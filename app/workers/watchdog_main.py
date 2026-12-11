# app/workers/watchdog_main.py
"""Loop do watchdog (runners offline, locks expirados, tasks travadas/órfãs).

Executado como thread por ``app.workers.main``. Rodar isoladamente só para depuração
e nunca junto com ``app.workers.main``.
"""
import threading
import time

from app.services.runner_log_service import RunnerLogService
from app.services.watchdog_service import WatchdogService
from app.workers._loop import run_service_loop

# Limpeza dos logs das máquinas (tela de Logs) não precisa rodar a cada 10s.
RUNNER_LOG_PURGE_INTERVAL_SECONDS = 600
_last_runner_log_purge = 0.0


def _purge_runner_logs(db, logger):
    global _last_runner_log_purge
    now = time.monotonic()
    if now - _last_runner_log_purge < RUNNER_LOG_PURGE_INTERVAL_SECONDS:
        return
    _last_runner_log_purge = now
    try:
        deleted = RunnerLogService(db).purge_expired()
        if deleted:
            logger.info("runner_log_lines expiradas removidas=%s", deleted)
    except Exception:
        # Nunca derruba o ciclo do watchdog por causa dos logs.
        db.rollback()
        logger.exception("Falha ao limpar runner_log_lines expiradas")


# Limpeza dos prints de erro antigos (peso no banco): de hora em hora, em lotes pequenos, e só se ligada por
# MAINTENANCE_SCREENSHOT_RETENTION_DAYS > 0 (o padrão é 0 = desligada).
SCREENSHOT_PURGE_INTERVAL_SECONDS = 3600
SCREENSHOT_PURGE_MAX_BATCHES = 20
_last_screenshot_purge = 0.0


def _purge_old_screenshots(db, logger):
    global _last_screenshot_purge
    from app.core.config import settings

    days = int(getattr(settings, "maintenance_screenshot_retention_days", 0) or 0)
    if days <= 0:
        return
    now = time.monotonic()
    if now - _last_screenshot_purge < SCREENSHOT_PURGE_INTERVAL_SECONDS:
        return
    _last_screenshot_purge = now
    try:
        from app.services import maintenance_service

        maintenance_service.clear_old_screenshots(db, days, max_batches=SCREENSHOT_PURGE_MAX_BATCHES)
    except Exception:
        # Nunca derruba o ciclo do watchdog por causa da limpeza.
        db.rollback()
        logger.exception("Falha ao limpar prints de erro antigos")


# Limpeza dos logs de tasks antigas: de hora em hora, poucos lotes, e só se ligada por
# MAINTENANCE_TASK_LOGS_RETENTION_DAYS (mínimo 30; o padrão é 0 = desligada).
TASK_LOG_PURGE_INTERVAL_SECONDS = 3600
TASK_LOG_PURGE_MAX_BATCHES = 20
_last_task_log_purge = 0.0


def _purge_old_task_logs(db, logger):
    global _last_task_log_purge
    from app.core.config import settings

    days = int(getattr(settings, "maintenance_task_logs_retention_days", 0) or 0)
    if days <= 0:
        return
    now = time.monotonic()
    if now - _last_task_log_purge < TASK_LOG_PURGE_INTERVAL_SECONDS:
        return
    _last_task_log_purge = now
    try:
        from app.services import maintenance_service

        maintenance_service.purge_old_task_logs(db, days, max_batches=TASK_LOG_PURGE_MAX_BATCHES)
    except Exception:
        # Nunca derruba o ciclo do watchdog por causa da limpeza.
        db.rollback()
        logger.exception("Falha ao limpar logs de tasks antigas")


# Limpeza dos anexos de tasks antigas: de hora em hora, poucos lotes, e só se ligada por
# MAINTENANCE_ATTACHMENTS_RETENTION_DAYS (mínimo 30; o padrão é 0 = desligada).
ATTACHMENT_PURGE_INTERVAL_SECONDS = 3600
ATTACHMENT_PURGE_MAX_BATCHES = 10
_last_attachment_purge = 0.0


def _purge_old_attachments(db, logger):
    global _last_attachment_purge
    from app.core.config import settings

    days = int(getattr(settings, "maintenance_attachments_retention_days", 0) or 0)
    if days <= 0:
        return
    now = time.monotonic()
    if now - _last_attachment_purge < ATTACHMENT_PURGE_INTERVAL_SECONDS:
        return
    _last_attachment_purge = now
    try:
        from app.services import maintenance_service

        maintenance_service.purge_old_attachments(db, days, max_batches=ATTACHMENT_PURGE_MAX_BATCHES)
    except Exception:
        # Nunca derruba o ciclo do watchdog por causa da limpeza.
        db.rollback()
        logger.exception("Falha ao limpar anexos de tasks antigas")


# Aviso de máquina offline (regras de evento "Máquina offline"): uma vez por ocorrência, depois de 5 minutos sem sinal.
RUNNER_OFFLINE_ALERT_AFTER_SECONDS = 300
# Máquina fora há mais que isso já é caso conhecido: não avisa de novo (evita repetir a cada reinício do watchdog).
RUNNER_OFFLINE_ALERT_MAX_SECONDS = 6 * 3600
_offline_alerted: set[int] = set()


def _alert_offline_runners(db, logger):
    try:
        from datetime import UTC, datetime

        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.models.runner import Runner
        from app.services import event_service
        from app.services.task_rules import as_aware, runner_in_maintenance

        now = datetime.now(UTC)
        runners = db.scalars(select(Runner).where(Runner.deleted_at.is_(None)).options(selectinload(Runner.config))).all()
        created = 0
        for runner in runners:
            age = None if runner.last_heartbeat is None else (now - as_aware(runner.last_heartbeat)).total_seconds()
            offline = bool(runner.enabled) and not runner_in_maintenance(runner) and age is not None and age >= RUNNER_OFFLINE_ALERT_AFTER_SECONDS
            if not offline:
                _offline_alerted.discard(runner.id)  # voltou (ou não conta): o próximo apagão avisa de novo
                continue
            if runner.id in _offline_alerted:
                continue
            if age > RUNNER_OFFLINE_ALERT_MAX_SECONDS:
                _offline_alerted.add(runner.id)  # já estava fora antes de este processo subir: não reavisa
                continue
            _offline_alerted.add(runner.id)
            message = f"{runner.label or runner.name}: sem sinal de vida há {int(age // 60)} min."
            created += event_service.enqueue_for_runner(db, runner, "runner_offline", message)
        if created:
            db.commit()
    except Exception:
        # Nunca derruba o ciclo do watchdog por causa do aviso.
        db.rollback()
        logger.exception("Falha ao avisar máquinas offline")


# P5: gatilhos de entrada (e-mail/SharePoint). Só roda com GRAPH_* configurado; no máximo uma volta a cada
# GRAPH_POLL_SECONDS (mínimo 30). Erro nunca derruba o ciclo do watchdog.
_last_input_poll = 0.0


def _poll_input_triggers(db, logger):
    global _last_input_poll
    from app.core.config import settings

    if not (settings.graph_tenant_id and settings.graph_client_id and settings.graph_client_secret):
        return
    now = time.monotonic()
    if now - _last_input_poll < max(30, int(settings.graph_poll_seconds or 60)):
        return
    _last_input_poll = now
    try:
        from app.api.v1.input_triggers import build_graph
        from app.services.input_trigger_service import InputTriggerService

        result = InputTriggerService(db).poll_all(build_graph())
        if result.get("added"):
            logger.info("gatilhos de entrada: itens novos=%s", result["added"])
    except Exception:
        db.rollback()
        logger.exception("Falha no ciclo dos gatilhos de entrada")


# Fila de entrada (P6): devolve itens presos em "processing" por task que terminou fora do caminho normal.
QUEUE_SWEEP_INTERVAL_SECONDS = 60
_last_queue_sweep = 0.0


def _sweep_queue_orphans(db, logger):
    global _last_queue_sweep
    now = time.monotonic()
    if now - _last_queue_sweep < QUEUE_SWEEP_INTERVAL_SECONDS:
        return
    _last_queue_sweep = now
    try:
        from app.services.queue_service import QueueService

        released = QueueService(db).release_all_orphans()
        if released:
            logger.info("fila de entrada: tasks com itens presos liberados=%s", released)
    except Exception:
        db.rollback()
        logger.exception("Falha na varredura da fila de entrada")


def _sweep_credential_leases(db, logger):
    from app.services.credential_pool_service import sweep_leases

    counts = sweep_leases(db)
    if counts["freed"] or counts["releasing"]:
        logger.info("pool de credenciais: liberadas=%s em_liberacao=%s", counts["freed"], counts["releasing"])


# F1/F2: alertas operacionais (task parada na fila, agendamento que não rodou, credencial a vencer). Sem regra de evento
# ativa nada é enviado; erro nunca derruba o ciclo.
OPS_ALERT_INTERVAL_SECONDS = 300
_last_ops_alert = 0.0


def _ops_alerts(db, logger):
    global _last_ops_alert
    now = time.monotonic()
    if now - _last_ops_alert < OPS_ALERT_INTERVAL_SECONDS:
        return
    _last_ops_alert = now
    from app.services.ops_alert_service import OpsAlertService

    service = OpsAlertService(db)
    for name in ("check_queue_waits", "check_overdue_schedules", "check_credential_expirations"):
        try:
            created = getattr(service, name)()
            db.commit()
            if created:
                logger.info("alertas operacionais (%s): %s", name, created)
        except Exception:
            db.rollback()
            from app.services import ops_alert_service

            ops_alert_service.forget_uncommitted()
            logger.exception("Falha nos alertas operacionais (%s)", name)


# AU3/AU4: disjuntor por automação e quarentena de máquina (ambos desligados por padrão; ver auto_protection_service).
PROTECTION_INTERVAL_SECONDS = 60
_last_protection = 0.0


def _auto_protections(db, logger):
    global _last_protection
    from app.services import auto_protection_service as ap

    if not (ap.breaker_enabled() or ap.quarantine_enabled()):
        return
    now = time.monotonic()
    if now - _last_protection < PROTECTION_INTERVAL_SECONDS:
        return
    _last_protection = now
    service = ap.AutoProtectionService(db)
    for name in ("evaluate_breakers", "evaluate_quarantines"):
        try:
            changed = getattr(service, name)()
            db.commit()
            if changed:
                logger.warning("proteções automáticas (%s): %s", name, changed)
        except Exception:
            db.rollback()
            logger.exception("Falha nas proteções automáticas (%s)", name)


def _cycle(db, logger):
    _purge_runner_logs(db, logger)
    _purge_old_screenshots(db, logger)
    _purge_old_task_logs(db, logger)
    _purge_old_attachments(db, logger)
    _alert_offline_runners(db, logger)

    service = WatchdogService(db)

    offline = service.mark_offline_runners()
    expired_locks = service.release_expired_locks()
    waiting_requeued = service.requeue_stale_waiting_assignments()
    timed_out = service.mark_timed_out_tasks()
    orphan_recovered = service.recover_orphan_tasks()
    no_worker_failed = service.fail_tasks_without_online_workers()

    if offline or expired_locks or waiting_requeued or timed_out or orphan_recovered or no_worker_failed:
        logger.info(
            "offline=%s expired_locks=%s waiting_requeued=%s timed_out=%s orphan_recovered=%s no_worker_failed=%s",
            offline,
            expired_locks,
            waiting_requeued,
            timed_out,
            orphan_recovered,
            no_worker_failed,
        )

    _sweep_queue_orphans(db, logger)
    _sweep_credential_leases(db, logger)
    _ops_alerts(db, logger)
    _auto_protections(db, logger)

    # P5 por último: rede lenta no Graph nunca atrasa o que o watchdog já faz.
    _poll_input_triggers(db, logger)


def run_watchdog(interval_seconds: int = 10, stop_event: threading.Event | None = None):
    run_service_loop("watchdog", interval_seconds, _cycle, stop_event)


if __name__ == "__main__":
    import os

    os.environ.setdefault("ORKAFLOW_LOG_NAME", "workers")
    run_watchdog()
