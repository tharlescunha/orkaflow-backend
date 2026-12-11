"""API do pool de credenciais: cadastro/consulta/liberação manual (painel) e reserva/renovação/confirmação (worker)."""
import types
import unittest
from contextlib import ExitStack
from unittest import mock

from app.api.v1 import credential_pools as api
from app.core.config import get_settings
from app.core.exceptions import ForbiddenException, NotFoundException, ValidationException
from app.domain.enums import TaskStatus
from app.models.audit_log import AuditLog
from app.models.credential import Credential
from app.models.credential_pool import LEASE_ACTIVE, LEASE_FREE, CredentialLease
from app.models.repository import Repository
from app.schemas.credential_pool import CredentialPoolCreate, CredentialPoolMemberSet, CredentialPoolUpdate
from app.services.worker_service import WorkerService
from tests.test_concurrency_watchdog import Fixture


def _flag(enabled: bool):
    settings = get_settings().model_copy(update={"credential_pool_enabled": enabled})
    stack = ExitStack()
    stack.enter_context(mock.patch("app.core.config.get_settings", return_value=settings))
    stack.enter_context(mock.patch("app.services.worker_service.get_settings", return_value=settings))
    return stack


class PanelApiTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.user = self.f.user
        self.creds = []
        for label in ("u1", "u2"):
            c = Credential(label=label, repository_id=self.f.repo.id, active=True)
            self.db.add(c)
            self.db.flush()
            self.creds.append(c)
        self.db.commit()

    def _create(self, name="sap"):
        return api.create_pool(
            CredentialPoolCreate(name=name, system="SAP Fiori", repository_id=self.f.repo.id), self.db, self.user
        )

    def test_create_list_and_duplicate_name(self):
        created = self._create()
        self.assertEqual(created.counts.free, 0)
        self.assertEqual([p.name for p in api.list_pools(self.db, self.user)], ["sap"])
        with self.assertRaises(ValidationException):
            self._create()

    def test_members_counts_and_detail(self):
        pool = self._create()
        for index, cred in enumerate(self.creds):
            detail = api.set_member(pool.id, cred.id, CredentialPoolMemberSet(priority=index), self.db, self.user)
        self.assertEqual(detail.counts.free, 2)
        self.assertEqual([m.label for m in detail.members], ["u2", "u1"])  # maior prioridade primeiro
        self.creds[0].status = "usuario_bloqueado"
        self.db.commit()
        self.assertEqual(api.get_pool(pool.id, self.db, self.user).counts.unavailable, 1)
        after = api.remove_member(pool.id, self.creds[1].id, self.db, self.user)
        self.assertEqual(after.counts.unavailable, 2)

    def test_member_from_another_repository_is_refused(self):
        pool = self._create()
        other = Repository(name="outro")
        self.db.add(other)
        self.db.flush()
        stranger = Credential(label="x", repository_id=other.id, active=True)
        self.db.add(stranger)
        self.db.commit()
        with self.assertRaises(ValidationException):
            api.set_member(pool.id, stranger.id, CredentialPoolMemberSet(priority=0), self.db, self.user)

    def test_unknown_pool_and_update(self):
        with self.assertRaises(NotFoundException):
            api.get_pool(999, self.db, self.user)
        pool = self._create()
        changed = api.update_pool(pool.id, CredentialPoolUpdate(active=False, lease_ttl_seconds=600), self.db, self.user)
        self.assertFalse(changed.active)
        self.assertEqual(changed.lease_ttl_seconds, 600)

    def test_manual_release_is_audited_and_only_for_members(self):
        pool = self._create()
        api.set_member(pool.id, self.creds[0].id, CredentialPoolMemberSet(priority=0), self.db, self.user)
        lease = self.db.query(CredentialLease).filter_by(credential_id=self.creds[0].id).one()
        lease.state, lease.task_id = LEASE_ACTIVE, 1
        self.db.commit()
        self.assertTrue(api.release_credential(pool.id, self.creds[0].id, self.db, self.user).released)
        self.assertFalse(api.release_credential(pool.id, self.creds[0].id, self.db, self.user).released)
        self.assertEqual(self.db.query(AuditLog).filter_by(action="release_manual").count(), 1)
        with self.assertRaises(NotFoundException):
            api.release_credential(pool.id, self.creds[1].id, self.db, self.user)  # não é membro


class WorkerApiTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1", max_concurrency=3)
        self.auto, self.version = self.f.automation("background", runners=[self.runner])
        self.pool = api.create_pool(
            CredentialPoolCreate(name="sap", system="SAP Fiori", repository_id=self.f.repo.id), self.db, self.f.user
        )
        self.cred = Credential(label="u1", repository_id=self.f.repo.id, active=True)
        self.db.add(self.cred)
        self.db.flush()
        api.set_member(self.pool.id, self.cred.id, CredentialPoolMemberSet(priority=0), self.db, self.f.user)
        self.db.commit()
        self.svc = WorkerService(self.db)

    def _task(self, status=TaskStatus.RUNNING):
        task = self.f.task(self.auto, self.version, status=status, runner=self.runner)
        self.db.commit()
        return task

    def _auth(self, **extra):
        return types.SimpleNamespace(uuid=self.runner.uuid, token=self.f.token, **extra)

    def _acquire(self, task, **extra):
        data = {"task_id": task.id, "pool_id": self.pool.id, "system": None}
        data.update(extra)
        return self.svc.acquire_pool_credential(self._auth(**data))

    def _state(self):
        self.db.expire_all()
        return self.db.query(CredentialLease).filter_by(credential_id=self.cred.id).one().state

    def test_flag_off_refuses_everything(self):
        with _flag(False), self.assertRaises(ValidationException):
            self._acquire(self._task())

    def test_acquire_by_pool_by_system_and_when_nothing_is_free(self):
        t1, t2 = self._task(), self._task()
        with _flag(True):
            first = self._acquire(t1, pool_id=None, system="SAP Fiori")
            self.assertTrue(first["found"])
            self.assertEqual(first["credential_id"], self.cred.id)
            self.assertEqual(self._state(), LEASE_ACTIVE)
            second = self._acquire(t2)
            self.assertFalse(second["found"])  # único usuário já está em uso
            with self.assertRaises(ValidationException):
                self._acquire(t2, pool_id=None, system=None)

    def test_task_of_another_runner_or_already_finished_is_refused(self):
        other = self.f.runner("r2", host="HOST2")
        foreign = self.f.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=other)
        done = self._task(status=TaskStatus.FINISHED)
        self.db.commit()
        with _flag(True):
            with self.assertRaises(ForbiddenException):
                self._acquire(foreign)
            with self.assertRaises(ForbiddenException):
                self._acquire(done)

    def test_pool_of_another_repository_is_refused(self):
        other = Repository(name="outro")
        self.db.add(other)
        self.db.flush()
        stranger = api.create_pool(
            CredentialPoolCreate(name="x", system="SAP", repository_id=other.id), self.db, self.f.user
        )
        with _flag(True), self.assertRaises(ForbiddenException):
            self._acquire(self._task(), pool_id=stranger.id)

    def test_confirmed_release_frees_the_user_for_the_next_task(self):
        t1, t2 = self._task(), self._task()
        with _flag(True):
            self._acquire(t1)
            self.assertEqual(self.svc.confirm_pool_release(t1.id, self._auth())["changed"], 1)
            self.assertEqual(self._state(), LEASE_FREE)
            self.assertTrue(self._acquire(t2)["found"])

    def test_confirm_from_the_wrong_runner_is_refused(self):
        other = self.f.runner("r2", host="HOST2")
        t = self._task()
        with _flag(True):
            self._acquire(t)
            intruder = types.SimpleNamespace(uuid=other.uuid, token=self.f.token)
            with self.assertRaises(Exception):
                self.svc.confirm_pool_release(t.id, intruder)
        self.assertEqual(self._state(), LEASE_ACTIVE)

    def test_renew_extends_the_lease(self):
        t = self._task()
        with _flag(True):
            self._acquire(t)
            self.assertEqual(self.svc.renew_pool_leases(t.id, self._auth())["changed"], 1)

    def test_resolve_credential_requires_the_lease_when_the_flag_is_on(self):
        holder, other = self._task(), self._task()
        with _flag(True):
            self._acquire(holder)
            ok = self.svc.resolve_credential_for_runner(self.cred.id, self._auth(keys=None, task_id=holder.id))
            self.assertIn("dados_acesso", ok)
            with self.assertRaises(ForbiddenException):
                self.svc.resolve_credential_for_runner(self.cred.id, self._auth(keys=None, task_id=other.id))

    def test_resolve_credential_unchanged_with_the_flag_off_or_outside_a_pool(self):
        t = self._task()
        with _flag(False):
            self.assertIn("dados_acesso", self.svc.resolve_credential_for_runner(self.cred.id, self._auth(keys=None, task_id=t.id)))
        loose = Credential(label="solta", repository_id=self.f.repo.id, active=True)
        self.db.add(loose)
        self.db.commit()
        with _flag(True):
            self.assertIn("dados_acesso", self.svc.resolve_credential_for_runner(loose.id, self._auth(keys=None, task_id=t.id)))


if __name__ == "__main__":
    unittest.main()
