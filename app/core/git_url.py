"""Validação do endereço de repositório Git antes de ir para a linha de comando do servidor.

Sem isso, um valor como `--upload-pack=<comando>` seria lido pelo `git clone` como opção e executaria comandos no servidor.
Aceita só https, http, ssh, git e o formato `usuario@host:caminho`. Endereço local (`file://`, caminho) só com
`ORKAFLOW_ALLOW_LOCAL_GIT=1` (usado pelos testes e por desenvolvimento).
"""
from __future__ import annotations

import os
import re

_ALLOWED = re.compile(r"^(https?://|ssh://|git://|[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:)", re.IGNORECASE)


def unsafe_git_url_reason(url: str | None) -> str | None:
    """Motivo pelo qual o endereço não pode ser usado; None quando está tudo bem."""
    value = (url or "").strip()
    if not value:
        return "O endereço do repositório está vazio."
    if value.startswith("-"):
        return "Endereço inválido: não pode começar com '-'."
    if any(ord(ch) < 33 for ch in value):
        return "Endereço inválido: contém espaço ou caractere de controle."
    if _ALLOWED.match(value):
        return None
    if os.environ.get("ORKAFLOW_ALLOW_LOCAL_GIT") == "1":
        return None
    return "Endereço do repositório não permitido: use https://, ssh:// ou usuario@host:caminho."
