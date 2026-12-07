from datetime import datetime
from typing import Any

from pydantic import Field, model_validator

from app.core.security import MASKED_PREVIEW
from app.domain.enums import ExecutionMode, TaskStatus
from app.schemas.common import OrkaBaseSchema


class TaskParameterBase(OrkaBaseSchema):
    parameter_name: str = Field(..., max_length=100)
    parameter_value: str | None = None
    is_secret: bool = False
    resolved_from_credential_item_id: int | None = None


class TaskParameterCreate(TaskParameterBase):
    pass


class TaskParameterRead(TaskParameterBase):
    id: int
    task_id: int

    @model_validator(mode="after")
    def _mask_secret_value(self):
        from app.core.config import settings  # import tardio: o schema não depende da configuração para carregar

        if settings.mask_secret_task_parameters and self.is_secret and self.parameter_value:
            self.parameter_value = MASKED_PREVIEW
        return self


class TaskTelemetryRead(OrkaBaseSchema):
    id: int
    task_id: int
    runner_id: int | None = None
    captured_at: datetime
    execution_started_at: datetime | None = None
    execution_finished_at: datetime | None = None
    duration_seconds: float | None = None
    cpu_percent_avg: float | None = None
    cpu_percent_peak: float | None = None
    memory_used_mb_avg: float | None = None
    memory_used_mb_peak: float | None = None
    process_memory_mb_peak: float | None = None
    disk_read_mb: float | None = None
    disk_write_mb: float | None = None
    net_sent_mb: float | None = None
    net_recv_mb: float | None = None
    exit_code: int | None = None
    telemetry_status: str | None = None
    message: str | None = None
    payload_json: str | None = None
    created_at: datetime


class TaskRunnerConfigRead(OrkaBaseSchema):
    id: int
    runner_id: int
    max_concurrency: int
    allowed_parallel_bots: dict | list | None = None
    polling_interval: int
    auto_update_bots: bool
    install_all_bots_on_register: bool
    maintenance_mode: bool
    created_at: datetime
    updated_at: datetime | None = None


class TaskRunnerRead(OrkaBaseSchema):
    id: int
    uuid: str
    name: str
    label: str | None = None
    display_name: str | None = None
    host_name: str | None = None
    ip: str | None = None
    os_name: str | None = None
    os_version: str | None = None
    cpu_arch: str | None = None
    memory_total: int | None = None
    access_remote: bool
    enabled: bool
    status: str
    last_heartbeat: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None
    config: TaskRunnerConfigRead | None = None


class TaskRunnerUsageRead(OrkaBaseSchema):
    period_start: datetime | None = None
    period_end: datetime | None = None
    available_seconds: int = 0
    execution_seconds: int = 0
    usage_percent: float = 0.0


class TaskBase(OrkaBaseSchema):
    automation_id: int
    bot_version_id: int | None = None
    runner_id: int | None = None
    schedule_id: int | None = None
    parent_task_id: int | None = None
    priority: int = 5
    requested_start_at: datetime | None = None
    timeout_seconds: int | None = None
    execution_mode: ExecutionMode = ExecutionMode.MANUAL
    correlation_id: str | None = Field(default=None, max_length=100)
    queue_name: str | None = Field(default=None, max_length=100)
    inactivity_timeout_seconds: int | None = None


class TaskCreate(TaskBase):
    parameters: list[TaskParameterCreate] = []
    # Execução de teste/desenvolvimento: fica fora do dashboard, dos alertas e das estatísticas de erro.
    is_test: bool = False


class TaskUpdate(OrkaBaseSchema):
    runner_id: int | None = None
    priority: int | None = None
    requested_start_at: datetime | None = None
    timeout_seconds: int | None = None
    queue_name: str | None = Field(default=None, max_length=100)
    inactivity_timeout_seconds: int | None = None


class TaskStatusUpdate(OrkaBaseSchema):
    status: TaskStatus
    final_message: str | None = None
    result_json: str | None = None
    items_processed: int | None = None
    items_failed: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_update_at: datetime | None = None
    retry_count: int | None = None
    dispatch_attempts: int | None = None
    stop_requested: bool | None = None


class TaskActionResponse(OrkaBaseSchema):
    message: str
    task_id: int
    status: TaskStatus


class TaskAttachmentRead(OrkaBaseSchema):
    """Arquivo anexado pelo robô (maestro.attach); o conteúdo vem pela rota de download."""

    id: int
    task_id: int
    filename: str
    content_type: str
    size_bytes: int
    description: str | None = None
    created_at: datetime


class TaskAttachmentListResponse(OrkaBaseSchema):
    items: list[TaskAttachmentRead]
    total: int


class TaskItemRead(OrkaBaseSchema):
    id: int
    ref: str
    status: str
    message: str | None = None
    created_at: datetime


class TaskItemsResponse(OrkaBaseSchema):
    """Itens da execução e o resumo por resultado (sucesso, erro de negócio, erro de aplicação)."""

    items: list[TaskItemRead]
    total: int
    success: int
    business_error: int
    system_error: int


class TaskStepRead(OrkaBaseSchema):
    number: int
    total: int | None = None
    text: str = ""
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None


class TaskStepsResponse(OrkaBaseSchema):
    """Passos da execução (maestro.step) com a duração de cada um."""

    task_id: int
    steps: list[TaskStepRead]
    total_seconds: float | None = None
    note: str


class TaskChildRead(OrkaBaseSchema):
    id: int
    automation_id: int
    automation_name: str | None = None
    status: TaskStatus
    execution_mode: ExecutionMode
    retry_count: int = 0
    created_at: datetime
    finished_at: datetime | None = None


class TaskRead(OrkaBaseSchema):
    id: int

    automation_id: int
    automation_name: str | None = None

    bot_version_id: int
    bot_version_label: str | None = None

    runner_id: int | None = None
    runner_name: str | None = None
    runner_label: str | None = None
    runner_display_name: str | None = None

    created_by: int | None = None
    created_by_name: str | None = None

    schedule_id: int | None = None
    schedule_name: str | None = None

    parent_task_id: int | None = None

    priority: int
    is_test: bool = False
    status: TaskStatus
    requested_start_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_update_at: datetime | None = None
    final_message: str | None = None
    result_json: str | None = None

    items_processed: int
    items_failed: int

    timeout_seconds: int
    retry_count: int
    execution_mode: ExecutionMode
    dispatch_attempts: int
    stop_requested: bool
    # Por que está na fila (só quando status=waiting): automação ocupada, grupo exclusivo, sem runner.
    waiting_reason: str | None = None
    # Etapa informada pelo robô (maestro.step); nulos quando o robô não informa.
    progress_current: int | None = None
    progress_total: int | None = None
    progress_text: str | None = None

    correlation_id: str | None = None
    queue_name: str | None = None
    inactivity_timeout_seconds: int | None = None
    runner_claimed_at: datetime | None = None

    created_at: datetime
    updated_at: datetime | None = None

    execution_duration_seconds: int | None = None

    parameters: list[TaskParameterRead] = []
    # Tasks criadas a partir desta (gatilho de sucesso, retentativa automática, parent_task_id via API).
    children: list[TaskChildRead] = []

    telemetry: TaskTelemetryRead | None = None
    runner_details: TaskRunnerRead | None = None
    runner_usage: TaskRunnerUsageRead | None = None


class TaskListItem(OrkaBaseSchema):
    id: int

    automation_id: int
    automation_name: str | None = None

    bot_version_id: int
    bot_version_label: str | None = None

    runner_id: int | None = None
    runner_name: str | None = None
    runner_label: str | None = None
    runner_display_name: str | None = None

    created_by: int | None = None
    created_by_name: str | None = None

    schedule_id: int | None = None
    schedule_name: str | None = None

    priority: int
    is_test: bool = False
    status: TaskStatus

    requested_start_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_update_at: datetime | None = None
    created_at: datetime

    items_processed: int
    items_failed: int

    execution_mode: ExecutionMode
    retry_count: int | None = None
    parent_task_id: int | None = None
    stop_requested: bool
    waiting_reason: str | None = None
    progress_current: int | None = None
    progress_total: int | None = None
    progress_text: str | None = None
    correlation_id: str | None = None
    queue_name: str | None = None

    final_message: str | None = None
    execution_duration_seconds: int | None = None


class TaskListResponse(OrkaBaseSchema):
    items: list[TaskListItem]
    total: int


class TaskParameterListResponse(OrkaBaseSchema):
    items: list[TaskParameterRead]
    total: int


class TaskFilterOptionItem(OrkaBaseSchema):
    id: int
    name: str
    label: str | None = None


class TaskFilterOptionsResponse(OrkaBaseSchema):
    automations: list[TaskFilterOptionItem] = []
    runners: list[TaskFilterOptionItem] = []
    statuses: list[TaskStatus] = []


class TaskFilters(OrkaBaseSchema):
    status: TaskStatus | None = None
    statuses: list[TaskStatus] | None = None

    automation_id: int | None = None
    automation_ids: list[int] | None = None

    runner_id: int | None = None
    runner_ids: list[int] | None = None

    created_by: int | None = None


class TaskManualCreateResponse(OrkaBaseSchema):
    message: str
    task: TaskRead
    
