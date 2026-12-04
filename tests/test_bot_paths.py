"""Entrypoint e requirements do bot precisam ser caminhos relativos dentro da pasta do robô."""
import unittest

from pydantic import ValidationError

from app.schemas.bot import BotCreate, BotRead, BotUpdate

BASE = dict(name="b", technology="python", repository_id=1, source_type="git", timeout_default=60, initial_version="1.0.0")


class BotPathTests(unittest.TestCase):
    def test_normal_paths_are_accepted(self):
        for value in ("main.py", "src/main.py", r"src\main.py", "app/run.py", "./main.py", "requirements.txt"):
            with self.subTest(value=value):
                BotCreate(entrypoint=value, requirements_file=value, **BASE)
                BotUpdate(entrypoint=value, requirements_file=value)

    def test_paths_that_escape_the_bot_folder_are_refused(self):
        refused = ("../x.py", r"..\x.py", "a/../../x.py", "/etc/x.py", r"C:\x.py", r"\\srv\share\x.py", "x" + chr(0) + ".py")
        for value in refused:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    BotCreate(entrypoint=value, **BASE)
                with self.assertRaises(ValidationError):
                    BotCreate(entrypoint="main.py", requirements_file=value, **BASE)
                with self.assertRaises(ValidationError):
                    BotUpdate(entrypoint=value)
                with self.assertRaises(ValidationError):
                    BotUpdate(requirements_file=value)

    def test_update_without_the_fields_still_works(self):
        self.assertIsNone(BotUpdate().entrypoint)
        self.assertIsNone(BotUpdate(name="novo nome").requirements_file)

    def test_reading_an_old_bot_never_fails_because_of_its_path(self):
        """A validação é só na entrada: um bot antigo com caminho estranho continua sendo lido."""
        read = BotRead.model_validate(
            dict(BASE, id=1, entrypoint=r"..\legado.py", requirements_file=None, created_at="2026-01-01T00:00:00Z")
        )
        self.assertEqual(read.entrypoint, r"..\legado.py")


if __name__ == "__main__":
    unittest.main()
