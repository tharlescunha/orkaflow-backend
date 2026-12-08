"""AU3/AU4: disjuntor por automação e quarentena automática de máquina. Tudo desligado por padrão e fail-open.

Disjuntor (AUTOMATION_BREAKER_FAILURES > 0): N falhas TÉCNICAS seguidas (erro ou timeout; erro de negócio/validação não
conta; cancelada/parada manual não conta nem quebra a sequência) abrem o disjuntor da automação: nenhuma task nova é criada
(agendamento, manual, retentativa) até passar `AUTOMATION_BREAKER_COOLDOWN_MINUTES`. Depois disso passa UMA tentativa
("half"): se der certo o disjuntor fecha sozinho; se falhar, reabre por mais um período.

Quarentena (RUNNER_QUARANTINE_FAILURES > 0): N falhas técnicas seguidas na mesma máquina, dentro de
`RUNNER_QUARANTINE_MINUTES` e de pelo menos duas automações diferentes, colocam a máquina em modo manutenção. A volta é
manual (tirar do modo manutenção ou `POST /ops/protections/quarantine/{id}/release`).
Cada abertura gera um evento (`automation_breaker`, `runner_quarantine`) para quem tiver regra cadastrada.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.domain.enums import ErrorCategory, TaskStatus
from app.models.auto_protection import AutoProtection
from app.models.automation import Automation
from app.models.runner import Runner
from app.models.runner_config import RunnerConfig
from app.models.task import Task
from app.models.task_error import TaskError
from app.services import event_service
from app.services.task_rules import as_aware, runner_in_maintenance

logger = logging.getLogger("orkaflow.protections")

FINAL = (TaskStatus.FINISHED, TaskStatus.ERROR, TaskStatus.TIMEOUT)
FAILURES = (TaskStatus.ERROR, TaskStatus.TIMEOUT)
NOT_TECHNICAL = (ErrorCategory.BUSINESS, ErrorCategory.VALIDATION)
MAX_CANDIDATES = 200


def _now() -> datetime:
    return datetime.now(UTC)


def breaker_enabled() -> bool:
    return int(settings.automation_breaker_failures or 0) > 0


def quarantine_enabled() -> bool:
    return int(settings.runner_quarantine_failures or 0) > 0


def breaker_blocked_reason(db: Session, automation_id: int | None) -> str | None:
    """Mensagem para recusar task nova enquanto o disjuntor da automação está aberto; None se liberado. Nunca levanta."""
    if not breaker_enabled() or not automation_id:
        return None
    try:
        with db.begin_nested():  # savepoint: se a tabela não existir, só a consulta é desfeita, não a transação do chamador
            row = db.scalar(
                select(AutoProtection).where(AutoProtection.kind == "breaker", AutoProtection.target_id == automation_id)
            )
        if row is None or row.state != "open":
            return None
        until = as_aware(row.opened_at) + timedelta(minutes=int(settings.automation_breaker_cooldown_minutes))
        return (
            f"Disjuntor aberto: {row.reason or 'falhas técnicas seguidas'}. "
            f"Uma nova tentativa é liberada sozinha após {until.astimezone().strftime('%H:%M')} (ou um administrador pode liberar)."
        )
    except Exception:  # noqa: BLE001
        return None


def _is_technical_failure(db: Session, task: Task) -> bool:
    error = db.scalars(select(TaskError).where(TaskError.task_id == task.id).order_by(TaskError.id.desc()).limit(1)).first()
    return getattr(error, "error_category", None) not in NOT_TECHNICAL


def _last_finals(db: Session, *, automation_id: int | None = None, runner_id: int | None = None, limit: int) -> list[Task]:
    query = select(Task).where(Task.status.in_(FINAL), Task.is_test == False)  # noqa: E712
    if automation_id is not None:
        query = query.where(Task.automation_id == automation_id)
    if runner_id is not None:
        query = query.where(Task.runner_id == runner_id)
    return list(db.scalars(query.order_by(Task.id.desc()).limit(limit)).all())


def _finished(task: Task) -> datetime | None:
    value = task.finished_at or task.last_update_at or task.created_at
    return as_aware(value) if value else None


class AutoProtectionService:
    def __init__(self, db: Session):
        self.db = db

    # ---------------------------------------------------------------- disjuntor
    def evaluate_breakers(self, now: datetime | None = None) -> int:
        if not breaker_enabled():
            return 0
        now = now or _now()
        n = int(settings.automation_breaker_failures)
        cooldown = timedelta(minutes=int(settings.automation_breaker_cooldown_minutes))
        opened = 0
        rows = {r.target_id: r for r in self.db.scalars(select(AutoProtection).where(AutoProtection.kind == "breaker")).all()}
        for automation_id, row in list(rows.items()):
            latest = _last_finals(self.db, automation_id=automation_id, limit=1)
            after = [t for t in latest if (_finished(t) or now) >= as_aware(row.opened_at)]
            if after and after[0].status == TaskStatus.FINISHED:
                self.db.delete(row)  # voltou a funcionar: disjuntor fecha sozinho
                continue
            if row.state == "half" and after and after[0].status in FAILURES:
                row.state, row.opened_at = "open", now  # a tentativa falhou: reabre por mais um período
                row.reason = "a tentativa de teste também falhou"
                continue
            if row.state == "open" and now >= as_aware(row.opened_at) + cooldown:
                row.state = "half"  # libera UMA tentativa
        since = now - timedelta(hours=24)
        candidates = self.db.scalars(
            select(Task.automation_id)
            .where(Task.status.in_(FAILURES), Task.is_test == False, Task.created_at >= since)  # noqa: E712
            .distinct()
            .limit(MAX_CANDIDATES)
        ).all()
        for automation_id in candidates:
            if automation_id in rows:
                continue
            tasks = _last_finals(self.db, automation_id=automation_id, limit=n)
            if len(tasks) < n or any(t.status not in FAILURES for t in tasks):
                continue
            if not all(_is_technical_failure(self.db, t) for t in tasks):
                continue
            automation = self.db.get(Automation, automation_id)
            if automation is None or not automation.active:
                continue
            name = automation.label or automation.name
            reason = f"{n} falhas técnicas seguidas"
            self.db.add(AutoProtection(kind="breaker", target_id=automation_id, state="open", opened_at=now, reason=reason))
            event_service.enqueue_system(
                self.db,
                "automation_breaker",
                f"{name}: {reason}. O disjuntor abriu e novas tasks ficam bloqueadas por {int(cooldown.total_seconds() // 60)} min.",
                {"automacao": name, "automacao_id": automation_id},
            )
            opened += 1
        return opened

    # ---------------------------------------------------------------- quarentena
    def evaluate_quarantines(self, now: datetime | None = None) -> int:
        if not quarantine_enabled():
            return 0
        now = now or _now()
        n = int(settings.runner_quarantine_failures)
        window = timedelta(minutes=int(settings.runner_quarantine_minutes))
        rows = {r.target_id: r for r in self.db.scalars(select(AutoProtection).where(AutoProtection.kind == "quarantine")).all()}
        quarantined_again = 0
        for runner_id, row in list(rows.items()):
            runner = self.db.get(Runner, runner_id)
            if runner is None:
                self.db.delete(row)
            elif row.state == "released":
                if now > as_aware(row.opened_at) + window:
                    self.db.delete(row)
                elif self._requarantine(runner, row, n, window, now):
                    quarantined_again += 1
            elif not runner_in_maintenance(runner):
                # alguém tirou do modo manutenção: quarentena encerrada, mas só reabre com N falhas NOVAS depois de agora
                row.state, row.opened_at = "released", now
        candidates = self.db.scalars(
            select(Task.runner_id)
            .where(Task.status.in_(FAILURES), Task.is_test == False, Task.runner_id.is_not(None), Task.created_at >= now - window)  # noqa: E712
            .distinct()
            .limit(MAX_CANDIDATES)
        ).all()
        quarantined = 0
        for runner_id in candidates:
            if runner_id in rows:
                continue
            runner = self.db.get(Runner, runner_id)
            if runner is None or runner.deleted_at is not None or runner_in_maintenance(runner):
                continue
            tasks = _last_finals(self.db, runner_id=runner_id, limit=n)
            if len(tasks) < n or any(t.status not in FAILURES for t in tasks):
                continue
            if any((_finished(t) or now) < now - window for t in tasks):
                continue
            if len({t.automation_id for t in tasks}) < 2:
                continue  # uma automação só falhando é problema do robô (disjuntor), não da máquina
            if not all(_is_technical_failure(self.db, t) for t in tasks):
                continue
            config = runner.config or RunnerConfig(runner_id=runner.id)
            config.maintenance_mode = True
            if runner.config is None:
                self.db.add(config)
            reason = f"{n} falhas técnicas seguidas em automações diferentes nos últimos {int(window.total_seconds() // 60)} min"
            self.db.add(AutoProtection(kind="quarantine", target_id=runner_id, state="open", opened_at=now, reason=reason))
            label = runner.label or runner.name
            event_service.enqueue_system(
                self.db,
                "runner_quarantine",
                f"{label}: {reason}. A máquina foi colocada em manutenção para não receber mais tasks.",
                {"runner": label},
            )
            quarantined += 1
        return quarantined + quarantined_again

    def _requarantine(self, runner: Runner, row: AutoProtection, n: int, window: timedelta, now: datetime) -> bool:
        """Depois de uma liberação manual: só volta à quarentena com N falhas técnicas NOVAS (depois da liberação)."""
        released_at = as_aware(row.opened_at)
        tasks = [t for t in _last_finals(self.db, runner_id=runner.id, limit=n) if (_finished(t) or now) > released_at]
        if len(tasks) < n or any(t.status not in FAILURES for t in tasks) or len({t.automation_id for t in tasks}) < 2:
            return False
        if not all(_is_technical_failure(self.db, t) for t in tasks):
            return False
        config = runner.config or RunnerConfig(runner_id=runner.id)
        config.maintenance_mode = True
        if runner.config is None:
            self.db.add(config)
        row.state, row.opened_at = "open", now
        row.reason = f"{n} novas falhas técnicas depois da liberação"
        return True

    # ---------------------------------------------------------------- painel
    def list(self) -> list[dict]:
        try:
            rows = self.db.scalars(select(AutoProtection).order_by(AutoProtection.opened_at.desc())).all()
        except Exception:  # noqa: BLE001  (tabela ainda não migrada: lista vazia, nunca 500)
            self.db.rollback()
            return []
        out = []
        for row in rows:
            if row.state == "released":
                continue
            if row.kind == "breaker":
                target = self.db.get(Automation, row.target_id)
                name = (target.label or target.name) if target else f"#{row.target_id}"
            else:
                target = self.db.get(Runner, row.target_id)
                name = (target.label or target.name) if target else f"#{row.target_id}"
            out.append(
                {"kind": row.kind, "target_id": row.target_id, "target_name": name, "state": row.state,
                 "opened_at": row.opened_at, "reason": row.reason}
            )
        return out

    def release(self, kind: str, target_id: int) -> dict:
        row = self.db.scalar(select(AutoProtection).where(AutoProtection.kind == kind, AutoProtection.target_id == target_id))
        if row is None:
            return {"ok": True, "released": False}
        now = _now()
        if kind == "quarantine":
            runner = self.db.get(Runner, target_id)
            if runner is not None and runner.config is not None:
                runner.config.maintenance_mode = False
            row.state, row.opened_at = "released", now  # só reabre com falhas NOVAS (depois deste momento)
        else:
            row.state, row.opened_at = "half", now  # deixa passar tentativas; só conta o que terminar depois daqui
            row.reason = "liberado manualmente"
        self.db.commit()
        return {"ok": True, "released": True}
