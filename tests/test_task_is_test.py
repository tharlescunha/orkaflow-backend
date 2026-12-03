"""Task de teste/desenvolvimento (is_test): aparece na lista de tasks, mas não entra no dashboard, na saúde,
nas estatísticas de erro, nas contagens da máquina nem nos eventos (dez/2026)."""
import unittest
from datetime import UTC, datetime, timedelta

from app.domain.enums import TaskStatus
from app.models.task import Task
from app.models.task_error import TaskError
from app.repositories.runner_repository import RunnerRepository
from app.schemas.task import TaskCreate
from app.services import event_service
from app.services.automation_health_service import AutomationHealthService
from app.services.dashboard_service import DashboardService
from app.services.task_error_service import TaskErrorService
from app.services.task_service import TaskService

from tests.test_concurrency_watchdog import Fixture


class TaskIsTestTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.now = datetime.now(UTC)

    def _finished(self, status, is_test, minutes_ago=5):
        t = self.f.task(
            self.auto, self.ver, status, runner=self.runner, is_test=is_test,
            created_at=self.now - timedelta(minutes=minutes_ago),
            started_at=self.now - timedelta(minutes=minutes_ago),
            finished_at=self.now - timedelta(minutes=minutes_ago - 1),
        )
        self.db.commit()
        return t

    # --- criação e lista -----------------------------------------------------------------------------------------

    def test_create_manual_task_keeps_the_test_flag(self):
        service = TaskService(self.db)
        created = service.create_manual_task(TaskCreate(automation_id=self.auto.id, is_test=True), created_by=self.f.user.id)
        self.assertTrue(created["is_test"])
        self.assertTrue(self.db.get(Task, created["id"]).is_test)

    def test_default_is_a_real_task(self):
        task = self.f.task(self.auto, self.ver, TaskStatus.FINISHED)
        self.db.commit()
        self.assertFalse(task.is_test)
        self.assertFalse(TaskCreate(automation_id=self.auto.id).is_test)

    def test_task_list_filter(self):
        real = self._finished(TaskStatus.ERROR, False)
        test = self._finished(TaskStatus.ERROR, True)
        service = TaskService(self.db)

        everything, total = service.list_tasks()
        self.assertEqual({i["id"] for i in everything}, {real.id, test.id})
        self.assertEqual(total, 2)
        self.assertTrue(next(i for i in everything if i["id"] == test.id)["is_test"])
        self.assertFalse(next(i for i in everything if i["id"] == real.id)["is_test"])

        only_real, total_real = service.list_tasks(is_test=False)
        self.assertEqual(({i["id"] for i in only_real}, total_real), ({real.id}, 1))

        only_test, total_test = service.list_tasks(is_test=True)
        self.assertEqual(({i["id"] for i in only_test}, total_test), ({test.id}, 1))

    # --- relatórios ----------------------------------------------------------------------------------------------

    def test_dashboard_ignores_test_tasks(self):
        self._finished(TaskStatus.FINISHED, False, 10)
        self._finished(TaskStatus.ERROR, True, 9)
        self._finished(TaskStatus.ERROR, True, 8)
        summary = DashboardService(self.db).get_overview(period="1d").summary
        self.assertEqual(summary.total_tasks, 1)
        self.assertEqual(summary.error_tasks, 0)
        self.assertEqual(summary.success_tasks, 1)

    def test_dashboard_counts_a_real_error(self):
        self._finished(TaskStatus.ERROR, False)
        summary = DashboardService(self.db).get_overview(period="1d").summary
        self.assertEqual(summary.error_tasks, 1)

    def test_health_uses_the_last_real_task(self):
        real = self._finished(TaskStatus.FINISHED, False, 30)
        self._finished(TaskStatus.ERROR, True, 5)  # teste mais recente com erro não derruba a saúde
        tasks = {t.automation_id: t for t in AutomationHealthService._load_last_tasks(self.db, [self.auto.id])}
        self.assertEqual(tasks[self.auto.id].id, real.id)
        item = {i["automation_id"]: i for i in AutomationHealthService.list(self.db)["items"]}[self.auto.id]
        self.assertFalse(item["has_recent_error"])

    def test_health_with_only_tests_shows_the_last_test_without_alert(self):
        """Robô em desenvolvimento (só execuções de teste) não aparece como erro nem como 'nunca rodou'."""
        failed = self._finished(TaskStatus.ERROR, True, 10)
        tasks = AutomationHealthService._load_last_tasks(self.db, [self.auto.id])
        self.assertEqual([t.id for t in tasks], [failed.id])
        item = {i["automation_id"]: i for i in AutomationHealthService.list(self.db)["items"]}[self.auto.id]
        self.assertFalse(item["has_recent_error"])
        self.assertNotEqual(item["health_status"], "error")
        self.assertTrue(item["last_task"]["is_test"])
        self.assertIsNotNone(item["last_execution_at"])

        self._finished(TaskStatus.FINISHED, True, 3)
        item = {i["automation_id"]: i for i in AutomationHealthService.list(self.db)["items"]}[self.auto.id]
        self.assertEqual(item["health_status"], "success")

    def test_real_task_wins_over_a_more_recent_test_in_the_card(self):
        real = self._finished(TaskStatus.FINISHED, False, 30)
        self._finished(TaskStatus.ERROR, True, 5)
        item = {i["automation_id"]: i for i in AutomationHealthService.list(self.db)["items"]}[self.auto.id]
        self.assertEqual(item["last_task"]["id"], real.id)
        self.assertEqual(item["health_status"], "success")

    def test_runner_final_counts_skip_tests_but_live_counts_stay(self):
        self._finished(TaskStatus.ERROR, False)
        self._finished(TaskStatus.ERROR, True)
        self._finished(TaskStatus.FINISHED, True)
        self.f.task(self.auto, self.ver, TaskStatus.RUNNING, runner=self.runner, is_test=True, started_at=self.now)
        self.db.commit()
        counts = RunnerRepository(self.db).get_runner_task_counts(self.runner.id)
        self.assertEqual(counts["error_tasks_count"], 1)
        self.assertEqual(counts["finished_tasks_count"], 0)
        self.assertEqual(counts["running_tasks_count"], 1)  # o que está rodando é real, mesmo sendo teste

    def test_error_list_hides_test_errors_unless_asked_by_task(self):
        real = self._finished(TaskStatus.ERROR, False)
        test = self._finished(TaskStatus.ERROR, True)
        self.db.add_all([
            TaskError(task_id=real.id, error_type="SapError", message="real"),
            TaskError(task_id=test.id, error_type="SapError", message="teste"),
        ])
        self.db.commit()
        service = TaskErrorService(self.db)

        items, total = service.list_all(skip=0, limit=50)
        self.assertEqual(total, 1)
        self.assertEqual([i["message"] for i in items], ["real"])

        items, total = service.list_all(skip=0, limit=50, task_id=test.id)
        self.assertEqual(total, 1)
        self.assertEqual([i["message"] for i in items], ["teste"])

    # --- eventos -------------------------------------------------------------------------------------------------

    def test_test_task_does_not_fire_events(self):
        event_service.create_rule(self.db, dict(
            name="Avisar", description=None, active=True, scope_type="all", scope_id=None,
            trigger_type="task_error", trigger_config={}, pre_steps=[], url="http://127.0.0.1:9/hook",
            method="POST", headers={}, body_template="{}", timeout_seconds=5,
        ), created_by=self.f.user.id)
        real = self.f.task(self.auto, self.ver, TaskStatus.ERROR, runner=self.runner, is_test=False)
        test = self.f.task(self.auto, self.ver, TaskStatus.ERROR, runner=self.runner, is_test=True)
        self.assertEqual(event_service.enqueue_for_task(self.db, test), 0)
        self.assertEqual(event_service.enqueue_for_task(self.db, real), 1)


if __name__ == "__main__":
    unittest.main()


class SqlServerCompatibilityTests(unittest.TestCase):
    """SQLite aceita `IS 0`, o SQL Server não: `coluna.is_(False)` derrubou o painel em produção (02/12/2026)."""

    def test_no_boolean_is_comparison_in_app_code(self):
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parent.parent / "app"
        offenders = [
            f"{path.relative_to(root.parent)}:{number}"
            for path in root.rglob("*.py")
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if not line.lstrip().startswith("#") and re.search(r"\.is_\((False|True)\)", line)
        ]
        self.assertEqual(offenders, [], "use `coluna == false()` / `== true()`: `IS 0` não existe no SQL Server")

    def test_report_queries_compile_for_sql_server(self):
        from sqlalchemy.dialects import mssql

        from app.repositories.dashboard_repository import DashboardRepository
        from app.repositories.runner_repository import RunnerRepository

        stmt = DashboardRepository(None)._base_task_stmt(date_from=datetime.now(UTC), date_to=datetime.now(UTC))
        sql = str(stmt.compile(dialect=mssql.dialect()))
        self.assertIn("tasks.is_test = 0", sql)
        self.assertNotIn("IS 0", sql)
        self.assertIsNotNone(RunnerRepository)
