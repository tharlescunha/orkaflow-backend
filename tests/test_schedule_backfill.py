"""Reativar agendamento parado e atraso grande: nada de repor meses de horários vencidos (nov/2026).

Caso real: o agendamento 9 ficou parado desde junho (next_run_at = 27/06). Ao reativar, o motor percorria os
horários perdidos de 100 em 100 e criava uma task por ciclo com um horário de meses atrás.
"""
import unittest
from datetime import UTC, datetime, timedelta

from app.domain.enums import CalendarType, SchedulePolicy, ScheduleStatus, ScheduleType
from app.models.task import Task
from app.services.schedule_service import ScheduleService
from app.services.scheduler_engine_service import SchedulerEngineService

from tests.test_concurrency_watchdog import Fixture


class ScheduleBackfillTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])

    def _create(self, **kw):
        data = dict(
            name="a cada 10 min", automation_id=self.auto.id, priority=5, schedule_type=ScheduleType.CRON,
            cron_expression="*/10 * * * *", calendar_type=None, policy=SchedulePolicy.IGNORE_IF_RUNNING,
            timezone="America/Sao_Paulo", active=True, use_default_runtime_parameters=True,
            runtime_parameters_json=None, interval_value=None, interval_unit=None,
            retry_max=0, retry_delay_seconds=300, retry_on=["erro", "timeout"], calendar_id=None,
            calendar_policy="defer",
        )
        data.update(kw)
        return ScheduleService.create(self.db, data)

    def _tasks(self, schedule):
        return self.db.query(Task).filter(Task.schedule_id == schedule.id).all()

    def _utc(self, dt):
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

    def _stale(self, schedule, days=150):
        schedule.next_run_at = datetime.now(UTC) - timedelta(days=days)
        self.db.commit()

    # --- reativar / editar -------------------------------------------------------------------------------------

    def test_reactivate_recomputes_stale_next_run(self):
        schedule = self._create()
        ScheduleService.pause(self.db, schedule.id)
        self._stale(schedule)
        ScheduleService.reactivate(self.db, schedule.id)
        self.db.refresh(schedule)
        self.assertIsNone(schedule.next_run_at)
        self.assertEqual(schedule.status, ScheduleStatus.ACTIVE)

    def test_reactivate_keeps_future_next_run(self):
        schedule = self._create()
        future = datetime.now(UTC) + timedelta(hours=3)
        schedule.next_run_at = future
        self.db.commit()
        ScheduleService.pause(self.db, schedule.id)
        ScheduleService.reactivate(self.db, schedule.id)
        self.db.refresh(schedule)
        self.assertEqual(self._utc(schedule.next_run_at), future)

    def test_reactivate_keeps_date_of_a_once_schedule(self):
        schedule = self._create(
            name="uma vez", schedule_type=ScheduleType.CALENDAR, cron_expression=None,
            calendar_type=CalendarType.ONCE, next_run_at=datetime.now(UTC) - timedelta(days=2),
        )
        old = self._utc(schedule.next_run_at)
        ScheduleService.pause(self.db, schedule.id)
        ScheduleService.reactivate(self.db, schedule.id)
        self.db.refresh(schedule)
        self.assertEqual(self._utc(schedule.next_run_at), old)

    def test_changing_cron_recomputes_next_run(self):
        schedule = self._create(cron_expression="0 8 * * *")
        schedule.next_run_at = datetime.now(UTC) + timedelta(hours=20)
        self.db.commit()
        ScheduleService.update(self.db, schedule.id, {"cron_expression": "*/10 * * * *"})
        self.db.refresh(schedule)
        self.assertIsNone(schedule.next_run_at)

    def test_update_without_timing_change_keeps_next_run(self):
        schedule = self._create()
        future = datetime.now(UTC) + timedelta(hours=3)
        schedule.next_run_at = future
        self.db.commit()
        ScheduleService.update(self.db, schedule.id, {"priority": 7, "cron_expression": "*/10 * * * *"})
        self.db.refresh(schedule)
        self.assertEqual(self._utc(schedule.next_run_at), future)

    # --- motor -------------------------------------------------------------------------------------------------

    def test_engine_with_huge_backlog_does_not_create_old_tasks(self):
        for policy in (
            SchedulePolicy.IGNORE_IF_RUNNING, SchedulePolicy.ENQUEUE_IF_NONE_PENDING,
            SchedulePolicy.SKIP_IF_MISSED, SchedulePolicy.RUN_IF_MISSED, SchedulePolicy.CREATE_ALWAYS,
        ):
            with self.subTest(policy=policy.value):
                schedule = self._create(name=f"atraso {policy.value}", policy=policy)
                self._stale(schedule)
                SchedulerEngineService(self.db).process_schedules()
                self.db.refresh(schedule)
                self.assertEqual(self._tasks(schedule), [])
                self.assertGreater(self._utc(schedule.next_run_at), datetime.now(UTC))
                self.assertIn("descartado", schedule.last_skipped_reason)

    def test_engine_recovers_in_one_cycle_not_hundreds(self):
        schedule = self._create()
        self._stale(schedule)
        engine = SchedulerEngineService(self.db)
        engine.process_schedules()
        self.db.refresh(schedule)
        first_next = self._utc(schedule.next_run_at)
        engine.process_schedules()
        self.db.refresh(schedule)
        self.assertEqual(self._utc(schedule.next_run_at), first_next)
        self.assertEqual(self._tasks(schedule), [])

    def test_small_delay_still_runs_once_with_a_current_time(self):
        schedule = self._create()
        late = datetime.now(UTC) - timedelta(minutes=5)
        schedule.next_run_at = late
        self.db.commit()
        SchedulerEngineService(self.db).process_schedules()
        tasks = self._tasks(schedule)
        self.assertEqual(len(tasks), 1)
        # Horário vencido além da tolerância: a task pede "agora", nunca a data antiga.
        self.assertGreater(self._utc(tasks[0].requested_start_at), late)
        self.assertLess(datetime.now(UTC) - self._utc(tasks[0].requested_start_at), timedelta(minutes=1))

    def test_reactivated_stale_schedule_runs_at_the_right_time_not_the_past(self):
        schedule = self._create()
        ScheduleService.pause(self.db, schedule.id)
        self._stale(schedule)
        ScheduleService.reactivate(self.db, schedule.id)
        SchedulerEngineService(self.db).process_schedules()
        self.db.refresh(schedule)
        self.assertEqual(self._tasks(schedule), [])
        self.assertGreater(self._utc(schedule.next_run_at), datetime.now(UTC))
        self.assertLessEqual(self._utc(schedule.next_run_at), datetime.now(UTC) + timedelta(minutes=10))


if __name__ == "__main__":
    unittest.main()
