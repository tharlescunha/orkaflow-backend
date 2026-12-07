"""D3: retenção de anexos de tasks antigas (apaga só o arquivo de tasks terminadas há muito tempo)."""
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects import mssql

from app.domain.enums import TaskStatus
from app.models.task_attachment import TaskAttachment
from app.services import maintenance_service as ms

from tests.test_concurrency_watchdog import Fixture


def _attach(db, task, name="a.xlsx", size=1024):
    db.add(TaskAttachment(task_id=task.id, filename=name, content_type="x", size_bytes=size, content=b"x" * 10))


class AttachmentRetentionTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        auto, version = self.f.automation()
        now = datetime.now(UTC)
        self.old = self.f.task(auto, version, status=TaskStatus.FINISHED, finished_at=now - timedelta(days=90))
        self.recent = self.f.task(auto, version, status=TaskStatus.FINISHED, finished_at=now - timedelta(days=5))
        self.running = self.f.task(auto, version, status=TaskStatus.RUNNING)
        for task in (self.old, self.recent, self.running):
            _attach(self.db, task, size=2 * 1024 * 1024)
            _attach(self.db, task, name="b.pdf", size=1024 * 1024)
        self.db.commit()

    def _count(self, task):
        return int(self.db.scalar(select(func.count()).select_from(TaskAttachment).where(TaskAttachment.task_id == task.id)))

    def test_minimum_retention_is_enforced(self):
        with self.assertRaises(ValueError):
            ms.preview_old_attachments(self.db, 10)
        with self.assertRaises(ValueError):
            ms.purge_old_attachments(self.db, 29)

    def test_preview_counts_only_old_finished_tasks_and_changes_nothing(self):
        preview = ms.preview_old_attachments(self.db, 60)
        self.assertEqual((preview["attachments"], preview["megabytes"]), (2, 3.0))
        self.assertEqual(self._count(self.old), 2)

    def test_purge_removes_only_old_attachments_and_keeps_the_task(self):
        result = ms.purge_old_attachments(self.db, 60, pause_seconds=0)
        self.assertEqual((result["deleted"], result["megabytes"]), (2, 3.0))
        self.assertTrue(result["finished"])
        self.assertEqual(self._count(self.old), 0)
        self.assertEqual(self._count(self.recent), 2)
        self.assertEqual(self._count(self.running), 2)
        self.assertIsNotNone(self.db.get(type(self.old), self.old.id))
        again = ms.purge_old_attachments(self.db, 60, pause_seconds=0)
        self.assertEqual(again["deleted"], 0)

    def test_batch_limit_leaves_the_rest_for_the_next_run(self):
        for _ in range(ms.ATTACHMENTS_PER_BATCH + 5):
            _attach(self.db, self.old, size=10)
        self.db.commit()
        first = ms.purge_old_attachments(self.db, 60, max_batches=1, pause_seconds=0)
        self.assertFalse(first["finished"])
        self.assertEqual(first["deleted"], ms.ATTACHMENTS_PER_BATCH)
        rest = ms.purge_old_attachments(self.db, 60, pause_seconds=0)
        self.assertTrue(rest["finished"])
        self.assertEqual(self._count(self.old), 0)

    def test_sql_is_valid_for_sql_server(self):
        from sqlalchemy import delete

        from app.models.task import Task

        cutoff = datetime.now(UTC)
        stmts = [
            select(func.count(TaskAttachment.id), func.coalesce(func.sum(TaskAttachment.size_bytes), 0))
            .join(Task, Task.id == TaskAttachment.task_id).where(Task.finished_at < cutoff),
            select(TaskAttachment.id, TaskAttachment.size_bytes).join(Task, Task.id == TaskAttachment.task_id)
            .where(Task.finished_at < cutoff).order_by(TaskAttachment.id).limit(20),
            delete(TaskAttachment).where(TaskAttachment.id.in_([1, 2])),
        ]
        for stmt in stmts:
            str(stmt.compile(dialect=mssql.dialect()))


if __name__ == "__main__":
    unittest.main()
