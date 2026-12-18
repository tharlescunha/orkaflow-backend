"""ES5: repete uma operação curta quando o SQL Server escolhe esta sessão como vítima de deadlock (erro 1205)."""
from __future__ import annotations

import logging
import time
from typing import Callable, TypeVar

from sqlalchemy.exc import DBAPIError, OperationalError

T = TypeVar("T")
logger = logging.getLogger("orkaflow.db_retry")


def is_deadlock(exc: BaseException) -> bool:
    text = str(getattr(exc, "orig", exc)).lower()
    return "1205" in text or "deadlock victim" in text


def retry_on_deadlock(fn: Callable[[], T], on_retry: Callable[[], None] | None = None, tries: int = 3, pause: float = 0.2) -> T:
    """Roda `fn`; se der deadlock (1205), chama `on_retry` (ex.: rollback) e tenta de novo, até `tries` vezes."""
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except (OperationalError, DBAPIError) as exc:
            if attempt >= tries or not is_deadlock(exc):
                raise
            logger.warning("Deadlock (1205); nova tentativa %s/%s.", attempt + 1, tries)
            if on_retry is not None:
                on_retry()
            time.sleep(pause * attempt)
    raise RuntimeError("inalcançável")


def run_with_retry(db, fn: Callable[[], T]) -> T:
    """Atalho das rotas do worker: roda `fn` e, em deadlock (1205), desfaz a transação da sessão `db` e repete."""
    return retry_on_deadlock(fn, on_retry=db.rollback)
