"""Plano de escala do banco, passo 4 (17/12/2026): a aquisição de locks não trava faixa de `locks`.

Duas máquinas adquirindo o lock do mesmo grupo exclusivo faziam SELECT ... WITH (UPDLOCK, HOLDLOCK) numa faixa vazia
e depois INSERT: uma bloqueava a outra (deadlock). O índice único uq_locks_active_lock_key já garante uma só trava
ativa por chave; o IntegrityError vira a mesma recusa de antes.
"""
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from sqlalchemy.dialects import mssql
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ValidationException
from app.domain.enums import LockScopeType, TaskStatus
from app.repositories.lock_repository import LockRepository
from app.services.lock_service import LockService
from tests.test_concurrency_watchdog import Fixture
from tests.test_leitura_sem_trava import _CapturingDb


class LeituraDeLockTests(unittest.TestCase):
    def test_get_active_by_key_padrao_com_trava_e_sem_trava_quando_pedido(self):
        db = _CapturingDb()
        repo = LockRepository(db)
        repo.get_active_by_key("automation:1")
        repo.get_active_by_key("automation:1", lock=False)
        self.assertIn("HOLDLOCK", db.statements[0])
        self.assertNotIn("HOLDLOCK", db.statements[1])
        self.assertNotIn("UPDLOCK", db.statements[1])


class AquisicaoSemTravaTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.service = LockService(self.db)
        self.runner = self.f.runner(max_concurrency=3)
        auto, version = self.f.automation(runners=[self.runner])
        self.auto, self.version = auto, version
        self.t1 = self.f.task(auto, version)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _specs_mock(self):
        return mock.patch.object(
            self.service, "build_task_lock_specs", return_value=[("exclusive_group:7", LockScopeType.BUSINESS_RESOURCE)]
        )

    def test_aquisicao_e_is_key_locked_leem_sem_trava(self):
        repo = self.service.repository
        with mock.patch.object(repo, "get_active_by_key", wraps=repo.get_active_by_key) as leitura, self._specs_mock():
            self.service.acquire_for_task(self.t1, runner_id=self.runner.id)
            self.service.is_key_locked("exclusive_group:7")
        self.assertGreaterEqual(leitura.call_count, 2)
        for call in leitura.call_args_list:
            self.assertIs(call.kwargs.get("lock"), False)

    def test_lock_de_outra_task_ativa_continua_recusando(self):
        t2 = self.f.task(self.auto, self.version)
        t2.status = TaskStatus.RUNNING
        self.db.commit()
        with self._specs_mock():
            self.service.acquire_for_task(t2, runner_id=self.runner.id)
            self.db.commit()
            self.t1.status = TaskStatus.RUNNING
            with self.assertRaises(ValidationException) as ctx:
                self.service.acquire_for_task(self.t1, runner_id=self.runner.id)
        self.assertIn("exclusive_group:7", str(ctx.exception))

    def test_corrida_pelo_indice_unico_vira_a_mesma_recusa(self):
        # Outra transação ganhou entre a leitura (nada encontrado) e a gravação: o índice único responde com IntegrityError.
        with self._specs_mock(), mock.patch.object(
            self.service.repository, "create", side_effect=IntegrityError("INSERT", {}, Exception("uq_locks_active_lock_key"))
        ):
            with self.assertRaises(ValidationException) as ctx:
                self.service.acquire_for_task(self.t1, runner_id=self.runner.id)
        self.assertIn("Já existe lock ativo para a chave 'exclusive_group:7'", str(ctx.exception))

    def test_lock_vencido_de_task_encerrada_e_reaproveitado(self):
        old = self.f.task(self.auto, self.version)
        old.status = TaskStatus.RUNNING
        self.db.commit()
        with self._specs_mock():
            first = self.service.acquire_for_task(old, runner_id=self.runner.id)[0]
            first.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            self.db.commit()
            self.t1.status = TaskStatus.RUNNING
            new = self.service.acquire_for_task(self.t1, runner_id=self.runner.id)[0]
        self.assertEqual(new.owner_task_id, self.t1.id)
        self.db.refresh(first)
        self.assertFalse(first.active)


if __name__ == "__main__":
    unittest.main()
