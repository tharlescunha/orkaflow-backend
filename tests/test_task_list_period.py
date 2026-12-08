"""Lista de tasks: filtro opcional de período por data de criação (created_from / created_to)."""
import unittest
from datetime import UTC, datetime, timedelta

from app.api.v1.tasks import _as_utc
from app.domain.enums import TaskStatus
from app.services.task_service import TaskService

from tests.test_concurrency_watchdog import Fixture


class TaskListPeriodTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.now = datetime.now(UTC)
        self.old = self.f.task(self.auto, self.ver, TaskStatus.FINISHED, runner=self.runner,
                               created_at=self.now - timedelta(days=5))
        self.mid = self.f.task(self.auto, self.ver, TaskStatus.ERROR, runner=self.runner,
                               created_at=self.now - timedelta(hours=10))
        self.new = self.f.task(self.auto, self.ver, TaskStatus.WAITING,
                               created_at=self.now - timedelta(minutes=5))
        self.db.commit()

    def _list(self, **kw):
        result = TaskService(self.db).list_tasks(**kw)
        items, total = result if isinstance(result, tuple) else (result["items"], result["total"])
        return {t["id"] for t in items}, total

    def test_without_period_nothing_changes(self):
        ids, total = self._list()
        self.assertEqual(ids, {self.old.id, self.mid.id, self.new.id})
        self.assertEqual(total, 3)

    def test_created_from_keeps_only_recent(self):
        ids, total = self._list(created_from=self.now - timedelta(hours=24))
        self.assertEqual(ids, {self.mid.id, self.new.id})
        self.assertEqual(total, 2)

    def test_created_to_keeps_only_older(self):
        ids, total = self._list(created_to=self.now - timedelta(hours=1))
        self.assertEqual(ids, {self.old.id, self.mid.id})
        self.assertEqual(total, 2)

    def test_range_and_status_together(self):
        ids, total = self._list(
            created_from=self.now - timedelta(days=1),
            created_to=self.now - timedelta(hours=1),
            statuses=[TaskStatus.ERROR],
        )
        self.assertEqual(ids, {self.mid.id})
        self.assertEqual(total, 1)

    def test_naive_datetime_is_read_as_utc(self):
        naive = datetime(2026, 12, 8, 12, 0)
        self.assertEqual(_as_utc(naive), datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
        self.assertEqual(
            _as_utc(datetime(2026, 12, 8, 9, 0, tzinfo=timezone_br())),
            datetime(2026, 12, 8, 12, 0, tzinfo=UTC),
        )
        self.assertIsNone(_as_utc(None))


def timezone_br():
    from datetime import timezone
    return timezone(timedelta(hours=-3))


if __name__ == "__main__":
    unittest.main()
