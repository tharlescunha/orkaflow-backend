"""S12: token do Git embutido na URL não pode ficar gravado em mensagens de task, log ou erro."""
import unittest

from app.core.text_masking import mask_url_credentials
from app.domain.enums import TaskStatus
from app.models.task import Task
from app.models.task_error import TaskError
from app.models.task_log import TaskLog

from tests.test_concurrency_watchdog import Fixture

URL = "https://alzgraos:SEGREDO123@dev.azure.com/alzgraos/PPI/_git/repo"


class MaskFunctionTests(unittest.TestCase):
    def test_masks_user_and_token_but_keeps_host(self):
        text = f"Falha ao clonar repositório {URL}: Authentication failed"
        masked = mask_url_credentials(text)
        self.assertNotIn("SEGREDO123", masked)
        self.assertNotIn("alzgraos:", masked)
        self.assertIn("https://***@dev.azure.com/alzgraos/PPI/_git/repo", masked)

    def test_leaves_normal_text_alone(self):
        for text in (None, "", "sem url", "erro em user@email.com", "https://dev.azure.com/x/y"):
            self.assertEqual(mask_url_credentials(text), text)

    def test_masks_several_urls_and_other_schemes(self):
        masked = mask_url_credentials(f"a {URL} b ssh://git:abc@host/r")
        self.assertNotIn("SEGREDO123", masked)
        self.assertNotIn("abc@", masked)


class MaskOnSaveTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db

    def test_task_log_error_and_final_message_are_masked_when_saved(self):
        auto, version = self.f.automation()
        task = self.f.task(auto, version, status=TaskStatus.ERROR)
        task.final_message = f"Erro ao executar task: Falha ao clonar {URL}"
        log = TaskLog(task_id=task.id, level="ERROR", message=f"clone {URL}", source="WORKER")
        error = TaskError(task_id=task.id, error_type="X", message=f"fail {URL}", stacktrace=f"trace {URL}")
        self.db.add_all([log, error])
        self.db.commit()
        for value in (task.final_message, log.message, error.message, error.stacktrace):
            self.assertNotIn("SEGREDO123", value)
            self.assertIn("***@dev.azure.com", value)


if __name__ == "__main__":
    unittest.main()


class MaskOldTokensTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import text

        self.f = Fixture()
        self.db = self.f.db
        self.text = text
        auto, version = self.f.automation()
        self.task = self.f.task(auto, version, status=TaskStatus.ERROR)
        self.other = self.f.task(auto, version, status=TaskStatus.FINISHED)
        self.db.commit()

    def _raw(self, table, column, row_id, value):
        # Grava direto, sem passar pelo mascaramento do ORM, como estavam as mensagens antigas.
        self.db.execute(self.text(f"UPDATE {table} SET {column} = :v WHERE id = :i"), {"v": value, "i": row_id})
        self.db.commit()

    def test_preview_and_mask_old_messages_keep_the_rest(self):
        from app.services import maintenance_service as ms

        self._raw("tasks", "final_message", self.task.id, f"Falha ao clonar {URL}")
        self._raw("tasks", "final_message", self.other.id, "Task finalizada com sucesso.")
        log = TaskLog(task_id=self.task.id, level="ERROR", message="ok", source="WORKER")
        error = TaskError(task_id=self.task.id, error_type="X", message="ok", stacktrace="ok")
        self.db.add_all([log, error])
        self.db.commit()
        self._raw("task_logs", "message", log.id, f"clone {URL}")
        self._raw("task_errors", "message", error.id, f"fail {URL}")
        self._raw("task_errors", "stacktrace", error.id, f"trace {URL}")

        before = ms.preview_old_tokens(self.db)
        self.assertEqual(before, {"tasks": 1, "task_errors_message": 1, "task_errors_stacktrace": 1})

        result = ms.mask_old_tokens(self.db, pause_seconds=0)
        self.assertEqual((result["tasks"], result["task_errors"], result["task_logs"]), (1, 1, 1))
        self.assertTrue(result["finished"])
        self.db.expire_all()
        self.assertNotIn("SEGREDO123", self.task.final_message)
        self.assertIn("Falha ao clonar https://***@dev.azure.com", self.task.final_message)
        self.assertEqual(self.other.final_message, "Task finalizada com sucesso.")
        self.assertNotIn("SEGREDO123", log.message)
        self.assertNotIn("SEGREDO123", error.message + error.stacktrace)
        self.assertEqual(ms.preview_old_tokens(self.db), {"tasks": 0, "task_errors_message": 0, "task_errors_stacktrace": 0})
        # rodar de novo não faz nada
        again = ms.mask_old_tokens(self.db, pause_seconds=0)
        self.assertEqual((again["tasks"], again["task_errors"], again["task_logs"]), (0, 0, 0))

    def test_sql_is_valid_for_sql_server(self):
        from sqlalchemy import func, select
        from sqlalchemy.dialects import mssql

        from app.models.task import Task
        from app.services.maintenance_service import URL_WITH_USERINFO_LIKE

        stmt = select(Task.id, Task.final_message).where(Task.final_message.like(URL_WITH_USERINFO_LIKE)).limit(50)
        sql = str(stmt.compile(dialect=mssql.dialect()))
        self.assertIn("LIKE", sql)
        self.assertNotIn(" IS 0", sql)
        self.assertNotIn("IS true", sql.lower())
        count = str(select(func.count()).select_from(Task).where(Task.final_message.like("%x%")).compile(dialect=mssql.dialect()))
        self.assertIn("count(*)", count.lower())
