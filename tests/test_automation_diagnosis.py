"""Diagnóstico "Por que não rodou?" (dez/2026): só lê e aponta o que impede a automação de rodar."""
import unittest
from datetime import UTC, datetime, timedelta

from app.core.exceptions import NotFoundException
from app.core.security import encrypt_credential_value
from app.domain.enums import CalendarType, SchedulePolicy, ScheduleStatus, ScheduleType, TaskStatus
from app.models.credential import Credential
from app.models.credential_item import CredentialItem
from app.models.schedule import Schedule
from app.models.task import Task
from app.services.automation_diagnosis_service import AutomationDiagnosisService

from tests.test_concurrency_watchdog import Fixture


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.db.commit()
        self.svc = AutomationDiagnosisService(self.db)

    def _diag(self):
        return self.svc.diagnose(self.auto.id)

    def _check(self, result, key):
        return next(c for c in result["checks"] if c["key"] == key)

    def _schedule(self, **kw):
        schedule = Schedule(
            name="a cada 30 min", automation_id=self.auto.id, schedule_type=ScheduleType.CALENDAR,
            calendar_type=CalendarType.MINUTE, interval_value=30, policy=SchedulePolicy.IGNORE_IF_RUNNING,
            status=ScheduleStatus.ACTIVE, active=True, timezone="UTC",
            next_run_at=datetime.now(UTC) + timedelta(minutes=12), start_at=datetime.now(UTC) - timedelta(hours=1), **kw,
        )
        self.db.add(schedule)
        self.db.commit()
        return schedule

    def test_healthy_automation_has_nothing_in_the_way(self):
        self._schedule()
        result = self._diag()
        self.assertEqual(result["verdict"]["level"], "ok")
        self.assertEqual(self._check(result, "maquinas")["status"], "ok")
        self.assertIn("próxima execução em 1", self._check(result, "agendamento")["detail"])

    def test_inactive_automation_and_bot(self):
        self.auto.active = False
        self.db.commit()
        result = self._diag()
        self.assertEqual(result["verdict"]["level"], "fail")
        self.assertIn("inativa", result["verdict"]["detail"])

        self.auto.active = True
        self.auto.bot.active = False
        self.db.commit()
        self.assertIn("bot", self._diag()["verdict"]["detail"].lower())

    def test_no_machine_linked(self):
        other, _ = self.f.automation(runners=[])
        self.db.commit()
        result = self.svc.diagnose(other.id)
        self.assertEqual(result["verdict"]["title"], "Não há máquina disponível")
        self.assertIn("Nenhuma máquina vinculada", result["verdict"]["detail"])

    def test_machine_in_maintenance_or_offline_or_disabled(self):
        self.runner.config.maintenance_mode = True
        self.db.commit()
        self.assertIn("manutenção", self._check(self._diag(), "maquinas")["detail"])

        self.runner.config.maintenance_mode = False
        self.runner.last_heartbeat = datetime.now(UTC) - timedelta(hours=2)
        self.db.commit()
        self.assertIn("sem sinal de vida", self._check(self._diag(), "maquinas")["detail"])

        self.runner.last_heartbeat = datetime.now(UTC)
        self.runner.enabled = False
        self.db.commit()
        self.assertIn("desabilitada", self._check(self._diag(), "maquinas")["detail"])

    def test_one_machine_down_but_another_available_is_not_a_failure(self):
        second = self.f.runner("r2", host="H2")
        from app.models.automation_runner import AutomationRunner

        self.db.add(AutomationRunner(automation_id=self.auto.id, runner_id=second.id))
        self.runner.enabled = False
        self.db.commit()
        check = self._check(self._diag(), "maquinas")
        self.assertEqual(check["status"], "info")
        self.assertIn("r2", check["detail"])

    def test_blocked_credential(self):
        credential = Credential(label="SAP produção", repository_id=self.auto.repository_id, active=True,
                                status="senha_expirada", status_reason="SAP: senha expirou")
        self.db.add(credential)
        self.db.flush()
        self.db.add(CredentialItem(credential_id=credential.id, key_name="senha", value_type="password",
                                   encrypted_value=encrypt_credential_value("x"), masked_preview="*"))
        self.auto.default_parameters_json = {"dados_acesso": {"credential_id": credential.id, "itens": {"senha": None}}}
        self.db.commit()
        result = self._diag()
        self.assertEqual(result["verdict"]["title"], "A senha está bloqueada")
        self.assertIn("SAP produção", result["verdict"]["detail"])

    def test_paused_schedule_shows_the_reason(self):
        schedule = self._schedule()
        schedule.status = ScheduleStatus.PAUSED
        schedule.active = False
        schedule.paused_reason = "credencial_invalida"
        schedule.last_error = "Pausado automaticamente: SIGAM recusou o login."
        self.db.commit()
        result = self._diag()
        self.assertEqual(result["verdict"]["title"], "O agendamento não está rodando")
        self.assertIn("credencial_invalida", result["verdict"]["detail"])
        self.assertIn("SIGAM", result["verdict"]["detail"])

    def test_waiting_task_in_front_explains_the_queue(self):
        self._schedule()
        task = self.f.task(self.auto, self.ver, TaskStatus.WAITING, waiting_reason="Aguardando runner: nenhum elegível")
        self.db.commit()
        result = self._diag()
        self.assertEqual(result["verdict"]["title"], "Tem uma task parada na frente")
        self.assertIn(f"#{task.id}", result["verdict"]["detail"])
        self.assertIn("nenhum elegível", result["verdict"]["detail"])

    def test_running_task_is_informational(self):
        self.f.task(self.auto, self.ver, TaskStatus.RUNNING, runner=self.runner, started_at=datetime.now(UTC) - timedelta(minutes=3))
        self.db.commit()
        self.assertEqual(self._diag()["verdict"]["title"], "Está rodando agora")

    def test_stop_requested_task_blocks_and_is_called_out(self):
        self.f.task(self.auto, self.ver, TaskStatus.STOP_REQUESTED, runner=self.runner, last_update_at=datetime.now(UTC) - timedelta(hours=1))
        self.db.commit()
        result = self._diag()
        self.assertEqual(self._check(result, "fila")["status"], "warn")
        self.assertIn("pedido de parada", result["verdict"]["detail"])

    def test_last_failures_counted_and_tests_ignored(self):
        now = datetime.now(UTC)
        for minutes, status, message in ((50, TaskStatus.FINISHED, "ok"), (30, TaskStatus.ERROR, "falha 1"), (10, TaskStatus.ERROR, "SIGAM recusou o login")):
            self.f.task(self.auto, self.ver, status, runner=self.runner, final_message=message,
                        finished_at=now - timedelta(minutes=minutes))
        self.f.task(self.auto, self.ver, TaskStatus.FINISHED, runner=self.runner, is_test=True, final_message="teste ok",
                    finished_at=now)  # teste mais recente não esconde a falha real
        self.db.commit()
        result = self._diag()
        self.assertEqual(result["verdict"]["title"], "Rodou, mas a última execução falhou")
        self.assertIn("2 falhas seguidas", result["verdict"]["detail"])
        self.assertIn("SIGAM recusou o login", result["verdict"]["detail"])

    def test_unknown_automation(self):
        with self.assertRaises(NotFoundException):
            self.svc.diagnose(999999)

    def test_diagnosis_writes_nothing(self):
        self._schedule()
        self.f.task(self.auto, self.ver, TaskStatus.WAITING)
        self.db.commit()
        before = (self.db.query(Task).count(), self.db.query(Schedule).count())
        self._diag()
        self.db.rollback()
        self.assertEqual((self.db.query(Task).count(), self.db.query(Schedule).count()), before)


if __name__ == "__main__":
    unittest.main()
