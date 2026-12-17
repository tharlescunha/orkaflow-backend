"""Plano de escala do banco, passo 5 (17/12/2026): o dispatcher confirma a transação a cada task, não só no fim do ciclo."""
import unittest
from unittest import mock

from sqlalchemy import event

from app.domain.enums import TaskStatus
from app.models.task import Task
from app.services import dispatch_service
from app.services.dispatch_service import DispatchService
from app.services.queue_reasons import WaitReason

from tests.test_concurrency_watchdog import Fixture


class DispatchConfirmaPorTaskTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.r1 = self.f.runner("r1", host="H1", max_concurrency=3)
        self.r2 = self.f.runner("r2", host="H2", max_concurrency=3)
        self.autos = []
        for _ in range(3):
            auto, ver = self.f.automation(runners=[self.r1, self.r2])
            self.autos.append(self.f.task(auto, ver, TaskStatus.WAITING))
        self.db.commit()
        self.commits = []
        event.listen(self.db, "after_commit", self._on_commit)

    def tearDown(self):
        event.remove(self.db, "after_commit", self._on_commit)
        self.db.close()

    def _on_commit(self, session):
        self.commits.append(1)

    def test_cada_pre_vinculacao_e_confirmada_na_hora(self):
        self.commits.clear()
        self.assertEqual(DispatchService(self.db).dispatch_pending_tasks(), 3)
        # uma confirmação por task pré-vinculada, mais a final do ciclo
        self.assertGreaterEqual(len(self.commits), 3)
        self.db.expire_all()
        self.assertTrue(all(self.db.get(Task, t.id).runner_id is not None for t in self.autos))

    def test_quando_uma_task_falha_as_anteriores_ja_estavam_gravadas(self):
        original = dispatch_service.add_task_log
        calls = {"n": 0}

        def falha_na_segunda(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("falha simulada")
            return original(*args, **kwargs)

        with mock.patch.object(dispatch_service, "add_task_log", side_effect=falha_na_segunda):
            with self.assertRaises(RuntimeError):
                DispatchService(self.db).dispatch_pending_tasks()
        self.db.rollback()
        self.db.expire_all()
        pinned = [t.id for t in self.autos if self.db.get(Task, t.id).runner_id is not None]
        self.assertEqual(len(pinned), 1)  # a primeira ficou confirmada; a segunda foi desfeita

    def test_motivo_de_espera_tambem_e_confirmado_por_task(self):
        razao = WaitReason("Aguardando teste", "WAIT_TESTE")
        self.commits.clear()
        with mock.patch.object(dispatch_service, "describe_wait_reason", return_value=razao):
            self.assertEqual(DispatchService(self.db).dispatch_pending_tasks(), 0)
        self.assertGreaterEqual(len(self.commits), 3)
        self.db.expire_all()
        self.assertTrue(all(self.db.get(Task, t.id).waiting_reason == "Aguardando teste" for t in self.autos))

    def test_sem_nada_a_gravar_nao_confirma_a_toa(self):
        razao = WaitReason("Aguardando teste", "WAIT_TESTE")
        with mock.patch.object(dispatch_service, "describe_wait_reason", return_value=razao):
            DispatchService(self.db).dispatch_pending_tasks()
            self.commits.clear()
            # segundo ciclo: o motivo e o log já existem, não há o que gravar nas tasks
            DispatchService(self.db).dispatch_pending_tasks()
        self.assertLessEqual(len(self.commits), 1)  # só a confirmação final do ciclo

    def test_expire_on_commit_volta_ao_valor_original(self):
        valor = self.db.expire_on_commit
        DispatchService(self.db).dispatch_pending_tasks()
        self.assertEqual(self.db.expire_on_commit, valor)


if __name__ == "__main__":
    unittest.main()
