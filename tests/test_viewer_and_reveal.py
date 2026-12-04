"""Perfil somente leitura não altera dados; revelar segredo exige permissão própria e fica na auditoria (dez/2026)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi.routing import APIRoute

from app.api.deps import block_viewer_writes, get_current_user, require_permission
from app.api.v1 import credentials as credentials_route
from app.core.exceptions import ForbiddenException
from app.core.security import encrypt_credential_value
from app.main import app
from app.models.audit_log import AuditLog
from app.models.credential import Credential
from app.models.credential_item import CredentialItem
from app.services.audit_log_service import AuditLogService, record_safely

from tests.test_concurrency_watchdog import Fixture


def user(role):
    return SimpleNamespace(id=1, role=role, profile=None)


def request(method, ip="10.0.0.5"):
    return SimpleNamespace(method=method, headers={"x-forwarded-for": ip}, client=SimpleNamespace(host="9.9.9.9"))


class ViewerGuardTests(unittest.TestCase):
    def test_viewer_can_read_but_not_write(self):
        viewer = user("viewer")
        self.assertIs(block_viewer_writes(request("GET"), viewer), viewer)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(ForbiddenException):
                    block_viewer_writes(request(method), viewer)

    def test_role_may_come_as_enum_value(self):
        enum_like = SimpleNamespace(value="VIEWER")
        with self.assertRaises(ForbiddenException):
            block_viewer_writes(request("POST"), SimpleNamespace(id=1, role=enum_like, profile=None))

    def test_admin_and_operator_keep_writing(self):
        for role in ("admin", "operator"):
            with self.subTest(role=role):
                candidate = user(role)
                self.assertIs(block_viewer_writes(request("POST"), candidate), candidate)
                self.assertIs(block_viewer_writes(request("DELETE"), candidate), candidate)

    def _calls(self, dependant):
        found = []
        for dep in dependant.dependencies:
            found.append(dep.call)
            found.extend(self._calls(dep))
        return found

    def _route(self, path, method):
        for route in app.routes:
            if isinstance(route, APIRoute) and route.path == path and method in route.methods:
                return route
        self.fail(f"rota {method} {path} não encontrada")

    def test_panel_routes_carry_the_guard_and_worker_routes_do_not(self):
        self.assertIn(block_viewer_writes, self._calls(self._route("/api/v1/tasks/", "POST").dependant))
        self.assertIn(block_viewer_writes, self._calls(self._route("/api/v1/bots/", "POST").dependant))
        # Login, refresh e as rotas das máquinas (uuid + token do runner) não passam por ele.
        self.assertNotIn(block_viewer_writes, self._calls(self._route("/api/v1/auth/login", "POST").dependant))
        self.assertNotIn(get_current_user, self._calls(self._route("/api/v1/worker/heartbeat/", "POST").dependant))


class RevealSecretTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.credential = Credential(label="SAP", repository_id=self.f.repo.id, active=True)
        self.db.add(self.credential)
        self.db.flush()
        self.item = CredentialItem(
            credential_id=self.credential.id, key_name="senha", encrypted_value=encrypt_credential_value("segredo-123"),
            value_type="password", masked_preview="****",
        )
        self.db.add(self.item)
        self.db.commit()

    def test_permission_dependency_refuses_viewer_and_lets_admin_through(self):
        dependency = require_permission("credentials", "reveal")
        with self.assertRaises(ForbiddenException):
            dependency(current_user=user("viewer"))
        admin = user("admin")
        self.assertIs(dependency(current_user=admin), admin)

    def test_reveal_returns_the_value_and_audits_without_the_secret(self):
        result = credentials_route.reveal_credential_item_secret(
            self.credential.id, self.item.id, request("GET"), self.db, current_user=self.f.user
        )
        self.assertEqual(result["value"], "segredo-123")
        logs = self.db.query(AuditLog).all()
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual((log.entity_name, log.action, log.entity_id, log.actor_user_id), ("credential_item", "reveal", self.item.id, self.f.user.id))
        self.assertIn("10.0.0.5", log.metadata_json)
        self.assertNotIn("segredo-123", (log.description or "") + (log.metadata_json or ""))

    def test_audit_failure_never_blocks_the_reveal(self):
        with mock.patch.object(AuditLogService, "register", side_effect=RuntimeError("banco fora")):
            result = credentials_route.reveal_credential_item_secret(
                self.credential.id, self.item.id, request("GET"), self.db, current_user=self.f.user
            )
        self.assertEqual(result["value"], "segredo-123")
        self.assertEqual(self.db.query(AuditLog).count(), 0)

    def test_record_safely_reports_failure(self):
        with mock.patch.object(AuditLogService, "register", side_effect=RuntimeError("x")):
            self.assertFalse(record_safely(self.db, entity_name="x", action="y"))
        self.assertTrue(record_safely(self.db, entity_name="x", action="y"))


if __name__ == "__main__":
    unittest.main()
