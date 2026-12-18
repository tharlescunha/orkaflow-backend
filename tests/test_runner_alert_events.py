"""Avisos por evento de máquina: offline e tela parada, um aviso por ocorrência (dez/2026)."""
import base64
import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from app.core.exceptions import ValidationException
from app.models.event_rule import EventRun
from app.services import event_service as svc
from app.services.screen_watch import screen_watch
from app.services.worker_service import WorkerService
from app.workers import watchdog_main

from tests.test_concurrency_watchdog import Fixture


class RunnerAlertBase(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("SRVVM824")
        self.db.commit()
        watchdog_main._offline_alerted.clear()
        screen_watch.forget(self.runner.id)

    def _rule(self, trigger, **kw):
        data = dict(
            name=f"Avisar {trigger}", description=None, active=True, scope_type="all", scope_id=None,
            trigger_type=trigger, trigger_config={}, pre_steps=[], url="http://127.0.0.1:9/hook", method="POST",
            headers={}, body_template='{"maquina": "{{runner}}", "aviso": "{{erro}}"}', timeout_seconds=5,
        )
        data.update(kw)
        return svc.create_rule(self.db, data, created_by=self.f.user.id)

    def _runs(self, trigger=None):
        query = self.db.query(EventRun)
        if trigger:
            query = query.filter(EventRun.trigger_type == trigger)
        return query.order_by(EventRun.id).all()


class RuleValidationTests(RunnerAlertBase):
    def test_runner_triggers_need_the_any_scope(self):
        for trigger in ("runner_offline", "screen_frozen"):
            with self.subTest(trigger=trigger):
                with self.assertRaises(ValidationException):
                    self._rule(trigger, scope_type="automation", scope_id=1)
                self._rule(trigger)  # escopo "qualquer" vale

    def test_triggers_are_listed_for_the_screen(self):
        names = {t for t, _label, _desc in svc.TRIGGERS}
        self.assertTrue({"runner_offline", "screen_frozen"} <= names)


class EnqueueForRunnerTests(RunnerAlertBase):
    def test_runs_are_created_only_for_active_rules_of_that_trigger(self):
        self._rule("screen_frozen")
        self._rule("runner_offline")
        self._rule("screen_frozen", name="desligada", active=False)
        created = svc.enqueue_for_runner(self.db, self.runner, "screen_frozen", "SRVVM824: tela parada há 12 min.")
        self.db.commit()
        self.assertEqual(created, 1)
        run = self._runs("screen_frozen")[0]
        self.assertIsNone(run.task_id)
        variables = json.loads(run.variables_json)
        self.assertEqual(variables["runner"], "SRVVM824")
        self.assertIn("tela parada há 12 min", variables["erro"])
        self.assertEqual(variables["evento"], "screen_frozen")

    def test_unknown_trigger_and_no_rules_do_nothing(self):
        self.assertEqual(svc.enqueue_for_runner(self.db, self.runner, "task_error", "x"), 0)
        self.assertEqual(svc.enqueue_for_runner(self.db, self.runner, "runner_offline", "x"), 0)


class DeliveryTests(RunnerAlertBase):
    """O aviso de máquina sai pelo mesmo caminho dos outros eventos (loop de notificações)."""

    @classmethod
    def setUpClass(cls):
        from tests.test_events import _serve

        cls.server = _serve()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_pending_runner_event_is_delivered_with_the_machine_name(self):
        from tests.test_events import _Handler

        _Handler.received.clear()
        self._rule("screen_frozen", url=f"{self.base}/hook", headers={"Content-Type": "application/json"})
        svc.enqueue_for_runner(self.db, self.runner, "screen_frozen", "SRVVM824: tela parada há 12 min.")
        self.db.commit()
        self.assertEqual(svc.process_pending(self.db), 1)
        run = self._runs("screen_frozen")[0]
        self.assertEqual(run.status, "success")
        body = json.loads(_Handler.received[-1]["body"])
        self.assertEqual(body["maquina"], "SRVVM824")
        self.assertIn("tela parada", body["aviso"])


class OfflineAlertTests(RunnerAlertBase):
    def _set_heartbeat(self, minutes_ago):
        self.runner.last_heartbeat = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        self.db.commit()

    def test_alerts_once_per_blackout_and_again_after_recovery(self):
        self._rule("runner_offline")
        self._set_heartbeat(2)
        watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.assertEqual(len(self._runs("runner_offline")), 0)  # ainda dentro dos 5 minutos

        self._set_heartbeat(8)
        for _ in range(3):
            watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.assertEqual(len(self._runs("runner_offline")), 1)  # um aviso só

        self._set_heartbeat(0)
        watchdog_main._alert_offline_runners(self.db, mock.Mock())  # voltou
        self._set_heartbeat(9)
        watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.assertEqual(len(self._runs("runner_offline")), 2)  # novo apagão, novo aviso

    def test_maintenance_disabled_and_removed_machines_do_not_alert(self):
        self._rule("runner_offline")
        self._set_heartbeat(30)
        self.runner.config.maintenance_mode = True
        self.db.commit()
        watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.runner.config.maintenance_mode = False
        self.runner.enabled = False
        self.db.commit()
        watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.runner.enabled = True
        self.runner.deleted_at = datetime.now(UTC)
        self.db.commit()
        watchdog_main._alert_offline_runners(self.db, mock.Mock())
        self.assertEqual(self._runs(), [])

    def test_failure_never_breaks_the_watchdog_cycle(self):
        with mock.patch.object(svc, "enqueue_for_runner", side_effect=RuntimeError("x")):
            self._rule("runner_offline")
            self._set_heartbeat(30)
            watchdog_main._alert_offline_runners(self.db, mock.Mock())  # não levanta


class FrozenScreenAlertTests(RunnerAlertBase):
    def _upload(self, content: bytes):
        payload = self.f.payload(self.runner, image_base64=base64.b64encode(content).decode())
        return WorkerService(self.db).upload_runner_screenshot(payload)

    def _age(self, minutes):
        """Faz o print atual parecer parado há `minutes` minutos."""
        now = datetime.now(UTC)
        screen_watch.forget(self.runner.id)
        screen_watch.observe(self.runner.id, "igual", now - timedelta(minutes=minutes))

    def test_one_alert_when_the_screen_stays_frozen_and_a_new_one_after_it_moves(self):
        self._rule("screen_frozen")
        self._upload(b"tela")
        self._age(17)
        # Mesmo conteúdo: o resumo da imagem enviada tem de ser o "igual" simulado; usa o digest real.
        import hashlib

        digest = hashlib.md5(b"tela", usedforsecurity=False).hexdigest()
        screen_watch.forget(self.runner.id)
        screen_watch.observe(self.runner.id, digest, datetime.now(UTC) - timedelta(minutes=17))

        self._upload(b"tela")
        self.assertEqual(len(self._runs("screen_frozen")), 1)
        self._upload(b"tela")
        self.assertEqual(len(self._runs("screen_frozen")), 1)  # não repete na mesma ocorrência

        self._upload(b"tela mexeu")
        screen_watch.observe(self.runner.id, hashlib.md5(b"outra").hexdigest(), datetime.now(UTC) - timedelta(minutes=17))
        screen_watch.observe(self.runner.id, hashlib.md5(b"tela mexeu").hexdigest(), datetime.now(UTC) - timedelta(minutes=17))
        self._upload(b"tela mexeu")
        self.assertEqual(len(self._runs("screen_frozen")), 2)

    def test_no_alert_below_ten_minutes_or_in_maintenance(self):
        import hashlib

        self._rule("screen_frozen")
        digest = hashlib.md5(b"tela").hexdigest()
        screen_watch.observe(self.runner.id, digest, datetime.now(UTC) - timedelta(minutes=5))
        self._upload(b"tela")
        self.assertEqual(self._runs("screen_frozen"), [])

        screen_watch.forget(self.runner.id)
        screen_watch.observe(self.runner.id, digest, datetime.now(UTC) - timedelta(minutes=30))
        self.runner.config.maintenance_mode = True
        self.db.commit()
        self._upload(b"tela")
        self.assertEqual(self._runs("screen_frozen"), [])

    def test_upload_still_works_when_the_alert_fails(self):
        import hashlib

        self._rule("screen_frozen")
        screen_watch.observe(self.runner.id, hashlib.md5(b"tela").hexdigest(), datetime.now(UTC) - timedelta(minutes=30))
        with mock.patch.object(svc, "enqueue_for_runner", side_effect=RuntimeError("x")):
            response = self._upload(b"tela")
        self.assertEqual(response.runner_id, self.runner.id)
        self.db.refresh(self.runner)
        from app.services import runner_screenshot_store

        self.assertEqual(runner_screenshot_store.latest_image(self.db, self.runner), b"tela")


if __name__ == "__main__":
    unittest.main()
