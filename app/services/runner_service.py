import uuid

from sqlalchemy.orm import Session

from app.core.exceptions import ConflictException, NotFoundException, ValidationException
from app.repositories.runner_repository import RunnerRepository
from app.services import runner_screenshot_store
from app.services.screen_watch import screen_watch
from app.services.task_rules import MIN_CONCURRENCY, concurrency_cap_for
from app.schemas.runner import RunnerConfigUpdate, RunnerCreate, RunnerRead, RunnerUpdate
from datetime import UTC, datetime, timedelta
import logging
from app.services.task_rules import as_aware, release_waiting_tasks_of_runner, runner_in_maintenance
from app.schemas.runner_overview import (
    RunnerOverviewLinkedBot,
    RunnerOverviewLastExecution,
    RunnerOverviewListItem,
    RunnerOverviewListResponse,
    RunnerOverviewQueue,
    RunnerOverviewResponse,
    RunnerOverviewRunnerInfo,
    RunnerOverviewSummary,
    RunnerOverviewTaskItem,
    RunnerOverviewUtilization,
)

logger = logging.getLogger(__name__)


class RunnerService:
    def __init__(self, db: Session):
        self.repo = RunnerRepository(db)
        self.db = db

    def _build_runner_read(self, runner):
        running_tasks_count = self.repo.count_running_tasks(runner.id)
        linked_bots_count = self.repo.count_linked_bots(runner.id)

        screenshot_at = runner_screenshot_store.latest_at(self.db, runner)

        display_status = runner.status
        if runner_in_maintenance(runner):
            display_status = "maintenance"
        elif running_tasks_count > 0:
            display_status = "busy"
        elif runner.status == "busy":
            display_status = "online"

        return RunnerRead.model_validate(
            {
                "id": runner.id,
                "uuid": runner.uuid,
                "name": runner.name,
                "label": runner.label,
                "host_name": runner.host_name,
                "ip": runner.ip,
                "os_name": runner.os_name,
                "os_version": runner.os_version,
                "cpu_arch": runner.cpu_arch,
                "memory_total": runner.memory_total,
                "access_remote": runner.access_remote,
                "enabled": runner.enabled,
                "status": display_status,
                "login_user": runner.login_user,
                "os_user": runner.os_user,
                "last_heartbeat": runner.last_heartbeat,
                "created_at": runner.created_at,
                "updated_at": runner.updated_at,
                "config": runner.config,
                "running_tasks_count": running_tasks_count,
                "has_running_task": running_tasks_count > 0,
                "linked_bots_count": linked_bots_count,
                "last_screenshot_at": screenshot_at,
                # Pelo horário, para não carregar a imagem (deferred) em cada runner da lista.
                "has_screenshot": screenshot_at is not None,
                # Segundos com o print igual (tela congelada); None quando não há print recente.
                "screen_frozen_seconds": screen_watch.frozen_seconds(runner.id, datetime.now(UTC)),
                "deleted_at": runner.deleted_at,
            }
        )

    def create(self, data: RunnerCreate):
        if self.repo.get_by_name(data.name):
            raise ConflictException("Já existe um runner com esse nome.")

        payload = data.model_dump(exclude={"config"})
        payload["uuid"] = str(uuid.uuid4())

        runner = self.repo.create(**payload)

        if data.config:
            self.repo.create_config(runner_id=runner.id, **data.config.model_dump())

        runner = self.repo.get_by_id(runner.id)
        return self._build_runner_read(runner)

    def list(
        self,
        skip: int = 0,
        limit: int = 100,
        enabled: bool | None = None,
        status: str | None = None,
        removed: bool = False,
    ):
        runners = self.repo.list_all(
            skip=skip, limit=limit, enabled=enabled, status=status, removed=removed
        )
        return [self._build_runner_read(runner) for runner in runners]

    def get(self, runner_id: int):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")
        return self._build_runner_read(runner)

    def update(self, runner_id: int, data: RunnerUpdate):
        return self._update_with_maintenance_guard(runner_id, data)

    def _update_with_maintenance_guard(self, runner_id: int, data: RunnerUpdate):
        before = self.repo.get_by_id(runner_id)
        was_in_maintenance = runner_in_maintenance(before) if before else False
        result = self._update_runner(runner_id, data)
        after = self.repo.get_by_id(runner_id)
        if after is not None and not was_in_maintenance and runner_in_maintenance(after):
            release_waiting_tasks_of_runner(self.db, after, reason="maquina_em_manutencao")
            self.db.commit()
        return result

    def _update_runner(self, runner_id: int, data: RunnerUpdate):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        update_data = data.model_dump(exclude_unset=True)

        if "name" in update_data and update_data["name"] != runner.name:
            if self.repo.get_by_name(update_data["name"]):
                raise ConflictException("Já existe um runner com esse nome.")

        updated_runner = self.repo.update(runner, **update_data)
        updated_runner = self.repo.get_by_id(updated_runner.id)
        return self._build_runner_read(updated_runner)

    def disable(self, runner_id: int):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        updated_runner = self.repo.disable(runner)
        updated_runner = self.repo.get_by_id(updated_runner.id)
        return self._build_runner_read(updated_runner)

    def remove(self, runner_id: int):
        """Remove o runner do painel (soft delete). Recusa se houver task em execução nele."""
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        if runner.deleted_at is None:
            if self.repo.count_executing_tasks(runner.id) > 0:
                raise ConflictException(
                    "Runner com task em execução. Aguarde terminar ou pare a task antes de remover."
                )
            self.repo.remove(runner)

        return self._build_runner_read(self.repo.get_by_id(runner_id))

    def get_config(self, runner_id: int):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        config = self.repo.get_config(runner_id)
        if not config:
            raise NotFoundException("Configuração do runner não encontrada.")
        return config

    def update_config(self, runner_id: int, data: RunnerConfigUpdate):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        config = self.repo.get_config(runner_id)
        if not config:
            raise NotFoundException("Configuração do runner não encontrada.")

        update_data = data.model_dump(exclude_unset=True)

        if "max_concurrency" in update_data and update_data["max_concurrency"] is not None:
            if update_data["max_concurrency"] < MIN_CONCURRENCY:
                raise ValidationException("max_concurrency deve ser maior ou igual a 1.")
            cap = concurrency_cap_for(runner)
            if update_data["max_concurrency"] > cap:
                raise ValidationException(f"max_concurrency deve ser menor ou igual a {cap}.")

        if "polling_interval" in update_data and update_data["polling_interval"] < 5:
            raise ValidationException("polling_interval deve ser maior ou igual a 5.")

        entering_maintenance = bool(update_data.get("maintenance_mode")) and not bool(config.maintenance_mode)
        updated = self.repo.update_config(config, **update_data)
        if entering_maintenance:
            # Out/2026: tasks já pré-vinculadas a esta máquina voltam para a fila na hora, para
            # outra máquina pegar; o que está em execução termina normalmente.
            release_waiting_tasks_of_runner(self.db, runner, reason="maquina_em_manutencao")
        return updated
    
    def _task_to_overview_item(self, task):
        execution_duration_seconds = None
        started_at = as_aware(task.started_at)
        finished_at = as_aware(task.finished_at)

        if started_at and finished_at:
            execution_duration_seconds = int((finished_at - started_at).total_seconds())
        elif started_at and str(task.status) == "TaskStatus.RUNNING":
            execution_duration_seconds = int((datetime.now(UTC) - started_at).total_seconds())
        elif started_at and getattr(task.status, "value", None) == "running":
            execution_duration_seconds = int((datetime.now(UTC) - started_at).total_seconds())

        return RunnerOverviewTaskItem(
            task_id=task.id,
            automation_id=task.automation_id,
            automation_name=task.automation.name if task.automation else None,
            status=task.status,
            started_at=task.started_at,
            finished_at=task.finished_at,
            created_at=task.created_at,
            execution_duration_seconds=execution_duration_seconds,
            final_message=task.final_message,
        )

    def get_overview(
        self,
        runner_id: int,
        date_from=None,
        date_to=None,
        status=None,
        automation_id: int | None = None,
    ):
        runner = self.repo.get_by_id(runner_id)
        if not runner:
            raise NotFoundException("Runner não encontrado.")

        counts = self.repo.get_runner_task_counts(
            runner_id=runner_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
            automation_id=automation_id,
        )

        linked_bots = self.repo.list_linked_bots(runner_id)
        running_tasks = self.repo.list_running_tasks(
            runner_id=runner_id,
            automation_id=automation_id,
        )
        recent_tasks = self.repo.list_recent_tasks(
            runner_id=runner_id,
            limit=10,
            date_from=date_from,
            date_to=date_to,
            status=status,
            automation_id=automation_id,
        )
        last_task = self.repo.get_last_execution_task(
            runner_id=runner_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
            automation_id=automation_id,
        )
        oldest_waiting = self.repo.get_oldest_waiting_task(
            runner_id=runner_id,
            automation_id=automation_id,
        )

        execution_seconds = self.repo.get_total_execution_seconds(
            runner_id=runner_id,
            date_from=date_from,
            date_to=date_to,
            status=status,
            automation_id=automation_id,
        )

        now = datetime.now(UTC)

        created_at = as_aware(runner.created_at) or now
        if date_from is not None:
            registered_base = date_from if date_from > created_at else created_at
        else:
            registered_base = created_at

        if date_to is not None:
            utilization_end = date_to
        else:
            utilization_end = now

        registered_seconds = max(0, int((utilization_end - registered_base).total_seconds()))
        utilization_percent = 0.0

        if registered_seconds > 0:
            utilization_percent = round((execution_seconds / registered_seconds) * 100, 2)

        # Últimas 24 h, igual ao Dashboard (período "1d"): o mesmo número nas duas telas.
        window_from = now - timedelta(hours=24)
        execution_seconds_24h = 0
        utilization_percent_24h = 0.0
        try:
            execution_seconds_24h = self.repo.get_total_execution_seconds(runner_id=runner_id, date_from=window_from)
            window_base = window_from if window_from > created_at else created_at
            window_seconds = int((now - window_base).total_seconds())
            if window_seconds > 0:
                utilization_percent_24h = round((execution_seconds_24h / window_seconds) * 100, 2)
        except Exception:  # noqa: BLE001 - número extra: nunca derruba a visão da máquina
            logger.exception("Não consegui calcular a utilização das últimas 24 h da máquina %s", runner_id)

        oldest_waiting_seconds = None
        if oldest_waiting and oldest_waiting.created_at:
            oldest_waiting_seconds = int((now - oldest_waiting.created_at).total_seconds())

        summary = RunnerOverviewSummary(
            linked_bots_count=len(linked_bots),
            running_tasks_count=counts["running_tasks_count"],
            waiting_tasks_count=counts["waiting_tasks_count"],
            scheduled_tasks_count=counts["scheduled_tasks_count"],
            ready_tasks_count=counts["ready_tasks_count"],
            stop_requested_tasks_count=counts["stop_requested_tasks_count"],
            finished_tasks_count=counts["finished_tasks_count"],
            error_tasks_count=counts["error_tasks_count"],
            timeout_tasks_count=counts["timeout_tasks_count"],
            canceled_tasks_count=counts["canceled_tasks_count"],
            forced_stop_tasks_count=counts["forced_stop_tasks_count"],
            executed_total_count=(
                counts["finished_tasks_count"]
                + counts["error_tasks_count"]
                + counts["timeout_tasks_count"]
                + counts["canceled_tasks_count"]
                + counts["forced_stop_tasks_count"]
            ),
            success_total_count=counts["finished_tasks_count"],
            error_total_count=(
                counts["error_tasks_count"]
                + counts["timeout_tasks_count"]
                + counts["forced_stop_tasks_count"]
            ),
        )

        return RunnerOverviewResponse(
            runner=RunnerOverviewRunnerInfo(
                id=runner.id,
                uuid=runner.uuid,
                name=runner.name,
                label=runner.label,
                host_name=runner.host_name,
                ip=runner.ip,
                os_name=runner.os_name,
                os_version=runner.os_version,
                cpu_arch=runner.cpu_arch,
                memory_total=runner.memory_total,
                access_remote=runner.access_remote,
                enabled=runner.enabled,
                status=getattr(self._build_runner_read(runner), "status"),
                login_user=runner.login_user,
                os_user=runner.os_user,
                created_at=runner.created_at,
                updated_at=runner.updated_at,
                last_heartbeat=runner.last_heartbeat,
            ),
            summary=summary,
            utilization=RunnerOverviewUtilization(
                registered_seconds=registered_seconds,
                execution_seconds=execution_seconds,
                utilization_percent=utilization_percent,
                execution_seconds_24h=execution_seconds_24h,
                utilization_percent_24h=utilization_percent_24h,
            ),
            queue=RunnerOverviewQueue(
                waiting_tasks_count=counts["waiting_tasks_count"],
                oldest_waiting_task_id=oldest_waiting.id if oldest_waiting else None,
                oldest_waiting_automation_name=oldest_waiting.automation.name if oldest_waiting and oldest_waiting.automation else None,
                oldest_waiting_since=oldest_waiting.created_at if oldest_waiting else None,
                oldest_waiting_seconds=oldest_waiting_seconds,
            ),
            last_execution=RunnerOverviewLastExecution(
                task_id=last_task.id if last_task else None,
                automation_id=last_task.automation_id if last_task else None,
                automation_name=last_task.automation.name if last_task and last_task.automation else None,
                status=last_task.status if last_task else None,
                started_at=last_task.started_at if last_task else None,
                finished_at=last_task.finished_at if last_task else None,
                execution_duration_seconds=self._task_to_overview_item(last_task).execution_duration_seconds if last_task else None,
                final_message=last_task.final_message if last_task else None,
            ),
            linked_bots=[
                RunnerOverviewLinkedBot(
                    bot_id=item["bot_id"],
                    bot_name=item["bot_name"],
                )
                for item in linked_bots
            ],
            running_tasks=[self._task_to_overview_item(task) for task in running_tasks],
            recent_tasks=[self._task_to_overview_item(task) for task in recent_tasks],
        )

    def list_overview(
        self,
        skip: int = 0,
        limit: int = 100,
        enabled: bool | None = None,
        status: str | None = None,
        date_from=None,
        date_to=None,
        task_status=None,
        automation_id: int | None = None,
    ):
        runners = self.repo.list_all(skip=skip, limit=limit, enabled=enabled, status=status)

        now = datetime.now(UTC)
        items = []
        for runner in runners:
            # Versão enxuta do get_overview: só o que a listagem mostra
            # (evita ~10 queries por runner e a carga de listas de tasks).
            counts = self.repo.get_runner_task_counts(
                runner_id=runner.id,
                date_from=date_from,
                date_to=date_to,
                status=task_status,
                automation_id=automation_id,
            )
            linked_bots_count = self.repo.count_linked_bots(runner.id)
            last_task = self.repo.get_last_execution_task(
                runner_id=runner.id,
                date_from=date_from,
                date_to=date_to,
                status=task_status,
                automation_id=automation_id,
            )
            execution_seconds = self.repo.get_total_execution_seconds(
                runner_id=runner.id,
                date_from=date_from,
                date_to=date_to,
                status=task_status,
                automation_id=automation_id,
            )

            registered_base = as_aware(runner.created_at) or now
            if date_from is not None and date_from > registered_base:
                registered_base = date_from
            utilization_end = date_to if date_to is not None else now
            registered_seconds = max(0, int((utilization_end - registered_base).total_seconds()))
            utilization_percent = (
                round((execution_seconds / registered_seconds) * 100, 2) if registered_seconds > 0 else 0.0
            )

            executed_total = (
                counts["finished_tasks_count"]
                + counts["error_tasks_count"]
                + counts["timeout_tasks_count"]
                + counts["canceled_tasks_count"]
                + counts["forced_stop_tasks_count"]
            )
            error_total = (
                counts["error_tasks_count"]
                + counts["timeout_tasks_count"]
                + counts["forced_stop_tasks_count"]
            )

            display_status = runner.status
            if runner_in_maintenance(runner):
                display_status = "maintenance"
            elif counts["running_tasks_count"] > 0:
                display_status = "busy"
            elif runner.status == "busy":
                display_status = "online"

            items.append(
                RunnerOverviewListItem(
                    runner_id=runner.id,
                    runner_name=runner.name,
                    runner_label=runner.label,
                    status=display_status,
                    enabled=runner.enabled,
                    linked_bots_count=linked_bots_count,
                    running_tasks_count=counts["running_tasks_count"],
                    waiting_tasks_count=counts["waiting_tasks_count"],
                    executed_total_count=executed_total,
                    success_total_count=counts["finished_tasks_count"],
                    error_total_count=error_total,
                    utilization_percent=utilization_percent,
                    last_execution_at=last_task.started_at if last_task else None,
                    last_execution_status=last_task.status if last_task else None,
                )
            )

        return RunnerOverviewListResponse(items=items, total=len(items))
