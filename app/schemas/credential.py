from datetime import date, datetime

from pydantic import Field, field_validator

from app.core.security import MASKED_PREVIEW
from app.domain.enums import CredentialValueType
from app.schemas.common import OrkaBaseSchema


class CredentialBase(OrkaBaseSchema):
    repository_id: int = Field(..., gt=0)
    label: str = Field(..., min_length=1, max_length=150)
    active: bool = True


class CredentialCreate(CredentialBase):
    pass


class CredentialUpdate(OrkaBaseSchema):
    repository_id: int | None = Field(default=None, gt=0)
    label: str | None = Field(default=None, min_length=1, max_length=150)
    active: bool | None = None


class CredentialRead(CredentialBase):
    id: int
    # Saúde: valida | nao_verificada | invalida | senha_incorreta | senha_expirada | usuario_bloqueado
    status: str = "nao_verificada"
    status_reason: str | None = None
    status_updated_at: datetime | None = None
    status_task_id: int | None = None
    created_at: datetime
    updated_at: datetime | None = None


class BlockedAutomationRead(OrkaBaseSchema):
    id: int
    name: str | None = None


class BlockedCredentialRead(OrkaBaseSchema):
    """Credencial bloqueada (senha errada/expirada, usuário bloqueado) e o que ela está segurando."""

    id: int
    label: str
    repository_id: int
    repository_name: str | None = None
    status: str
    status_label: str
    status_reason: str | None = None
    status_updated_at: datetime | None = None
    status_task_id: int | None = None
    automations: list[BlockedAutomationRead] = []
    schedules_paused: int = 0


class CredentialUnblockResult(OrkaBaseSchema):
    id: int
    status: str
    schedules_reactivated: int = 0


class CredentialItemBase(OrkaBaseSchema):
    key: str = Field(..., min_length=1, max_length=120)
    value_type: CredentialValueType = CredentialValueType.SECRET


class CredentialItemCreate(CredentialItemBase):
    value: str = Field(..., min_length=1)


class CredentialItemUpdate(OrkaBaseSchema):
    key: str | None = Field(default=None, min_length=1, max_length=120)
    value_type: CredentialValueType | None = None
    value: str | None = None


class CredentialItemRead(OrkaBaseSchema):
    id: int
    credential_id: int
    key: str = Field(alias="key_name")
    value_type: CredentialValueType
    masked_preview: str | None = None
    created_at: datetime
    updated_at: datetime | None = None

    class Config:
        from_attributes = True
        populate_by_name = True

    @field_validator("masked_preview")
    @classmethod
    def _never_show_part_of_the_secret(cls, value):
        # Itens antigos guardaram os 4 últimos caracteres: a leitura devolve sempre a prévia fixa.
        return None if value is None else MASKED_PREVIEW


class CredentialExpirationSet(OrkaBaseSchema):
    expires_on: date = Field(..., description="Data em que a senha vence")
    warn_days: int = Field(7, ge=1, le=90, description="Avisar quando faltarem tantos dias ou menos")


class CredentialExpirationRead(OrkaBaseSchema):
    credential_id: int
    credential_label: str | None = None
    expires_on: date
    warn_days: int
    days_left: int
    status: str  # ok | vence_em_breve | vencida


class CredentialWithItemsRead(CredentialRead):
    items: list[CredentialItemRead] = []


class CredentialItemSecretRead(OrkaBaseSchema):
    id: int
    credential_id: int
    key: str = Field(alias="key_name")
    value_type: CredentialValueType
    value: str

    class Config:
        from_attributes = True
        populate_by_name = True
