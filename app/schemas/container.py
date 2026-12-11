"""Containers de execução (modo container): contratos do painel e do worker. Nenhum campo carrega segredo."""
from datetime import datetime

from pydantic import Field

from app.schemas.common import OrkaBaseSchema


class ContainerRead(OrkaBaseSchema):
    id: int
    runner_id: int
    runner_name: str | None = None
    task_id: int | None = None
    task_status: str | None = None
    automation_id: int | None = None
    automation_name: str | None = None
    # Versão do robô que a task executa (a imagem do container é construída a partir do commit dela).
    bot_version: str | None = None
    bot_commit: str | None = None
    name: str
    image: str | None = None
    # O que o worker disse: running | stopping | removed.
    state: str
    # O que vale para a tela: running | stopping | removed | no_signal (worker calou) | orphan (a task já terminou).
    effective_state: str
    started_at: datetime | None = None
    last_seen_at: datetime | None = None
    removed_at: datetime | None = None
    running_seconds: int | None = None
    cpu_percent: float | None = None
    memory_mb: float | None = None


class ContainerSummary(OrkaBaseSchema):
    running: int = 0
    stopping: int = 0
    no_signal: int = 0
    orphan: int = 0


class ContainerList(OrkaBaseSchema):
    summary: ContainerSummary
    items: list[ContainerRead]


class ContainerStopResult(OrkaBaseSchema):
    requested: bool
    message: str
    task_id: int | None = None


# ---- worker -------------------------------------------------------------------------------------------------------
class WorkerContainerItem(OrkaBaseSchema):
    name: str = Field(..., min_length=1, max_length=200)
    task_id: int | None = Field(default=None, gt=0)
    image: str | None = Field(default=None, max_length=300)
    state: str = Field("running", pattern="^(running|stopping|removed)$")
    started_at: datetime | None = None
    cpu_percent: float | None = Field(default=None, ge=0, le=100000)
    memory_mb: float | None = Field(default=None, ge=0, le=10_000_000)


class WorkerContainerReport(OrkaBaseSchema):
    uuid: str
    token: str
    containers: list[WorkerContainerItem] = Field(default_factory=list, max_length=200)
    # true = a lista é TODO o que vive neste runner: o que não vier nela é dado como destruído (partida do worker).
    replace: bool = False


class WorkerContainerReportResponse(OrkaBaseSchema):
    updated: int
    removed: int
