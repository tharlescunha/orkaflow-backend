"""Plano de escala do banco, passo 3 (17/12/2026): a criação de task confere "já existe task aberta" sem trava.

Quem decide a corrida é o índice único uq_tasks_one_open_per_automation. `TaskRepository.create_guarded` cria a task
dentro de um savepoint e, se o banco recusar por causa desse índice, levanta OpenTaskAlreadyExists. Cada um dos cinco
lugares que criam task responde como sempre respondeu a "já existe task aberta" (mesma mensagem, mesmo resultado).
"""
import unittest
from datetime import UTC, datetime
from unittest import mock

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ValidationException
from app.domain.enums import CalendarType, SchedulePolicy, ScheduleStatus, ScheduleType, TaskLogLevel, TaskStatus
from app.models.automation_success_trigger import AutomationSuccessTrigger
from app.models.schedule import Schedule
from app.models.task import Task
from app.models.task_log import TaskLog
from app.repositories.task_repository import OpenTaskAlreadyExists, TaskRepository
from app.schemas.task import TaskCreate
from app.services.automation_trigger_service import AutomationTriggerService
from app.services.retry_service import schedule_retry_if_applicable
from app.services.scheduler_engine_service import OUTCOME_RETRY, SchedulerEngineService
from app.services.task_service import TaskService
from tests.test_concurrency_watchdog import Fixture

_ABERTOS = ("waiting", "scheduled", "ready", "running", "stop_requested")


def _indice_unico(db):
    """O mesmo índice do REGENTE (único e filtrado pelos 5 status abertos). O SQLite aceita índice filtrado."""
    lista = ",".join(f"'{s}','{s.upper()}'" for s in _ABERTOS)
    db.execute(text(
        f"CREATE UNIQUE INDEX uq_tasks_one_open_per_automation ON tasks (automation_id) WHERE status IN ({lista})"
    ))


def _corrida(repo_cls=TaskRepository):
    """Simula a corrida: a conferência diz 'livre'; o INSERT é recusado; a releitura acha a task do vencedor.

    Devolve (patch_criacao, patch_conferencia, vencedora)."""
    vencedora = mock.Mock(id=777)
    vencedora.status.value = "running"
    estado = {"recusou": False}

    def recusar(self, data):
        estado["recusou"] = True
        raise OpenTaskAlreadyExists()

    def conferir(self, automation_id, exclude_task_id=None, *, lock=True):
        return vencedora if estado["recusou"] else None

    return (
        mock.patch.object(repo_cls, "create_guarded", recusar),
        mock.patch.object(repo_cls, "get_open_task_for_automation", conferir),
        vencedora,
    )


class CreateGuardedTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.repo = TaskRepository(self.db)

    def tearDown(self):
        self.db.close()

    def _dados(self, **kw):
        base = {"automation_id": self.auto.id, "bot_version_id": self.ver.id, "status": TaskStatus.WAITING}
        base.update(kw)
        return base

    def test_cria_normalmente_quando_nao_ha_task_aberta(self):
        _indice_unico(self.db)
        task = self.repo.create_guarded(self._dados())
        self.assertIsNotNone(task.id)
        self.assertEqual(task.status, TaskStatus.WAITING)

    def test_indice_unico_recusa_a_segunda_e_a_primeira_continua_intacta(self):
        _indice_unico(self.db)
        primeira = self.repo.create_guarded(self._dados())
        self.db.commit()

        with self.assertRaises(OpenTaskAlreadyExists):
            self.repo.create_guarded(self._dados())

        # o savepoint desfez só a segunda; a sessão continua utilizável e a primeira está lá
        abertas = self.db.query(Task).filter(Task.automation_id == self.auto.id).all()
        self.assertEqual([t.id for t in abertas], [primeira.id])
        outra, _ = self.f.automation(runners=[self.runner])
        self.assertIsNotNone(self.repo.create_guarded(self._dados(automation_id=outra.id)).id)

    def test_task_fechada_nao_bloqueia_a_proxima(self):
        _indice_unico(self.db)
        self.repo.create_guarded(self._dados(status=TaskStatus.FINISHED))
        self.assertIsNotNone(self.repo.create_guarded(self._dados()).id)

    def test_outro_erro_de_integridade_nao_vira_task_aberta(self):
        erro = IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))
        with mock.patch.object(TaskRepository, "create", side_effect=erro):
            with self.assertRaises(IntegrityError):
                self.repo.create_guarded(self._dados())

    def test_erro_do_indice_no_formato_do_sql_server_e_reconhecido(self):
        msg = (
            "Cannot insert duplicate key row in object 'orkaflow.tasks' with unique index "
            "'uq_tasks_one_open_per_automation'. The duplicate key value is (12)."
        )
        erro = IntegrityError("INSERT", {}, Exception(msg))
        with mock.patch.object(TaskRepository, "create", side_effect=erro):
            with self.assertRaises(OpenTaskAlreadyExists):
                self.repo.create_guarded(self._dados())


class ConferenciaSemTravaTests(unittest.TestCase):
    """Os cinco lugares leem "task aberta" sem trava e usam a criação protegida."""

    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.auto, self.ver = self.f.automation(runners=[self.runner])

    def tearDown(self):
        self.db.close()

    def _schedule(self):
        s = Schedule(
            name="s", automation_id=self.auto.id, schedule_type=ScheduleType.CALENDAR,
            calendar_type=CalendarType.HOUR, interval_value=1, interval_unit="hours", priority=5,
            policy=SchedulePolicy.CREATE_ALWAYS, status=ScheduleStatus.ACTIVE, active=True, timezone="UTC",
            retry_max=2, retry_delay_seconds=300, retry_on_json=["erro", "timeout"],
        )
        self.db.add(s)
        self.db.flush()
        return s

    def _logs(self, task):
        return [log.message for log in self.db.query(TaskLog).filter(TaskLog.task_id == task.id).all()]

    def _espiar_conferencia(self):
        return mock.patch.object(
            TaskRepository, "get_open_task_for_automation",
            autospec=True, side_effect=lambda self_, *a, **kw: None,
        )

    # --- agendador ---------------------------------------------------------------------------------------------
    def test_agendador_confere_sem_trava(self):
        schedule = self._schedule()
        with self._espiar_conferencia() as conferir:
            outcome, _ = SchedulerEngineService(self.db)._create_task(schedule, datetime.now(UTC), datetime.now(UTC))
        self.assertEqual(outcome, "created")
        self.assertIs(conferir.call_args.kwargs.get("lock"), False)

    def test_agendador_corrida_vira_retry_com_a_mesma_mensagem(self):
        schedule = self._schedule()
        criacao, conferencia, vencedora = _corrida()
        with criacao, conferencia:
            outcome, motivo = SchedulerEngineService(self.db)._create_task(
                schedule, datetime.now(UTC), datetime.now(UTC)
            )
        self.assertEqual(outcome, OUTCOME_RETRY)
        self.assertEqual(
            motivo,
            "Já existe task 777 aberta (status=running) para a automação; nova execução aguardando.",
        )

    # --- criação manual / API ----------------------------------------------------------------------------------
    def test_manual_confere_sem_trava(self):
        with self._espiar_conferencia() as conferir:
            TaskService(self.db).create_manual_task(TaskCreate(automation_id=self.auto.id), created_by=self.f.user.id)
        self.assertIs(conferir.call_args.kwargs.get("lock"), False)

    def test_manual_corrida_vira_validation_com_a_mesma_mensagem(self):
        criacao, conferencia, vencedora = _corrida()
        with criacao, conferencia:
            with self.assertRaises(ValidationException) as ctx:
                TaskService(self.db).create_manual_task(
                    TaskCreate(automation_id=self.auto.id), created_by=self.f.user.id
                )
        self.assertEqual(
            ctx.exception.detail,
            "Ja existe task aberta para esta automacao (task_id=777, status=running).",
        )

    def test_manual_com_indice_real_recusa_a_segunda_com_mensagem_de_negocio(self):
        _indice_unico(self.db)
        svc = TaskService(self.db)
        svc.create_manual_task(TaskCreate(automation_id=self.auto.id), created_by=self.f.user.id)
        # a conferência amigável pega o caso normal; forçamos a corrida fazendo a conferência dizer "livre"
        with mock.patch.object(
            TaskRepository, "get_open_task_for_automation", autospec=True, side_effect=[None, mock.Mock(id=5)]
        ):
            with self.assertRaises(ValidationException) as ctx:
                svc.create_manual_task(TaskCreate(automation_id=self.auto.id), created_by=self.f.user.id)
        self.assertIn("Ja existe task aberta para esta automacao", str(ctx.exception.detail))

    # --- retentativa -------------------------------------------------------------------------------------------
    def _falha(self):
        schedule = self._schedule()
        return self.f.task(
            self.auto, self.ver, status=TaskStatus.ERROR, runner=self.runner, schedule_id=schedule.id
        )

    def test_retentativa_confere_sem_trava(self):
        task = self._falha()
        with self._espiar_conferencia() as conferir:
            self.assertIsNotNone(schedule_retry_if_applicable(self.db, task))
        self.assertIs(conferir.call_args.kwargs.get("lock"), False)

    def test_retentativa_corrida_pula_com_o_mesmo_motivo(self):
        task = self._falha()
        criacao, conferencia, vencedora = _corrida()
        with criacao, conferencia:
            self.assertIsNone(schedule_retry_if_applicable(self.db, task))
        self.assertTrue(any("já existe a task #777 aberta para a automação" in m for m in self._logs(task)))

    # --- gatilho de sucesso ------------------------------------------------------------------------------------
    def _gatilho(self):
        destino, destino_v = self.f.automation(runners=[self.runner])
        self.db.add(AutomationSuccessTrigger(
            source_automation_id=self.auto.id, target_automation_id=destino.id, active=True
        ))
        self.db.flush()
        pai = self.f.task(self.auto, self.ver, status=TaskStatus.FINISHED, runner=self.runner)
        return pai

    def test_gatilho_de_sucesso_confere_sem_trava(self):
        pai = self._gatilho()
        with self._espiar_conferencia() as conferir:
            filhos = AutomationTriggerService(self.db).create_success_followups(pai)
        self.assertEqual(len(filhos), 1)
        self.assertIs(conferir.call_args.kwargs.get("lock"), False)

    def test_gatilho_de_sucesso_corrida_avisa_e_nao_cria(self):
        pai = self._gatilho()
        criacao, conferencia, vencedora = _corrida()
        with criacao, conferencia:
            filhos = AutomationTriggerService(self.db).create_success_followups(pai)
        self.assertEqual(filhos, [])
        self.assertTrue(any("ja possui task aberta #777" in m for m in self._logs(pai)))

    # --- gatilho de entrada ------------------------------------------------------------------------------------
    def test_gatilho_de_entrada_confere_sem_trava(self):
        from app.services import input_trigger_service

        fonte = open(input_trigger_service.__file__, encoding="utf-8").read()
        self.assertIn("get_open_task_for_automation(trigger.automation_id, lock=False)", fonte)


if __name__ == "__main__":
    unittest.main()
