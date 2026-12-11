"""Um erro no gatilho de sucesso não pode desfazer o FINISHED que o robô já informou (relato de 11/12/2026).

No SQL Server um erro dentro do gatilho cancela a transação inteira; o savepoint some junto e o FINISHED, ainda sem
commit, ia com ele (a task ficava "executando" até o watchdog dar timeout)."""
import types
import unittest
from unittest import mock

from app.domain.enums import TaskStatus
from app.models.task_log import TaskLog
from app.services.automation_trigger_service import AutomationTriggerService
from app.services.worker_service import WorkerService
from tests.test_concurrency_watchdog import Fixture


def _abort_whole_transaction(self, parent_task):
    """Simula o SQL Server: o erro cancela a transação inteira (não só o savepoint) e o erro original fica por baixo."""
    self.db.rollback()
    try:
        raise TimeoutError("consulta bloqueada por 19 s")
    except TimeoutError:
        raise RuntimeError("Cannot roll back sa_savepoint_1 (6401)")


class GatilhoNaoPerdeFinalizadoTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.runner = self.f.runner("r1", max_concurrency=2)
        self.auto, self.version = self.f.automation("background", runners=[self.runner])
        self.task = self.f.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.f.db.commit()
        self.svc = WorkerService(self.f.db)

    def _payload(self):
        return types.SimpleNamespace(
            uuid=self.runner.uuid, token=self.f.token, status=TaskStatus.FINISHED,
            final_message="ok", result_json=None, items_processed=1, items_failed=0,
        )

    def test_finish_task_keeps_finished_when_the_trigger_aborts_the_transaction(self):
        with mock.patch.object(AutomationTriggerService, "_create_success_followups", _abort_whole_transaction):
            self.svc.finish_task(self.task.id, self._payload())
        self.f.db.expire_all()
        self.assertEqual(self.f.db.get(type(self.task), self.task.id).status, TaskStatus.FINISHED)

    def test_warning_names_the_original_cause(self):
        with mock.patch.object(AutomationTriggerService, "_create_success_followups", _abort_whole_transaction):
            self.svc.finish_task(self.task.id, self._payload())
        self.f.db.expire_all()
        messages = [log.message for log in self.f.db.query(TaskLog).filter(TaskLog.task_id == self.task.id)]
        warning = next(m for m in messages if "Gatilho de sucesso falhou" in m)
        self.assertIn("consulta bloqueada por 19 s", warning)

    def test_update_task_status_keeps_finished_too(self):
        with mock.patch.object(AutomationTriggerService, "_create_success_followups", _abort_whole_transaction):
            self.svc.update_task_status(self.task.id, self._payload())
        self.f.db.expire_all()
        self.assertEqual(self.f.db.get(type(self.task), self.task.id).status, TaskStatus.FINISHED)


if __name__ == "__main__":
    unittest.main()
