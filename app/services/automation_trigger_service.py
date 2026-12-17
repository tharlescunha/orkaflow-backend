import json
import logging
from datetime import UTC, datetime
from typing import Any

from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import ExecutionMode, TaskLogLevel, TaskLogSource, TaskStatus
from app.models.automation import Automation
from app.models.task import Task
from app.repositories.automation_success_trigger_repository import (
    AutomationSuccessTriggerRepository,
)
from app.repositories.task_log_repository import TaskLogRepository
from app.repositories.task_repository import OpenTaskAlreadyExists, TaskRepository

logger = logging.getLogger(__name__)

# Profundidade máxima de uma cadeia de gatilhos (pai -> filho -> neto ...).
MAX_CHAIN_DEPTH = 25


class AutomationTriggerService:
    def __init__(self, db: Session):
        self.db = db
        self.task_repository = TaskRepository(db)
        self.task_log_repository = TaskLogRepository(db)

    def create_success_followups(self, parent_task: Task) -> list[Task]:
        """Cria as tasks encadeadas. Qualquer erro aqui fica no log da task pai e não derruba
        o fechamento da task (antes um erro no gatilho desfazia o próprio FINISHED do robô)."""
        if parent_task.status != TaskStatus.FINISHED:
            return []
        # Os chamadores gravam (commit) o FINISHED ANTES de chamar aqui. Transação própria, sem savepoint: o SQL Server
        # pode cancelar a transação inteira num erro (ex.: consulta que estoura o tempo), e aí o savepoint some junto.
        parent_id = parent_task.id
        try:
            created = self._create_success_followups(parent_task)
            self.db.commit()
            return created
        except Exception as exc:  # noqa: BLE001
            detail = self._error_detail(exc)
            logger.exception("Gatilho de sucesso falhou para task #%s: %s", parent_id, detail)
            try:
                self.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._log_parent_warning(parent_task, f"Gatilho de sucesso falhou e foi ignorado: {detail}")
                self.db.commit()
            except Exception:  # noqa: BLE001
                try:
                    self.db.rollback()
                except Exception:  # noqa: BLE001
                    pass
                logger.warning("Nao foi possivel registrar o aviso do gatilho na task #%s", parent_id)
            return []

    @staticmethod
    def _error_detail(exc: BaseException) -> str:
        """Mensagem com a causa de verdade: num erro de rollback o que importa é o erro que veio antes."""
        parts = [str(getattr(exc, "orig", None) or exc)]
        context = exc.__context__
        depth = 0
        while context is not None and depth < 3:
            text = str(getattr(context, "orig", None) or context)
            if text and text not in parts:
                parts.append(f"causa: {text}")
            context = context.__context__
            depth += 1
        return " | ".join(parts)[:900]

    def _create_success_followups(self, parent_task: Task) -> list[Task]:

        triggers = list(
            AutomationSuccessTriggerRepository.list_for_source(
                self.db,
                parent_task.automation_id,
                active=True,
            )
        )

        workflow_requests = self._parse_result_workflow(parent_task)
        if not triggers and workflow_requests is None:
            return []

        requests_by_target: dict[int, dict[str, Any]] | None = None

        if workflow_requests is not None:
            # Out/2026 (maestro.next_automation): o robô pode pedir pelo nome e não precisa de gatilho
            # cadastrado, desde que a automação seja ativa e do mesmo repositório (área) da
            # automação que terminou. Fora disso, o pedido é ignorado com aviso na task.
            requests_by_target = {}
            for item in workflow_requests:
                target_id = self._resolve_workflow_target(parent_task, item)
                if target_id is not None:
                    requests_by_target[target_id] = item

            triggers_by_target = {trigger.target_automation_id: trigger for trigger in triggers}
            selected = []
            for target_id in requests_by_target:
                trigger = triggers_by_target.get(target_id)
                if trigger is None:
                    trigger = SimpleNamespace(
                        id=None,
                        source_automation_id=parent_task.automation_id,
                        target_automation_id=target_id,
                        priority_override=None,
                        inherit_parent_parameters=False,
                    )
                selected.append(trigger)
            triggers = selected

        created_tasks: list[Task] = []
        for trigger in triggers:
            extra_parameters = None
            if requests_by_target is not None:
                extra_parameters = requests_by_target.get(
                    trigger.target_automation_id,
                    {},
                ).get("parameters")

            child_task = self._create_followup_task(
                parent_task=parent_task,
                trigger=trigger,
                extra_parameters=extra_parameters,
            )
            if child_task:
                created_tasks.append(child_task)

        return created_tasks

    def _create_followup_task(
        self,
        *,
        parent_task: Task,
        trigger,
        extra_parameters: dict[str, Any] | None,
    ) -> Task | None:
        target_automation = self.task_repository.get_automation_by_id(
            trigger.target_automation_id
        )
        if not target_automation or not target_automation.active:
            self._log_parent_warning(
                parent_task,
                f"Gatilho de sucesso ignorado: automacao destino #{trigger.target_automation_id} inativa ou inexistente.",
            )
            return None

        bot = target_automation.bot
        if not bot or not bot.active:
            self._log_parent_warning(
                parent_task,
                f"Gatilho de sucesso ignorado: bot da automacao #{target_automation.id} inativo ou inexistente.",
            )
            return None

        if self._target_in_ancestry(parent_task, target_automation.id):
            self._log_parent_warning(
                parent_task,
                f"Gatilho de sucesso ignorado: automacao #{target_automation.id} ja esta na cadeia desta execucao "
                "(ciclo A -> B -> A). Revise os gatilhos.",
            )
            return None

        existing_child = self.task_repository.get_child_task_for_parent_and_automation(
            parent_task.id,
            target_automation.id,
        )
        if existing_child:
            return None

        existing_open_target = self.task_repository.get_open_task_for_automation(
            target_automation.id,
            lock=False,
        )
        if existing_open_target:
            self._log_parent_warning(
                parent_task,
                "Gatilho de sucesso aguardando: automacao destino "
                f"#{target_automation.id} ja possui task aberta #{existing_open_target.id}.",
            )
            return None

        latest_bot_version = self.task_repository.get_latest_bot_version_for_bot(
            target_automation.bot_id
        )
        if not latest_bot_version:
            self._log_parent_warning(
                parent_task,
                f"Gatilho de sucesso ignorado: automacao #{target_automation.id} sem bot version disponivel.",
            )
            return None

        parameters = self._build_child_parameters(
            parent_task,
            target_automation.id,
            trigger,
            extra_parameters=extra_parameters,
        )
        if parameters is None:
            return None

        now = datetime.now(UTC)
        try:
            child_task = self.task_repository.create_guarded(
                {
                    "automation_id": target_automation.id,
                    "bot_version_id": latest_bot_version.id,
                    "runner_id": None,
                    "created_by": None,
                    "schedule_id": None,
                    "parent_task_id": parent_task.id,
                    "priority": trigger.priority_override or target_automation.default_priority,
                    "status": TaskStatus.WAITING,
                    "requested_start_at": None,
                    "timeout_seconds": bot.timeout_default or 3600,
                    "execution_mode": ExecutionMode.TRIGGER,
                    "correlation_id": parent_task.correlation_id,
                    "queue_name": parent_task.queue_name,
                    "inactivity_timeout_seconds": parent_task.inactivity_timeout_seconds,
                    "last_update_at": now,
                    "created_at": now,
                }
            )
        except OpenTaskAlreadyExists:
            # Corrida: outra criação ganhou entre a conferência e o INSERT (quem decide é o índice único).
            existing_open_target = self.task_repository.get_open_task_for_automation(
                target_automation.id,
                lock=False,
            )
            detail = f" #{existing_open_target.id}" if existing_open_target is not None else ""
            self._log_parent_warning(
                parent_task,
                "Gatilho de sucesso aguardando: automacao destino "
                f"#{target_automation.id} ja possui task aberta{detail}.",
            )
            return None

        if parameters:
            self.task_repository.create_parameters_bulk(child_task.id, parameters)

        self._log_parent_info(
            parent_task,
            f"Gatilho de sucesso criou task #{child_task.id} para automacao #{target_automation.id}.",
        )
        return child_task

    def _target_in_ancestry(self, parent_task: Task, target_automation_id: int) -> bool:
        """Sobe a cadeia pai -> avô -> ... (até MAX_CHAIN_DEPTH) e diz se o destino já rodou nela."""
        current: Task | None = parent_task
        depth = 0
        while current is not None and depth < MAX_CHAIN_DEPTH:
            if current.automation_id == target_automation_id:
                return True
            if not current.parent_task_id:
                return False
            current = self.db.get(Task, current.parent_task_id)
            depth += 1
        # Cadeia longa demais também é tratada como ciclo: ninguém encadeia 25 automações de propósito.
        return current is not None

    def _resolve_workflow_target(self, parent_task: Task, item: dict[str, Any]) -> int | None:
        """Id da automação pedida pelo robô (por id ou por nome), ou None (com aviso) se não pode."""
        parent_automation = getattr(parent_task, "automation", None)
        if parent_automation is None:
            parent_automation = self.task_repository.get_automation_by_id(parent_task.automation_id)
        repository_id = getattr(parent_automation, "repository_id", None)

        target = None
        name = item.get("automation")
        if isinstance(name, str) and name.strip():
            stmt = (
                select(Automation)
                .where(Automation.repository_id == repository_id)
                .where((Automation.name == name.strip()) | (Automation.label == name.strip()))
                .order_by(Automation.active.desc(), Automation.id.asc())
            )
            target = self.db.execute(stmt).scalars().first()
            if target is None:
                self._log_parent_warning(
                    parent_task,
                    f"Proximo robo ignorado: nenhuma automacao chamada '{name.strip()}' no mesmo repositorio.",
                )
                return None
        elif isinstance(item.get("automation_id"), int):
            target = self.task_repository.get_automation_by_id(item["automation_id"])
            if target is None:
                self._log_parent_warning(parent_task, f"Proximo robo ignorado: automacao #{item['automation_id']} nao existe.")
                return None
            if target.repository_id != repository_id:
                self._log_parent_warning(
                    parent_task,
                    f"Proximo robo ignorado: automacao #{target.id} e de outro repositorio.",
                )
                return None
        else:
            return None

        if not target.active:
            self._log_parent_warning(parent_task, f"Proximo robo ignorado: automacao #{target.id} esta inativa.")
            return None
        return target.id

    def _parse_result_workflow(self, parent_task: Task) -> list[dict[str, Any]] | None:
        raw_result = (parent_task.result_json or "").strip()
        if not raw_result:
            return None

        try:
            result = json.loads(raw_result)
        except Exception:
            self._log_parent_warning(parent_task, "result_json invalido; workflow dinamico ignorado (gatilhos fixos mantidos).")
            return None

        if not isinstance(result, dict):
            self._log_parent_warning(parent_task, "result_json precisa ser objeto JSON; workflow dinamico ignorado (gatilhos fixos mantidos).")
            return None

        workflow = result.get("orkaflow")
        if workflow is None:
            workflow = result.get("workflow")

        if not isinstance(workflow, dict):
            return None

        raw_items = (
            workflow.get("next_automations")
            or workflow.get("trigger_automations")
            or workflow.get("next_automation_ids")
        )

        if raw_items is None:
            return None

        if not isinstance(raw_items, list):
            self._log_parent_warning(parent_task, "Lista de proximas automacoes invalida no result_json.")
            return []

        parsed_items: list[dict[str, Any]] = []
        for item in raw_items:
            if isinstance(item, int):
                parsed_items.append({"automation_id": item, "parameters": None})
                continue

            if not isinstance(item, dict):
                self._log_parent_warning(parent_task, "Item de workflow invalido no result_json; item ignorado.")
                continue

            automation_id = item.get("automation_id")
            automation_name = item.get("automation")
            if not isinstance(automation_id, int) and not (isinstance(automation_name, str) and automation_name.strip()):
                self._log_parent_warning(parent_task, "Item de workflow sem automation_id numerico nem automation (nome); item ignorado.")
                continue

            parameters = item.get("parameters")
            if parameters is not None and not isinstance(parameters, dict):
                self._log_parent_warning(parent_task, "Parametros de workflow precisam ser objeto JSON; parametros ignorados.")
                parameters = None

            parsed_items.append(
                {
                    "automation_id": automation_id if isinstance(automation_id, int) else None,
                    "automation": automation_name.strip() if isinstance(automation_name, str) else None,
                    "parameters": parameters,
                }
            )

        return parsed_items

    def _build_child_parameters(
        self,
        parent_task: Task,
        target_automation_id: int,
        trigger,
        *,
        extra_parameters: dict[str, Any] | None,
    ):
        target_automation = self.task_repository.get_automation_by_id(target_automation_id)
        target_parameters = self.task_repository.get_automation_parameters(target_automation_id)
        final_parameters_by_name: dict[str, dict] = {}

        if trigger.inherit_parent_parameters:
            for parent_param in self.task_repository.get_parameters(parent_task.id):
                final_parameters_by_name[parent_param.parameter_name] = {
                    "parameter_name": parent_param.parameter_name,
                    "parameter_value": parent_param.parameter_value,
                    "is_secret": parent_param.is_secret,
                    "resolved_from_credential_item_id": parent_param.resolved_from_credential_item_id,
                }

        if extra_parameters:
            # Padrões de execução da automação destino < herdados do pai < o que o robô passou.
            # (Antes, qualquer parâmetro passado pelo robô descartava os padrões da automação.)
            runtime_parameters: dict[str, Any] = {}
            default_runtime = getattr(target_automation, "default_runtime_parameters_json", None)
            if isinstance(default_runtime, dict):
                runtime_parameters.update(default_runtime)
            runtime_parameters.update(self._load_runtime_parameters(final_parameters_by_name))
            runtime_parameters.update(extra_parameters)
            final_parameters_by_name["runtime_parameters_json"] = {
                "parameter_name": "runtime_parameters_json",
                "parameter_value": json.dumps(runtime_parameters, ensure_ascii=False),
                "is_secret": False,
                "resolved_from_credential_item_id": None,
            }

        # Aplica defaults da automação destino para parâmetros ainda ausentes
        if target_automation is not None:
            if "parameters_json" not in final_parameters_by_name:
                default_params = getattr(target_automation, "default_parameters_json", None)
                if isinstance(default_params, dict) and default_params:
                    final_parameters_by_name["parameters_json"] = {
                        "parameter_name": "parameters_json",
                        "parameter_value": json.dumps(default_params, ensure_ascii=False),
                        "is_secret": False,
                        "resolved_from_credential_item_id": None,
                    }

            if "runtime_parameters_json" not in final_parameters_by_name:
                default_runtime = getattr(target_automation, "default_runtime_parameters_json", None)
                if isinstance(default_runtime, dict) and default_runtime:
                    final_parameters_by_name["runtime_parameters_json"] = {
                        "parameter_name": "runtime_parameters_json",
                        "parameter_value": json.dumps(default_runtime, ensure_ascii=False),
                        "is_secret": False,
                        "resolved_from_credential_item_id": None,
                    }

        for target_param in target_parameters:
            if (
                target_param.name not in final_parameters_by_name
                and getattr(target_param, "default_value", None) not in (None, "")
            ):
                final_parameters_by_name[target_param.name] = {
                    "parameter_name": target_param.name,
                    "parameter_value": target_param.default_value,
                    "is_secret": False,
                    "resolved_from_credential_item_id": None,
                }

        runtime_parameters = self._load_runtime_parameters(final_parameters_by_name)
        missing_required = [
            target_param.name
            for target_param in target_parameters
            if getattr(target_param, "required", False)
            and target_param.name not in final_parameters_by_name
            and target_param.name not in runtime_parameters
        ]
        if missing_required:
            self._log_parent_warning(
                parent_task,
                "Gatilho de sucesso ignorado: automacao destino exige parametros sem valor: "
                + ", ".join(missing_required),
            )
            return None

        return list(final_parameters_by_name.values())

    def _load_runtime_parameters(self, parameters_by_name: dict[str, dict]) -> dict[str, Any]:
        runtime_param = parameters_by_name.get("runtime_parameters_json")
        if not runtime_param:
            return {}

        raw_value = runtime_param.get("parameter_value")
        if not raw_value:
            return {}

        try:
            parsed_value = json.loads(raw_value)
        except Exception:
            return {}

        return parsed_value if isinstance(parsed_value, dict) else {}

    def _log_parent_info(self, parent_task: Task, message: str) -> None:
        self._log_parent(parent_task, TaskLogLevel.INFO, message)

    def _log_parent_warning(self, parent_task: Task, message: str) -> None:
        self._log_parent(parent_task, TaskLogLevel.WARNING, message)

    def _log_parent(self, parent_task: Task, level: TaskLogLevel, message: str) -> None:
        self.task_log_repository.create(
            {
                "task_id": parent_task.id,
                "level": level,
                "message": message,
                "source": TaskLogSource.BACKEND,
                "runner_id": parent_task.runner_id,
                "event_code": "success_trigger",
            }
        )
