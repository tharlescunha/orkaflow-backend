"""S7: permissão por módulo nas rotas que ainda não pedem nenhuma. Começa só OBSERVANDO.

Por que não trancar de uma vez: o usuário só é barrado se tiver um *perfil* e o perfil não tiver a permissão; quem não tem
perfil segue pelo papel (admin/operador/viewer) como sempre. Antes de ligar `ENFORCE_MODULE_PERMISSIONS=true` o admin vê em
`GET /api/v1/permissions/observed-denials` quem seria barrado em quê, e ajusta os perfis. Nada disso muda o que é respondido
enquanto a chave estiver desligada (padrão).
"""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone

# Primeiro trecho da rota -> módulo da permissão. Só entram rotas que ainda não têm `require_permission` próprio.
MODULE_BY_SEGMENT = {
    "automations": "automations",
    "automation-health": "automations",
    "bots": "bots",
    "bot-versions": "bot_versions",
    "runners": "runners",
    "runner-logs": "runners",
    "schedules": "schedules",
    "tasks": "tasks",
    "task-logs": "tasks",
    "task-errors": "tasks",
    "repositories": "repositories",
    "dashboard": "dashboard",
    "ops": "tasks",  # erros agrupados, proteções e saúde: quem não vê tasks não vê isto
}

_MAX_ENTRIES = 300
_lock = threading.Lock()
_entries: deque[dict] = deque(maxlen=_MAX_ENTRIES)
_counts: dict[tuple[str, str, str], int] = {}


def required_permission(method: str, path: str) -> tuple[str, str] | None:
    """(módulo, ação) exigidos pela rota, ou None se ela não está no mapa."""
    parts = [p for p in path.split("/") if p]
    try:
        segment = parts[parts.index("v1") + 1] if "v1" in parts else parts[0]
        rest = parts[parts.index("v1") + 2 :] if "v1" in parts else parts[1:]
    except (IndexError, ValueError):
        return None
    module = MODULE_BY_SEGMENT.get(segment)
    if module is None:
        return None
    method = method.upper()
    if method in {"GET", "HEAD", "OPTIONS"}:
        return module, "view"
    # A3: mudar origem/entrypoint/auto_update do bot e criar ou liberar versão é "publicar" (código que roda nas máquinas).
    if module == "bots" and method in {"PUT", "PATCH"} and len(rest) == 1:
        return "bots", "publish"
    if segment == "bot-versions" and method in {"POST", "PUT", "PATCH"}:
        return "bots", "publish"
    if method == "POST" and not rest:
        return module, "create"
    return module, "edit"  # PUT/PATCH/DELETE e ações como /tasks/{id}/stop


def record_denial(user_id: int, login: str, module: str, action: str, method: str, path: str) -> None:
    with _lock:
        key = (login, module, action)
        _counts[key] = _counts.get(key, 0) + 1
        _entries.append(
            {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "user_id": user_id,
                "login": login,
                "permission": f"{module}:{action}",
                "method": method,
                "path": path,
            }
        )


def snapshot() -> dict:
    with _lock:
        summary = [
            {"login": login, "permission": f"{module}:{action}", "count": count}
            for (login, module, action), count in sorted(_counts.items(), key=lambda kv: -kv[1])
        ]
        return {"summary": summary, "recent": list(_entries)[-100:]}


def reset() -> None:
    with _lock:
        _entries.clear()
        _counts.clear()
