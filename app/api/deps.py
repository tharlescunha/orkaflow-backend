from __future__ import annotations

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, selectinload

from app.core import permission_observer
from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenException, UnauthorizedException
from app.core.security import decode_token
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services import api_token_service


bearer_scheme = HTTPBearer(
    auto_error=True,
    bearerFormat="JWT",
    description=(
        "Informe o token no header Authorization: Bearer <access_token do login> "
        "ou Bearer <token de integração ork_...>"
    ),
)


def user_from_token(token: str, db: Session) -> User:
    """Usuário de um token de login (JWT) ou de integração (ork_...), com as mesmas checagens."""
    if api_token_service.is_api_token(token):
        user = api_token_service.authenticate(db, token)
        if user is None:
            raise UnauthorizedException("Token de integração inválido, revogado ou expirado.")
    else:
        try:
            payload = decode_token(token)
        except ValueError as exc:
            raise UnauthorizedException(str(exc)) from exc

        if payload.get("type") != "access":
            raise UnauthorizedException("Token de acesso inválido.")

        user_id = payload.get("sub")
        if not user_id:
            raise UnauthorizedException("Token inválido.")

        user = UserRepository(db).get_by_id(int(user_id))

    if not user:
        raise UnauthorizedException("Usuário não encontrado.")

    if not user.active:
        raise ForbiddenException("Usuário inativo.")

    if user.profile_id is not None and user.profile and not user.profile.active:
        raise ForbiddenException("O perfil vinculado ao usuário está inativo.")

    return user


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    user = user_from_token(credentials.credentials, db)
    # Auditoria: quem está agindo e por qual porta (painel ou token de integração).
    request.state.audit_user_id = user.id
    request.state.audit_login = user.login
    if api_token_service.is_api_token(credentials.credentials):
        request.state.token_scope = api_token_service.scope_for_raw(db, credentials.credentials)
        # chamar_api do MCP entra pela mesma API, por dentro (cliente "mcp"): a origem verdadeira é o MCP.
        client = getattr(request, "client", None)
        request.state.audit_source = "mcp" if client is not None and client.host == "mcp" else "token"
        request.state.audit_token_prefix = credentials.credentials[:12]
    return user


def _is_legacy_admin(user: User) -> bool:
    role_value = getattr(user, "role", None)

    if role_value is None:
        return False

    if hasattr(role_value, "value"):
        role_value = role_value.value

    return str(role_value).lower() == "admin"


def _user_has_permission(user: User, module: str, action: str) -> bool:
    if _is_legacy_admin(user):
        return True

    if not user.profile or not user.profile.active:
        return False

    normalized_module = module.strip().lower()
    normalized_action = action.strip().lower()

    for permission in user.profile.permissions or []:
        permission_module = (permission.module or "").strip().lower()
        permission_action = (permission.action or "").strip().lower()

        if permission_module == normalized_module and permission_action == normalized_action:
            return True

    return False


WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def block_viewer_writes(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """Perfil "viewer" só lê: qualquer rota protegida que altera dados responde 403 para ele.

    Antes bastava estar logado para apagar bot, parar task ou mexer em agendamento. Admin e operador seguem como antes.
    """
    role_value = getattr(current_user, "role", None)
    if hasattr(role_value, "value"):
        role_value = role_value.value
    if request.method.upper() in WRITE_METHODS and str(role_value or "").lower() == "viewer":
        raise ForbiddenException("Seu perfil é somente leitura: não pode alterar dados.")
    return current_user


def module_permission_guard(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """S7: usuário com PERFIL precisa da permissão do módulo da rota. Sem a chave ENFORCE ligada só registra quem seria barrado.

    Admin e usuário sem perfil seguem pelo papel, como sempre; rota fora do mapa não é tocada. Nunca derruba a requisição
    por erro próprio: qualquer falha aqui é ignorada."""
    try:
        if _is_legacy_admin(current_user) or current_user.profile_id is None or not current_user.profile:
            return current_user
        needed = permission_observer.required_permission(request.method, request.url.path)
        if needed is None:
            return current_user
        module, action = needed
        if _user_has_permission(current_user, module, action):
            return current_user
        permission_observer.record_denial(
            current_user.id, current_user.login, module, action, request.method.upper(), request.url.path
        )
    except Exception:  # noqa: BLE001
        return current_user
    if settings.enforce_module_permissions:
        raise ForbiddenException(f"Você não possui permissão para executar '{action}' no módulo '{module}'.")
    return current_user


# SG1: áreas que um token "operate" nunca alcança (administração de acesso e configuração).
SCOPED_BLOCKED_PREFIXES = (
    "/users", "/profiles", "/permissions", "/api-tokens", "/settings", "/maintenance",
    "/credentials", "/env-variables", "/worker", "/audit",
)


def token_scope_guard(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """SG1: token de integração com escopo. "read" só consulta; "operate" opera, mas não mexe em acesso/configuração
    nem revela segredo. Token sem escopo (todos os de antes) e login normal passam como sempre."""
    scope = getattr(request.state, "token_scope", "full")
    if scope == "full":
        return current_user
    method = request.method.upper()
    path = request.url.path
    prefix = settings.api_prefix.rstrip("/")
    after_prefix = path[len(prefix):] if prefix and path.startswith(prefix) else path
    if "/reveal" in path or "token-rotation" in path or ("/tasks/" in path and path.rstrip("/").endswith("/parameters")):
        raise ForbiddenException("Este token não pode revelar segredos nem trocar tokens.")
    if scope == "read" and method not in ("GET", "HEAD", "OPTIONS"):
        raise ForbiddenException("Este token é somente leitura.")
    if after_prefix.startswith(SCOPED_BLOCKED_PREFIXES):  # vale para "operate" e também para "read"
        raise ForbiddenException("Este token não alcança as áreas de administração.")
    return current_user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if _is_legacy_admin(current_user):
        return current_user

    if _user_has_permission(current_user, "users", "admin"):
        return current_user

    raise ForbiddenException("Acesso permitido apenas para administradores.")


def require_permission(module: str, action: str):
    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if _user_has_permission(current_user, module, action):
            return current_user

        raise ForbiddenException(
            f"Você não possui permissão para executar '{action}' no módulo '{module}'."
        )

    return dependency
