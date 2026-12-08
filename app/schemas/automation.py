from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from app.domain.enums import NotificationType, ParameterType


class AutomationExclusiveGroupMemberResponse(BaseModel):
    id: int
    name: str
    label: str | None = None
    active: bool = True


class AutomationExclusiveGroupLockResponse(BaseModel):
    """Quem está segurando o grupo agora (task em execução de uma automação do grupo)."""

    task_id: int
    automation_id: int | None = None
    automation_name: str | None = None
    runner_id: int | None = None
    runner_name: str | None = None
    acquired_at: datetime | None = None


class AutomationExclusiveGroupResponse(BaseModel):
    id: int
    name: str
    label: str | None = None
    description: str | None = None
    capacity: int = 1
    active: bool = True
    automation_ids: list[int] = Field(default_factory=list)
    # Preenchidos só nas rotas de grupo (lista/detalhe): membros com nome e lock atual.
    automations: list[AutomationExclusiveGroupMemberResponse] = Field(default_factory=list)
    current_lock: AutomationExclusiveGroupLockResponse | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class AutomationExclusiveGroupCreate(BaseModel):
    name: str = Field(..., max_length=120)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    capacity: int = Field(default=1, ge=1, le=20)
    active: bool = True
    # Opcional: já vincula automações ao criar pela tela de grupos.
    automation_ids: Optional[list[int]] = None


class AutomationExclusiveGroupUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    active: Optional[bool] = None
    # Quando enviado, substitui a lista de automações do grupo.
    automation_ids: Optional[list[int]] = None


class AutomationSuccessTriggerResponse(BaseModel):
    id: int
    source_automation_id: int
    target_automation_id: int
    target_automation_name: str | None = None
    priority_override: int | None = None
    inherit_parent_parameters: bool = True
    active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class AutomationBase(BaseModel):
    name: str = Field(..., max_length=120)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    bot_id: int
    repository_id: int
    default_priority: int = Field(default=5, ge=1, le=10)
    notification_type: Optional[NotificationType] = None
    active: bool = True
    exclusive_group_ids: list[int] = Field(default_factory=list)
    success_trigger_automation_ids: list[int] = Field(default_factory=list)
    default_parameters_json: Optional[dict] = None
    default_runtime_parameters_json: Optional[dict] = None


class AutomationCreate(AutomationBase):
    pass


class AutomationUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    bot_id: Optional[int] = None
    repository_id: Optional[int] = None
    default_priority: Optional[int] = Field(default=None, ge=1, le=10)
    notification_type: Optional[NotificationType] = None
    active: Optional[bool] = None
    exclusive_group_ids: Optional[list[int]] = None
    success_trigger_automation_ids: Optional[list[int]] = None
    default_parameters_json: Optional[dict] = None
    default_runtime_parameters_json: Optional[dict] = None


class CredentialAlertResponse(BaseModel):
    """Credencial inválida usada pela automação (tela mostra a faixa de aviso)."""

    credential_id: int
    credential_label: str
    status: str
    status_label: str
    status_reason: str | None = None
    status_updated_at: datetime | None = None
    status_task_id: int | None = None


class AutomationResponse(AutomationBase):
    id: int
    credential_alerts: list[CredentialAlertResponse] = Field(default_factory=list)
    queue_pending: int = Field(default=0, description="Itens pendentes na fila de entrada")
    queue_errors: int = Field(default=0, description="Itens da fila de entrada com erro (negócio ou aplicação)")
    paused_by_system: bool = Field(default=False, description="Disjuntor aberto: o sistema parou de criar tasks")
    paused_reason: str | None = Field(default=None, description="Motivo do disjuntor aberto")
    bot_name: str | None = None
    repository_name: str | None = None
    exclusive_groups: list[AutomationExclusiveGroupResponse] = Field(default_factory=list)
    success_triggers: list[AutomationSuccessTriggerResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AutomationRunnerCreate(BaseModel):
    runner_id: int


class AutomationRunnerResponse(BaseModel):
    id: int
    automation_id: int
    runner_id: int
    runner_name: str | None = None
    runner_label: str | None = None
    runner_status: str | None = None
    runner_enabled: bool | None = None
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class AutomationParameterBase(BaseModel):
    name: str = Field(..., max_length=100)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    type: ParameterType
    allowed_values: Optional[dict | list] = None
    default_value: Optional[str] = None
    required: bool = False
    order_index: int = 0


class AutomationParameterCreate(AutomationParameterBase):
    pass


class AutomationParameterUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=100)
    label: Optional[str] = Field(default=None, max_length=150)
    description: Optional[str] = None
    type: Optional[ParameterType] = None
    allowed_values: Optional[dict | list] = None
    default_value: Optional[str] = None
    required: Optional[bool] = None
    order_index: Optional[int] = None


class AutomationParameterResponse(AutomationParameterBase):
    id: int
    automation_id: int

    model_config = {"from_attributes": True}
    
