"""S10: troca do token da máquina pedida pelo painel; o token antigo vale até o worker usar o novo; falha aberta."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app.core.exceptions import NotFoundException, UnauthorizedException, ValidationException
from app.core.security import get_runner_token_hash
from app.services.token_rotation_service import TokenRotationService
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture

NEW = "n" * 48
NEW2 = "N" * 48
NEWER = "m" * 48


class RotationTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.old = self.fx.token  # token da fixture
        self.svc = TokenRotationService(self.db)
        self.worker = WorkerService(self.db)

    def _auth(self, token):
        return self.worker._authenticate_runner(self.runner.uuid, token)

    def _heartbeat(self, token):
        payload = SimpleNamespace(uuid=self.runner.uuid, token=token, ip=None, running_tasks=0, os_user=None,
                                  worker_commit=None, worker_version=None, update_ack=None)
        return self.worker.heartbeat(payload)

    def test_request_shows_up_in_the_heartbeat_and_can_be_cancelled(self):
        self.assertFalse(self._heartbeat(self.old).rotate_token)
        self.assertTrue(self.svc.request(self.runner.id)["pending"])
        self.assertTrue(self._heartbeat(self.old).rotate_token)
        self.assertFalse(self.svc.cancel(self.runner.id)["pending"])
        self.assertFalse(self._heartbeat(self.old).rotate_token)

    def test_unknown_runner_cannot_request(self):
        with self.assertRaises(NotFoundException):
            self.svc.request(99999)

    def test_rotate_switches_the_token_and_old_one_works_until_the_new_is_used(self):
        self.svc.request(self.runner.id)
        result = self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.assertEqual(result, {"ok": True, "already_rotated": False})
        self.assertEqual(self.runner.token_hash, get_runner_token_hash(NEW))
        self.assertFalse(self._heartbeat(NEW).rotate_token)  # pedido cumprido
        # o worker caiu antes de salvar o novo: o antigo ainda autentica (até o novo ser usado)
        self.assertTrue(self.svc.status(self.runner.id)["old_token_still_valid"] is False)  # o heartbeat com NEW já apagou
        with self.assertRaises(UnauthorizedException):
            self._auth(self.old)
        self.assertIsNotNone(self._auth(NEW))

    def test_old_token_still_valid_before_the_new_one_is_used(self):
        self.svc.request(self.runner.id)
        self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.assertTrue(self.svc.status(self.runner.id)["old_token_still_valid"])
        self.assertIsNotNone(self._auth(self.old))
        self.assertIsNotNone(self._auth(NEW))

    def test_rotate_is_idempotent_for_a_worker_that_crashed_midway(self):
        self.svc.request(self.runner.id)
        self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        # na partida seguinte o worker repete com o token novo (o atual no servidor): confirma sem trocar de novo
        again = self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=NEW, new_token=NEW))
        self.assertEqual(again, {"ok": True, "already_rotated": True})
        self.assertEqual(self.runner.token_hash, get_runner_token_hash(NEW))

    def test_wrong_token_and_weak_new_token_are_refused(self):
        self.svc.request(self.runner.id)
        with self.assertRaises(UnauthorizedException):
            self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token="errado", new_token=NEW))
        with self.assertRaises(ValidationException):
            self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token="curto"))

    def test_missing_table_never_blocks_authentication_or_heartbeat(self):
        with mock.patch.object(TokenRotationService, "_state", side_effect=RuntimeError("tabela não existe")):
            self.assertIsNotNone(self._auth(self.old))
            self.assertFalse(self._heartbeat(self.old).rotate_token)
            with self.assertRaises(UnauthorizedException):
                self._auth("errado")


class RotationHardeningTests(RotationTests):
    """Revisão independente de 08/12/2026."""

    def test_sem_pedido_do_painel_nao_troca(self):
        with self.assertRaises(ValidationException):
            self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.assertTrue(self._auth(self.old))  # nada mudou

    def test_token_antigo_nao_serve_para_trocar_de_novo(self):
        self.svc.request(self.runner.id)
        self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.svc.request(self.runner.id)
        with self.assertRaises(UnauthorizedException):
            self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW2))
        self.assertEqual(self.runner.token_hash, get_runner_token_hash(NEW))

    def test_token_antigo_expira(self):
        from datetime import UTC, datetime, timedelta

        self.svc.request(self.runner.id)
        self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.assertIsNotNone(self._auth(self.old))
        state = self.svc._state(self.runner.id)
        state.rotated_at = datetime.now(UTC) - timedelta(minutes=16)
        self.db.commit()
        with self.assertRaises(UnauthorizedException):
            self._auth(self.old)
        self.assertIsNotNone(self._auth(NEW))

    def test_re_registro_apaga_token_antigo_guardado(self):
        self.svc.request(self.runner.id)
        self.worker.rotate_runner_token(SimpleNamespace(uuid=self.runner.uuid, token=self.old, new_token=NEW))
        self.svc.request(self.runner.id)
        self.svc.forget(self.runner.id)
        with self.assertRaises(UnauthorizedException):
            self._auth(self.old)
        self.assertFalse(self.svc.status(self.runner.id)["pending"])


if __name__ == "__main__":
    unittest.main()
