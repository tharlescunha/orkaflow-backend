"""Rotas curtas do worker repetem a chamada quando o banco escolhe a sessão como vítima de deadlock (1205)."""
import unittest
from unittest import mock

from sqlalchemy.exc import OperationalError

from app.api.v1 import worker_credential_pools, worker_errors, worker_logs, worker_tasks, worker_telemetry
from app.core import db_retry
from app.core.db_retry import run_with_retry


def deadlock():
    return OperationalError("stmt", {}, Exception("Transaction (Process ID 61) was deadlocked ... chosen as the deadlock victim. (1205)"))


class FakeDb:
    def __init__(self):
        self.rollbacks = 0

    def rollback(self):
        self.rollbacks += 1


class RunWithRetryTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(db_retry.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retries_after_deadlock_and_rolls_back(self):
        db = FakeDb()
        calls = []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise deadlock()
            return "ok"

        self.assertEqual(run_with_retry(db, fn), "ok")
        self.assertEqual(len(calls), 2)
        self.assertEqual(db.rollbacks, 1)

    def test_gives_up_after_three_tries(self):
        db = FakeDb()
        calls = []

        def fn():
            calls.append(1)
            raise deadlock()

        with self.assertRaises(OperationalError):
            run_with_retry(db, fn)
        self.assertEqual(len(calls), 3)

    def test_other_database_error_is_not_retried(self):
        db = FakeDb()
        calls = []

        def fn():
            calls.append(1)
            raise OperationalError("stmt", {}, Exception("Login failed for user (18456)"))

        with self.assertRaises(OperationalError):
            run_with_retry(db, fn)
        self.assertEqual(len(calls), 1)
        self.assertEqual(db.rollbacks, 0)


class RoutesRetryTests(unittest.TestCase):
    """Cada rota protegida: a 1ª chamada ao serviço dá deadlock, a 2ª funciona e a resposta é a do serviço."""

    def setUp(self):
        patcher = mock.patch.object(db_retry.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = FakeDb()

    def _check(self, module, method, call):
        calls = []

        def impl(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise deadlock()
            return {"ok": method}

        with mock.patch.object(module.WorkerService, method, side_effect=impl):
            self.assertEqual(call(), {"ok": method})
        self.assertEqual(len(calls), 2, method)
        self.assertEqual(self.db.rollbacks, 1, method)

    def test_task_routes(self):
        p = object()
        for route, method in [
            (worker_tasks.claim_task, "claim_task"),
            (worker_tasks.check_task_status, "check_task_status"),
            (worker_tasks.update_task_status, "update_task_status"),
            (worker_tasks.finish_task, "finish_task"),
            (worker_tasks.update_task_progress, "update_task_progress"),
            (worker_tasks.create_task_attachment, "create_task_attachment"),
            (worker_tasks.create_task_items, "create_task_items"),
            (worker_tasks.claim_queue_items, "claim_queue_items"),
            (worker_tasks.report_credential_alert, "report_credential_alert"),
        ]:
            self.db.rollbacks = 0
            with self.subTest(method=method):
                self._check(worker_tasks, method, lambda route=route: route(1, p, self.db))

    def test_log_error_and_telemetry_routes(self):
        p = object()
        for module, route, method in [
            (worker_logs, worker_logs.create_worker_task_log, "create_task_log"),
            (worker_logs, worker_logs.create_worker_task_logs_batch, "create_task_logs_batch"),
            (worker_errors, worker_errors.create_worker_task_error, "create_task_error"),
            (worker_telemetry, worker_telemetry.create_worker_task_telemetry, "create_task_telemetry"),
        ]:
            self.db.rollbacks = 0
            with self.subTest(method=method):
                self._check(module, method, lambda route=route: route(1, p, self.db))

    def test_credential_pool_routes(self):
        p = object()
        self._check(worker_credential_pools, "acquire_pool_credential", lambda: worker_credential_pools.acquire(p, self.db))
        self.db.rollbacks = 0
        self._check(worker_credential_pools, "renew_pool_leases", lambda: worker_credential_pools.renew(1, p, self.db))
        self.db.rollbacks = 0
        self._check(worker_credential_pools, "confirm_pool_release", lambda: worker_credential_pools.released(1, p, self.db))


if __name__ == "__main__":
    unittest.main()
