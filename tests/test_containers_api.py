import unittest
from datetime import UTC, datetime, timedelta

from app.models.runner_container import RunnerContainer
from app.schemas.container import WorkerContainerItem
from app.services.container_service import ContainerService, effective_state
from tests.test_concurrency_watchdog import Fixture


def item(name, task_id=None, state="running", **kw):
    return WorkerContainerItem(name=name, task_id=task_id, state=state, **kw)


class ContainerServiceTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = ContainerService(self.db)

    def tearDown(self):
        self.db.close()

    def test_report_creates_then_updates_without_duplicating(self):
        self.svc.report(self.runner, [item("c1", image="img:1", cpu_percent=10)], replace=False)
        self.svc.report(self.runner, [item("c1", cpu_percent=55, memory_mb=120)], replace=False)
        rows = self.db.query(RunnerContainer).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cpu_percent, 55)
        self.assertEqual(rows[0].image, "img:1")  # não perde a imagem quando o aviso não a traz

    def test_replace_marks_missing_as_removed(self):
        self.svc.report(self.runner, [item("a"), item("b")], replace=False)
        updated, removed = self.svc.report(self.runner, [item("a")], replace=True)
        self.assertEqual(removed, 1)
        states = {r.name: r.state for r in self.db.query(RunnerContainer).all()}
        self.assertEqual(states, {"a": "running", "b": "removed"})

    def test_removed_item_sets_removed_at_and_leaves_active_list(self):
        self.svc.report(self.runner, [item("a")], replace=False)
        self.svc.report(self.runner, [item("a", state="removed")], replace=False)
        self.assertEqual(self.svc.list(scope="active")["items"], [])
        gone = self.svc.list(scope="removed")["items"]
        self.assertEqual(len(gone), 1)
        self.assertIsNotNone(gone[0]["removed_at"])

    def test_task_of_another_runner_is_ignored(self):
        self.svc.report(self.runner, [item("a", task_id=999999)], replace=False)
        self.assertIsNone(self.db.query(RunnerContainer).one().task_id)

    def test_own_task_is_linked_and_shows_automation(self):
        auto, version = self.f.automation()
        task = self.f.task(auto, version, runner=self.runner)
        self.svc.report(self.runner, [item("a", task_id=task.id)], replace=False)
        row = self.svc.list()["items"][0]
        self.assertEqual(row["task_id"], task.id)
        self.assertEqual(row["automation_id"], auto.id)
        self.assertEqual(row["effective_state"], "running")

    def test_shows_bot_version_and_short_commit(self):
        auto, version = self.f.automation()
        version.commit_hash = "0123456789abcdef0123456789abcdef01234567"
        self.f.db.commit()
        task = self.f.task(auto, version, runner=self.runner)
        self.svc.report(self.runner, [item("a", task_id=task.id), item("b")], replace=False)
        rows = {r["name"]: r for r in self.svc.list()["items"]}
        self.assertEqual(rows["a"]["bot_version"], "1")
        self.assertEqual(rows["a"]["bot_commit"], "0123456789ab")
        self.assertIsNone(rows["b"]["bot_version"])  # container sem task: sem versão, sem erro
        self.assertIsNone(rows["b"]["bot_commit"])

    def test_no_signal_is_derived_from_last_seen(self):
        self.svc.report(self.runner, [item("a")], replace=False)
        row = self.db.query(RunnerContainer).one()
        now = datetime.now(UTC)
        self.assertEqual(effective_state(row, None, now), "running")
        row.last_seen_at = now - timedelta(seconds=300)
        self.assertEqual(effective_state(row, None, now), "no_signal")
        self.assertEqual(self.svc.list()["summary"]["no_signal"], 1)

    def test_container_of_finished_task_is_orphan(self):
        from app.models.task import TaskStatus

        self.assertEqual(effective_state(RunnerContainer(state="running", task_id=1, last_seen_at=datetime.now(UTC)),
                                         TaskStatus.FINISHED, datetime.now(UTC)), "orphan")

    def test_purge_old_removes_only_old_removed(self):
        self.svc.report(self.runner, [item("old"), item("new"), item("live")], replace=False)
        rows = {r.name: r for r in self.db.query(RunnerContainer).all()}
        for name, days in (("old", 10), ("new", 1)):
            rows[name].state = "removed"
            rows[name].removed_at = datetime.now(UTC) - timedelta(days=days)
        self.db.flush()
        self.assertEqual(self.svc.purge_old(), 1)
        self.assertEqual({r.name for r in self.db.query(RunnerContainer).all()}, {"new", "live"})

    def test_list_has_no_secret_fields(self):
        self.svc.report(self.runner, [item("a")], replace=False)
        keys = set(self.svc.list()["items"][0])
        self.assertFalse(keys & {"token", "env", "command", "password"})


if __name__ == "__main__":
    unittest.main()


class StopContainerTests(unittest.TestCase):
    def setUp(self):
        from app.api.v1 import containers as api
        from app.core.exceptions import NotFoundException, ValidationException
        from app.models.audit_log import AuditLog

        self.api, self.NotFound, self.Invalid, self.AuditLog = api, NotFoundException, ValidationException, AuditLog
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = ContainerService(self.db)

    def tearDown(self):
        self.db.close()

    def _container(self, status):
        auto, version = self.f.automation(runners=[self.runner])
        task = self.f.task(auto, version, status, runner=self.runner)
        self.svc.report(self.runner, [item("c1", task_id=task.id)], replace=False)
        self.db.commit()
        return self.db.query(RunnerContainer).one(), task

    def test_stop_requests_the_task_stop_and_audits(self):
        from app.models.task import TaskStatus

        row, task = self._container(TaskStatus.RUNNING)
        result = self.api.stop_container(row.id, self.db, self.f.user)
        self.assertTrue(result.requested)
        self.db.refresh(task)
        self.assertEqual(task.status, TaskStatus.STOP_REQUESTED)
        self.assertEqual(self.db.query(self.AuditLog).filter_by(entity_name="container", action="stop").count(), 1)
        # o worker continua avisando "running": a tela mostra "parando" pela task
        self.assertEqual(self.svc.list()["items"][0]["effective_state"], "stopping")

    def test_second_stop_is_a_no_op(self):
        from app.models.task import TaskStatus

        row, _ = self._container(TaskStatus.RUNNING)
        self.api.stop_container(row.id, self.db, self.f.user)
        again = self.api.stop_container(row.id, self.db, self.f.user)
        self.assertFalse(again.requested)

    def test_orphan_removed_and_missing_are_refused(self):
        from app.models.task import TaskStatus

        row, _ = self._container(TaskStatus.FINISHED)
        with self.assertRaises(self.Invalid):
            self.api.stop_container(row.id, self.db, self.f.user)
        row.state = "removed"
        self.db.commit()
        with self.assertRaises(self.Invalid):
            self.api.stop_container(row.id, self.db, self.f.user)
        with self.assertRaises(self.NotFound):
            self.api.stop_container(99999, self.db, self.f.user)


class LinuxConcurrencyCapTests(unittest.TestCase):
    def test_cap_is_20_for_linux_and_5_otherwise(self):
        from types import SimpleNamespace

        from app.services.task_rules import concurrency_cap_for

        self.assertEqual(concurrency_cap_for(SimpleNamespace(os_name="Linux")), 20)
        self.assertEqual(concurrency_cap_for(SimpleNamespace(os_name="Ubuntu linux 24.04")), 20)
        self.assertEqual(concurrency_cap_for(SimpleNamespace(os_name="Windows")), 5)
        self.assertEqual(concurrency_cap_for(SimpleNamespace(os_name=None)), 5)

    def test_capacity_uses_the_runner_cap_and_config_validation_follows_it(self):
        from app.core.exceptions import ValidationException
        from app.schemas.runner import RunnerConfigUpdate
        from app.services.capacity_service import runner_max_concurrency
        from app.services.runner_service import RunnerService

        f = Fixture()
        try:
            linux, windows = f.runner("lin"), f.runner("win")
            linux.os_name, windows.os_name = "Linux", "Windows 11"
            for r in (linux, windows):
                r.config.max_concurrency = 15
            self.assertEqual(runner_max_concurrency(linux), 15)
            self.assertEqual(runner_max_concurrency(windows), 5)
            svc = RunnerService(f.db)
            svc.update_config(linux.id, RunnerConfigUpdate(max_concurrency=20))
            with self.assertRaises(ValidationException):
                svc.update_config(linux.id, RunnerConfigUpdate(max_concurrency=21))
            with self.assertRaises(ValidationException):
                svc.update_config(windows.id, RunnerConfigUpdate(max_concurrency=6))
        finally:
            f.db.close()
