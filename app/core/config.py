# app/core/config.py
from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        populate_by_name=True,
    )

    # App
    app_name: str = Field("OrkaFlow API", alias="APP_NAME")
    app_env: str = Field("development", alias="APP_ENV")
    app_debug: bool = Field(True, alias="APP_DEBUG")
    app_host: str = Field("0.0.0.0", alias="APP_HOST")
    app_port: int = Field(8000, alias="APP_PORT")

    api_prefix: str = Field("/api/v1", alias="API_PREFIX")

    # Database
    db_host: str = Field(alias="DB_HOST")
    db_port: int = Field(1433, alias="DB_PORT")
    db_name: str = Field(alias="DB_NAME")
    db_user: str = Field(alias="DB_USER")
    db_password: str = Field(alias="DB_PASSWORD")
    db_driver: str = Field("ODBC Driver 18 for SQL Server", alias="DB_DRIVER")
    db_schema: str = Field("orkaflow", alias="DB_SCHEMA")  # 🔥 ajuste aqui
    db_trusted_connection: str = Field("no", alias="DB_TRUSTED_CONNECTION")
    db_timeout: int = Field(30, alias="DB_TIMEOUT")
    db_pool_size: int = Field(10, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(20, alias="DB_MAX_OVERFLOW")
    db_pool_recycle_seconds: int = Field(1800, alias="DB_POOL_RECYCLE_SECONDS")

    
    # Auth
    jwt_secret_key: str = Field(alias="JWT_SECRET_KEY")
    # Chave própria das credenciais do cofre. Sem ela, usa a derivada do JWT_SECRET_KEY (comportamento de sempre).
    # Com ela, o valor novo é gravado com esta chave e o antigo continua sendo lido pela chave derivada do JWT.
    # Atenção: só os valores gravados DEPOIS dela ficam livres do JWT; trocar o JWT_SECRET_KEY ainda inutiliza os
    # valores antigos até serem regravados (regrave as credenciais antes de trocar o JWT).
    credentials_encryption_key: str | None = Field(default=None, alias="CREDENTIALS_ENCRYPTION_KEY")
    # Dias de prints de erro guardados. 0 (padrão) = a limpeza automática em segundo plano fica desligada; a limpeza
    # manual (tela/rota de administrador e scripts/limpar_prints.py) funciona sempre.
    # Escala do banco, passo 7: segundos mínimos entre duas gravações do mesmo dado "vivo". 0 = grava sempre (como antes).
    # Máquina só é dada como offline após 180 s sem sinal e o lock/timeout de task é de minutos ou horas, então estes
    # intervalos não mudam nenhuma decisão; só tiram escrita repetida das linhas mais disputadas (runners, locks, tasks).
    runner_heartbeat_min_write_seconds: int = Field(default=10, alias="RUNNER_HEARTBEAT_MIN_WRITE_SECONDS", ge=0, le=60)
    lock_renew_min_seconds: int = Field(default=60, alias="LOCK_RENEW_MIN_SECONDS", ge=0, le=600)
    task_touch_min_seconds: int = Field(default=5, alias="TASK_TOUCH_MIN_SECONDS", ge=0, le=60)
    maintenance_screenshot_retention_days: int = Field(default=0, alias="MAINTENANCE_SCREENSHOT_RETENTION_DAYS", ge=0)
    # Dias de logs de task guardados (mínimo 30). 0 (padrão) = a limpeza automática fica desligada.
    maintenance_task_logs_retention_days: int = Field(default=0, alias="MAINTENANCE_TASK_LOGS_RETENTION_DAYS", ge=0)
    # Dias de anexos de task (arquivos do maestro.attach) guardados (mínimo 30). 0 (padrão) = limpeza automática desligada.
    maintenance_attachments_retention_days: int = Field(default=0, alias="MAINTENANCE_ATTACHMENTS_RETENTION_DAYS", ge=0)
    jwt_algorithm: str = Field("HS256", alias="JWT_ALGORITHM")
    jwt_access_token_expire_minutes: int = Field(30, alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES")
    jwt_refresh_token_expire_days: int = Field(7, alias="JWT_REFRESH_TOKEN_EXPIRE_DAYS")

    # S7: permissão por módulo nas rotas sem permissão própria. Desligado = só observa (ver core/permission_observer.py).
    enforce_module_permissions: bool = Field(False, alias="ENFORCE_MODULE_PERMISSIONS")

    # A5: com a chave ligada, a leitura de uma task devolve "••••••••" no valor dos parâmetros marcados como secretos.
    # "Rodar de novo" continua funcionando (o backend recupera o valor da task original). Desligado = como sempre.
    mask_secret_task_parameters: bool = Field(False, alias="MASK_SECRET_TASK_PARAMETERS")

    # F1: alerta de task parada na fila (evento "Task parada na fila"). 0 desliga. Sem regra de evento ativa nada é enviado.
    alert_task_queue_minutes: int = Field(30, alias="ALERT_TASK_QUEUE_MINUTES", ge=0)

    # ES2: concessão de processo único para os serviços de fundo. Desligado = como sempre (todo processo roda).
    # Ligado: só um processo `app.workers.main` roda por vez; o outro fica de reserva e assume se o primeiro cair.
    background_lease_enabled: bool = Field(False, alias="BACKGROUND_LEASE_ENABLED")
    # ES3: com a chave ligada a API se recusa a subir com o banco numa migração anterior à do código. Padrão: só avisa no log.
    schema_check_strict: bool = Field(False, alias="SCHEMA_CHECK_STRICT")

    # AU1: retentativa inteligente. Desligado = como sempre (atraso fixo, qualquer erro, máquina qualquer).
    # Ligado: erro de negócio/validação não retenta; o atraso dobra a cada tentativa (teto de 30 min) e a nova tentativa
    # prefere outra máquina livre da automação.
    smart_retry: bool = Field(False, alias="SMART_RETRY")
    # Auditoria automática de alterações (tabela audit_events). Ligada; AUDIT_EVENTS_ENABLED=false desliga.
    audit_events_enabled: bool = Field(True, alias="AUDIT_EVENTS_ENABLED")
    # ES5: espera máxima por um lock no SQL Server (ms) em cada conexão; 0 = como sempre foi (espera sem limite).
    db_lock_timeout_ms: int = Field(0, alias="DB_LOCK_TIMEOUT_MS")
    # SG1: teto de validade (dias) para tokens de integração NOVOS; 0 = sem teto (como sempre foi).
    api_token_max_days: int = Field(0, alias="API_TOKEN_MAX_DAYS")

    # AU4: disjuntor por automação. 0 = desligado (padrão). N falhas técnicas seguidas bloqueiam tasks novas por
    # AUTOMATION_BREAKER_COOLDOWN_MINUTES; depois passa uma tentativa e, se der certo, fecha sozinho.
    automation_breaker_failures: int = Field(0, alias="AUTOMATION_BREAKER_FAILURES", ge=0)
    automation_breaker_cooldown_minutes: int = Field(60, alias="AUTOMATION_BREAKER_COOLDOWN_MINUTES", ge=1)
    # AU3: quarentena automática de máquina. 0 = desligada (padrão). N falhas técnicas seguidas em automações diferentes
    # dentro de RUNNER_QUARANTINE_MINUTES colocam a máquina em manutenção; a volta é manual.
    runner_quarantine_failures: int = Field(0, alias="RUNNER_QUARANTINE_FAILURES", ge=0)
    runner_quarantine_minutes: int = Field(30, alias="RUNNER_QUARANTINE_MINUTES", ge=1)

    # M5: foreground paralelo por SESSÃO do Windows. Desligado (padrão) = 1 foreground por máquina (host), como sempre.
    # Ligado: runners do mesmo host com usuário do Windows (os_user) diferente contam separado. Só serve em Windows Server
    # com sessões RDP simultâneas licenciadas, um worker por sessão (ver docs, seção M5).
    foreground_per_session: bool = Field(False, alias="FOREGROUND_PER_SESSION")

    # D4: espera longa na busca de task do worker. 0 = desligado (padrão); teto de esperas simultâneas protege as threads.
    long_poll_max_seconds: int = Field(0, alias="LONG_POLL_MAX_SECONDS")
    long_poll_max_waiters: int = Field(10, alias="LONG_POLL_MAX_WAITERS")

    # P5: acesso de leitura ao Microsoft Graph (aplicativo registrado pela TI). Vazios = gatilhos de e-mail/SharePoint parados.
    graph_tenant_id: str | None = Field(None, alias="GRAPH_TENANT_ID")
    graph_client_id: str | None = Field(None, alias="GRAPH_CLIENT_ID")
    graph_client_secret: str | None = Field(None, alias="GRAPH_CLIENT_SECRET")
    graph_poll_seconds: int = Field(60, alias="GRAPH_POLL_SECONDS")

    # Telemetria do Claude Code (OpenTelemetry): token que as máquinas do time usam para enviar o consumo. Vazio = rota desligada.
    # Não é segredo forte (fica legível nas configurações gerenciadas do Claude Code): só permite ENVIAR telemetria; troque quando quiser.
    telemetry_ingest_token: str | None = Field(None, alias="TELEMETRY_INGEST_TOKEN")
    telemetry_ingest_max_bytes: int = Field(5_000_000, ge=1000, alias="TELEMETRY_INGEST_MAX_BYTES")

    # A2: exigir `task_id` ao resolver credencial. Desligado = aceita sem task (robôs antigos que chamam a rota direto) e só
    # registra aviso. Ligar depois de conferir nos logs que ninguém mais cai nesse caminho.
    credentials_require_task: bool = Field(False, alias="CREDENTIALS_REQUIRE_TASK")

    # Pool de credenciais por sistema (modo container). Desligado = tudo como antes (credencial fixa por máquina).
    credential_pool_enabled: bool = Field(False, alias="CREDENTIAL_POOL_ENABLED")

    # S6: CSP frame-ancestors (origens do painel) e HSTS (só em resposta HTTPS). Desligado = nada muda.
    security_headers_strict: bool = Field(False, alias="SECURITY_HEADERS_STRICT")

    # Tela de Logs: dias que as linhas do worker.log das máquinas ficam no banco.
    runner_log_retention_days: int = Field(3, ge=1, alias="RUNNER_LOG_RETENTION_DAYS")

    # Origens do front que podem chamar a API (separadas por vírgula).
    cors_origins: str = Field(
        "http://localhost:5173,http://127.0.0.1:5173,http://10.50.156.202:5173",
        alias="CORS_ORIGINS",
    )

    # Cópia "só painel" (ex.: Azure): nenhuma máquina conecta nela, então as rotas
    # /worker/* ficam desligadas e o /health não espera os processos de fundo
    # (agendador, dispatcher, watchdog e notificações rodam só no servidor principal).
    enable_worker_api: bool = Field(True, alias="ENABLE_WORKER_API")

    # /docs, /redoc e /openapi.json públicos (sem login). Desligado: a documentação fica
    # na aba Integração do painel (GET /api/v1/integration/openapi, exige login).
    enable_public_docs: bool = Field(False, alias="ENABLE_PUBLIC_DOCS")

    # Servidor MCP (POST /mcp) para IAs, autenticado com token de integração.
    enable_mcp: bool = Field(True, alias="ENABLE_MCP")
    # Database Status (monitoramento dos bancos Azure SQL). Desligado por padrão: só liga onde o servidor tem
    # identidade com acesso de leitura aos bancos (App Service). Ver app/dbstatus/service.py.
    dbstatus_enabled: bool = Field(False, alias="DBSTATUS_ENABLED")
    # Azure > Serviços (inventário e custo estimado dos recursos da assinatura). Desligado por padrão; usa o mesmo
    # acesso de leitura do Database Status. `AZURE_USD_BRL` é só para mostrar o valor em reais (estimativa).
    azure_inventory_enabled: bool = Field(False, alias="AZURE_INVENTORY_ENABLED")
    azure_usd_brl: float = Field(5.5, alias="AZURE_USD_BRL")
    # Login com a conta Microsoft (SSO, Microsoft Entra ID). Identificadores públicos do aplicativo registrado pela TI
    # (ID do diretório e ID do aplicativo); sem segredo. Vazios = botão apagado e rota recusando tudo.
    ms_tenant_id: str | None = Field(None, alias="MS_TENANT_ID")
    ms_client_id: str | None = Field(None, alias="MS_CLIENT_ID")
    # Endereço público do backend mostrado na tela do MCP (ex.: https://orkaflow.empresa.com.br). Vazio = automático.
    public_api_url: str | None = Field(None, alias="PUBLIC_API_URL")
    health_check_background_workers: bool = Field(True, alias="HEALTH_CHECK_BACKGROUND_WORKERS")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def database_url(self) -> str:
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        driver = quote_plus(self.db_driver)

        return (
            f"mssql+pyodbc://{user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
            f"?driver={driver}"
            f"&TrustServerCertificate=yes"
            f"&Encrypt=yes"
            f"&Connection Timeout={self.db_timeout}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
