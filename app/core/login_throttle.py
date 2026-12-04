# app/core/login_throttle.py
"""Limite de senhas erradas no login (força bruta).

Conta só a senha errada, por IP + login: quem erra 10 vezes em 10 minutos espera o tempo acabar. Outro IP, ou o mesmo
login vindo de outro lugar, não é afetado, então ninguém consegue trancar um usuário de fora. A contagem fica na memória
de cada instância da API (com mais de uma instância o limite vale por instância), e acertar a senha zera a contagem.
Defesa em camadas: não substitui senha forte nem o login pela conta Microsoft.
"""
from __future__ import annotations

import threading
import time
from collections import deque

from app.core.exceptions import TooManyRequestsException

MAX_FAILURES = 10
WINDOW_SECONDS = 600
MAX_KEYS = 10000


class LoginThrottle:
    def __init__(self, max_failures: int = MAX_FAILURES, window_seconds: int = WINDOW_SECONDS, clock=time.monotonic) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        failures = self._failures.get(key)
        if failures is None:
            return deque()
        while failures and now - failures[0] > self.window_seconds:
            failures.popleft()
        if not failures:
            self._failures.pop(key, None)
        return failures

    def check(self, key: str) -> None:
        """Levanta 429 se este IP + login já errou a senha demais na janela."""
        with self._lock:
            now = self._clock()
            failures = self._recent(key, now)
            if len(failures) >= self.max_failures:
                wait = max(1, int(self.window_seconds - (now - failures[0])))
                raise TooManyRequestsException(
                    f"Muitas tentativas de login com senha errada. Tente de novo em {max(1, wait // 60)} min."
                    if wait > 60
                    else f"Muitas tentativas de login com senha errada. Tente de novo em {wait} s."
                )

    def register_failure(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            if key not in self._failures and len(self._failures) >= MAX_KEYS:
                # Proteção de memória: descarta a chave mais antiga.
                self._failures.pop(next(iter(self._failures)), None)
            self._failures.setdefault(key, deque()).append(now)
            self._recent(key, now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


login_throttle = LoginThrottle()


def client_ip(request) -> str:
    """IP de quem chamou; atrás do Azure vale o primeiro do X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for") if getattr(request, "headers", None) else None
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "desconhecido"


def throttle_key(request, login: str) -> str:
    return f"{client_ip(request)}|{(login or '').strip().lower()}"
