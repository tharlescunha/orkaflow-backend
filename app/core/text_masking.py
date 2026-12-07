# app/core/text_masking.py
"""Mascara credenciais embutidas em URLs (https://usuario:TOKEN@host/...) antes de gravar texto no banco.

Rede de segurança para mensagens vindas dos robôs e dos workers (ex.: "Falha ao clonar repositório https://...@dev.azure.com/..."):
mesmo que um worker antigo mande o endereço com o token, o que fica gravado, visível nas telas, na API e no CSV, já vai mascarado.
"""
from __future__ import annotations

import re

from sqlalchemy import event

_URL_CREDENTIALS_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")


def mask_url_credentials(text: str | None) -> str | None:
    if not text or "@" not in text or "://" not in text:
        return text
    return _URL_CREDENTIALS_RE.sub(r"\1***@", text)


def mask_secrets_on_save(model, fields: tuple[str, ...]) -> None:
    """Registra, no modelo, o mascaramento dos campos de texto a cada INSERT ou UPDATE pelo ORM."""

    def _mask(_mapper, _connection, target) -> None:
        for field in fields:
            value = getattr(target, field, None)
            if isinstance(value, str):
                masked = mask_url_credentials(value)
                if masked != value:
                    setattr(target, field, masked)

    event.listen(model, "before_insert", _mask)
    event.listen(model, "before_update", _mask)
