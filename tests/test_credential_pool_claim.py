"""Gancho no claim: o usuário do pool é reservado no fim do claim (mesma transação); sem usuário livre a task nem é
oferecida e, se a corrida for perdida, o claim desfaz tudo."""
import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

from app.core.config import get_settings
from app.core.exceptions import ValidationException
from app.domain.enums import TaskStatus
from app.models.credential import Credential
from app.models.credential_pool import LEASE_ACTIVE, LEASE_FREE, CredentialLease
from app.models.task import Task
from app.models.task_parameter import TaskParameter
from app.services.credential_pool_service import CredentialPoolService
from app.services.worker_service import WorkerService
from tests.test_concurrency_watchdog import Fixture


def _flag(enabled: bool):
    settings = get_settings().model_copy(update={"credential_pool_enabled": enabled})
    stack = ExitStack()
    stack.enter_context(mock.patch("app.core.config.get_settings", return_value=settings))
    stack.enter_context(mock.patch("app.services.worker_service.get_settings", return_value=settings))
    return stack


DECLARATION = {"dados_acesso": {"credential_pool": "SAP Fiori", "itens": {"usuario": None, "senha": None}}}


class ClaimHookTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = WorkerService(self.db)
        self.runner = self.f.runner(max_concurrency=3)
        self.pools = CredentialPoolService(self.db)
        self.pool = self.pools.create_pool(name="sap", system="SAP Fiori", repository_id=self.f.repo.id)
        self.creds = []
        for label in ("u1", "u2"):
            c = Credential(label=label, repository_id=self.f.repo.id, active=True)
            self.db.add(c)
            self.db.flush()
            self.pools.add_member(self.pool.id, c.id)
            self.creds.append(c)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _task(self, declaration=DECLARATION):
        auto, version = self.f.automation(runners=[self.runner])
        task = self.f.task(auto, version)
        if declaration is not None:
            self.db.add(TaskParameter(
                task_id=task.id, parameter_name="parameters_json", parameter_value=json.dumps(declaration)
            ))
        self.db.commit()
        self.db.refresh(task)
        return task

    def _leases(self):
        return {l.credential_id: (l.state, l.task_id) for l in self.db.query(CredentialLease).all()}

    def _active(self):
        return sum(1 for state, _ in self._leases().values() if state == LEASE_ACTIVE)

    def _claim(self, task):
        return self.svc.claim_task(task.id, self.f.payload(self.runner))

    def test_claim_reserves_the_credential_in_the_same_transaction(self):
        task = self._task()
        with _flag(True):
            self._claim(task)
        self.assertEqual(task.status, TaskStatus.READY)
        held = [c for c, (state, tid) in self._leases().items() if tid == task.id and state == LEASE_ACTIVE]
        self.assertEqual(held, [self.creds[0].id])

    def test_worker_acquire_after_claim_returns_the_same_credential(self):
        task = self._task()
        with _flag(True):
            self._claim(task)
            answer = self.svc.acquire_pool_credential(
                self.f.payload(self.runner, task_id=task.id, pool_id=None, system="SAP Fiori")
            )
        self.assertTrue(answer["found"])
        self.assertEqual(answer["credential_id"], self.creds[0].id)
        self.assertEqual(sum(1 for s, _ in self._leases().values() if s == LEASE_ACTIVE), 1)

    def test_no_free_credential_rolls_the_claim_back(self):
        first, second, third = self._task(), self._task(), self._task()
        with _flag(True):
            self._claim(first)
            self._claim(second)
            with self.assertRaises(ValidationException):
                self._claim(third)
        self.db.refresh(third)
        self.assertEqual(third.status, TaskStatus.WAITING)
        self.assertIsNone(third.runner_id)
        self.assertEqual(sum(1 for s, _ in self._leases().values() if s == LEASE_ACTIVE), 2)

    def test_task_without_free_credential_is_not_offered_and_does_not_block_the_queue(self):
        for credential in self.creds:
            self.pools._ensure_lease(credential.id)
        self.db.execute(
            CredentialLease.__table__.update().values(state=LEASE_ACTIVE, task_id=999, pool_id=self.pool.id)
        )
        pool_task = self._task()
        plain_task = self._task(declaration=None)
        with _flag(True):
            offered = self.svc.get_next_task(
                self.f.payload(self.runner, execution_mode="background")
            )
        self.assertTrue(offered["found"])
        self.assertEqual(offered["task_id"], plain_task.id)
        self.db.refresh(pool_task)
        self.assertIn("pool", (pool_task.waiting_reason or "").lower())

    def test_flag_off_changes_nothing(self):
        task = self._task()
        with _flag(False):
            self._claim(task)
        self.assertEqual(task.status, TaskStatus.READY)
        self.assertEqual(self._active(), 0)

    def test_task_without_declaration_is_untouched(self):
        task = self._task(declaration=None)
        with _flag(True):
            self._claim(task)
        self.assertEqual(task.status, TaskStatus.READY)
        self.assertEqual(self._active(), 0)

    def test_fixed_credential_id_is_not_a_pool_request(self):
        declaration = {"dados_acesso": {"credential_id": 5, "credential_pool": "SAP Fiori", "itens": {"u": None}}}
        task = self._task(declaration)
        with _flag(True):
            self._claim(task)
        self.assertEqual(self._active(), 0)

    def test_pool_of_another_system_is_ignored_without_breaking_claim(self):
        task = self._task({"dados_acesso": {"credential_pool": "Outro", "itens": {"u": None}}})
        with _flag(True):
            self._claim(task)
        self.assertEqual(task.status, TaskStatus.READY)


if __name__ == "__main__":
    unittest.main()
