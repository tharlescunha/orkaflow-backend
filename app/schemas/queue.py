from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.common import OrkaBaseSchema


class QueueItemIn(OrkaBaseSchema):
    ref: str = Field(..., min_length=1, max_length=200, description="Identificador do item (ex.: número do pedido)")
    payload: dict[str, Any] | None = Field(default=None, description="Dados do item que o robô vai ler (JSON, até 20 KB)")


class QueueEnqueueRequest(OrkaBaseSchema):
    items: list[QueueItemIn] = Field(..., min_length=1, max_length=1000)


class QueueEnqueueResponse(OrkaBaseSchema):
    automation_id: int
    added: int
    duplicated: int


class QueueItemRead(OrkaBaseSchema):
    id: int
    ref: str
    payload: dict[str, Any] | None = None
    status: str
    task_id: int | None = None
    attempts: int
    message: str | None = None
    created_at: datetime


class QueueListResponse(OrkaBaseSchema):
    automation_id: int
    counts: dict[str, int]
    total: int = Field(default=0, description="Itens que batem com os filtros (status e ref), para paginar")
    items: list[QueueItemRead]


class QueueBulkResponse(OrkaBaseSchema):
    automation_id: int
    affected: int = Field(description="Itens que mudaram de situação")
    skipped: int = Field(default=0, description="Itens que ficaram de fora (ex.: ref já pendente)")
    truncated: bool = Field(default=False, description="Havia mais itens que o limite da chamada; repita a ação")


class WorkerQueueClaimRequest(OrkaBaseSchema):
    uuid: str
    token: str
    limit: int = Field(default=200, ge=1, le=200)


class WorkerQueueClaimResponse(OrkaBaseSchema):
    task_id: int
    items: list[QueueItemRead]
