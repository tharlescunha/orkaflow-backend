"""Pool de credenciais por sistema: contratos da API do painel e do worker. Nenhum campo carrega segredo."""
from datetime import datetime

from pydantic import Field

from app.schemas.common import OrkaBaseSchema


class CredentialPoolCreate(OrkaBaseSchema):
    name: str = Field(..., min_length=1, max_length=150)
    system: str = Field(..., min_length=1, max_length=100)
    repository_id: int = Field(..., gt=0)
    lease_ttl_seconds: int = Field(1800, ge=60, le=86400)
    release_grace_seconds: int = Field(120, ge=10, le=3600)


class CredentialPoolUpdate(OrkaBaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    system: str | None = Field(default=None, min_length=1, max_length=100)
    active: bool | None = None
    lease_ttl_seconds: int | None = Field(default=None, ge=60, le=86400)
    release_grace_seconds: int | None = Field(default=None, ge=10, le=3600)


class CredentialPoolMemberSet(OrkaBaseSchema):
    priority: int = Field(0, ge=-1000, le=1000)


class CredentialPoolCounts(OrkaBaseSchema):
    free: int = 0
    active: int = 0
    releasing: int = 0
    unavailable: int = 0  # membro ou credencial inativa, ou credencial com problema de senha/bloqueio


class CredentialPoolRead(OrkaBaseSchema):
    id: int
    name: str
    system: str
    repository_id: int
    active: bool
    lease_ttl_seconds: int
    release_grace_seconds: int
    counts: CredentialPoolCounts = CredentialPoolCounts()


class CredentialPoolMemberRead(OrkaBaseSchema):
    credential_id: int
    label: str
    member_active: bool
    credential_active: bool
    credential_status: str
    priority: int
    state: str  # free | active | releasing
    task_id: int | None = None
    runner_id: int | None = None
    since: datetime | None = None
    expires_at: datetime | None = None


class CredentialPoolDetail(CredentialPoolRead):
    members: list[CredentialPoolMemberRead] = []


class CredentialReleaseResult(OrkaBaseSchema):
    released: bool


# ---- worker -------------------------------------------------------------------------------------------------------
class WorkerPoolAcquireRequest(OrkaBaseSchema):
    uuid: str
    token: str
    task_id: int = Field(..., gt=0)
    pool_id: int | None = Field(default=None, gt=0)
    system: str | None = Field(default=None, max_length=100)


class WorkerPoolAcquireResponse(OrkaBaseSchema):
    found: bool
    credential_id: int | None = None
    pool_id: int | None = None
    expires_at: datetime | None = None


class WorkerPoolTaskRequest(OrkaBaseSchema):
    uuid: str
    token: str


class WorkerPoolTaskResponse(OrkaBaseSchema):
    changed: int
