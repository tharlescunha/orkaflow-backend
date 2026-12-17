from pydantic import BaseModel, Field


class AiUsagePerson(BaseModel):
    email: str
    tokens: int = Field(description="Entrada + saída + cache lido + cache criado.")
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    calls: int
    sessions: int
    new_sessions: int = Field(description="Sessões abertas do zero (start_type fresh).")
    resumed_sessions: int = Field(description="Sessões retomadas ou continuadas.")
    fixed_tokens: int = Field(description="Carga da primeira chamada de cada sessão (entrada + cache criado).")
    pause_recreated_tokens: int = Field(description="Cache criado de novo depois de uma pausa maior que a validade do cache.")
    read_tool_bytes: int = Field(description="Bytes devolvidos por Read, Glob e Grep (leitura do projeto).")
    lines_added: int
    commits: int
    active_cli_seconds: int


class AiUsageProject(BaseModel):
    repo_name: str
    tokens: int
    by_person: dict[str, int]


class AiUsageModel(BaseModel):
    model: str
    tokens: int
    calls: int


class AiUsageRisk(BaseModel):
    email: str
    level: str = Field(description="hit (levou 429 nas últimas 5 h), near, watch ou ok.")
    reason: str
    current_5h_tokens: int
    peak_5h_tokens: int
    peak_5h_at: str | None = None
    limit_hits: int = Field(description="Erros 429 (limite) no período.")
    last_limit_hit_at: str | None = None
    observed_ceiling_tokens: int | None = Field(None, description="Gasto nas 5 h antes do primeiro 429.")
    current_pct_of_reference: int
    peak_pct_of_ceiling: int | None = None
    reference: str
    current_7d_tokens: int = 0
    peak_7d_tokens: int = 0
    peak_7d_at: str | None = None
    week_ceiling_tokens: int | None = Field(None, description="Gasto nos 7 dias antes do primeiro 429.")
    rate_per_hour_tokens: int = Field(0, description="Ritmo das últimas 2 horas, em tokens por hora.")
    projected_hours_to_limit: float | None = Field(None, description="Estimativa de horas até o teto, só para quem já levou 429 e não está no limite agora.")


class AiUsageLimitHit(BaseModel):
    email: str
    at: str
    model: str | None = None
    repo_name: str
    tokens_5h_before: int
    tokens_7d_before: int
    minutes_into_window: int | None = Field(None, description="Minutos entre a primeira chamada das 5 h anteriores e o erro.")


class AiUsagePersonModel(BaseModel):
    model: str
    tokens: int
    output_tokens: int
    calls: int


class AiUsageModelsOfPerson(BaseModel):
    email: str
    models: list[AiUsagePersonModel]


class AiUsageSummary(BaseModel):
    days: int
    since: str
    until: str | None = Field(None, description="Fim do período quando filtrado por data (exclusivo).")
    all_people: list[str] = Field(default_factory=list, description="Quem tem chamadas no período, sem o filtro de pessoa.")
    total_tokens: int
    calls: int
    people: list[AiUsagePerson]
    projects: list[AiUsageProject]
    models: list[AiUsageModel]
    data_since: str | None = Field(None, description="Primeira chamada recebida no período.")
    risk: list[AiUsageRisk] = []
    limit_history: list[AiUsageLimitHit] = []
    models_by_person: list[AiUsageModelsOfPerson] = []


class AiUsageAssignProject(BaseModel):
    session_ids: list[str] = Field(min_length=1, max_length=200, description="Sessões a ligar (até 200).")
    repo_name: str | None = Field(None, max_length=200, description="Nome do projeto; vazio ou ausente limpa o nome.")
