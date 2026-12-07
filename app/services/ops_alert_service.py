"""Alertas operacionais (F1/F2): task parada na fila, agendamento que não rodou e credencial perto de vencer.

Cada alerta vira um disparo de evento (`event_service.enqueue_system`), só para regras ativas no escopo "qualquer": sem
regra cadastrada nada acontece. Tudo fail-open: erro aqui é registrado e nunca derruba o watchdog. A repetição é evitada
guardando o que já foi avisado (memória do processo; no vencimento, `notified_stage` no banco).
"""
from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.domain.enums import TaskStatus
from app.models.credential import Credential
from app.models.credential_expiration import CredentialExpiration
from app.models.task import Task
from app.services import event_service
from app.services.task_rules import as_aware

logger = logging.getLogger("orkaflow.ops_alerts")

QUEUE_WAIT_MAX_ALERTS_PER_CYCLE = 20

_queue_alerted: set[int] = set()
_overdue_seen: dict[int, str] | None = None  # None = primeira volta: só registra o que já estava atrasado, sem avisar


def reset_memory() -> None:
    global _overdue_seen, _overdue_before
    _queue_alerted.clear()
    _overdue_seen = None
    _overdue_before = None


_overdue_before: dict[int, str] | None = None


def forget_uncommitted() -> None:
    """O ciclo falhou antes do commit: o que foi marcado como avisado não chegou a ser gravado, então volta ao estado anterior."""
    global _overdue_seen
    _queue_alerted.clear()  # reavisa as da fila no próximo ciclo (sem duplicar o que já foi gravado: ele só reenvia estas)
    _overdue_seen = _overdue_before


class OpsAlertService:
    def __init__(self, db: Session):
        self.db = db

    # ---- F1: task parada na fila ----
    def check_queue_waits(self, now: datetime | None = None) -> int:
        minutes = int(settings.alert_task_queue_minutes or 0)
        if minutes <= 0:
            return 0
        now = now or datetime.now(UTC)
        limit = now - timedelta(minutes=minutes)
        waiting = [TaskStatus.WAITING, TaskStatus.READY]
        waiting_ids = set(
            self.db.scalars(select(Task.id).where(Task.status.in_(waiting), Task.is_test == False).limit(5000)).all()  # noqa: E712
        )
        _queue_alerted.intersection_update(waiting_ids)  # saiu da fila: o próximo travamento avisa de novo
        query = select(Task).where(Task.status.in_(waiting), Task.is_test == False)  # noqa: E712
        if _queue_alerted:
            query = query.where(Task.id.notin_(list(_queue_alerted)))  # quem já avisou não ocupa vaga: sem inanição
        tasks = self.db.scalars(query.order_by(Task.id).limit(200)).all()
        created = 0
        for task in tasks:
            if task.id in _queue_alerted or task.created_at is None or as_aware(task.created_at) > limit:
                continue
            if created >= QUEUE_WAIT_MAX_ALERTS_PER_CYCLE:
                break
            automation = task.automation
            name = (automation.label or automation.name) if automation else f"#{task.automation_id}"
            waited = int((now - as_aware(task.created_at)).total_seconds() // 60)
            sent = event_service.enqueue_system(
                self.db,
                "task_queue_wait",
                f"A task #{task.id} de {name} está na fila há {waited} min sem começar a rodar.",
                {"task_id": task.id, "automacao": name, "automacao_id": task.automation_id},
            )
            if sent:
                _queue_alerted.add(task.id)  # sem regra ativa não conta como avisado: quem criar a regra depois ainda recebe
                created += sent
        return created

    # ---- F1: agendamento que não rodou ----
    def check_overdue_schedules(self) -> int:
        global _overdue_seen
        from app.services.automation_health_service import AutomationHealthService

        items = AutomationHealthService.list(self.db).get("items", [])
        overdue = {
            i["automation_id"]: f"{i.get('last_execution_at')}"
            for i in items
            if i.get("is_overdue") and i.get("health_status") == "warning" and i.get("schedule")
        }
        global _overdue_before
        previous, _overdue_before, _overdue_seen = _overdue_seen, _overdue_seen, overdue
        if previous is None:
            return 0  # primeira volta depois de subir: o que já estava atrasado é caso conhecido
        by_id = {i["automation_id"]: i for i in items}
        created = 0
        for automation_id, reference in overdue.items():
            if previous.get(automation_id) == reference:
                continue
            item = by_id[automation_id]
            name = item.get("automation_label") or item.get("automation_name")
            last = item.get("last_execution_at")
            when = last.astimezone(UTC).strftime("%d/%m %H:%M UTC") if isinstance(last, datetime) else "nunca rodou"
            created += event_service.enqueue_system(
                self.db,
                "schedule_overdue",
                f"{name}: o agendamento não rodou no horário esperado (última execução: {when}).",
                {"automacao": name, "automacao_id": automation_id},
            )
        return created

    # ---- F2: credencial perto de vencer ----
    def check_credential_expirations(self, today: date | None = None) -> int:
        today = today or datetime.now(UTC).date()
        rows = self.db.scalars(select(CredentialExpiration)).all()
        created = 0
        for row in rows:
            days_left = (row.expires_on - today).days
            stage = "expired" if days_left < 0 else "warn" if days_left <= (row.warn_days or 7) else None
            if stage is None or row.notified_stage == stage or (stage == "warn" and row.notified_stage == "expired"):
                continue
            credential = self.db.get(Credential, row.credential_id)
            if credential is None or not credential.active:
                continue
            motivo = "senha_vencida" if stage == "expired" else "senha_vai_vencer"
            message = (
                f"A senha da credencial {credential.label} venceu em {row.expires_on:%d/%m/%Y}."
                if stage == "expired"
                else f"A senha da credencial {credential.label} vence em {days_left} dia(s) ({row.expires_on:%d/%m/%Y})."
            )
            sent = event_service.enqueue_system(
                self.db,
                "credential_expiring",
                message,
                {"credencial": credential.label, "credencial_id": credential.id, "motivo": motivo},
            )
            if sent:
                row.notified_stage = stage  # sem regra ativa não conta como avisado
                created += sent
        return created
