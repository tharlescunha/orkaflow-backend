"""Pool de credenciais por sistema: reserva atômica, fencing, liberação em três estados e varredura."""
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.domain.enums import TaskStatus
from app.models.credential import Credential
from app.models.credential_pool import LEASE_ACTIVE, LEASE_FREE, LEASE_RELEASING, CredentialLease
from app.models.repository import Repository
from app.services.credential_pool_service import CredentialPoolService
from tests.test_concurrency_watchdog import Fixture


class CredentialPoolTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.svc = CredentialPoolService(self.db)
        self.runner = self.f.runner("r1")
        self.auto, self.version = self.f.automation("background", runners=[self.runner])
        self.pool = self.svc.create_pool(name="sap-fiori", system="SAP Fiori", repository_id=self.f.repo.id)
        self.cred = {}
        for label, prio in (("u1", 10), ("u2", 5), ("u3", 1)):
            c = Credential(label=label, repository_id=self.f.repo.id, active=True)
            self.db.add(c)
            self.db.flush()
            self.svc.add_member(self.pool.id, c.id, priority=prio)
            self.cred[label] = c
        self.db.commit()

    def _task(self, status=TaskStatus.RUNNING):
        task = self.f.task(self.auto, self.version, status=status, runner=self.runner)
        self.db.commit()
        return task

    def _state(self, label):
        return self.db.query(CredentialLease).filter_by(credential_id=self.cred[label].id).one().state

    def _acquire(self, task):
        return self.svc.acquire(self.pool.id, task_id=task.id, runner_id=self.runner.id)

    def test_highest_priority_first_and_never_the_same_user_twice(self):
        tasks = [self._task() for _ in range(4)]
        got = [self._acquire(t) for t in tasks]
        self.assertEqual(got[:3], [self.cred["u1"].id, self.cred["u2"].id, self.cred["u3"].id])
        self.assertIsNone(got[3])  # pool esgotado: sem usuário livre

    def test_same_task_gets_the_same_credential_again(self):
        t = self._task()
        first = self._acquire(t)
        self.assertEqual(self._acquire(t), first)
        self.assertEqual(self.db.query(CredentialLease).filter_by(state=LEASE_ACTIVE).count(), 1)

    def test_unusable_credentials_are_skipped(self):
        self.cred["u1"].status = "usuario_bloqueado"
        self.cred["u2"].active = False
        self.db.commit()
        self.assertEqual(self._acquire(self._task()), self.cred["u3"].id)
        self.svc.remove_member(self.pool.id, self.cred["u3"].id)
        self.assertIsNone(self._acquire(self._task()))

    def test_inactive_pool_gives_nothing(self):
        self.pool.active = False
        self.db.commit()
        self.assertIsNone(self._acquire(self._task()))

    def test_conditional_update_lets_only_one_winner_take_a_user(self):
        """O CAS é o que impede dois workers de levarem o mesmo usuário."""
        cid = self.cred["u1"].id

        def take(task_id):
            return self.db.execute(
                update(CredentialLease)
                .where(CredentialLease.credential_id == cid, CredentialLease.state == LEASE_FREE)
                .values(state=LEASE_ACTIVE, task_id=task_id)
            ).rowcount

        self.assertEqual(take(1), 1)
        self.assertEqual(take(2), 0)

    def test_fencing_only_the_holder_task_is_allowed(self):
        t1, t2 = self._task(), self._task()
        cid = self._acquire(t1)
        self.assertTrue(self.svc.holds(t1.id, cid))
        self.assertFalse(self.svc.holds(t2.id, cid))
        lease = self.db.query(CredentialLease).filter_by(credential_id=cid).one()
        lease.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.assertFalse(self.svc.holds(t1.id, cid))  # prazo vencido: perdeu a posse

    def test_renew_extends_the_deadline(self):
        t = self._task()
        cid = self._acquire(t)
        lease = self.db.query(CredentialLease).filter_by(credential_id=cid).one()
        lease.expires_at = datetime.now(UTC) + timedelta(seconds=5)
        self.assertEqual(self.svc.renew(t.id), 1)
        self.assertGreater(lease.expires_at.replace(tzinfo=UTC), datetime.now(UTC) + timedelta(seconds=600))

    def test_release_confirmed_frees_right_away(self):
        t = self._task()
        self._acquire(t)
        self.assertEqual(self.svc.release_for_task(t.id, container_confirmed=True), 1)
        self.assertEqual(self._state("u1"), LEASE_FREE)
        self.assertEqual(self._acquire(self._task()), self.cred["u1"].id)

    def test_release_without_confirmation_goes_through_releasing(self):
        t = self._task()
        cid = self._acquire(t)
        self.svc.release_for_task(t.id, container_confirmed=False)
        self.assertEqual(self._state("u1"), LEASE_RELEASING)
        # Em "liberando" ninguém pega: o container pode estar vivo.
        taken = [self._acquire(self._task()) for _ in range(3)]
        self.assertNotIn(cid, taken)
        # Antes do prazo a varredura mantém; a confirmação do worker libera.
        self.assertEqual(self.svc.sweep()["freed"], 0)
        self.svc.release_for_task(t.id, container_confirmed=True)
        self.assertEqual(self._state("u1"), LEASE_FREE)

    def test_sweep_frees_releasing_after_the_deadline(self):
        t = self._task()
        self._acquire(t)
        self.svc.release_for_task(t.id, container_confirmed=False)
        lease = self.db.query(CredentialLease).filter_by(state=LEASE_RELEASING).one()
        lease.release_deadline_at = datetime.now(UTC) - timedelta(seconds=1)
        self.assertEqual(self.svc.sweep()["freed"], 1)
        self.assertEqual(self._state("u1"), LEASE_FREE)

    def test_sweep_never_frees_an_active_lease_directly(self):
        done = self._task(status=TaskStatus.TIMEOUT)
        self._acquire(done)
        self.assertEqual(self.svc.sweep(), {"freed": 0, "releasing": 1})
        self.assertEqual(self._state("u1"), LEASE_RELEASING)

    def test_sweep_moves_expired_active_lease_to_releasing_but_keeps_live_ones(self):
        live, old = self._task(), self._task()
        self._acquire(live)
        self._acquire(old)
        self.db.query(CredentialLease).filter_by(task_id=old.id).one().expires_at = (
            datetime.now(UTC) - timedelta(seconds=1)
        )
        self.svc.sweep()
        self.assertEqual(self._state("u1"), LEASE_ACTIVE)
        self.assertEqual(self._state("u2"), LEASE_RELEASING)

    def test_manual_release(self):
        cid = self._acquire(self._task())
        self.assertTrue(self.svc.release_manual(cid))
        self.assertFalse(self.svc.release_manual(cid))  # já estava livre

    def test_credential_of_another_repository_cannot_join(self):
        other = Repository(name="outro")
        self.db.add(other)
        self.db.flush()
        c = Credential(label="x", repository_id=other.id, active=True)
        self.db.add(c)
        self.db.flush()
        with self.assertRaises(ValueError):
            self.svc.add_member(self.pool.id, c.id)

    def test_snapshot_shows_who_has_whom_without_secrets(self):
        t = self._task()
        self._acquire(t)
        rows = self.svc.snapshot(self.pool.id)
        self.assertEqual([r["label"] for r in rows], ["u1", "u2", "u3"])
        self.assertEqual(rows[0]["state"], LEASE_ACTIVE)
        self.assertEqual(rows[0]["task_id"], t.id)
        self.assertEqual(rows[1]["state"], LEASE_FREE)
        for row in rows:
            self.assertFalse({"password", "encrypted_value", "value"} & set(row))


class PoolHooksTests(unittest.TestCase):
    """Ligação com o fim da task: desligado (flag) não muda nada; ligado, a posse sai de "ativa" sem nunca ir
    direto para livre quando o fim vem do backend."""

    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1", max_concurrency=2)
        self.auto, self.version = self.f.automation("background", runners=[self.runner])
        self.svc = CredentialPoolService(self.db)
        pool = self.svc.create_pool(name="p", system="S", repository_id=self.f.repo.id)
        cred = Credential(label="u1", repository_id=self.f.repo.id, active=True)
        self.db.add(cred)
        self.db.flush()
        self.svc.add_member(pool.id, cred.id)
        self.pool_id, self.cred_id = pool.id, cred.id
        self.task = self.f.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.db.commit()
        self.svc.acquire(self.pool_id, task_id=self.task.id, runner_id=self.runner.id)
        self.db.commit()

    def _payload(self):
        import types

        return types.SimpleNamespace(
            uuid=self.runner.uuid, token=self.f.token, status=TaskStatus.FINISHED,
            final_message="ok", result_json=None, items_processed=1, items_failed=0,
        )

    def _lease_state(self):
        self.db.expire_all()
        return self.db.query(CredentialLease).filter_by(credential_id=self.cred_id).one().state

    def _flag(self, enabled):
        from unittest import mock

        from app.core.config import get_settings

        settings = get_settings().model_copy(update={"credential_pool_enabled": enabled})
        return mock.patch("app.core.config.get_settings", return_value=settings)

    def test_flag_off_leaves_the_lease_alone(self):
        from app.services.worker_service import WorkerService

        with self._flag(False):
            WorkerService(self.db).finish_task(self.task.id, self._payload())
        self.assertEqual(self._lease_state(), LEASE_ACTIVE)

    def test_flag_on_finish_task_moves_the_lease_to_releasing(self):
        from app.services.worker_service import WorkerService

        with self._flag(True):
            WorkerService(self.db).finish_task(self.task.id, self._payload())
        self.assertEqual(self._lease_state(), LEASE_RELEASING)

    def test_a_failure_while_releasing_never_breaks_the_task_end(self):
        from unittest import mock

        from app.services.worker_service import WorkerService

        with self._flag(True), mock.patch.object(
            CredentialPoolService, "release_for_task", side_effect=RuntimeError("banco fora")
        ):
            WorkerService(self.db).finish_task(self.task.id, self._payload())
        self.db.expire_all()
        self.assertEqual(self.db.get(type(self.task), self.task.id).status, TaskStatus.FINISHED)

    def test_sweep_is_a_noop_with_the_flag_off_and_works_with_it_on(self):
        from app.services.credential_pool_service import sweep_leases

        self.db.get(type(self.task), self.task.id).status = TaskStatus.TIMEOUT
        self.db.commit()
        with self._flag(False):
            self.assertEqual(sweep_leases(self.db), {"freed": 0, "releasing": 0})
        self.assertEqual(self._lease_state(), LEASE_ACTIVE)
        with self._flag(True):
            self.assertEqual(sweep_leases(self.db)["releasing"], 1)
        self.assertEqual(self._lease_state(), LEASE_RELEASING)


if __name__ == "__main__":
    unittest.main()
