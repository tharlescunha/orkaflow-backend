"""P6: fila de entrada por automação (enfileirar, reservar, fechar com maestro.item, devolver quando a task cai)."""
import unittest
from types import SimpleNamespace

from app.core.exceptions import NotFoundException, ValidationException
from app.domain.enums import TaskStatus
from app.models.queue_item import QueueItem
from app.services.queue_service import QueueService
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


def _items(*refs):
    return [SimpleNamespace(ref=r, payload={"n": r}) for r in refs]


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation()
        self.task = self.fx.task(self.auto, self.version, runner=self.runner)
        self.svc = QueueService(self.db)

    def _status(self, ref):
        return self.db.query(QueueItem).filter_by(ref=ref).order_by(QueueItem.id.desc()).first().status

    def test_enqueue_ignores_duplicates_of_open_items_and_lists_counts(self):
        self.assertEqual(self.svc.enqueue(self.auto.id, _items("A", "B"))["added"], 2)
        again = self.svc.enqueue(self.auto.id, _items("B", "C"))
        self.assertEqual((again["added"], again["duplicated"]), (1, 1))
        data = self.svc.list_items(self.auto.id)
        self.assertEqual(data["counts"]["pending"], 3)
        self.assertEqual(data["items"][0]["payload"], {"n": "A"})

    def test_enqueue_validates_unknown_automation_empty_ref_and_big_payload(self):
        with self.assertRaises(NotFoundException):
            self.svc.enqueue(99999, _items("A"))
        with self.assertRaises(ValidationException):
            self.svc.enqueue(self.auto.id, _items("  "))
        big = [SimpleNamespace(ref="X", payload={"d": "x" * 25000})]
        with self.assertRaises(ValidationException):
            self.svc.enqueue(self.auto.id, big)

    def test_claim_reserves_in_order_respects_limit_and_is_idempotent(self):
        self.svc.enqueue(self.auto.id, _items("A", "B", "C"))
        got = self.svc.claim_for_task(self.task, limit=2)
        self.assertEqual([i["ref"] for i in got], ["A", "B"])
        self.assertEqual([i["status"] for i in got], ["processing", "processing"])
        self.assertEqual([i["ref"] for i in self.svc.claim_for_task(self.task, limit=2)], ["A", "B"])
        self.assertEqual(self._status("C"), "pending")

    def test_claim_with_empty_queue_returns_nothing(self):
        self.assertEqual(self.svc.claim_for_task(self.task), [])

    def test_other_automation_items_are_never_claimed(self):
        other, _v = self.fx.automation()
        self.svc.enqueue(other.id, _items("Z"))
        self.assertEqual(self.svc.claim_for_task(self.task), [])

    def test_maestro_item_closes_the_queue_item(self):
        self.svc.enqueue(self.auto.id, _items("A", "B"))
        self.svc.claim_for_task(self.task)
        self.svc.apply_task_item_results(self.task.id, [("A", "success", None), ("B", "business_error", "Cliente bloqueado")])
        self.assertEqual(self._status("A"), "success")
        self.assertEqual(self._status("B"), "business_error")

    def test_worker_items_route_feeds_the_queue(self):
        worker = WorkerService(self.db)
        worker._authenticate_runner = lambda uuid, token: self.runner
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(self.task)
        payload = SimpleNamespace(uuid="u", token="t", items=[SimpleNamespace(ref="A", status="success", message=None)])
        worker.create_task_items(self.task.id, payload)
        self.assertEqual(self._status("A"), "success")

    def test_failed_task_returns_items_until_the_attempt_limit(self):
        self.svc.enqueue(self.auto.id, _items("A"))
        for expected in ("pending", "pending", "system_error"):
            self.svc.claim_for_task(self.task)
            self.svc.release_task_items(self.task.id, finished_ok=False)
            self.assertEqual(self._status("A"), expected)

    def test_finished_task_without_report_marks_system_error(self):
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(self.task)
        self.svc.release_task_items(self.task.id, finished_ok=True)
        self.assertEqual(self._status("A"), "system_error")

    def test_orphans_of_tasks_ended_elsewhere_are_released_on_next_claim(self):
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(self.task)
        self.task.status = TaskStatus.FORCED_STOP  # parada manual / watchdog: não passa pelo finish do worker
        self.db.commit()
        second = self.fx.task(self.auto, self.version, runner=self.runner)
        got = self.svc.claim_for_task(second)
        self.assertEqual([i["ref"] for i in got], ["A"])
        self.assertEqual(got[0]["task_id"], second.id)

    def test_cancel_and_retry(self):
        self.svc.enqueue(self.auto.id, _items("A"))
        item_id = self.svc.list_items(self.auto.id)["items"][0]["id"]
        self.assertEqual(self.svc.cancel(self.auto.id, item_id)["status"], "canceled")
        with self.assertRaises(ValidationException):
            self.svc.cancel(self.auto.id, item_id)
        self.assertEqual(self.svc.retry(self.auto.id, item_id)["status"], "pending")
        with self.assertRaises(ValidationException):
            self.svc.retry(self.auto.id, item_id)  # já pendente
        with self.assertRaises(NotFoundException):
            self.svc.cancel(self.auto.id + 1, item_id)


class DialectTests(unittest.TestCase):
    def test_queries_compile_for_sql_server(self):
        from sqlalchemy import select, update
        from sqlalchemy.dialects import mssql

        from app.models.task import Task

        stmts = [
            update(QueueItem).where(QueueItem.id.in_([1, 2]), QueueItem.status == "pending")
            .values(status="processing", task_id=1, attempts=QueueItem.attempts + 1),
            select(QueueItem.task_id).join(Task, Task.id == QueueItem.task_id)
            .where(QueueItem.status == "processing", Task.status.in_([TaskStatus.ERROR])).distinct(),
        ]
        for stmt in stmts:
            str(stmt.compile(dialect=mssql.dialect()))


if __name__ == "__main__":
    unittest.main()
