"""Containers de execução (modo container): registro do que o worker informa e leitura derivada para o painel.

O Regente não fala com o Podman. O worker avisa (começou, vivo, destruído) e aqui se registra; "sem sinal" e "órfão" são
derivados na leitura, nunca gravados, para não ficarem desatualizados.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.automation import Automation
from app.models.bot_version import BotVersion
from app.models.runner import Runner
from app.models.bot import Bot
from app.models.runner_container import (
    CONTAINER_REMOVED,
    CONTAINER_RUNNING,
    CONTAINER_STOPPING,
    RunnerContainer,
    RunnerContainerFrame,
    RunnerContainerImage,
)
from app.models.task import Task
from app.domain.enums import TaskStatus
from app.services.task_rules import FINAL_STATUSES

logger = logging.getLogger("orkaflow.containers")

# O worker reporta a cada ~15 s; sem sinal por mais que isso, o container está sem dono vivo (worker caiu ou rede).
NO_SIGNAL_AFTER_SECONDS = 90
RETENTION_DAYS = 7
MAX_LIST = 300
MAX_FRAME_BYTES = 300 * 1024

EFFECTIVE_NO_SIGNAL = "no_signal"
EFFECTIVE_ORPHAN = "orphan"


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def effective_state(row: RunnerContainer, task_status, now: datetime) -> str:
    if row.state == CONTAINER_REMOVED:
        return CONTAINER_REMOVED
    # Task já terminou e o container continua: ficou para trás (a reconciliação do worker o destrói na partida).
    if row.task_id is not None and task_status is not None and task_status in FINAL_STATUSES:
        return EFFECTIVE_ORPHAN
    seen = _aware(row.last_seen_at)
    if seen is None or (now - seen).total_seconds() > NO_SIGNAL_AFTER_SECONDS:
        return EFFECTIVE_NO_SIGNAL
    # Parada pedida pelo painel: o worker segue avisando "running" até destruir; "parando" vem da task.
    if row.state == CONTAINER_RUNNING and task_status == TaskStatus.STOP_REQUESTED:
        return CONTAINER_STOPPING
    return row.state


class ContainerService:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------ worker
    def report(self, runner: Runner, items: list, *, replace: bool) -> tuple[int, int]:
        """Grava o que o worker informou. Devolve (atualizados, dados como destruídos).

        `task_id` só vale se a task é deste runner (o worker não pode apontar task de outra máquina)."""
        now = _now()
        task_ids = {item.task_id for item in items if item.task_id}
        own_tasks: set[int] = set()
        if task_ids:
            own_tasks = {
                row[0]
                for row in self.db.execute(
                    select(Task.id).where(Task.id.in_(task_ids), Task.runner_id == runner.id)
                ).all()
            }

        existing = {
            row.name: row
            for row in self.db.execute(
                select(RunnerContainer).where(RunnerContainer.runner_id == runner.id)
            ).scalars()
        }

        updated = removed = 0
        seen_names: set[str] = set()
        for item in items:
            seen_names.add(item.name)
            row = existing.get(item.name)
            task_id = item.task_id if item.task_id in own_tasks else None
            if row is None:
                row = RunnerContainer(runner_id=runner.id, name=item.name, state=item.state)
                self.db.add(row)
                existing[item.name] = row
            elif row.state == CONTAINER_REMOVED and item.state != CONTAINER_REMOVED:
                row.removed_at = None  # o mesmo nome voltou a existir
                row.started_at = None
            row.image = item.image or row.image
            row.task_id = task_id if task_id is not None else row.task_id
            row.state = item.state
            row.started_at = _aware(item.started_at) or row.started_at or now
            row.last_seen_at = now
            if item.cpu_percent is not None:
                row.cpu_percent = item.cpu_percent
            if item.memory_mb is not None:
                row.memory_mb = item.memory_mb
            if item.state == CONTAINER_REMOVED:
                row.removed_at = row.removed_at or now
                removed += 1
            updated += 1

        if replace:
            for name, row in existing.items():
                if name not in seen_names and row.state != CONTAINER_REMOVED:
                    row.state = CONTAINER_REMOVED
                    row.removed_at = now
                    removed += 1

        gone_ids = [row.id for row in existing.values() if row.state == CONTAINER_REMOVED and row.id is not None]
        if gone_ids:
            self.db.execute(delete(RunnerContainerFrame).where(RunnerContainerFrame.container_id.in_(gone_ids)))
        self.db.flush()
        return updated, removed

    def purge_old(self) -> int:
        """Apaga os destruídos há mais de RETENTION_DAYS dias. Só metadado: nada de log nem segredo."""
        limit = _now() - timedelta(days=RETENTION_DAYS)
        result = self.db.execute(
            delete(RunnerContainer).where(
                RunnerContainer.state == CONTAINER_REMOVED, RunnerContainer.removed_at < limit
            )
        )
        return result.rowcount or 0

    # ------------------------------------------------------------------ painel
    def get(self, container_id: int) -> RunnerContainer | None:
        return self.db.get(RunnerContainer, container_id)

    def task_status(self, row: RunnerContainer):
        if row.task_id is None:
            return None
        return self.db.execute(select(Task.status).where(Task.id == row.task_id)).scalar_one_or_none()

    def list(self, *, runner_id: int | None = None, scope: str = "active", limit: int = 100) -> dict:
        """scope: active (não destruídos), removed (destruídos) ou all."""
        now = _now()
        stmt = (
            select(RunnerContainer, Runner.name, Task.status, Task.automation_id, Automation.name,
                   BotVersion.version, BotVersion.commit_hash, RunnerContainerFrame.captured_at)
            .join(Runner, Runner.id == RunnerContainer.runner_id)
            .outerjoin(Task, Task.id == RunnerContainer.task_id)
            .outerjoin(Automation, Automation.id == Task.automation_id)
            .outerjoin(BotVersion, BotVersion.id == Task.bot_version_id)
            .outerjoin(RunnerContainerFrame, RunnerContainerFrame.container_id == RunnerContainer.id)
        )
        if runner_id is not None:
            stmt = stmt.where(RunnerContainer.runner_id == runner_id)
        if scope == "active":
            stmt = stmt.where(RunnerContainer.state.in_((CONTAINER_RUNNING, CONTAINER_STOPPING)))
        elif scope == "removed":
            stmt = stmt.where(RunnerContainer.state == CONTAINER_REMOVED)
        stmt = stmt.order_by(RunnerContainer.started_at.desc(), RunnerContainer.id.desc()).limit(min(limit, MAX_LIST))

        items = []
        summary = {"running": 0, "stopping": 0, "no_signal": 0, "orphan": 0}
        for row, runner_name, task_status, automation_id, automation_name, bot_version, bot_commit, frame_at in self.db.execute(stmt).all():
            effective = effective_state(row, task_status, now)
            if effective in summary:
                summary[effective] += 1
            started = _aware(row.started_at)
            end = _aware(row.removed_at) or now
            items.append(
                {
                    "id": row.id,
                    "runner_id": row.runner_id,
                    "runner_name": runner_name,
                    "task_id": row.task_id,
                    "task_status": getattr(task_status, "value", task_status),
                    "automation_id": automation_id,
                    "automation_name": automation_name,
                    "bot_version": bot_version,
                    "bot_commit": (bot_commit or None) and bot_commit[:12],
                    "name": row.name,
                    "image": row.image,
                    "state": row.state,
                    "effective_state": effective,
                    "started_at": row.started_at,
                    "last_seen_at": row.last_seen_at,
                    "removed_at": row.removed_at,
                    "running_seconds": int((end - started).total_seconds()) if started else None,
                    "cpu_percent": row.cpu_percent,
                    "memory_mb": row.memory_mb,
                    "has_frame": frame_at is not None and row.state != CONTAINER_REMOVED,
                    "frame_at": frame_at if row.state != CONTAINER_REMOVED else None,
                }
            )
        return {"summary": summary, "items": items}

    # ------------------------------------------------------------------ tela por container
    def store_frame(self, runner: Runner, name: str, data: bytes, content_type: str) -> bool:
        """Guarda o último quadro do container (sobrescreve). Só de container vivo deste runner; senão ignora."""
        if not data or len(data) > MAX_FRAME_BYTES:
            return False
        row = self.db.execute(
            select(RunnerContainer).where(RunnerContainer.runner_id == runner.id, RunnerContainer.name == name)
        ).scalar_one_or_none()
        if row is None or row.state == CONTAINER_REMOVED:
            return False
        frame = self.db.execute(
            select(RunnerContainerFrame).where(RunnerContainerFrame.container_id == row.id)
        ).scalar_one_or_none()
        now = _now()
        if frame is None:
            frame = RunnerContainerFrame(container_id=row.id, image=data, content_type=content_type, captured_at=now)
            self.db.add(frame)
        else:
            frame.image = data
            frame.content_type = content_type
            frame.captured_at = now
        self.db.flush()
        return True

    def get_frame(self, container_id: int) -> RunnerContainerFrame | None:
        return self.db.execute(
            select(RunnerContainerFrame).where(RunnerContainerFrame.container_id == container_id)
        ).scalar_one_or_none()

    # ------------------------------------------------------------------ imagens prontas
    def report_images(self, runner: Runner, items: list) -> tuple[int, list[str]]:
        """Grava a lista de imagens que o worker tem. Devolve (atualizadas, tags que o painel pediu para apagar)."""
        now = _now()
        existing = {
            row.tag: row
            for row in self.db.execute(
                select(RunnerContainerImage).where(RunnerContainerImage.runner_id == runner.id)
            ).scalars()
        }
        seen: set[str] = set()
        remove: list[str] = []
        for item in items:
            seen.add(item.tag)
            row = existing.get(item.tag)
            if row is None:
                row = RunnerContainerImage(runner_id=runner.id, tag=item.tag)
                self.db.add(row)
                existing[item.tag] = row
            row.bot_id = item.bot_id
            row.commit_hash = item.commit_hash
            row.size_mb = item.size_mb
            row.built_at = _aware(item.built_at)
            row.last_used_at = _aware(item.last_used_at) or row.last_used_at
            row.in_use = bool(item.in_use)
            row.last_seen_at = now
            if row.remove_requested and not row.in_use:
                remove.append(item.tag)
        for tag, row in list(existing.items()):
            if tag not in seen and row.id is not None:
                self.db.delete(row)  # a imagem não existe mais no servidor
        self.db.flush()
        return len(items), remove

    def list_images(self, *, runner_id: int | None = None) -> dict:
        stmt = (
            select(RunnerContainerImage, Runner.name, Bot.name)
            .join(Runner, Runner.id == RunnerContainerImage.runner_id)
            .outerjoin(Bot, Bot.id == RunnerContainerImage.bot_id)
        )
        if runner_id is not None:
            stmt = stmt.where(RunnerContainerImage.runner_id == runner_id)
        stmt = stmt.order_by(RunnerContainerImage.built_at.desc(), RunnerContainerImage.id.desc()).limit(MAX_LIST)
        items = []
        total = 0.0
        for row, runner_name, bot_name in self.db.execute(stmt).all():
            total += row.size_mb or 0
            items.append(
                {
                    "id": row.id,
                    "runner_id": row.runner_id,
                    "runner_name": runner_name,
                    "tag": row.tag,
                    "bot_id": row.bot_id,
                    "bot_name": bot_name,
                    "commit_hash": (row.commit_hash or None) and row.commit_hash[:12],
                    "size_mb": row.size_mb,
                    "built_at": row.built_at,
                    "last_used_at": row.last_used_at,
                    "in_use": row.in_use,
                    "remove_requested": row.remove_requested,
                }
            )
        return {"total_size_mb": round(total, 1), "items": items}

    def get_image(self, image_id: int) -> RunnerContainerImage | None:
        return self.db.get(RunnerContainerImage, image_id)
