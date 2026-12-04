"""Logs da task em lote: uma chamada, várias linhas (dez/2026). Antes cada linha era uma chamada com 3 a 4 transações."""
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from pydantic import ValidationError

from app.core.exceptions import ForbiddenException, UnauthorizedException
from app.domain.enums import TaskLogLevel, TaskLogSource, TaskStatus
from app.models.task_log import TaskLog
from app.schemas.worker import WorkerTaskLogBatchCreate, WorkerTaskLogLine
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


def line(message, seq, level=TaskLogLevel.INFO, **kw):
    return SimpleNamespace(
        level=level, message=message, source=TaskLogSource.WORKER, reference=None, error_type=None,
        sequence_number=seq, event_code=None, logged_at=kw.get("logged_at"),
    )


class TaskLogsBatchTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = WorkerService(self.db)
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.task = self.f.task(self.auto, self.ver, status=TaskStatus.RUNNING, runner=self.runner)
        self.db.commit()

    def _payload(self, lines, **kw):
        return self.f.payload(self.runner, lines=lines, **kw)

    def _logs(self):
        return self.db.query(TaskLog).filter(TaskLog.task_id == self.task.id).order_by(TaskLog.sequence_number).all()

    def test_all_lines_are_saved_in_one_call(self):
        result = self.svc.create_task_logs_batch(self.task.id, self._payload([line("a", 1), line("b", 2), line("c", 3)]))
        self.assertEqual(result.received, 3)
        logs = self._logs()
        self.assertEqual([x.message for x in logs], ["a", "b", "c"])
        self.assertEqual([x.sequence_number for x in logs], [1, 2, 3])
        self.assertTrue(all(x.runner_id == self.runner.id for x in logs))

    def test_the_task_counts_as_active(self):
        self.task.last_update_at = datetime.now(UTC) - timedelta(minutes=9)
        self.db.commit()
        self.svc.create_task_logs_batch(self.task.id, self._payload([line("a", 1)]))
        self.db.refresh(self.task)
        last = self.task.last_update_at if self.task.last_update_at.tzinfo else self.task.last_update_at.replace(tzinfo=UTC)
        self.assertGreater(last, datetime.now(UTC) - timedelta(seconds=30))

    def test_logged_at_is_used_only_when_reasonable(self):
        now = datetime.now(UTC)
        recent = now - timedelta(seconds=40)
        self.svc.create_task_logs_batch(
            self.task.id,
            self._payload([
                line("recente", 1, logged_at=recent),
                line("futuro", 2, logged_at=now + timedelta(hours=3)),
                line("velho", 3, logged_at=now - timedelta(days=3)),
                line("sem hora", 4),
            ]),
        )
        by_seq = {x.sequence_number: x for x in self._logs()}

        def aware(value):
            return value if value.tzinfo else value.replace(tzinfo=UTC)

        self.assertLess(abs((aware(by_seq[1].created_at) - recent).total_seconds()), 1)
        for seq in (2, 3, 4):
            self.assertLess(abs((aware(by_seq[seq].created_at) - now).total_seconds()), 30)

    def test_very_long_message_is_cut(self):
        self.svc.create_task_logs_batch(self.task.id, self._payload([line("x" * 50000, 1)]))
        self.assertEqual(len(self._logs()[0].message), WorkerService.TASK_LOG_BATCH_MESSAGE_MAX)

    def test_wrong_token_and_other_runners_task_are_refused(self):
        with self.assertRaises((UnauthorizedException, ForbiddenException)):
            self.svc.create_task_logs_batch(self.task.id, SimpleNamespace(uuid=self.runner.uuid, token="errado", lines=[line("a", 1)]))
        other = self.f.runner("r2", host="HOST2")
        other_task = self.f.task(self.auto, self.ver, status=TaskStatus.RUNNING, runner=other)
        self.db.commit()
        with self.assertRaises(ForbiddenException):
            self.svc.create_task_logs_batch(other_task.id, self._payload([line("a", 1)]))
        self.assertEqual(self._logs(), [])

    def test_schema_limits(self):
        base = dict(uuid="u", token="t")
        with self.assertRaises(ValidationError):
            WorkerTaskLogBatchCreate(lines=[], **base)
        with self.assertRaises(ValidationError):
            WorkerTaskLogBatchCreate(lines=[WorkerTaskLogLine(level="info", message="x")] * 501, **base)
        ok = WorkerTaskLogBatchCreate(lines=[WorkerTaskLogLine(level="info", message="x")] * 500, **base)
        self.assertEqual(len(ok.lines), 500)

    def test_single_line_endpoint_keeps_working(self):
        payload = self.f.payload(
            self.runner, level=TaskLogLevel.INFO, message="uma", source=TaskLogSource.WORKER, reference=None,
            error_type=None, sequence_number=9, event_code=None,
        )
        self.svc.create_task_log(self.task.id, payload)
        self.assertEqual([x.message for x in self._logs()], ["uma"])


if __name__ == "__main__":
    unittest.main()
