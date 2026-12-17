from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Select, and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.domain.enums import TaskStatus
from app.models.automation import Automation
from app.models.automation_exclusive_group import (
    AutomationExclusiveGroup,
    AutomationExclusiveGroupMember,
)
from app.models.automation_runner import AutomationRunner
from app.models.bot import Bot
from app.models.bot_version import BotVersion
from app.models.lock import Lock
from app.models.runner import Runner
from app.models.task import Task
from app.models.task_parameter import TaskParameter


OPEN_TASK_INDEX = "uq_tasks_one_open_per_automation"


class OpenTaskAlreadyExists(Exception):
    """O banco recusou criar a task porque a automação já tem uma task aberta (índice único)."""


def _is_open_task_violation(exc: IntegrityError) -> bool:
    """Só o índice de "uma task aberta por automação". SQL Server cita o nome do índice; o SQLite dos testes, a coluna."""
    text = str(getattr(exc, "orig", exc))
    return OPEN_TASK_INDEX in text or "tasks.automation_id" in text


class TaskRepository:
    def __init__(self, db: Session):
        self.db = db

    def _detail_query(self) -> Select[tuple[Task]]:
        return (
            select(Task)
            .options(
                selectinload(Task.parameters),
                selectinload(Task.automation),
                selectinload(Task.runner).selectinload(Runner.config),
                selectinload(Task.bot_version),
                selectinload(Task.created_by_user),
                selectinload(Task.schedule),
                selectinload(Task.telemetry),
            )
        )

    def _list_query(self) -> Select[tuple[Task]]:
        return (
            select(Task)
            .options(
                selectinload(Task.automation),
                selectinload(Task.runner),
                selectinload(Task.bot_version),
                selectinload(Task.created_by_user),
            )
        )

    def get_by_id(self, task_id: int) -> Task | None:
        stmt = self._detail_query().where(Task.id == task_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def list_all(
        self,
        *,
        skip: int = 0,
        limit: int = 100,
        statuses: list[TaskStatus] | None = None,
        status: TaskStatus | None = None,
        automation_ids: list[int] | None = None,
        runner_ids: list[int] | None = None,
        created_by: int | None = None,
        is_test: bool | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> tuple[Sequence[Task], int]:

        # compatibilidade com código antigo
        if status and not statuses:
            statuses = [status]

        stmt = self._list_query()
        count_stmt = select(func.count(Task.id))

        if statuses:
            stmt = stmt.where(Task.status.in_(statuses))
            count_stmt = count_stmt.where(Task.status.in_(statuses))

        if automation_ids:
            stmt = stmt.where(Task.automation_id.in_(automation_ids))
            count_stmt = count_stmt.where(Task.automation_id.in_(automation_ids))

        if runner_ids:
            stmt = stmt.where(Task.runner_id.in_(runner_ids))
            count_stmt = count_stmt.where(Task.runner_id.in_(runner_ids))

        if created_by is not None:
            stmt = stmt.where(Task.created_by == created_by)
            count_stmt = count_stmt.where(Task.created_by == created_by)

        if is_test is not None:
            stmt = stmt.where(Task.is_test == is_test)
            count_stmt = count_stmt.where(Task.is_test == is_test)

        # Período pela data de criação (coluna indexada): inclui as tasks que ainda não começaram.
        if created_from is not None:
            stmt = stmt.where(Task.created_at >= created_from)
            count_stmt = count_stmt.where(Task.created_at >= created_from)

        if created_to is not None:
            stmt = stmt.where(Task.created_at <= created_to)
            count_stmt = count_stmt.where(Task.created_at <= created_to)

        stmt = stmt.order_by(Task.id.desc()).offset(skip).limit(limit)

        items = self.db.execute(stmt).scalars().all()
        total = self.db.execute(count_stmt).scalar_one()

        return items, total

    def list_active_automation_options(self) -> Sequence[Automation]:
        stmt = (
            select(Automation)
            .where(Automation.active == True)
            .order_by(Automation.name.asc())
        )
        return self.db.execute(stmt).scalars().all()

    def list_active_runner_options(self) -> Sequence[Runner]:
        stmt = (
            select(Runner)
            .where(Runner.enabled == True)
            .where(Runner.deleted_at.is_(None))
            .order_by(Runner.name.asc())
        )
        return self.db.execute(stmt).scalars().all()

    def create(self, data: dict) -> Task:
        task = Task(**data)
        self.db.add(task)
        self.db.flush()
        self.db.refresh(task)
        return task

    def create_guarded(self, data: dict) -> Task:
        """Cria a task dentro de um savepoint. Sem a trava na conferência, quem decide a corrida é o índice único
        `uq_tasks_one_open_per_automation`: se ele recusar, levanta OpenTaskAlreadyExists (o chamador responde como
        sempre respondeu a "já existe task aberta"). Qualquer outro erro de integridade é relançado."""
        try:
            with self.db.begin_nested():
                return self.create(data)
        except IntegrityError as exc:
            if _is_open_task_violation(exc):
                raise OpenTaskAlreadyExists() from exc
            raise

    def update(self, task: Task, data: dict) -> Task:
        for field, value in data.items():
            setattr(task, field, value)

        self.db.add(task)
        self.db.flush()
        self.db.refresh(task)
        return task

    def create_parameter(self, data: dict) -> TaskParameter:
        parameter = TaskParameter(**data)
        self.db.add(parameter)
        self.db.flush()
        self.db.refresh(parameter)
        return parameter

    def create_parameters_bulk(self, task_id: int, parameters: list[dict]) -> list[TaskParameter]:
        created: list[TaskParameter] = []

        for param in parameters:
            payload = dict(param)
            payload["task_id"] = task_id
            created.append(self.create_parameter(payload))

        return created

    def get_parameters(self, task_id: int) -> Sequence[TaskParameter]:
        stmt = (
            select(TaskParameter)
            .where(TaskParameter.task_id == task_id)
            .order_by(TaskParameter.id.asc())
        )
        return self.db.execute(stmt).scalars().all()

    def get_automation_by_id(self, automation_id: int) -> Automation | None:
        stmt = select(Automation).where(Automation.id == automation_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_child_task_for_parent_and_automation(
        self,
        parent_task_id: int,
        automation_id: int,
    ) -> Task | None:
        stmt = (
            select(Task)
            .where(Task.parent_task_id == parent_task_id)
            .where(Task.automation_id == automation_id)
            .order_by(Task.id.desc())
        )
        return self.db.execute(stmt).scalars().first()

    def get_latest_bot_version_for_bot(self, bot_id: int) -> BotVersion | None:
        """Versão que deve ser usada pelo bot: a ativa mais recente; senão a última criada.

        Usada tanto na criação de tasks quanto no sync do worker (mesma versão).
        A versão fixada por "Release" (bots.pinned_version_id) tem prioridade.
        """
        bot = self.db.get(Bot, bot_id)
        if bot is not None and bot.pinned_version_id is not None:
            pinned = self.db.get(BotVersion, bot.pinned_version_id)
            if pinned is not None and pinned.bot_id == bot_id:
                return pinned

        active_stmt = (
            select(BotVersion)
            .where(BotVersion.bot_id == bot_id)
            .where(BotVersion.is_active == True)
            .order_by(BotVersion.id.desc())
        )
        active = self.db.execute(active_stmt).scalars().first()
        if active:
            return active

        stmt = (
            select(BotVersion)
            .where(BotVersion.bot_id == bot_id)
            .order_by(BotVersion.id.desc())
        )
        return self.db.execute(stmt).scalars().first()

    def get_automation_parameters(self, automation_id: int):
        from app.models.automation_parameter import AutomationParameter

        stmt = (
            select(AutomationParameter)
            .where(AutomationParameter.automation_id == automation_id)
            .order_by(AutomationParameter.order_index.asc(), AutomationParameter.id.asc())
        )
        return self.db.execute(stmt).scalars().all()

    def automation_has_runner_link(self, automation_id: int, runner_id: int) -> bool:
        stmt = select(AutomationRunner).where(
            AutomationRunner.automation_id == automation_id,
            AutomationRunner.runner_id == runner_id,
        )
        return self.db.execute(stmt).scalar_one_or_none() is not None

    def list_children(self, task_id: int, *, limit: int = 50) -> Sequence[Task]:
        """Tasks criadas a partir desta (gatilho de sucesso, retentativa, encadeamento via API)."""
        stmt = (
            select(Task)
            .options(selectinload(Task.automation))
            .where(Task.parent_task_id == task_id)
            .order_by(Task.id.asc())
            .limit(limit)
        )
        return self.db.execute(stmt).scalars().all()

    def get_open_task_for_automation(
        self,
        automation_id: int,
        exclude_task_id: int | None = None,
        *,
        lock: bool = True,
    ) -> Task | None:
        """Task aberta da automação. `lock=False` é leitura sem trava (só para informar, nunca para decidir)."""
        open_statuses = (
            TaskStatus.WAITING,
            TaskStatus.SCHEDULED,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.STOP_REQUESTED,
        )

        stmt = (
            select(Task)
            .where(Task.automation_id == automation_id)
            .where(Task.status.in_(open_statuses))
            .order_by(Task.id.desc())
        )
        if lock:
            stmt = stmt.with_hint(Task, "WITH (UPDLOCK, ROWLOCK, HOLDLOCK)", "mssql")
        if exclude_task_id is not None:
            stmt = stmt.where(Task.id != exclude_task_id)

        return self.db.execute(stmt).scalars().first()

    def get_reserved_task_for_exclusive_groups(
        self,
        automation_id: int,
        exclude_task_id: int | None = None,
        *,
        lock: bool = True,
    ) -> Task | None:
        """Task reservada no mesmo grupo exclusivo. `lock=False` é leitura sem trava (só para informar)."""
        reserved_statuses = (
            TaskStatus.WAITING,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.STOP_REQUESTED,
        )

        group_ids_stmt = (
            select(AutomationExclusiveGroupMember.group_id)
            .join(
                AutomationExclusiveGroup,
                AutomationExclusiveGroup.id == AutomationExclusiveGroupMember.group_id,
            )
            .where(AutomationExclusiveGroupMember.automation_id == automation_id)
            .where(AutomationExclusiveGroup.active == True)
        )
        group_ids = list(self.db.execute(group_ids_stmt).scalars().all())
        if not group_ids:
            return None

        stmt = (
            select(Task)
            .join(
                AutomationExclusiveGroupMember,
                AutomationExclusiveGroupMember.automation_id == Task.automation_id,
            )
            .where(AutomationExclusiveGroupMember.group_id.in_(group_ids))
            .where(Task.status.in_(reserved_statuses))
            .where(Task.runner_id.is_not(None))
            .order_by(Task.id.desc())
        )
        if lock:
            stmt = stmt.with_hint(Task, "WITH (UPDLOCK, ROWLOCK, HOLDLOCK)", "mssql")
        if exclude_task_id is not None:
            stmt = stmt.where(Task.id != exclude_task_id)

        return self.db.execute(stmt).scalars().first()

    def has_active_lock_for_exclusive_groups(self, automation_id: int, *, lock: bool = True) -> bool:
        """Grupo exclusivo com lock ativo. `lock=False` é leitura sem trava (só para informar)."""
        group_ids_stmt = (
            select(AutomationExclusiveGroupMember.group_id)
            .join(
                AutomationExclusiveGroup,
                AutomationExclusiveGroup.id == AutomationExclusiveGroupMember.group_id,
            )
            .where(AutomationExclusiveGroupMember.automation_id == automation_id)
            .where(AutomationExclusiveGroup.active == True)
        )
        group_ids = list(self.db.execute(group_ids_stmt).scalars().all())
        if not group_ids:
            return False

        lock_keys = [f"exclusive_group:{group_id}" for group_id in group_ids]
        stmt = (
            select(Lock.id)
            .where(Lock.lock_key.in_(lock_keys))
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
            .limit(1)
        )
        if lock:
            stmt = stmt.with_hint(Lock, "WITH (UPDLOCK, ROWLOCK, HOLDLOCK)", "mssql")
        return self.db.execute(stmt).scalar_one_or_none() is not None

    def count_active_for_runner(self, runner_id: int) -> int:
        active_statuses = (
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.STOP_REQUESTED,
        )

        stmt = (
            select(func.count(Task.id))
            .where(Task.runner_id == runner_id)
            .where(Task.status.in_(active_statuses))
        )
        return int(self.db.execute(stmt).scalar_one())

    def count_open_for_runner(self, runner_id: int) -> int:
        """
        Conta tasks abertas vinculadas ao runner.

        Essa contagem é usada pelo dispatcher para impedir fila interna no runner.

        Inclui WAITING porque o dispatcher pré-vincula a task ao runner
        e ela continua WAITING até o WorkerService.claim_task().

        Não inclui status finais:
        - FINISHED
        - ERROR
        - TIMEOUT
        - CANCELED
        - FORCED_STOP
        """

        open_statuses = (
            TaskStatus.WAITING,
            TaskStatus.SCHEDULED,
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.STOP_REQUESTED,
        )

        stmt = (
            select(func.count(Task.id))
            .where(Task.runner_id == runner_id)
            .where(Task.status.in_(open_statuses))
        )

        return int(self.db.execute(stmt).scalar_one() or 0)

    def list_active_for_runner(self, runner_id: int) -> Sequence[Task]:
        active_statuses = (
            TaskStatus.READY,
            TaskStatus.RUNNING,
            TaskStatus.STOP_REQUESTED,
        )

        stmt = (
            self._detail_query()
            .where(Task.runner_id == runner_id)
            .where(Task.status.in_(active_statuses))
            .order_by(Task.id.asc())
        )
        return self.db.execute(stmt).scalars().all()

    def list_claim_candidates(
        self,
        runner_id: int,
        execution_mode: str | None = None,
        *,
        limit: int = 25,
    ):
        """Candidatos WAITING que o runner pode assumir, já filtrados no SQL.

        Retorna linhas (Task, bot_id, bot_execution_mode) ordenadas por
        priority DESC, id ASC. Não carrega relacionamentos (só colunas da task).
        Filtra: status WAITING, sem runner ou vinculada a este runner, janela de
        requested_start_at, automação vinculada ao runner, Automation/Bot ativos e modo.
        """
        now = datetime.now(UTC)

        stmt = (
            select(Task, Bot.id, Bot.execution_mode)
            .join(BotVersion, BotVersion.id == Task.bot_version_id)
            .join(Bot, Bot.id == BotVersion.bot_id)
            .join(Automation, Automation.id == Task.automation_id)
            .join(
                AutomationRunner,
                and_(
                    AutomationRunner.automation_id == Task.automation_id,
                    AutomationRunner.runner_id == runner_id,
                ),
            )
            .where(Task.status == TaskStatus.WAITING)
            .where((Task.runner_id.is_(None)) | (Task.runner_id == runner_id))
            .where((Task.requested_start_at.is_(None)) | (Task.requested_start_at <= now))
            .where(Automation.active == True)
            .where(Bot.active == True)
            .order_by(Task.priority.desc(), Task.id.asc())
            .limit(limit)
        )

        fg = func.lower(func.coalesce(Bot.execution_mode, "")) == "foreground"
        if execution_mode == "foreground":
            stmt = stmt.where(fg)
        elif execution_mode == "background":
            stmt = stmt.where(~fg)

        return list(self.db.execute(stmt).all())
