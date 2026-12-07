"""Achados da 3ª bateria independente (08/12/2026): segredo entre automações, refs que só mudam de caixa, dot-segments, avisos."""
import os
import unittest
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from app.core.git_url import unsafe_git_url_reason
from app.core.security import MASKED_PREVIEW
from app.domain.enums import TaskStatus
from app.models.event_rule import EventRule
from app.models.queue_item import QueueItem
from app.models.task import Task
from app.models.task_parameter import TaskParameter
from app.schemas.task import TaskParameterCreate
from app.services import ops_alert_service
from app.services.credential_service import CredentialExpirationService
from app.services.ops_alert_service import OpsAlertService
from app.services.queue_service import QueueService
from app.services.task_service import TaskService

from tests.test_concurrency_watchdog import Fixture


def _items(*refs):
    return [SimpleNamespace(ref=r, payload=None) for r in refs]


class SecretRestoreScopeTests(unittest.TestCase):
    def test_nao_copia_segredo_de_task_de_outra_automacao(self):
        fx = Fixture()
        runner = fx.runner()
        a, va = fx.automation(runners=(runner,))
        b, vb = fx.automation(runners=(runner,))
        da_a = fx.task(a, va, status=TaskStatus.FINISHED)
        fx.db.add(TaskParameter(task_id=da_a.id, parameter_name="senha", parameter_value="SEGREDO-A", is_secret=True))
        fx.db.commit()
        provided = {"senha": TaskParameterCreate(parameter_name="senha", parameter_value=MASKED_PREVIEW, is_secret=True)}
        TaskService(fx.db)._restore_masked_parameters(provided, da_a.id, b.id)
        self.assertIsNone(provided["senha"].parameter_value)

    def test_task_pai_inexistente_nao_levanta_nem_vaza(self):
        fx = Fixture()
        provided = {"s": TaskParameterCreate(parameter_name="s", parameter_value=MASKED_PREVIEW, is_secret=True)}
        TaskService(fx.db)._restore_masked_parameters(provided, 99999, 1)
        self.assertIsNone(provided["s"].parameter_value)

    def test_da_mesma_automacao_continua_funcionando_e_so_secretos(self):
        fx = Fixture()
        runner = fx.runner()
        a, va = fx.automation(runners=(runner,))
        pai = fx.task(a, va, status=TaskStatus.FINISHED)
        fx.db.add(TaskParameter(task_id=pai.id, parameter_name="senha", parameter_value="real", is_secret=True))
        fx.db.add(TaskParameter(task_id=pai.id, parameter_name="filial", parameter_value="010", is_secret=False))
        fx.db.commit()
        provided = {
            "senha": TaskParameterCreate(parameter_name="senha", parameter_value=MASKED_PREVIEW, is_secret=True),
            "filial": TaskParameterCreate(parameter_name="filial", parameter_value=MASKED_PREVIEW, is_secret=True),
        }
        TaskService(fx.db)._restore_masked_parameters(provided, pai.id, a.id)
        self.assertEqual("real", provided["senha"].parameter_value)
        self.assertIsNone(provided["filial"].parameter_value)  # parâmetro comum do pai não vira segredo


class QueueCaseTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = QueueService(self.db)

    def test_ref_que_so_muda_de_caixa_conta_como_repetido(self):
        out = self.svc.enqueue(self.auto.id, _items("Pedido-1", "pedido-1", "PEDIDO-1"))
        self.assertEqual((1, 2), (out["added"], out["duplicated"]))
        self.assertEqual(1, self.db.query(QueueItem).count())
        self.assertEqual(1, self.svc.enqueue(self.auto.id, _items("pEDIDO-1"))["duplicated"])


class GitDotSegmentTests(unittest.TestCase):
    def test_dot_segments_nao_furam_a_lista_de_organizacao(self):
        with mock.patch.dict(os.environ, {"GIT_ALLOWED_HOSTS": "dev.azure.com/alzgraos"}):
            for url in (
                "https://dev.azure.com/alzgraos/../evil/x",
                "https://dev.azure.com/alzgraos/./x/../../evil",
                "https://dev.azure.com/alzgraos/%2e%2e/evil/x",
            ):
                self.assertIn("lista de servidores", unsafe_git_url_reason(url) or "", url)
            self.assertIsNone(unsafe_git_url_reason("https://dev.azure.com/alzgraos/PPI/_git/bot"))


class AlertWithoutRuleTests(unittest.TestCase):
    def setUp(self):
        ops_alert_service.reset_memory()
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = OpsAlertService(self.db)

    def _rule(self, trigger):
        self.db.add(EventRule(name="A", trigger_type=trigger, scope_type="all", url="http://x", body_template="{{erro}}", active=True))
        self.db.commit()

    def test_fila_parada_sem_regra_avisa_quando_a_regra_for_criada(self):
        t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        t.created_at = datetime.now(UTC) - timedelta(hours=1)
        self.db.commit()
        self.assertEqual(0, self.svc.check_queue_waits())
        self._rule("task_queue_wait")
        self.assertEqual(1, self.svc.check_queue_waits())
        self.assertEqual(0, self.svc.check_queue_waits())

    def test_vencimento_sem_regra_nao_queima_o_aviso(self):
        from app.models.credential import Credential

        cred = Credential(label="SAP", repository_id=self.fx.repo.id, active=True)
        self.db.add(cred)
        self.db.commit()
        CredentialExpirationService(self.db).set(cred.id, date(2026, 12, 10), 7)
        self.assertEqual(0, self.svc.check_credential_expirations(today=date(2026, 12, 8)))
        self._rule("credential_expiring")
        self.assertEqual(1, self.svc.check_credential_expirations(today=date(2026, 12, 8)))


if __name__ == "__main__":
    unittest.main()


class StressFixesTests(unittest.TestCase):
    def setUp(self):
        ops_alert_service.reset_memory()
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = QueueService(self.db)

    def test_varredura_espera_a_carencia_antes_de_devolver(self):
        task = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(task)
        task.status = TaskStatus.TIMEOUT
        task.finished_at = datetime.now(UTC)
        self.db.commit()
        self.assertEqual(0, self.svc.release_all_orphans())  # acabou de terminar: o robô ainda pode reportar o item
        task.finished_at = datetime.now(UTC) - timedelta(minutes=10)
        self.db.commit()
        self.assertEqual(1, self.svc.release_all_orphans())

    def test_fila_alerta_nao_deixa_as_200_mais_antigas_travarem_as_outras(self):
        self.db.add(EventRule(name="A", trigger_type="task_queue_wait", scope_type="all", url="http://x", body_template="{{erro}}", active=True))
        old = datetime.now(UTC) - timedelta(hours=2)
        ids = []
        for _ in range(25):
            t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
            t.created_at = old
            ids.append(t.id)
        self.db.commit()
        total = 0
        for _ in range(4):
            total += OpsAlertService(self.db).check_queue_waits()
            self.db.commit()
        self.assertEqual(25, total)  # 20 por ciclo: todas avisam, nenhuma fica para sempre de fora

    def test_ciclo_que_falha_no_commit_nao_queima_o_aviso(self):
        self.db.add(EventRule(name="A", trigger_type="task_queue_wait", scope_type="all", url="http://x", body_template="{{erro}}", active=True))
        t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        t.created_at = datetime.now(UTC) - timedelta(hours=1)
        self.db.commit()
        self.assertEqual(1, OpsAlertService(self.db).check_queue_waits())
        self.db.rollback()  # commit do ciclo falhou
        ops_alert_service.forget_uncommitted()
        self.assertEqual(1, OpsAlertService(self.db).check_queue_waits())

    def test_throttle_cheio_nao_destrava_quem_esta_bloqueado(self):
        from app.core import login_throttle as lt

        th = lt.LoginThrottle()
        for _ in range(th.max_failures):
            th.register_failure("ip|alvo")
        with mock.patch.object(lt, "MAX_KEYS", 50):
            for i in range(200):
                th.register_failure(f"ip|outro{i}")
        with self.assertRaises(Exception):
            th.check("ip|alvo")
