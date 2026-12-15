"""Plano de escala do banco, passo 1 (15/12/2026): leituras que só informam não travam faixa.

As consultas de "task aberta" / "grupo exclusivo" têm duas versões:
- padrão (lock=True): com WITH (UPDLOCK, ROWLOCK, HOLDLOCK). É a que o claim do worker usa para decidir.
- lock=False: leitura simples, usada só pelo motivo de espera (dispatcher e next-task).

O SQL é compilado para SQL Server para provar que a dica aparece onde deve e só onde deve.
"""
import unittest
from types import SimpleNamespace

from sqlalchemy.dialects import mssql

from app.repositories.task_repository import TaskRepository
from app.services import queue_reasons

HOLDLOCK = "HOLDLOCK"


class _FakeResult:
    def scalars(self):
        return self

    def first(self):
        return None

    def scalar_one_or_none(self):
        return None

    def all(self):
        return []


class _CapturingDb:
    """Guarda cada comando que o repositório manda e responde 'nada encontrado'."""

    def __init__(self):
        self.statements = []

    def execute(self, stmt):
        self.statements.append(str(stmt.compile(dialect=mssql.dialect())))
        return _FakeResult()


class LeituraSemTravaTests(unittest.TestCase):
    def setUp(self):
        self.db = _CapturingDb()
        self.repo = TaskRepository(self.db)

    def _last_sql(self):
        return self.db.statements[-1]

    def test_task_aberta_padrao_continua_com_trava(self):
        self.repo.get_open_task_for_automation(1)
        self.assertIn(HOLDLOCK, self._last_sql())

    def test_task_aberta_sem_trava(self):
        self.repo.get_open_task_for_automation(1, exclude_task_id=5, lock=False)
        sql = self._last_sql()
        self.assertNotIn(HOLDLOCK, sql)
        self.assertNotIn("UPDLOCK", sql)
        self.assertIn("tasks.automation_id", sql)  # o filtro continua igual
        self.assertIn("tasks.id !=", sql)  # e o exclude também

    def test_task_reservada_do_grupo_padrao_continua_com_trava(self):
        # sem grupos o método sai cedo; força um grupo para chegar na consulta de tasks
        self.db.execute = self._com_grupo(self.db.execute)
        self.repo.get_reserved_task_for_exclusive_groups(1)
        self.assertIn(HOLDLOCK, self._last_sql())

    def test_task_reservada_do_grupo_sem_trava(self):
        self.db.execute = self._com_grupo(self.db.execute)
        self.repo.get_reserved_task_for_exclusive_groups(1, exclude_task_id=5, lock=False)
        sql = self._last_sql()
        self.assertNotIn(HOLDLOCK, sql)
        self.assertNotIn("UPDLOCK", sql)
        self.assertIn("tasks.runner_id IS NOT NULL", sql)

    def test_lock_de_grupo_padrao_continua_com_trava(self):
        self.db.execute = self._com_grupo(self.db.execute)
        self.repo.has_active_lock_for_exclusive_groups(1)
        self.assertIn(HOLDLOCK, self._last_sql())

    def test_lock_de_grupo_sem_trava(self):
        self.db.execute = self._com_grupo(self.db.execute)
        self.repo.has_active_lock_for_exclusive_groups(1, lock=False)
        sql = self._last_sql()
        self.assertNotIn(HOLDLOCK, sql)
        self.assertIn("locks.lock_key IN", sql)

    @staticmethod
    def _com_grupo(execute_original):
        """A primeira consulta (ids dos grupos) devolve um grupo; as seguintes seguem o fluxo normal."""
        estado = {"primeira": True}

        class _Grupos(_FakeResult):
            def all(self):
                return [7]

        def execute(stmt):
            if estado["primeira"]:
                estado["primeira"] = False
                return _Grupos()
            return execute_original(stmt)

        return execute

    def test_motivo_de_espera_le_sem_trava(self):
        """describe_wait_reason (dispatcher e next-task) só pode usar leituras sem trava."""
        chamadas = []

        class _RepoEspiao:
            def get_open_task_for_automation(self, automation_id, exclude_task_id=None, **kw):
                chamadas.append(("open", kw))
                return None

            def get_reserved_task_for_exclusive_groups(self, automation_id, exclude_task_id=None, **kw):
                chamadas.append(("reserved", kw))
                return None

            def has_active_lock_for_exclusive_groups(self, automation_id, **kw):
                chamadas.append(("lock", kw))
                return False

        task = SimpleNamespace(id=10, automation_id=3)
        self.assertIsNone(queue_reasons.describe_wait_reason(_RepoEspiao(), task))
        self.assertEqual([c[0] for c in chamadas], ["open", "reserved", "lock"])
        for nome, kw in chamadas:
            self.assertIs(kw.get("lock"), False, f"{nome} deveria ler sem trava")


if __name__ == "__main__":
    unittest.main()
