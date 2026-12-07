"""P4: gatilho "Duração fora do normal": task com sucesso muito mais lenta/rápida que a média das últimas execuções."""
import json
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects import mssql

from app.core.exceptions import ValidationException
from app.domain.enums import TaskStatus
from app.models.event_rule import EventRun
from app.services import event_service as svc

from tests.test_concurrency_watchdog import Fixture

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


class DurationBase(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("SRV1")
        self.auto, self.version = self.f.automation()

    def _finished(self, minutes, status=TaskStatus.FINISHED, **kw):
        task = self.f.task(self.auto, self.version, status=status, runner=self.runner, **kw)
        task.started_at = T0
        task.finished_at = T0 + timedelta(minutes=minutes)
        self.db.flush()
        return task

    def _history(self, minutes=20, n=6):
        for _ in range(n):
            self._finished(minutes)

    def _rule(self, name="Duração", **config):
        data = dict(
            name=name, description=None, active=True, scope_type="all", scope_id=None,
            trigger_type="duration_anomaly", trigger_config=config, pre_steps=[], url="http://127.0.0.1:9/hook",
            method="POST", headers={}, body_template='{"aviso": "{{erro}}", "pct": "{{variacao_pct}}"}', timeout_seconds=5,
        )
        return svc.create_rule(self.db, data, created_by=self.f.user.id)

    def _runs(self):
        return self.db.query(EventRun).filter(EventRun.trigger_type == "duration_anomaly").all()


class StatsTests(DurationBase):
    def test_compares_with_the_average_of_previous_successful_runs(self):
        self._history(20, 6)
        task = self._finished(40)
        stats = svc.duration_stats(self.db, task)
        self.assertAlmostEqual(stats["average"], 20)
        self.assertAlmostEqual(stats["percent"], 100)
        self.assertEqual(stats["runs"], 6)

    def test_without_enough_history_it_says_nothing(self):
        self._history(20, 4)
        self.assertIsNone(svc.duration_stats(self.db, self._finished(90)))

    def test_failed_runs_and_later_runs_do_not_count_in_the_baseline(self):
        self._history(20, 5)
        for _ in range(5):
            self._finished(1000, status=TaskStatus.ERROR)
        task = self._finished(20)
        self._finished(500)  # depois desta task: fora da base
        self.assertAlmostEqual(svc.duration_stats(self.db, task)["average"], 20)

    def test_query_compiles_for_sql_server(self):
        from sqlalchemy import false, select
        from app.models.task import Task

        sql = str(select(Task.id).where(Task.is_test == false()).compile(dialect=mssql.dialect()))
        self.assertNotIn("IS 0", sql)


class TriggerTests(DurationBase):
    def test_slower_than_limit_fires_once_with_clear_variables(self):
        self._history(20, 6)
        self._rule(percent=50, direction="slower")
        task = self._finished(40)
        svc.enqueue_for_task(self.db, task)
        runs = self._runs()
        self.assertEqual(len(runs), 1)
        variables = json.loads(runs[0].variables_json)
        self.assertEqual(variables["variacao_pct"], "+100")
        self.assertIn("40.0 min contra média de 20.0", variables["erro"])

    def test_inside_the_limit_or_wrong_direction_does_not_fire(self):
        self._history(20, 6)
        self._rule(percent=50, direction="slower")
        svc.enqueue_for_task(self.db, self._finished(25))  # +25%
        svc.enqueue_for_task(self.db, self._finished(5))   # mais rápida, mas o sentido é "slower"
        self.assertEqual(self._runs(), [])

    def test_faster_and_any_directions(self):
        self._history(20, 6)
        self._rule(percent=50, direction="faster", name="rapida")
        self._rule(percent=50, direction="any", name="qualquer")
        svc.enqueue_for_task(self.db, self._finished(5))
        self.assertEqual(sorted(r.rule_name for r in self._runs()), ["qualquer", "rapida"])

    def test_failed_task_never_triggers_duration(self):
        self._history(20, 6)
        self._rule()
        svc.enqueue_for_task(self.db, self._finished(120, status=TaskStatus.ERROR))
        self.assertEqual(self._runs(), [])

    def test_defaults_are_50_percent_slower(self):
        self._history(20, 6)
        self._rule()  # sem config
        svc.enqueue_for_task(self.db, self._finished(29))
        self.assertEqual(self._runs(), [])
        svc.enqueue_for_task(self.db, self._finished(60))
        self.assertEqual(len(self._runs()), 1)

    def test_validation(self):
        for bad in ({"percent": 5}, {"percent": "abc"}, {"percent": 50, "direction": "sideways"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationException):
                self._rule(**bad)
        self._rule(percent=200, direction="any")

    def test_trigger_is_listed_and_variables_exist(self):
        self.assertIn("duration_anomaly", {t for t, _l, _d in svc.TRIGGERS})
        names = {n for n, _d, _e in svc.VARIABLES}
        self.assertTrue({"duracao_min", "media_min", "variacao_pct"} <= names)


if __name__ == "__main__":
    unittest.main()
