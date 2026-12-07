"""D4: espera longa opcional na busca de task do worker (desligada por padrão).

Com `LONG_POLL_MAX_SECONDS` > 0 e o worker pedindo `wait_seconds`, a rota `/worker/tasks/next` não responde "nada" de
imediato: repete a consulta de 2 em 2 segundos até achar uma task ou acabar o tempo. A task disparada passa a ser vista em
segundos, em vez de esperar o intervalo de consulta do worker (mínimo 5 s).

Proteção: cada espera ocupa uma thread do servidor, então há um teto de esperas simultâneas (`LONG_POLL_MAX_WAITERS`).
Passou do teto, a requisição responde na hora, como sempre. A conexão com o banco não fica presa durante a espera (cada
consulta termina com commit).
"""
from __future__ import annotations

import threading
import time
from typing import Callable

STEP_SECONDS = 2.0

_lock = threading.Lock()
_waiting = 0


def waiting_now() -> int:
    return _waiting


def _acquire(limit: int) -> bool:
    global _waiting
    with _lock:
        if _waiting >= limit:
            return False
        _waiting += 1
        return True


def _release() -> None:
    global _waiting
    with _lock:
        _waiting = max(0, _waiting - 1)


def next_with_wait(
    fetch: Callable[[], dict],
    wait_seconds: int,
    max_seconds: int,
    max_waiters: int,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict:
    """Primeira consulta sempre acontece; só espera se nada foi achado e a espera está ligada e há vaga."""
    result = fetch()
    wait = min(max(0, int(wait_seconds or 0)), max(0, int(max_seconds or 0)))
    if result.get("found") or wait <= 0 or not _acquire(max(1, int(max_waiters or 1))):
        return result
    try:
        deadline = now() + wait
        while True:
            remaining = deadline - now()
            if remaining <= 0:
                return result
            sleep(min(STEP_SECONDS, remaining))
            result = fetch()
            if result.get("found"):
                return result
    finally:
        _release()
