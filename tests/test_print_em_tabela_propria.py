"""Escala do banco, passo 6 (estágio 1): o print da máquina vai para `runner_screenshots`, fora da linha de `runners`."""
import base64
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import event, select

from app.models.runner_screenshot import RunnerScreenshot
from app.services import runner_screenshot_store
from app.services.runner_service import RunnerService
from app.services.screen_watch import screen_watch
from app.services.task_rules import as_aware
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


class PrintEmTabelaPropriaTests(unittest.TestCase):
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

    def _statements(self):
        statements = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(self.db.get_bind(), "before_cursor_execute", capture)
        self.addCleanup(event.remove, self.db.get_bind(), "before_cursor_execute", capture)
        return statements

    def test_upload_does_not_touch_the_runner_row(self):
        self._upload(b"tela-a")  # cria a linha nova
        statements = self._statements()
        self._upload(b"tela-b")
        self._upload(b"tela-b")
        self.assertFalse([s for s in statements if s.lstrip().upper().startswith("UPDATE RUNNERS")], statements)
        row = self.db.get(RunnerScreenshot, self.runner.id)
        self.assertEqual(row.image, b"tela-b")

    def test_old_column_stays_empty_after_upload(self):
        self._upload(b"tela-a")
        self.db.expire_all()
        runner = self.db.get(type(self.runner), self.runner.id)
        self.assertIsNone(runner.last_screenshot_image)
        self.assertIsNone(runner.last_screenshot_at)

    def test_response_has_the_time(self):
        response = self._upload(b"tela-a")
        self.assertEqual(response.runner_id, self.runner.id)
        self.assertIsNotNone(response.last_screenshot_at)

    def test_runner_list_uses_the_new_table(self):
        runner = self.db.get(type(self.runner), self.runner.id)
        read = RunnerService(self.db)._build_runner_read(runner)
        self.assertFalse(read.has_screenshot)
        self._upload(b"tela-a")
        read = RunnerService(self.db)._build_runner_read(runner)
        self.assertTrue(read.has_screenshot)
        self.assertIsNotNone(read.last_screenshot_at)

    def test_old_column_is_the_fallback_for_prints_from_before(self):
        runner = self.db.get(type(self.runner), self.runner.id)
        antigo = datetime.now(UTC) - timedelta(hours=2)
        runner.last_screenshot_image = b"antigo"
        runner.last_screenshot_at = antigo
        self.db.commit()
        self.assertEqual(runner_screenshot_store.latest_image(self.db, runner), b"antigo")
        self.assertEqual(as_aware(runner_screenshot_store.latest_at(self.db, runner)), antigo)
        self._upload(b"novo")
        self.assertEqual(runner_screenshot_store.latest_image(self.db, runner), b"novo")
        self.assertGreater(as_aware(runner_screenshot_store.latest_at(self.db, runner)), antigo)

    def test_machine_without_print_returns_nothing(self):
        runner = self.db.get(type(self.runner), self.runner.id)
        self.assertIsNone(runner_screenshot_store.latest_image(self.db, runner))
        self.assertIsNone(runner_screenshot_store.latest_at(self.db, runner))

    def test_clear_removes_the_row(self):
        self._upload(b"tela-a")
        runner_screenshot_store.clear(self.db, self.runner.id)
        self.db.commit()
        self.assertIsNone(self.db.scalar(select(RunnerScreenshot).where(RunnerScreenshot.runner_id == self.runner.id)))


if __name__ == "__main__":
    unittest.main()


class TipoDaImagemDoPrintTests(unittest.TestCase):
    """O worker novo manda JPEG e o antigo PNG: a tela da máquina responde com o tipo certo."""

    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r2")
        self.db.commit()

    def _tipo(self, conteudo: bytes) -> str:
        from app.api.v1.runners import get_runner_screenshot

        runner_screenshot_store.save(self.db, self.runner.id, conteudo, "d" * 32, datetime.now(UTC))
        return get_runner_screenshot(self.runner.id, db=self.db).media_type

    def test_jpeg_responde_como_jpeg(self):
        self.assertEqual(self._tipo(b"\xff\xd8\xff\xe0jpeg"), "image/jpeg")

    def test_png_continua_png(self):
        self.assertEqual(self._tipo(b"\x89PNG\r\n\x1a\nxx"), "image/png")
