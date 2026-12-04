# app/services/automation_diagnosis_service.py
"""Diagnóstico "Por que não rodou?" de uma automação (inspirado nas seis perguntas do Sync).

Só lê (nenhuma escrita, nenhum bloqueio de linha) e junta o que antes se descobria olhando várias telas: automação e
bot ativos, versão, máquinas vinculadas e online, credencial bloqueada, agendamento, fila e a última execução real.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import NotFoundException
from app.domain.enums import ScheduleStatus, TaskStatus
from app.models.automation import Automation
from app.models.automation_runner import AutomationRunner
from app.models.runner import Runner
from app.models.schedule import Schedule
from app.models.task import Task
from app.repositories.task_repository import TaskRepository
from app.services.credential_health_service import CredentialHealthService
from app.services.task_rules import RUNNER_OFFLINE_AFTER_SECONDS, as_aware, runner_in_maintenance

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"

OPEN_STATUSES = (TaskStatus.WAITING, TaskStatus.SCHEDULED, TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.STOP_REQUESTED)
FAILED_STATUSES = (TaskStatus.ERROR, TaskStatus.TIMEOUT, TaskStatus.FORCED_STOP)


def _value(x) -> str:
    return str(x.value if hasattr(x, "value") else x or "")


def _ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "nunca"
    seconds = max(0, int((now - as_aware(moment)).total_seconds()))
    if seconds < 90:
        return f"há {seconds} s"
    if seconds < 5400:
        return f"há {seconds // 60} min"
    if seconds < 172800:
        return f"há {seconds // 3600} h"
    return f"há {seconds // 86400} dias"


def _in(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "sem horário calculado"
    seconds = int((as_aware(moment) - now).total_seconds())
    if seconds <= 0:
        return f"já venceu ({_ago(moment, now)})"
    if seconds < 90:
        return f"em {seconds} s"
    if seconds < 5400:
        return f"em {seconds // 60} min"
    if seconds < 172800:
        return f"em {seconds // 3600} h"
    return f"em {seconds // 86400} dias"


class AutomationDiagnosisService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def diagnose(self, automation_id: int) -> dict:
        automation = self.db.scalars(
            select(Automation).where(Automation.id == automation_id).options(selectinload(Automation.bot))
        ).first()
        if automation is None:
            raise NotFoundException("Automação não encontrada.")

        now = datetime.now(UTC)
        checks: list[dict] = []

        checks.append(self._check_automation(automation))
        machines, machines_check = self._check_machines(automation, now)
        checks.append(machines_check)
        checks.append(self._check_credential(automation))
        schedules, schedule_check = self._check_schedules(automation, now)
        checks.append(schedule_check)
        open_task, queue_check = self._check_queue(automation, now)
        checks.append(queue_check)
        last_check = self._check_last_execution(automation, now)
        checks.append(last_check)

        return {
            "automation_id": automation.id,
            "automation_name": automation.label or automation.name,
            "generated_at": now,
            "verdict": self._verdict(checks, schedules, open_task, now),
            "checks": checks,
        }

    # ---------------------------------------------------------------- verificações
    def _check_automation(self, automation: Automation) -> dict:
        bot = automation.bot
        if not automation.active:
            return self._c("automacao", "Automação e bot", FAIL, "A automação está inativa: nada roda enquanto ela estiver assim.")
        if bot is None or not bot.active:
            return self._c("automacao", "Automação e bot", FAIL, "O bot da automação está inativo ou foi removido.")
        version = TaskRepository(self.db).get_latest_bot_version_for_bot(bot.id)
        if version is None:
            return self._c("automacao", "Automação e bot", FAIL, f"O bot {bot.name} não tem nenhuma versão cadastrada.")
        return self._c("automacao", "Automação e bot", OK, f"Ativos. Versão em uso: {version.version}.")

    def _check_machines(self, automation: Automation, now: datetime):
        links = self.db.scalars(
            select(AutomationRunner).where(AutomationRunner.automation_id == automation.id)
        ).all()
        runner_ids = [link.runner_id for link in links]
        runners = []
        if runner_ids:
            runners = self.db.scalars(
                select(Runner)
                .where(Runner.id.in_(runner_ids), Runner.deleted_at.is_(None))
                .options(selectinload(Runner.config))
            ).all()
        if not runners:
            return [], self._c("maquinas", "Máquinas", FAIL, "Nenhuma máquina vinculada à automação: não há onde rodar.")

        eligible, problems = [], []
        for runner in runners:
            name = runner.label or runner.name
            age = None if runner.last_heartbeat is None else (now - as_aware(runner.last_heartbeat)).total_seconds()
            if not runner.enabled:
                problems.append(f"{name}: desabilitada")
            elif runner_in_maintenance(runner):
                problems.append(f"{name}: em manutenção")
            elif age is None or age > RUNNER_OFFLINE_AFTER_SECONDS:
                problems.append(f"{name}: sem sinal de vida {_ago(runner.last_heartbeat, now)}")
            else:
                eligible.append(name)
        if not eligible:
            return runners, self._c("maquinas", "Máquinas", FAIL, "Nenhuma máquina vinculada pode rodar agora. " + "; ".join(problems) + ".")
        detail = f"Disponível(is): {', '.join(eligible)}."
        if problems:
            detail += " Fora do ar: " + "; ".join(problems) + "."
        return runners, self._c("maquinas", "Máquinas", OK if not problems else INFO, detail)

    def _check_credential(self, automation: Automation) -> dict:
        reason = CredentialHealthService(self.db).blocked_reason(automation)
        if reason:
            return self._c("credencial", "Senha e credencial", FAIL, reason)
        return self._c("credencial", "Senha e credencial", OK, "Nenhuma credencial cadastrada desta automação está marcada como inválida.")

    def _check_schedules(self, automation: Automation, now: datetime):
        schedules = self.db.scalars(
            select(Schedule).where(Schedule.automation_id == automation.id).order_by(Schedule.id)
        ).all()
        if not schedules:
            return [], self._c("agendamento", "Agendamento", INFO, "Sem agendamento: a automação só roda quando alguém cria a task.")
        active = [s for s in schedules if s.active and _value(s.status) == ScheduleStatus.ACTIVE.value]
        if not active:
            parts = []
            for s in schedules:
                why = s.paused_reason or _value(s.status)
                note = f" ({s.last_error})" if s.last_error else ""
                parts.append(f"{s.name}: {why}{note}")
            return schedules, self._c("agendamento", "Agendamento", FAIL, "Nenhum agendamento ativo. " + "; ".join(parts))
        lines = []
        level = OK
        for s in active:
            line = f"{s.name}: próxima execução {_in(s.next_run_at, now)}"
            if s.last_skipped_reason:
                line += f". Última execução pulada: {s.last_skipped_reason}"
                level = WARN
            if s.last_error:
                line += f". Erro: {s.last_error}"
                level = WARN
            lines.append(line)
        return schedules, self._c("agendamento", "Agendamento", level, " | ".join(lines))

    def _check_queue(self, automation: Automation, now: datetime):
        task = self.db.scalars(
            select(Task)
            .where(Task.automation_id == automation.id, Task.status.in_(OPEN_STATUSES))
            .order_by(Task.id.desc())
        ).first()
        if task is None:
            return None, self._c("fila", "Fila", OK, "Nenhuma task aberta: nada está esperando nem rodando.")
        status = _value(task.status)
        if status == TaskStatus.RUNNING.value:
            return task, self._c("fila", "Fila", INFO, f"A task #{task.id} está rodando desde {_ago(task.started_at, now)}.")
        if status == TaskStatus.STOP_REQUESTED.value:
            return task, self._c("fila", "Fila", WARN, f"A task #{task.id} recebeu pedido de parada e ainda não encerrou ({_ago(task.last_update_at, now)}). Enquanto isso nenhuma outra roda.")
        if status == TaskStatus.SCHEDULED.value:
            return task, self._c("fila", "Fila", INFO, f"A task #{task.id} está agendada para {_in(task.requested_start_at, now)}.")
        reason = task.waiting_reason or "aguardando o próximo ciclo do despachante"
        return task, self._c("fila", "Fila", WARN, f"A task #{task.id} espera na fila desde {_ago(task.created_at, now)}: {reason}")

    def _check_last_execution(self, automation: Automation, now: datetime) -> dict:
        tasks = self.db.scalars(
            select(Task)
            .where(Task.automation_id == automation.id, Task.is_test == False)  # noqa: E712
            .order_by(Task.id.desc())
            .limit(10)
        ).all()
        finished = [t for t in tasks if t.status not in OPEN_STATUSES]
        if not finished:
            return self._c("ultima", "Última execução", INFO, "Ainda não há execução real concluída desta automação.")
        last = finished[0]
        status = _value(last.status)
        message = (last.final_message or "").strip().splitlines()[0][:200] if (last.final_message or "").strip() else ""
        when = _ago(last.finished_at or last.last_update_at or last.created_at, now)
        if last.status in FAILED_STATUSES:
            streak = 0
            for task in finished:
                if task.status in FAILED_STATUSES:
                    streak += 1
                else:
                    break
            seguidas = f" ({streak} falhas seguidas)" if streak > 1 else ""
            return self._c("ultima", "Última execução", WARN, f"A task #{last.id} terminou com {status} {when}{seguidas}. {message}".strip())
        return self._c("ultima", "Última execução", OK, f"A task #{last.id} terminou com {status} {when}. {message}".strip())

    # ---------------------------------------------------------------- resposta
    @staticmethod
    def _c(key: str, label: str, status: str, detail: str) -> dict:
        return {"key": key, "label": label, "status": status, "detail": detail}

    def _verdict(self, checks: list[dict], schedules, open_task, now: datetime) -> dict:
        by_key = {c["key"]: c for c in checks}
        for key, title in (
            ("automacao", "A automação não pode rodar"),
            ("maquinas", "Não há máquina disponível"),
            ("credencial", "A senha está bloqueada"),
            ("agendamento", "O agendamento não está rodando"),
        ):
            check = by_key[key]
            if check["status"] == FAIL:
                return {"level": FAIL, "title": title, "detail": check["detail"]}
        queue = by_key["fila"]
        if queue["status"] == WARN:
            return {"level": WARN, "title": "Tem uma task parada na frente", "detail": queue["detail"]}
        if open_task is not None and _value(open_task.status) == TaskStatus.RUNNING.value:
            return {"level": INFO, "title": "Está rodando agora", "detail": queue["detail"]}
        if by_key["agendamento"]["status"] == WARN:
            return {"level": WARN, "title": "O agendamento está pulando execuções", "detail": by_key["agendamento"]["detail"]}
        if by_key["ultima"]["status"] == WARN:
            return {"level": WARN, "title": "Rodou, mas a última execução falhou", "detail": by_key["ultima"]["detail"]}
        return {"level": OK, "title": "Nada impede de rodar", "detail": by_key["agendamento"]["detail"]}
