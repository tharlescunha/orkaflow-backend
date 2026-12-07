from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenException, NotFoundException, UnauthorizedException
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.repositories.user_repository import UserRepository
from app.services import token_revocation_service


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)

    def login(self, login: str, password: str):
        user = self.user_repo.get_by_login_or_email(login)
        if not user:
            raise UnauthorizedException("Login ou senha inválidos.")

        if not user.active:
            raise ForbiddenException("Usuário inativo.")

        if not verify_password(password, user.password_hash):
            raise UnauthorizedException("Login ou senha inválidos.")

        return self.issue_tokens(user)

    def issue_tokens(self, user):
        """Tokens do Regente para um usuário já autenticado (senha ou login com a conta Microsoft)."""
        access_token = create_access_token(
            subject=user.id,
            extra_data={"role": user.role, "login": user.login},
        )
        refresh_token = create_refresh_token(subject=user.id)

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
        }

    def refresh_token(self, refresh_token: str):
        try:
            payload = decode_token(refresh_token)
        except ValueError as exc:
            # Refresh token vencido/inválido é sessão expirada (401), nunca erro 500.
            raise UnauthorizedException(str(exc)) from exc

        if payload.get("type") != "refresh":
            raise UnauthorizedException("Token de refresh inválido.")

        user_id = payload.get("sub")
        if not user_id:
            raise UnauthorizedException("Token inválido.")

        if token_revocation_service.is_revoked(self.db, payload.get("jti")):
            raise UnauthorizedException("Sessão encerrada. Entre novamente.")

        user = self.user_repo.get_by_id(int(user_id))
        if not user:
            raise UnauthorizedException("Usuário não encontrado.")

        if not user.active:
            raise ForbiddenException("Usuário inativo.")

        access_token = create_access_token(
            subject=user.id,
            extra_data={"role": user.role, "login": user.login},
        )
        new_refresh_token = create_refresh_token(subject=user.id)

        return {
            "access_token": access_token,
            "refresh_token": new_refresh_token,
            "token_type": "bearer",
        }

    def logout(self, refresh_token: str | None) -> None:
        """Encerra a sessão: o refresh token informado deixa de renovar. Sem token ou token inválido: não faz nada."""
        if not refresh_token:
            return
        try:
            payload = decode_token(refresh_token)
        except ValueError:
            return
        token_revocation_service.revoke(self.db, payload)

    def get_me(self, user_id: int):
        user = self.user_repo.get_by_id(user_id)
        if not user:
            raise UnauthorizedException("Usuário não encontrado.")

        if not user.active:
            raise ForbiddenException("Usuário inativo.")

        return user
    