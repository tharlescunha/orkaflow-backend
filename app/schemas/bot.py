from datetime import datetime

from pydantic import Field, field_validator

from app.schemas.bot_version import GitCommitRead
from app.schemas.common import OrkaBaseSchema


def _safe_relative_path(value: str | None) -> str | None:
    """Caminho dentro da pasta do robô: sem '..', sem caminho absoluto e sem letra de unidade.

    O worker executa o que o bot indicar (entrypoint) e instala o requirements indicado; um caminho que escapa da pasta
    faria o robô rodar qualquer arquivo da máquina.
    """
    if value is None:
        return value
    normalized = value.strip().replace("\\", "/")
    segments = normalized.split("/")
    if (
        normalized.startswith("/")
        or (len(normalized) > 1 and normalized[1] == ":")
        or ".." in segments
        or chr(0) in value
    ):
        raise ValueError("Informe um caminho relativo dentro da pasta do robô (sem '..' e sem caminho absoluto).")
    return value


class BotBase(OrkaBaseSchema):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    technology: str = Field(..., min_length=1, max_length=50)
    repository_id: int
    source_type: str = Field(..., min_length=1, max_length=50)
    execution_mode: str = Field(default="background", pattern="^(background|foreground)$")
    source_url: str | None = Field(default=None, max_length=500)
    entrypoint: str = Field(..., min_length=1, max_length=255)
    requirements_file: str | None = Field(default=None, max_length=255)
    timeout_default: int = Field(..., ge=1)
    active: bool = True
    auto_update: bool = False
    # Robô antigo recebe o caminho do JSON da task por argumento. Padrão True na API (compatível);
    # a tela de novo bot desmarca, porque robô com maestro não precisa.
    reads_task_file_arg: bool = True


class BotCreate(BotBase):
    initial_version: str = Field(..., min_length=1, max_length=50)

    # Só na entrada: ler um bot antigo nunca pode falhar por causa do caminho gravado.
    _check_paths = field_validator("entrypoint", "requirements_file")(_safe_relative_path)


class BotUpdate(OrkaBaseSchema):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    technology: str | None = Field(default=None, min_length=1, max_length=50)
    repository_id: int | None = None
    source_type: str | None = Field(default=None, min_length=1, max_length=50)
    execution_mode: str | None = Field(default=None, pattern="^(background|foreground)$")
    source_url: str | None = Field(default=None, max_length=500)
    entrypoint: str | None = Field(default=None, min_length=1, max_length=255)
    requirements_file: str | None = Field(default=None, max_length=255)
    timeout_default: int | None = Field(default=None, ge=1)
    release_version: str | None = Field(default=None, min_length=1, max_length=50)
    active: bool | None = None
    auto_update: bool | None = None
    reads_task_file_arg: bool | None = None

    _check_paths = field_validator("entrypoint", "requirements_file")(_safe_relative_path)


class BotRead(BotBase):
    id: int
    repository_name: str | None = None
    current_version: str | None = None
    release_version: str | None = None
    auto_update: bool = False
    created_at: datetime
    updated_at: datetime | None = None


class BotListItem(OrkaBaseSchema):
    id: int
    name: str
    description: str | None = None
    repository_id: int
    repository_name: str | None = None
    execution_mode: str
    current_version: str | None = None
    release_version: str | None = None
    active: bool
    auto_update: bool = False
    reads_task_file_arg: bool = True
    created_at: datetime


class BotListResponse(OrkaBaseSchema):
    items: list[BotListItem]
    total: int
    

class BotSourceInspect(OrkaBaseSchema):
    source_url: str = Field(..., min_length=1, max_length=500)


class BotSourceInspection(OrkaBaseSchema):
    """Tela de Novo bot: o que o Git sabe sobre o link, antes de salvar."""

    name: str
    description: str | None = None
    branch: str
    repository: str  # URL sem usuário/token
    head: GitCommitRead
    latest_tag: str | None = None
    suggested_version: str
