"""Limpeza de prints de erro antigos: tira só a imagem, em lotes, sem apagar o erro (dez/2026)."""
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from fastapi.routing import APIRoute

from app.api.deps import require_admin
from app.main import app
from app.models.task_error import TaskError
from app.services import maintenance_service as ms
from app.workers import watchdog_main

from tests.test_concurrency_watchdog import Fixture

PNG = b"\x89PNG-imagem-de-teste"


class MaintenanceScreenshotsTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.task = self.f.task(self.auto, self.ver)
        self.db.commit()

    def _error(self, days_ago, image=PNG, message="falhou"):
        error = TaskError(task_id=self.task.id, error_type="SapError", message=message, error_screenshot=image,
                          created_at=datetime.now(UTC) - timedelta(days=days_ago, hours=1))
        self.db.add(error)
        self.db.commit()
        return error

    def test_clears_only_old_images_and_keeps_the_error(self):
        old = self._error(5, message="erro antigo")
        recent = self._error(1, message="erro recente")
        result = ms.clear_old_screenshots(self.db, 3, pause_seconds=0)
        self.assertEqual((result["cleared"], result["finished"]), (1, True))
        self.db.refresh(old)
        self.db.refresh(recent)
        self.assertIsNone(old.error_screenshot)
        self.assertEqual(old.message, "erro antigo")  # o registro do erro continua
        self.assertEqual(recent.error_screenshot, PNG)

    def test_error_without_image_is_left_alone_and_running_twice_is_harmless(self):
        self._error(10, image=None)
        self._error(10)
        self.assertEqual(ms.clear_old_screenshots(self.db, 3, pause_seconds=0)["cleared"], 1)
        self.assertEqual(ms.clear_old_screenshots(self.db, 3, pause_seconds=0)["cleared"], 0)

    def test_batches_are_bounded_and_can_be_resumed(self):
        for _ in range(ms.BATCH_SIZE * 2 + 30):
            self.db.add(TaskError(task_id=self.task.id, error_type="E", message="m", error_screenshot=PNG,
                                  created_at=datetime.now(UTC) - timedelta(days=9)))
        self.db.commit()
        first = ms.clear_old_screenshots(self.db, 3, max_batches=1, pause_seconds=0)
        self.assertEqual((first["cleared"], first["batches"], first["finished"]), (ms.BATCH_SIZE, 1, False))
        second = ms.clear_old_screenshots(self.db, 3, max_batches=10, pause_seconds=0)
        self.assertEqual((second["cleared"], second["finished"]), (ms.BATCH_SIZE + 30, True))
        self.assertEqual(self.db.query(TaskError).filter(TaskError.error_screenshot.is_not(None)).count(), 0)

    def test_preview_counts_without_changing_anything(self):
        self._error(5)
        self._error(8)
        self._error(1)
        preview = ms.preview_old_screenshots(self.db, 3)
        self.assertEqual((preview["prints_to_clear"], preview["more_than_limit"]), (2, False))
        self.assertEqual(self.db.query(TaskError).filter(TaskError.error_screenshot.is_not(None)).count(), 3)

    def test_retention_must_be_at_least_one_day(self):
        with self.assertRaises(ValueError):
            ms.clear_old_screenshots(self.db, 0)
        with self.assertRaises(ValueError):
            ms.preview_old_screenshots(self.db, -2)

    def test_failure_in_a_batch_keeps_what_was_already_cleared(self):
        for _ in range(ms.BATCH_SIZE + 5):
            self.db.add(TaskError(task_id=self.task.id, error_type="E", message="m", error_screenshot=PNG,
                                  created_at=datetime.now(UTC) - timedelta(days=9)))
        self.db.commit()
        real_commit = self.db.commit
        calls = {"n": 0}

        def flaky_commit():
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("banco caiu")
            return real_commit()

        with mock.patch.object(self.db, "commit", side_effect=flaky_commit):
            with self.assertRaises(RuntimeError):
                ms.clear_old_screenshots(self.db, 3, pause_seconds=0)
        self.db.rollback()
        remaining = self.db.query(TaskError).filter(TaskError.error_screenshot.is_not(None)).count()
        self.assertEqual(remaining, 5)  # o primeiro lote (200) ficou limpo

    # -------------------------------------------------------------- rotas e processo de segundo plano
    def _route(self, path, method):
        for route in app.routes:
            if isinstance(route, APIRoute) and route.path == path and method in route.methods:
                return route
        self.fail(f"rota {method} {path} não encontrada")

    def _calls(self, dependant):
        found = []
        for dep in dependant.dependencies:
            found.append(dep.call)
            found.extend(self._calls(dep))
        return found

    def test_routes_are_admin_only(self):
        for path, method in (("/api/v1/maintenance/screenshots/preview", "GET"), ("/api/v1/maintenance/screenshots/clear", "POST")):
            with self.subTest(path=path):
                self.assertIn(require_admin, self._calls(self._route(path, method).dependant))

    def test_background_purge_is_off_by_default_and_throttled_when_on(self):
        from app.core.config import settings

        self.assertEqual(settings.maintenance_screenshot_retention_days, 0)
        old = self._error(9)

        watchdog_main._last_screenshot_purge = 0.0
        with mock.patch.object(settings, "maintenance_screenshot_retention_days", 0):
            watchdog_main._purge_old_screenshots(self.db, mock.Mock())
        self.db.refresh(old)
        self.assertEqual(old.error_screenshot, PNG)  # desligada: não mexe

        watchdog_main._last_screenshot_purge = 0.0
        with mock.patch.object(settings, "maintenance_screenshot_retention_days", 3):
            with mock.patch.object(ms, "PAUSE_BETWEEN_BATCHES_SECONDS", 0):
                watchdog_main._purge_old_screenshots(self.db, mock.Mock())
        self.db.refresh(old)
        self.assertIsNone(old.error_screenshot)

        # Segunda chamada logo depois: respeita o intervalo de uma hora.
        again = self._error(9)
        with mock.patch.object(settings, "maintenance_screenshot_retention_days", 3):
            watchdog_main._purge_old_screenshots(self.db, mock.Mock())
        self.db.refresh(again)
        self.assertEqual(again.error_screenshot, PNG)

    def test_background_purge_never_raises(self):
        from app.core.config import settings

        watchdog_main._last_screenshot_purge = 0.0
        with mock.patch.object(settings, "maintenance_screenshot_retention_days", 3):
            with mock.patch.object(ms, "clear_old_screenshots", side_effect=RuntimeError("x")):
                watchdog_main._purge_old_screenshots(self.db, mock.Mock())  # não levanta


if __name__ == "__main__":
    unittest.main()
