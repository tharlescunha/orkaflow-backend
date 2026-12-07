# app/services/screen_watch.py
"""Detecta tela congelada: o print da máquina para de mudar enquanto o worker segue mandando sinal de vida.

Caso real (02/12/2026): a SRVVM824 ficou com a tela parada no relógio 13:18 por mais de uma hora, o heartbeat chegava
normal e o Regente a mostrava como "ocupada". Cada print novo traz o resumo (MD5) da imagem; se o resumo não muda por
muito tempo, a área de trabalho não está andando (relógio do Windows muda todo minuto).

Fica na memória da instância (sem tabela nem migração): reiniciar a API zera a contagem, que volta a valer depois de
alguns prints. Só detecta e avisa; não faz nenhuma ação sobre a máquina.
"""
from __future__ import annotations

import threading
from datetime import datetime

# Print velho demais não diz nada sobre a tela de agora (worker parado, máquina desligada).
MAX_SAMPLE_AGE_SECONDS = 300


class ScreenWatch:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # runner_id -> (resumo da imagem, quando o resumo mudou pela última vez, quando foi visto pela última vez)
        self._state: dict[int, tuple[str, datetime, datetime]] = {}
        # Máquinas que já geraram aviso nesta ocorrência de tela parada (volta a avisar só depois que a tela mexer).
        self._alerted: set[int] = set()

    def observe(self, runner_id: int, digest: str, now: datetime) -> None:
        with self._lock:
            previous = self._state.get(runner_id)
            changed = previous is None or previous[0] != digest
            changed_at = now if changed else previous[1]
            self._state[runner_id] = (digest, changed_at, now)
            if changed:
                self._alerted.discard(runner_id)

    def last_digest(self, runner_id: int) -> str | None:
        with self._lock:
            state = self._state.get(runner_id)
        return state[0] if state else None

    def claim_alert(self, runner_id: int, now: datetime, threshold_seconds: int) -> int | None:
        """Devolve há quantos segundos a tela está parada se passou do limite e ainda não avisou; senão None.

        Chamar uma vez por print novo. Garante um aviso só por ocorrência de tela parada.
        """
        frozen = self.frozen_seconds(runner_id, now)
        if frozen is None or frozen < threshold_seconds:
            return None
        with self._lock:
            if runner_id in self._alerted:
                return None
            self._alerted.add(runner_id)
        return frozen

    def frozen_seconds(self, runner_id: int, now: datetime) -> int | None:
        """Há quantos segundos o print não muda; None quando não há amostra recente (não dá para afirmar nada)."""
        with self._lock:
            state = self._state.get(runner_id)
        if state is None:
            return None
        _digest, changed_at, seen_at = state
        if (now - seen_at).total_seconds() > MAX_SAMPLE_AGE_SECONDS:
            return None
        return max(0, int((now - changed_at).total_seconds()))

    def forget(self, runner_id: int) -> None:
        with self._lock:
            self._state.pop(runner_id, None)
            self._alerted.discard(runner_id)


screen_watch = ScreenWatch()
