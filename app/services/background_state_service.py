"""ES1/ES2/ES3: batimento dos serviços de fundo no banco, concessão de processo único e conferência do schema.

Tudo aqui é fail-open: sem as tabelas, sem o arquivo do Alembic ou com erro de banco, devolve "desconhecido" e o sistema
segue exatamente como antes.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ops_state import BackgroundHeartbeat, BackgroundLease

logger = logging.getLogger("orkaflow.background_state")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
HEARTBEAT_WRITE_EVERY_SECONDS = 20
STALE_FACTOR = 3
MIN_STALE_SECONDS = 90
HOST = socket.gethostname()

_last_write: dict[str, float] = {}
_write_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return _aware(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


# ------------------------------------------------------------------ ES1: batimento
def record_heartbeat(service: str, data: dict[str, Any]) -> None:
    """Espelha o batimento do arquivo no banco (no máximo a cada 20 s por serviço). Nunca levanta."""
    try:
        now = time.monotonic()
        with _write_lock:
            if now - _last_write.get(service, -1e9) < HEARTBEAT_WRITE_EVERY_SECONDS and not data.get("consecutive_failures"):
                return
            _last_write[service] = now
        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            row = db.scalar(select(BackgroundHeartbeat).where(BackgroundHeartbeat.service == service))
            if row is None:
                row = BackgroundHeartbeat(service=service)
                db.add(row)
            row.host, row.pid = HOST, data.get("pid")
            row.interval_seconds = int(data.get("interval_seconds") or 0) or None
            row.started_at = _parse(data.get("started_at"))
            row.last_attempt_at = _parse(data.get("last_attempt_at"))
            row.last_ok_at = _parse(data.get("last_ok_at"))
            row.consecutive_failures = int(data.get("consecutive_failures") or 0)
            row.last_error = (data.get("last_error") or None) and str(data["last_error"])[:500]
            db.commit()
        except IntegrityError:
            db.rollback()  # outro processo criou a linha ao mesmo tempo: o próximo batimento atualiza
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        logger.debug("Batimento no banco indisponível", exc_info=True)


def read_heartbeats(db: Session) -> dict[str, Any]:
    """{serviço: {status ok|stale|unknown, age_seconds, host, last_ok_at, last_error}}; {} se a tabela não existe."""
    try:
        now = _now()
        out: dict[str, Any] = {}
        for row in db.scalars(select(BackgroundHeartbeat)).all():
            seen = _aware(row.last_attempt_at) or _aware(row.updated_at)
            age = int((now - seen).total_seconds()) if seen else None
            limit = max(MIN_STALE_SECONDS, STALE_FACTOR * int(row.interval_seconds or 30))
            status = "unknown" if age is None else "stale" if age > limit else "ok"
            out[row.service] = {
                "status": status,
                "age_seconds": age,
                "host": row.host,
                "last_ok_at": _aware(row.last_ok_at).isoformat() if row.last_ok_at else None,
                "consecutive_failures": row.consecutive_failures,
                "last_error": row.last_error,
            }
        return out
    except Exception:  # noqa: BLE001
        db.rollback()
        return {}


# ------------------------------------------------------------------ ES3: schema
_schema_cache: tuple[float, dict[str, Any]] | None = None
SCHEMA_CACHE_SECONDS = 60


def alembic_head() -> str | None:
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        ini = PROJECT_ROOT / "alembic.ini"
        if not ini.exists():
            return None
        cfg = Config(str(ini))
        cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
        return ScriptDirectory.from_config(cfg).get_current_head()
    except Exception:  # noqa: BLE001
        return None


def _known_revision(rev: str) -> bool:
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
        return ScriptDirectory.from_config(cfg).get_revision(rev) is not None
    except Exception:  # noqa: BLE001
        return True


def schema_status(db: Session, *, force: bool = False) -> dict[str, Any]:
    """{status: ok|behind|unknown, current, head}. 'behind' = o banco está numa migração anterior à do código."""
    global _schema_cache
    now = time.monotonic()
    if not force and _schema_cache and now - _schema_cache[0] < SCHEMA_CACHE_SECONDS:
        return _schema_cache[1]
    result: dict[str, Any] = {"status": "unknown", "current": None, "head": None}
    try:
        head = alembic_head()
        current = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        result.update(current=current, head=head)
        if head and current:
            if current == head:
                result["status"] = "ok"
            elif _known_revision(current):
                result["status"] = "behind"
            # revisão que o código não conhece = banco à frente (rollback do código): não é "atrasado"
    except Exception:  # noqa: BLE001
        db.rollback()
    _schema_cache = (now, result)
    return result


# ------------------------------------------------------------------ ES2: concessão de processo único
def _holder() -> str:
    import os

    return f"{HOST}:{os.getpid()}"


def acquire_lease(db: Session, name: str = "background", ttl_seconds: int = 60, holder: str | None = None) -> bool:
    """True se este processo detém (ou acabou de assumir) a concessão. Falha aberta: erro de banco = True (roda como antes)."""
    holder = holder or _holder()
    try:
        now = _now()
        row = db.scalar(select(BackgroundLease).where(BackgroundLease.name == name))
        if row is None:
            db.add(BackgroundLease(name=name, holder=holder, expires_at=now + timedelta(seconds=ttl_seconds)))
            db.commit()
            return True
        taken = db.execute(
            update(BackgroundLease)
            .where(BackgroundLease.name == name, or_(BackgroundLease.holder == holder, BackgroundLease.expires_at <= now))
            .values(holder=holder, expires_at=now + timedelta(seconds=ttl_seconds))
            .execution_options(synchronize_session=False)
        )
        db.commit()
        return bool(taken.rowcount)
    except IntegrityError:
        db.rollback()
        return False  # outro processo criou primeiro
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        text_ = str(getattr(exc, "orig", exc)).lower()
        if "no such table" in text_ or "invalid object name" in text_:
            logger.warning("Concessão do processo de fundo indisponível (migração pendente); seguindo sem ela")
            return True
        # Erro passageiro de banco (lock, deadlock): não assume; tenta de novo no próximo ciclo em vez de arriscar dois processos.
        logger.warning("Não foi possível confirmar a concessão do processo de fundo; esperando", exc_info=True)
        return False


def release_lease(db: Session, name: str = "background", holder: str | None = None) -> None:
    try:
        row = db.scalar(select(BackgroundLease).where(BackgroundLease.name == name))
        if row is not None and row.holder == (holder or _holder()):
            row.expires_at = _now() - timedelta(seconds=1)
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
