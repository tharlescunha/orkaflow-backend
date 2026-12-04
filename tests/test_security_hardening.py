"""Reforço de segurança (dez/2026): limite de senha errada no login, chave própria para o cofre de credenciais,
comparação de token em tempo constante e cabeçalhos de segurança."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from cryptography.fernet import Fernet

from app.api.v1 import auth as auth_route
from app.core import security
from app.core.config import settings
from app.core.exceptions import TooManyRequestsException, UnauthorizedException
from app.core.login_throttle import LoginThrottle, client_ip, throttle_key
from app.schemas.auth import LoginRequest

from tests.test_concurrency_watchdog import Fixture


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LoginThrottleTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.throttle = LoginThrottle(max_failures=3, window_seconds=600, clock=self.clock)

    def test_blocks_after_the_limit_and_frees_when_the_window_passes(self):
        for _ in range(3):
            self.throttle.check("ip|ana")
            self.throttle.register_failure("ip|ana")
        with self.assertRaises(TooManyRequestsException) as ctx:
            self.throttle.check("ip|ana")
        self.assertEqual(ctx.exception.status_code, 429)
        self.clock.now += 601
        self.throttle.check("ip|ana")

    def test_other_ip_or_login_is_not_affected(self):
        for _ in range(3):
            self.throttle.register_failure("ip1|ana")
        self.throttle.check("ip2|ana")
        self.throttle.check("ip1|bruno")

    def test_success_resets_the_count(self):
        for _ in range(2):
            self.throttle.register_failure("ip|ana")
        self.throttle.reset("ip|ana")
        for _ in range(2):
            self.throttle.register_failure("ip|ana")
        self.throttle.check("ip|ana")

    def test_old_failures_leave_the_window_one_by_one(self):
        self.throttle.register_failure("ip|ana")
        self.clock.now += 400
        self.throttle.register_failure("ip|ana")
        self.throttle.register_failure("ip|ana")
        with self.assertRaises(TooManyRequestsException):
            self.throttle.check("ip|ana")
        self.clock.now += 250  # a primeira (de 650 s atrás) saiu da janela
        self.throttle.check("ip|ana")

    def test_key_uses_forwarded_ip_and_lowercase_login(self):
        request = SimpleNamespace(headers={"x-forwarded-for": "10.1.1.1, 172.0.0.1"}, client=SimpleNamespace(host="9.9.9.9"))
        # vale o ÚLTIMO item (o que o proxy acrescenta); o primeiro o cliente pode forjar
        self.assertEqual(client_ip(request), "172.0.0.1")
        self.assertEqual(throttle_key(request, " Ana "), "172.0.0.1|ana")
        for header, expected in (("1.2.3.4:5678", "1.2.3.4"), ("[2001:db8::1]:443", "2001:db8::1"),
                                 ("2001:db8::1", "2001:db8::1"), ("6.6.6.6, 1.2.3.4:99", "1.2.3.4")):
            req = SimpleNamespace(headers={"x-forwarded-for": header}, client=SimpleNamespace(host="9.9.9.9"))
            self.assertEqual(client_ip(req), expected)
        no_header = SimpleNamespace(headers={}, client=SimpleNamespace(host="9.9.9.9"))
        self.assertEqual(client_ip(no_header), "9.9.9.9")


class LoginRouteTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.f.user.password_hash = security.get_password_hash("senha-certa-123")
        self.db.commit()
        self.request = SimpleNamespace(headers={}, client=SimpleNamespace(host="1.2.3.4"))
        patcher = mock.patch.object(auth_route, "login_throttle", LoginThrottle(max_failures=3, window_seconds=600))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _login(self, password):
        return auth_route.login(LoginRequest(login="u", password=password), self.request, self.db)

    def test_wrong_password_three_times_then_even_the_right_one_waits(self):
        for _ in range(3):
            with self.assertRaises(UnauthorizedException):
                self._login("errada")
        with self.assertRaises(TooManyRequestsException):
            self._login("senha-certa-123")

    def test_right_password_works_and_resets(self):
        for _ in range(2):
            with self.assertRaises(UnauthorizedException):
                self._login("errada")
        self.assertIn("access_token", self._login("senha-certa-123"))
        for _ in range(2):
            with self.assertRaises(UnauthorizedException):
                self._login("errada")
        self.assertIn("access_token", self._login("senha-certa-123"))


class CredentialCipherTests(unittest.TestCase):
    def _legacy(self):
        import base64
        from hashlib import sha256

        return Fernet(base64.urlsafe_b64encode(sha256(settings.jwt_secret_key.encode("utf-8")).digest()))

    def test_without_own_key_nothing_changes(self):
        with mock.patch.object(settings, "credentials_encryption_key", None):
            token = security.encrypt_credential_value("senha")
            self.assertEqual(self._legacy().decrypt(token.encode()).decode(), "senha")
            old = self._legacy().encrypt(b"antiga").decode()
            self.assertEqual(security.decrypt_credential_value(old), "antiga")

    def test_with_own_key_new_values_use_it_and_old_values_still_open(self):
        old = self._legacy().encrypt(b"antiga").decode()
        with mock.patch.object(settings, "credentials_encryption_key", "chave-propria-do-cofre"):
            new = security.encrypt_credential_value("nova")
            self.assertEqual(security.decrypt_credential_value(new), "nova")
            self.assertEqual(security.decrypt_credential_value(old), "antiga")
            # O valor novo não abre com a chave derivada do JWT: trocar o JWT não inutiliza mais o cofre.
            from cryptography.fernet import InvalidToken

            with self.assertRaises(InvalidToken):
                self._legacy().decrypt(new.encode())

    def test_garbage_is_still_refused(self):
        with self.assertRaises(ValueError):
            security.decrypt_credential_value("isso-nao-e-um-token")


class RunnerTokenTests(unittest.TestCase):
    def test_verify_runner_token(self):
        token = security.generate_runner_token()
        digest = security.get_runner_token_hash(token)
        self.assertTrue(security.verify_runner_token(token, digest))
        self.assertFalse(security.verify_runner_token(token + "x", digest))
        self.assertFalse(security.verify_runner_token(token, None))
        self.assertFalse(security.verify_runner_token(token, ""))


class SecurityHeadersTests(unittest.TestCase):
    def test_middleware_adds_the_safe_headers(self):
        from starlette.responses import JSONResponse

        from app.main import log_requests

        request = SimpleNamespace(method="GET", url=SimpleNamespace(path="/api/v1/x"))

        async def call_next(_request):
            return JSONResponse({"ok": True})

        response = asyncio.run(log_requests(request, call_next))
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertNotIn("x-frame-options", response.headers)

    def test_batch_log_route_is_quiet_in_the_access_log(self):
        from app.main import _HIGH_FREQUENCY_RE

        self.assertTrue(_HIGH_FREQUENCY_RE.search("/api/v1/worker/tasks/123/logs/batch"))
        self.assertTrue(_HIGH_FREQUENCY_RE.search("/api/v1/worker/tasks/123/logs"))
        self.assertFalse(_HIGH_FREQUENCY_RE.search("/api/v1/tasks/123/logs-export"))


if __name__ == "__main__":
    unittest.main()
