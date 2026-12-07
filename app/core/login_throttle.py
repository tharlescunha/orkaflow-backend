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
                # Proteção de memória: descarta a chave mais antiga que NÃO está bloqueada (encher o dicionário não destrava ninguém).
                victim = next((k for k, v in self._failures.items() if len(v) < self.max_failures), None)
                if victim is None:
                    return
                self._failures.pop(victim, None)
            self._failures.setdefault(key, deque()).append(now)
            self._recent(key, now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


login_throttle = LoginThrottle()


def _strip_port(value: str) -> str:
    """O Azure manda o IP com a porta ("1.2.3.4:5678" ou "[2001:db8::1]:443"); a porta muda a cada conexão."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else value
    if value.count(":") == 1:  # IPv4 com porta (IPv6 puro tem vários ":")
        return value.split(":", 1)[0]
    return value


def client_ip(request) -> str:
    """IP de quem chamou. Atrás do Azure vale o ÚLTIMO item do X-Forwarded-For: é o que o proxy do Azure acrescenta; os
    anteriores o próprio cliente pode escrever (e assim fugir do limite ou usar o IP de outra pessoa)."""
    forwarded = request.headers.get("x-forwarded-for") if getattr(request, "headers", None) else None
    if forwarded:
        parts = [p for p in (item.strip() for item in forwarded.split(",")) if p]
        if parts:
            return _strip_port(parts[-1])
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "desconhecido"


def throttle_key(request, login: str) -> str:
    return f"{client_ip(request)}|{(login or '').strip().lower()}"
