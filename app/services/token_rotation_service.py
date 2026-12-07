"""Rotação do token da máquina (S10). Falha aberta: tabela ausente ou erro no banco nunca impede a máquina de autenticar.

Fluxo: painel pede (`request`) -> heartbeat devolve `rotate_token` -> o worker gera o token novo e chama `rotate` com o
token atual -> o backend guarda o hash antigo como `previous` (ainda aceito) -> o worker reinicia com o token novo e, no
primeiro heartbeat com ele, `on_current_used` apaga o antigo. `rotate` é idempotente: repetir com o mesmo token novo
(worker que caiu no meio) só confirma.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException, ValidationException
from app.core.security import get_runner_token_hash, verify_runner_token
from app.models.runner import Runner
from app.models.runner_token_state import RunnerTokenState

logger = logging.getLogger(__name__)

MIN_NEW_TOKEN_LENGTH = 32
MAX_NEW_TOKEN_LENGTH = 200
PREVIOUS_TOKEN_TTL_SECONDS = 15 * 60  # janela em que o token antigo ainda vale depois da troca


class TokenRotationService:
    def __init__(self, db: Session):
        self.db = db

    def _state(self, runner_id: int, create: bool = False) -> RunnerTokenState | None:
        state = self.db.execute(select(RunnerTokenState).where(RunnerTokenState.runner_id == runner_id)).scalar_one_or_none()
        if state is None and create:
            try:
                with self.db.begin_nested():
                    state = RunnerTokenState(runner_id=runner_id)
                    self.db.add(state)
                    self.db.flush()
            except IntegrityError:
                # Outro pedido criou a linha ao mesmo tempo: usa a dele.
                state = self.db.execute(select(RunnerTokenState).where(RunnerTokenState.runner_id == runner_id)).scalar_one()
        return state

    # ----- painel -----
    def request(self, runner_id: int) -> dict:
        runner = self.db.get(Runner, runner_id)
        if runner is None or runner.deleted_at is not None:
            raise NotFoundException("Máquina não encontrada.")
        state = self._state(runner_id, create=True)
        state.requested_at = datetime.now(UTC)
        self.db.commit()
        return self.status(runner_id)

    def cancel(self, runner_id: int) -> dict:
        state = self._state(runner_id)
        if state is not None:
            state.requested_at = None
            self.db.commit()
        return self.status(runner_id)

    def status(self, runner_id: int) -> dict:
        state = self._state(runner_id)
        return {
            "runner_id": runner_id,
            "pending": bool(state and state.requested_at is not None),
            "requested_at": state.requested_at if state else None,
            "rotated_at": state.rotated_at if state else None,
            "old_token_still_valid": bool(state and state.previous_token_hash),
        }

    # ----- worker (nunca levanta, nunca atrapalha a autenticação) -----
    def is_requested(self, runner_id: int) -> bool:
        try:
            state = self._state(runner_id)
            return bool(state and state.requested_at is not None)
        except Exception:  # noqa: BLE001
            self.db.rollback()
            return False

    def accepts_previous(self, runner_id: int, token: str) -> bool:
        try:
            state = self._state(runner_id)
            if not (state and state.previous_token_hash):
                return False
            rotated = state.rotated_at
            if rotated is not None:
                rotated = rotated.replace(tzinfo=UTC) if rotated.tzinfo is None else rotated
                if (datetime.now(UTC) - rotated).total_seconds() > PREVIOUS_TOKEN_TTL_SECONDS:
                    return False  # o token antigo expira: não fica válido para sempre se o worker nunca usar o novo
            return verify_runner_token(token, state.previous_token_hash)
        except Exception:  # noqa: BLE001
            self.db.rollback()
            return False

    def forget(self, runner_id: int) -> None:
        """Re-registro da máquina: apaga o token antigo guardado e qualquer pedido de troca pendente."""
        state = self._state(runner_id)
        if state is not None and (state.previous_token_hash or state.requested_at):
            state.previous_token_hash = None
            state.requested_at = None
            self.db.commit()

    def on_current_used(self, runner_id: int) -> None:
        """O worker já usa o token novo: o antigo deixa de valer."""
        try:
            state = self._state(runner_id)
            if state is not None and state.previous_token_hash:
                state.previous_token_hash = None
                self.db.commit()
        except Exception:  # noqa: BLE001
            self.db.rollback()
            logger.warning("Rotação de token: não foi possível apagar o token antigo do runner %s", runner_id)

    def rotate(self, runner: Runner, new_token: str) -> dict:
        token = (new_token or "").strip()
        if not (MIN_NEW_TOKEN_LENGTH <= len(token) <= MAX_NEW_TOKEN_LENGTH):
            raise ValidationException(f"O token novo precisa ter entre {MIN_NEW_TOKEN_LENGTH} e {MAX_NEW_TOKEN_LENGTH} caracteres.")
        if verify_runner_token(token, runner.token_hash):
            return {"ok": True, "already_rotated": True}  # repetição de uma troca que já aconteceu
        state = self._state(runner.id)
        if state is None or state.requested_at is None:
            # Só troca quando o painel pediu: quem tem o token (ou o antigo) não expulsa o worker por conta própria.
            raise ValidationException("Não há pedido de troca de token para esta máquina.")
        state.previous_token_hash = runner.token_hash
        state.requested_at = None
        state.rotated_at = datetime.now(UTC)
        runner.token_hash = get_runner_token_hash(token)
        self.db.commit()
        return {"ok": True, "already_rotated": False}
