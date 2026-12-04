"""Alerta de senha de robô que usa a senha das Variáveis da automação (sem credencial cadastrada), caso do SIGAM em
03/12/2026: o agendamento pausa e a retentativa automática não insiste com a senha recusada."""
import unittest
from datetime import UTC, datetime, timedelta

from app.domain.enums import CalendarType, SchedulePolicy, ScheduleStatus, ScheduleType, TaskStatus
from app.models.schedule import Schedule
from app.services.credential_health_service import PAUSE_REASON
from app.services.retry_service import schedule_retry_if_applicable
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


class AlertWithoutCredentialTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = WorkerService(self.db)
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.other_auto, _ = self.f.automation(runners=[self.runner])

    def _schedule(self, auto, **kw):
        schedule = Schedule(
            name=f"s-{auto.id}-{kw.get('retry_max', 0)}",
            automation_id=auto.id,
            schedule_type=ScheduleType.CALENDAR,
            calendar_type=CalendarType.MINUTE,
            interval_value=30,
            policy=SchedulePolicy.IGNORE_IF_RUNNING,
            status=ScheduleStatus.ACTIVE,
            active=True,
            timezone="UTC",
            next_run_at=datetime.now(UTC) + timedelta(minutes=10),
            start_at=datetime.now(UTC) - timedelta(hours=1),
            **kw,
        )
        self.db.add(schedule)
        self.db.flush()
        return schedule

    def _alert(self, **kw):
        base = dict(credential_id=None, chave="SIGAM_SENHA", motivo="senha_incorreta",
                    mensagem="SIGAM recusou o login", sistema="SIGAM")
        base.update(kw)
        return self.f.payload(self.runner, **base)

    def _task(self, schedule=None, **kw):
        return self.f.task(
            self.auto, self.ver, status=TaskStatus.RUNNING, runner=self.runner,
            schedule_id=schedule.id if schedule else None, **kw,
        )

    def test_alert_pauses_the_automation_schedules_and_nothing_else(self):
        schedule = self._schedule(self.auto, retry_max=2, retry_delay_seconds=300)
        other = self._schedule(self.other_auto)
        task = self._task(schedule)

        result = self.svc.report_credential_alert(task.id, self._alert())

        self.assertEqual(result["status"], "nao_encontrada")
        self.assertEqual(result["schedules_paused"], 1)
        self.db.refresh(schedule)
        self.assertEqual(schedule.status, ScheduleStatus.PAUSED)
        self.assertFalse(schedule.active)
        self.assertEqual(schedule.paused_reason, PAUSE_REASON)
        self.assertIsNone(schedule.paused_credential_id)
        self.assertIn("SIGAM", schedule.last_error)
        self.db.refresh(other)
        self.assertEqual(other.status, ScheduleStatus.ACTIVE)
        self.assertTrue(other.active)

    def test_no_automatic_retry_after_the_alert(self):
        schedule = self._schedule(self.auto, retry_max=2, retry_delay_seconds=300)
        task = self._task(schedule)
        self.svc.report_credential_alert(task.id, self._alert())

        task.status = TaskStatus.ERROR
        task.finished_at = datetime.now(UTC)
        self.db.flush()

        self.assertIsNone(schedule_retry_if_applicable(self.db, task))

    def test_manual_task_also_pauses_the_schedule_of_the_automation(self):
        schedule = self._schedule(self.auto)
        task = self._task(None)
        self.assertEqual(self.svc.report_credential_alert(task.id, self._alert())["schedules_paused"], 1)
        self.db.refresh(schedule)
        self.assertEqual(schedule.status, ScheduleStatus.PAUSED)

    def test_test_task_does_not_pause_anything(self):
        schedule = self._schedule(self.auto)
        task = self._task(None, is_test=True)
        result = self.svc.report_credential_alert(task.id, self._alert())
        self.assertEqual(result["schedules_paused"], 0)
        self.db.refresh(schedule)
        self.assertEqual(schedule.status, ScheduleStatus.ACTIVE)

    def test_alert_without_any_schedule_still_answers_and_logs(self):
        task = self._task(None)
        result = self.svc.report_credential_alert(task.id, self._alert())
        self.assertEqual(result, {"task_id": task.id, "credential_id": None, "status": "nao_encontrada", "schedules_paused": 0})

    def test_already_paused_schedule_is_left_alone(self):
        schedule = self._schedule(self.auto)
        schedule.status = ScheduleStatus.PAUSED
        schedule.active = False
        schedule.paused_reason = "manual"
        self.db.flush()
        task = self._task(None)
        self.assertEqual(self.svc.report_credential_alert(task.id, self._alert())["schedules_paused"], 0)
        self.db.refresh(schedule)
        self.assertEqual(schedule.paused_reason, "manual")


if __name__ == "__main__":
    unittest.main()
