"""Trava de segurança do script de validação: nunca migra nem consulta o banco do .env (produção)."""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validar_sql_server.py"


def _load():
    spec = importlib.util.spec_from_file_location("validar_sql_server", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TravaTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.mod.errors.clear()

    def test_recusa_banco_do_env_sem_migrar(self):
        from app.core.config import settings

        env = {k: v for k, v in os.environ.items() if k != "DB_NAME"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(self.mod, "dotenv_target", return_value=(settings.db_host, settings.db_name)), \
                mock.patch("alembic.command.upgrade", side_effect=AssertionError("não podia migrar")) as upgrade:
            self.mod.run_online(settings.db_name)
        upgrade.assert_not_called()
        self.assertTrue(any("produção" in e for e in self.mod.errors))

    def test_recusa_nome_que_nao_confere(self):
        with mock.patch("alembic.command.upgrade", side_effect=AssertionError("não podia migrar")) as upgrade:
            self.mod.run_online("outro_banco_qualquer")
        upgrade.assert_not_called()
        self.assertTrue(any("não bate" in e for e in self.mod.errors))

    def test_online_sem_confirmar_banco_nao_faz_nada(self):
        with mock.patch.object(self.mod, "run_online") as run:
            with mock.patch("sys.argv", ["x", "--online", "--saida-sql", os.devnull]):
                code = self.mod.main()
        run.assert_not_called()
        self.assertEqual(1, code)


if __name__ == "__main__":
    unittest.main()
