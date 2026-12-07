"""D3: retenção de logs de tasks antigas (apaga só os logs de tasks terminadas há muito tempo)."""
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects import mssql

from app.domain.enums import TaskStatus
from app.models.task_log import TaskLog
from app.services import maintenance_service as ms

from tests.test_concurrency_watchdog import Fixture


class TaskLogRetentionTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        auto, version = self.f.automation()
        now = datetime.now(UTC)
        self.old = self.f.task(auto, version, status=TaskStatus.FINISHED, finished_at=now - timedelta(days=90))
        self.recent = self.f.task(auto, version, status=TaskStatus.FINISHED, finished_at=now - timedelta(days=5))
        self.running = self.f.task(auto, version, status=TaskStatus.RUNNING)  # sem finished_at
        for task in (self.old, self.recent, self.running):
            for i in range(3):
                self.db.add(TaskLog(task_id=task.id, level="INFO", message=f"linha {i}", source="WORKER"))
        self.db.commit()

    def _count(self, task):
        return int(self.db.scalar(select(func.count()).select_from(TaskLog).where(TaskLog.task_id == task.id)))

    def test_minimum_retention_is_enforced(self):
        with self.assertRaises(ValueError):
            ms.preview_old_task_logs(self.db, 10)
        with self.assertRaises(ValueError):
            ms.purge_old_task_logs(self.db, 29)

    def test_preview_counts_only_old_finished_tasks_and_changes_nothing(self):
        preview = ms.preview_old_task_logs(self.db, 60)
        self.assertEqual(preview["tasks_with_old_logs"], 1)
        self.assertEqual(self._count(self.old), 3)

    def test_purge_removes_only_logs_of_old_tasks(self):
        result = ms.purge_old_task_logs(self.db, 60, pause_seconds=0)
        self.assertEqual((result["tasks_cleaned"], result["rows_deleted"]), (1, 3))
        self.assertTrue(result["finished"])
        self.assertEqual(self._count(self.old), 0)
        self.assertEqual(self._count(self.recent), 3)
        self.assertEqual(self._count(self.running), 3)
        again = ms.purge_old_task_logs(self.db, 60, pause_seconds=0)
        self.assertEqual((again["tasks_cleaned"], again["rows_deleted"]), (0, 0))

    def test_batch_limit_leaves_the_rest_for_the_next_run(self):
        auto, version = self.f.automation()
        old_finished = datetime.now(UTC) - timedelta(days=100)
        for _ in range(7):
            task = self.f.task(auto, version, status=TaskStatus.FINISHED, finished_at=old_finished)
            self.db.add(TaskLog(task_id=task.id, level="INFO", message="x", source="WORKER"))
        self.db.commit()
        first = ms.purge_old_task_logs(self.db, 60, max_batches=1, pause_seconds=0)
        self.assertFalse(first["finished"])
        self.assertEqual(first["tasks_cleaned"], ms.LOG_TASKS_PER_BATCH)
        rest = ms.purge_old_task_logs(self.db, 60, pause_seconds=0)
        self.assertTrue(rest["finished"])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(TaskLog).where(TaskLog.task_id == self.old.id)), 0)

    def test_sql_is_valid_for_sql_server(self):
        from sqlalchemy import delete, exists

        from app.models.task import Task

        cutoff = datetime.now(UTC)
        select_sql = str(
            select(Task.id)
            .where(Task.finished_at < cutoff, exists().where(TaskLog.task_id == Task.id))
            .order_by(Task.id)
            .limit(5)
            .compile(dialect=mssql.dialect())
        )
        delete_sql = str(delete(TaskLog).where(TaskLog.task_id.in_([1, 2])).compile(dialect=mssql.dialect()))
        self.assertIn("EXISTS", select_sql)
        self.assertNotIn(" IS 0", select_sql)
        self.assertIn("DELETE FROM task_logs", delete_sql)


if __name__ == "__main__":
    unittest.main()
