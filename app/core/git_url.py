"""Validação do endereço de repositório Git antes de ir para a linha de comando do servidor.

Sem isso, um valor como `--upload-pack=<comando>` seria lido pelo `git clone` como opção e executaria comandos no servidor.
Aceita só https, http, ssh, git e o formato `usuario@host:caminho`. Endereço local (`file://`, caminho) só com
`ORKAFLOW_ALLOW_LOCAL_GIT=1` (usado pelos testes e por desenvolvimento).
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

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
        return not_in_allowed_hosts_reason(value)
    if os.environ.get("ORKAFLOW_ALLOW_LOCAL_GIT") == "1":
        return None
    return "Endereço do repositório não permitido: use https://, ssh:// ou usuario@host:caminho."


def _host_and_path(url: str) -> tuple[str, str]:
    """(host, caminho) em minúsculas, sem usuário/token, para https/ssh/git e para `usuario@host:caminho`."""
    value = url.strip()
    if "://" in value:
        parts = urlsplit(value)
        return (parts.hostname or "").lower(), parts.path.lstrip("/").lower()
    after_at = value.split("@", 1)[-1]
    host, _, path = after_at.partition(":")
    return host.lower(), path.lstrip("/").lower()


def not_in_allowed_hosts_reason(url: str) -> str | None:
    """A3: com `GIT_ALLOWED_HOSTS` (lista separada por vírgula de `host` ou `host/organizacao`), só esses endereços valem.

    Vazio (padrão) = sem restrição. Vale também para link com token embutido, que antes aceitava qualquer servidor."""
    allowed = [a.strip().lower().strip("/") for a in os.environ.get("GIT_ALLOWED_HOSTS", "").split(",") if a.strip()]
    if not allowed:
        return None
    host, path = _host_and_path(url)
    # `org/../outra` passaria pelo prefixo, mas o git normaliza o caminho: com lista ativa, `.`/`..` e `%2e` são recusados.
    if "%2e" in path or any(seg in (".", "..") for seg in path.split("/")):
        return "Endereço fora da lista de servidores Git permitidos (GIT_ALLOWED_HOSTS)."
    for rule in allowed:
        rule_host, _, rule_path = rule.partition("/")
        if host != rule_host:
            continue
        if not rule_path or path == rule_path or path.startswith(rule_path + "/"):
            return None
    return "Endereço fora da lista de servidores Git permitidos (GIT_ALLOWED_HOSTS)."
