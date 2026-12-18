"""Tela congelada: o print que não muda enquanto o sinal de vida segue chegando (caso SRVVM824, 02/12/2026)."""
import base64
import re
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.schemas.runner import RunnerRead
from app.services import runner_screenshot_store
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
        self.assertEqual(runner_screenshot_store.latest_image(self.db, runner), b"imagem-2")

    def test_frozen_runner_is_reported_after_ten_minutes_of_identical_prints(self):
        screen_watch.observe(self.runner.id, "igual", datetime.now(UTC) - timedelta(minutes=70))
        screen_watch.observe(self.runner.id, "igual", datetime.now(UTC) - timedelta(seconds=30))
        runner = self.db.get(type(self.runner), self.runner.id)
        read = RunnerService(self.db)._build_runner_read(runner)
        self.assertGreaterEqual(read.screen_frozen_seconds, 69 * 60)

    def test_runner_without_recent_print_has_no_value(self):
        runner = self.db.get(type(self.runner), self.runner.id)
        self.assertIsNone(RunnerService(self.db)._build_runner_read(runner).screen_frozen_seconds)


class ScreenshotBlobWriteTests(ScreenshotUploadTests):
    """D2: tela igual não regrava o blob de ~200 KB; imagem nova, primeira vez e reinício da API gravam normalmente."""

    def _blob_updates(self):
        from sqlalchemy import event

        statements = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("UPDATE RUNNER_SCREENSHOTS") and re.search(r"SET.*\bimage\b", statement, re.S):
                statements.append(statement)

        event.listen(self.db.get_bind(), "before_cursor_execute", capture)
        self.addCleanup(event.remove, self.db.get_bind(), "before_cursor_execute", capture)
        return statements

    def _stored(self):
        self.db.expire_all()
        return self.db.get(type(self.runner), self.runner.id)

    def _image(self):
        return runner_screenshot_store.latest_image(self.db, self._stored())

    def _at(self):
        return runner_screenshot_store.latest_at(self.db, self._stored())

    def test_same_image_only_advances_the_time(self):
        self._upload(b"tela-a")
        first_at = self._at()
        writes = self._blob_updates()
        self._upload(b"tela-a")
        self._upload(b"tela-a")
        self.assertEqual(writes, [])  # nenhum UPDATE com o blob
        self.assertEqual(self._image(), b"tela-a")
        self.assertGreater(self._at(), first_at)

    def test_new_image_is_written(self):
        self._upload(b"tela-a")
        self._upload(b"tela-b")
        self.assertEqual(self._image(), b"tela-b")
        self._upload(b"tela-b")
        self.assertEqual(self._image(), b"tela-b")

    def test_after_an_api_restart_the_same_image_is_still_not_rewritten(self):
        # O resumo da imagem fica no banco (passo 6): reiniciar a API não faz regravar o blob.
        self._upload(b"tela-a")
        screen_watch.forget(self.runner.id)
        writes = self._blob_updates()
        self._upload(b"tela-a")
        self.assertEqual(writes, [])

    def test_failed_write_does_not_make_the_next_one_be_skipped(self):
        self._upload(b"tela-a")
        original_commit = self.db.commit
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("banco indisponível")
            return original_commit()

        self.db.commit = flaky
        with self.assertRaises(RuntimeError):
            self._upload(b"tela-b")
        self.db.rollback()
        self.db.commit = original_commit
        self._upload(b"tela-b")
        self.assertEqual(self._image(), b"tela-b")


if __name__ == "__main__":
    unittest.main()
