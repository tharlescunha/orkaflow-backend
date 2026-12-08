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


class AiUsageSummary(BaseModel):
    days: int
    since: str
    total_tokens: int
    calls: int
    people: list[AiUsagePerson]
    projects: list[AiUsageProject]
    models: list[AiUsageModel]
