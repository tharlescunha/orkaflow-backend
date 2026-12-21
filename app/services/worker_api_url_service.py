"""Troca do endereço da API nas máquinas, pedida pelo painel (dez/2026).

Serve para mudar a API de região sem editar o ``auth.json`` de cada máquina. O heartbeat devolve ``api_base_url`` só às
máquinas listadas; o worker testa o endereço novo antes de trocar e volta sozinho ao antigo se não conseguir falar com ele.

- Desligado por padrão: sem a chave (ou vazia) o heartbeat devolve ``None`` e nada muda.
- A chave ``worker_api_switch`` guarda ``{"url": "https://...", "runner_ids": [1, 2]}`` em ``system_settings``.
- Só aceita ``https://`` (ou ``http://`` de localhost, para teste) e sem credenciais na URL.
"""
from __future__ import annotations

import json
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationException
from app.models.system_setting import SystemSetting

KEY_SWITCH = "worker_api_switch"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_url(url: str) -> str:
    """Devolve a URL sem barra final; 422 se não for um endereço seguro de API."""
    value = (url or "").strip().rstrip("/")
    parsed = urlparse(value)
    local = (parsed.hostname or "") in _LOCAL_HOSTS
    if parsed.scheme not in ("https", "http") or (parsed.scheme == "http" and not local):
        raise ValidationException("O endereço da API precisa começar com https://.")
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValidationException("Endereço inválido: use só o endereço da API, sem usuário, senha ou parâmetros.")
    return value


class WorkerApiUrlService:
    def __init__(self, db: Session):
        self.db = db

    def _row(self) -> SystemSetting | None:
        return self.db.scalar(select(SystemSetting).where(SystemSetting.key == KEY_SWITCH))

    def current(self) -> dict:
        """{"url": str | None, "runner_ids": list[int]}; valor ilegível conta como desligado."""
        row = self._row()
        if row is None or not (row.value or "").strip():
            return {"url": None, "runner_ids": []}
        try:
            data = json.loads(row.value)
            url = data.get("url") or None
            ids = [int(i) for i in data.get("runner_ids") or []]
            return {"url": url, "runner_ids": ids}
        except Exception:  # noqa: BLE001
            return {"url": None, "runner_ids": []}

    def set(self, url: str | None, runner_ids: list[int] | None) -> dict:
        """url vazia desliga. Sem runner_ids, nenhuma máquina recebe o pedido."""
        if not (url or "").strip():
            value = ""
            result = {"url": None, "runner_ids": []}
        else:
            result = {"url": normalize_url(url), "runner_ids": sorted({int(i) for i in runner_ids or []})}
            value = json.dumps(result)
        row = self._row()
        if row is None:
            self.db.add(SystemSetting(key=KEY_SWITCH, value=value))
        else:
            row.value = value
        self.db.commit()
        return result

    def url_for(self, runner_id: int) -> str | None:
        """Endereço que esta máquina deve usar, ou None (nada a trocar)."""
        data = self.current()
        if data["url"] and runner_id in data["runner_ids"]:
            return data["url"]
        return None
