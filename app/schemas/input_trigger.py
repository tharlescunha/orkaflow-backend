from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.schemas.common import OrkaBaseSchema


class InputTriggerCreate(OrkaBaseSchema):
    automation_id: int
    kind: Literal["mail", "sharepoint"]
    name: str = Field(..., min_length=1, max_length=120)
    mailbox: str | None = Field(default=None, max_length=200, description="Caixa do Outlook a vigiar (kind=mail)")
    sender_contains: str | None = Field(default=None, max_length=200, description="Só mensagens cujo remetente contém este texto")
    subject_contains: str | None = Field(default=None, max_length=200, description="Só assunto (mail) ou nome de arquivo (sharepoint) que contém este texto")
    site_id: str | None = Field(default=None, max_length=300, description="Site do SharePoint, ex.: contoso.sharepoint.com:/sites/Fiscal:")
    folder_path: str | None = Field(default=None, max_length=400, description="Pasta dentro da biblioteca padrão do site")
    active: bool = True


class InputTriggerUpdate(OrkaBaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    mailbox: str | None = Field(default=None, max_length=200)
    sender_contains: str | None = Field(default=None, max_length=200)
    subject_contains: str | None = Field(default=None, max_length=200)
    site_id: str | None = Field(default=None, max_length=300)
    folder_path: str | None = Field(default=None, max_length=400)
    active: bool | None = None

    @field_validator("name", "active")
    @classmethod
    def _not_null(cls, value):
        if value is None:
            raise ValueError("Não pode ser nulo.")
        return value


class InputTriggerRead(OrkaBaseSchema):
    id: int
    automation_id: int
    kind: str
    name: str
    mailbox: str | None = None
    sender_contains: str | None = None
    subject_contains: str | None = None
    site_id: str | None = None
    folder_path: str | None = None
    active: bool
    cursor_at: datetime | None = None
    needs_task: bool = False
    last_checked_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime


class InputTriggerStatus(OrkaBaseSchema):
    graph_configured: bool
    poll_seconds: int


class InputTriggerTestResult(OrkaBaseSchema):
    ok: bool
    message: str
    amostra: list[dict[str, Any]] = []
