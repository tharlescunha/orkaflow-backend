"""Tela congelada: o print que não muda enquanto o sinal de vida segue chegando (caso SRVVM824, 02/12/2026)."""
import base64
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.schemas.runner import RunnerRead
from app.services.runner_service import RunnerService
from app.services.screen_watch import MAX_SAMPLE_AGE_SECONDS, ScreenWatch, screen_watch
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture

T0 = datetime(2026, 12, 2, 13, 18, tzinfo=UTC)


class ScreenWatchTests(unittest.TestCase):
    def test_same_image_keeps_counting_and_a_new_one_resets(self):
        watch = ScreenWatch()
        watch.observe(1, "aaa", T0)
        watch.observe(1, "aaa", T0 + timedelta(minutes=2))
        watch.observe(1, "aaa", T0 + timedelta(minutes=4))
        self.assertEqual(watch.frozen_seconds(1, T0 + timedelta(minutes=4)), 240)
        watch.observe(1, "bbb", T0 + timedelta(minutes=5))
        self.assertEqual(watch.frozen_seconds(1, T0 + timedelta(minutes=5)), 0)

    def test_old_sample_says_nothing(self):
        watch = ScreenWatch()
        watch.observe(1, "aaa", T0)
        self.assertIsNone(watch.frozen_seconds(1, T0 + timedelta(seconds=MAX_SAMPLE_AGE_SECONDS + 1)))
        self.assertIsNone(watch.frozen_seconds(99, T0))

    def test_machines_are_independent(self):
        watch = ScreenWatch()
        watch.observe(1, "aaa", T0)
        watch.observe(2, "bbb", T0 + timedelta(minutes=3))
        self.assertEqual(watch.frozen_seconds(1, T0 + timedelta(minutes=3)), 180)
        self.assertEqual(watch.frozen_seconds(2, T0 + timedelta(minutes=3)), 0)


class ScreenshotUploadTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = WorkerService(self.db)
        self.runner = self.f.runner("r1")
        self.db.commit()
        screen_watch.forget(self.runner.id)

    def _upload(self, content: bytes):
        payload = self.f.payload(self.runner, image_base64=base64.b64encode(content).decode())
        return self.svc.upload_runner_screenshot(payload)

    def test_upload_feeds_the_watch_and_runner_read_exposes_it(self):
        self._upload(b"imagem-1")
        self._upload(b"imagem-1")
        runner = self.db.get(type(self.runner), self.runner.id)
        read = RunnerService(self.db)._build_runner_read(runner)
        self.assertIsInstance(read, RunnerRead)
        self.assertIsNotNone(read.screen_frozen_seconds)
        self.assertLess(read.screen_frozen_seconds, 5)

        # Imagem diferente zera; o upload continua gravando a última imagem como sempre.
        self._upload(b"imagem-2")
        self.db.refresh(runner)
        self.assertEqual(runner.last_screenshot_image, b"imagem-2")

    def test_frozen_runner_is_reported_after_ten_minutes_of_identical_prints(self):
        screen_watch.observe(self.runner.id, "igual", datetime.now(UTC) - timedelta(minutes=70))
        screen_watch.observe(self.runner.id, "igual", datetime.now(UTC) - timedelta(seconds=30))
        runner = self.db.get(type(self.runner), self.runner.id)
        read = RunnerService(self.db)._build_runner_read(runner)
        self.assertGreaterEqual(read.screen_frozen_seconds, 69 * 60)

    def test_runner_without_recent_print_has_no_value(self):
        runner = self.db.get(type(self.runner), self.runner.id)
        self.assertIsNone(RunnerService(self.db)._build_runner_read(runner).screen_frozen_seconds)


if __name__ == "__main__":
    unittest.main()
