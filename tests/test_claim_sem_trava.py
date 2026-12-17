"""Plano de escala do banco, passo 2 (16/12/2026): o claim do worker confere "outra task aberta" sem trava.

A regra "uma task aberta por automação" é garantida pelo índice único uq_tasks_one_open_per_automation.
O claim continua conferindo (mesma mensagem), mas sem WITH (UPDLOCK, ROWLOCK, HOLDLOCK). A conferência de grupo
exclusivo do claim passou a ser sem trava no passo 4 (17/12/2026); ver test_locks_sem_trava.py.
"""
import unittest
from unittest import mock

from app.core.exceptions import ValidationException
from app.domain.enums import TaskStatus
from app.services.worker_service import WorkerService
from tests.test_concurrency_watchdog import Fixture


class ClaimSemTravaTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = WorkerService(self.db)
        self.runner = self.f.runner(max_concurrency=3)
        auto, version = self.f.automation(runners=[self.runner])
        self.task = self.f.task(auto, version)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _claim(self):
        return self.svc.claim_task(self.task.id, self.f.payload(self.runner))

    def test_claim_le_task_aberta_e_grupo_exclusivo_sem_trava(self):
        repo = self.svc.task_repository
        with mock.patch.object(
            repo, "get_open_task_for_automation", wraps=repo.get_open_task_for_automation
        ) as aberta, mock.patch.object(
            repo, "get_reserved_task_for_exclusive_groups", wraps=repo.get_reserved_task_for_exclusive_groups
        ) as reservada:
            self._claim()

        self.assertEqual(self.task.status, TaskStatus.READY)
        aberta.assert_called_once()
        self.assertIs(aberta.call_args.kwargs.get("lock"), False)
        self.assertEqual(aberta.call_args.kwargs.get("exclude_task_id"), self.task.id)
        reservada.assert_called_once()
        self.assertIs(reservada.call_args.kwargs.get("lock"), False)

    def test_outra_task_aberta_continua_recusando_o_claim(self):
        outra = mock.Mock(id=999)
        with mock.patch.object(self.svc.task_repository, "get_open_task_for_automation", return_value=outra):
            with self.assertRaises(ValidationException) as ctx:
                self._claim()

        self.assertIn("Automacao ja possui outra task aberta.", str(ctx.exception))
        self.db.refresh(self.task)
        self.assertEqual(self.task.status, TaskStatus.WAITING)
        self.assertIsNone(self.task.runner_id)


if __name__ == "__main__":
    unittest.main()
