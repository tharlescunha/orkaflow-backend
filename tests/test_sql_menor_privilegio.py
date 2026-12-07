"""S8: o gerador de T-SQL de menor privilégio só cobre tabelas do Regente e recusa nomes perigosos."""
import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "sql_menor_privilegio", Path(__file__).resolve().parents[1] / "scripts" / "sql_menor_privilegio.py"
)
gen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gen)


class GeneratorTests(unittest.TestCase):
    def test_lists_the_regente_tables_from_the_models(self):
        names = {t for _s, t in gen.regente_tables()}
        self.assertTrue({"tasks", "runners", "users", "task_items", "revoked_tokens", "alembic_version"} <= names)
        self.assertFalse(any(n.startswith("tbl_") for n in names))

    def test_script_grants_data_access_only_on_those_tables_and_no_ddl(self):
        script = gen.build_script("regente_app")
        self.assertIn("GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::[dbo].[tasks] TO [regente_app];", script)
        self.assertIn("GRANT SELECT ON OBJECT::[dbo].[alembic_version] TO [regente_app];", script)
        self.assertIn("GRANT VIEW DATABASE STATE", script)
        grants = [l for l in script.splitlines() if l.startswith("GRANT")]
        for line in grants:
            self.assertNotIn("CREATE", line.upper())
            self.assertNotIn("ALTER", line.upper())
            self.assertNotIn("db_owner", line)
        self.assertNotIn("tbl_", script)

    def test_bad_user_names_are_refused(self):
        for bad in ("x]; DROP TABLE tasks;--", "a b", "", "x" * 80):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gen.build_script(bad)


if __name__ == "__main__":
    unittest.main()
