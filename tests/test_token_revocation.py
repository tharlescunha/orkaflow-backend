"""S4: logout revoga o refresh token; nada que já funcionava deixa de funcionar."""
import unittest
from unittest import mock

from sqlalchemy import select

from app.core.exceptions import UnauthorizedException
from app.core.security import create_access_token, create_refresh_token, decode_token
from app.models.user import User
from app.models.revoked_token import RevokedToken
from app.services import token_revocation_service as trs
from app.services.auth_service import AuthService

from tests.test_concurrency_watchdog import Fixture


class RevocationTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.service = AuthService(self.db)
        self.user = self.db.scalars(select(User)).first()  # o Fixture já cria um usuário

    def _token(self):
        return create_refresh_token(subject=self.user.id)

    def test_refresh_token_now_carries_a_unique_jti(self):
        a, b = create_refresh_token(subject=1), create_refresh_token(subject=1)
        self.assertTrue(decode_token(a)["jti"])
        self.assertNotEqual(decode_token(a)["jti"], decode_token(b)["jti"])

    def test_refresh_works_until_logout_then_returns_401(self):
        token = self._token()
        self.assertIn("access_token", self.service.refresh_token(token))
        self.service.logout(token)
        with self.assertRaises(UnauthorizedException):
            self.service.refresh_token(token)

    def test_logout_only_revokes_that_token_not_the_other_sessions(self):
        mine, other = self._token(), self._token()
        self.service.logout(mine)
        self.assertIn("access_token", self.service.refresh_token(other))

    def test_logout_twice_and_with_garbage_never_fails(self):
        token = self._token()
        self.service.logout(token)
        self.service.logout(token)
        self.service.logout("lixo")
        self.service.logout(None)
        self.service.logout(create_access_token(subject=1))  # access token não é revogável aqui
        self.assertEqual(len(self.db.scalars(select(RevokedToken)).all()), 1)

    def test_token_without_jti_keeps_working_as_before(self):
        self.assertFalse(trs.is_revoked(self.db, None))
        self.assertFalse(trs.revoke(self.db, {"type": "refresh", "sub": "1", "exp": 9999999999}))

    def test_missing_table_never_breaks_refresh_or_logout(self):
        token = self._token()
        with mock.patch.object(self.db, "scalar", side_effect=RuntimeError("no such table")):
            self.assertFalse(trs.is_revoked(self.db, "abc"))
            self.assertFalse(trs.revoke(self.db, decode_token(token)))

    def test_expired_rows_are_purged_on_the_next_revoke(self):
        from datetime import datetime, timedelta, timezone

        self.db.add(RevokedToken(jti="velho", user_id=1, expires_at=datetime.now(timezone.utc) - timedelta(days=1)))
        self.db.commit()
        self.service.logout(self._token())
        jtis = {r.jti for r in self.db.scalars(select(RevokedToken)).all()}
        self.assertNotIn("velho", jtis)


if __name__ == "__main__":
    unittest.main()
