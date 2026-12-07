"""Revogação de refresh token no logout (S4).

Segurança sem derrubar o login: se a tabela ainda não existir (migração atrasada) ou o banco falhar na consulta, o
refresh segue como antes (falha aberta) e o erro vai para o log. Token antigo, sem jti, não é revogável e continua
valendo até vencer, como sempre foi.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.revoked_token import RevokedToken

logger = logging.getLogger(__name__)

PURGE_BATCH = 200


def is_revoked(db: Session, jti: str | None) -> bool:
    if not jti:
        return False
    try:
        return db.scalar(select(RevokedToken.id).where(RevokedToken.jti == str(jti)[:64])) is not None
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Falha ao consultar tokens revogados; refresh liberado")
        return False


def revoke(db: Session, payload: dict[str, Any]) -> bool:
    """Marca o refresh token (já decodificado) como encerrado. True se gravou. Nunca levanta."""
    try:
        jti = payload.get("jti")
        exp = payload.get("exp")
        if payload.get("type") != "refresh" or not jti or not exp:
            return False
        jti = str(jti)[:64]
        if db.scalar(select(RevokedToken.id).where(RevokedToken.jti == jti)) is not None:
            return True
        expires_at = datetime.fromtimestamp(int(exp), tz=timezone.utc)
        user_id = int(payload["sub"]) if str(payload.get("sub", "")).isdigit() else None
        db.add(RevokedToken(jti=jti, user_id=user_id, expires_at=expires_at))
        _purge_expired(db)
        db.commit()
        return True
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Falha ao revogar o refresh token no logout")
        return False


def _purge_expired(db: Session) -> None:
    """Apaga (em pequeno lote) o que já venceu: depois do exp o token nem decodifica mais."""
    ids = db.scalars(
        select(RevokedToken.id).where(RevokedToken.expires_at < datetime.now(timezone.utc)).limit(PURGE_BATCH)
    ).all()
    if ids:
        db.execute(delete(RevokedToken).where(RevokedToken.id.in_(ids)))
