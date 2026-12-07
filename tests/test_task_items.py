"""P1: itens por execução reportados pelo robô; resumo por resultado; nada que já existia muda."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app.core.exceptions import ForbiddenException, NotFoundException
from app.services.task_service import TaskService
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


class TaskItemsTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        auto, version = self.fx.automation()
        self.task = self.fx.task(auto, version, runner=self.runner)
        self.worker = WorkerService(self.db)
        self.worker._authenticate_runner = lambda uuid, token: self.runner  # a autenticação tem testes próprios

    def _post(self, items):
        payload = SimpleNamespace(uuid="u", token="t", items=[SimpleNamespace(**i) for i in items])
        return self.worker.create_task_items(self.task.id, payload)

    def test_saves_items_and_summarizes_by_result(self):
        result = self._post([
            {"ref": "A", "status": "success", "message": None},
            {"ref": "B", "status": "business_error", "message": "Cliente bloqueado"},
            {"ref": "C", "status": "system_error", "message": "Portal fora"},
            {"ref": "D", "status": "success", "message": None},
        ])
        self.assertEqual(result["saved"], 4)
        data = TaskService(self.db).list_task_items(self.task.id)
        self.assertEqual((data["total"], data["success"], data["business_error"], data["system_error"]), (4, 2, 1, 1))
        only_errors = TaskService(self.db).list_task_items(self.task.id, status="business_error")
        self.assertEqual([i["ref"] for i in only_errors["items"]], ["B"])

    def test_unknown_status_becomes_system_error(self):
        self._post([{"ref": "X", "status": "sucesso??", "message": None}])
        self.assertEqual(TaskService(self.db).list_task_items(self.task.id)["system_error"], 1)

    def test_limit_per_task_is_enforced(self):
        self.worker.TASK_ITEMS_MAX = 3
        self._post([{"ref": str(i), "status": "success", "message": None} for i in range(2)])
        result = self._post([{"ref": str(i), "status": "success", "message": None} for i in range(5)])
        self.assertEqual((result["received"], result["saved"]), (5, 1))
        self.assertEqual(TaskService(self.db).list_task_items(self.task.id)["total"], 3)

    def test_task_without_items_is_just_empty(self):
        data = TaskService(self.db).list_task_items(self.task.id)
        self.assertEqual((data["items"], data["total"]), ([], 0))

    def test_unknown_task_is_404_and_foreign_task_is_forbidden(self):
        with self.assertRaises(NotFoundException):
            TaskService(self.db).list_task_items(999999)
        other = self.fx.runner(name="r2", host="HOST2")
        self.worker._authenticate_runner = lambda uuid, token: other
        with self.assertRaises(ForbiddenException):
            self._post([{"ref": "A", "status": "success", "message": None}])

    def test_listing_never_breaks_when_the_table_is_missing(self):
        svc = TaskService(self.db)
        real_execute = self.db.execute
        calls = {"n": 0}

        def flaky(*a, **k):
            calls["n"] += 1
            if "task_items" in str(a[0]):
                raise RuntimeError("no such table: task_items")
            return real_execute(*a, **k)

        with mock.patch.object(self.db, "execute", side_effect=flaky):
            data = svc.list_task_items(self.task.id)
        self.assertEqual(data["total"], 0)


if __name__ == "__main__":
    unittest.main()
