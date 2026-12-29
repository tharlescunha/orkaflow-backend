from fastapi import APIRouter, Depends

from app.api.deps import block_viewer_writes, get_current_user, module_permission_guard, token_scope_guard
from app.core.config import settings

from app.api.v1.health import router as health_router
from app.api.v1.auth import router as auth_router

from app.api.v1.users import router as users_router
from app.api.v1.repositories import router as repositories_router
from app.api.v1.runners import router as runners_router
from app.api.v1.bots import router as bots_router
from app.api.v1.bot_versions import router as bot_versions_router
from app.api.v1.automations import router as automations_router
from app.api.v1.input_triggers import router as input_triggers_router
from app.api.v1.queue import router as queue_router
from app.api.v1.automation_health import router as automation_health_router
from app.api.v1.schedules import router as schedules_router
from app.api.v1.tasks import router as tasks_router
from app.api.v1.task_logs import router as task_logs_router
from app.api.v1.task_errors import router as task_errors_router
from app.api.v1.containers import router as containers_router
from app.api.v1.credential_pools import router as credential_pools_router
from app.api.v1.credentials import router as credentials_router
from app.api.v1.access_releases import router as access_releases_router
from app.api.v1.releases import public_router as releases_public_router
from app.api.v1.releases import router as releases_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.maintenance import router as maintenance_router
from app.api.v1.ops import router as ops_router
from app.api.v1.audit_events import router as audit_events_router

from app.api.v1.worker_registration import router as worker_registration_router
from app.api.v1.worker_auth import router as worker_auth_router
from app.api.v1.worker_heartbeat import router as worker_heartbeat_router
from app.api.v1.worker_tasks import router as worker_tasks_router
from app.api.v1.worker_logs import router as worker_logs_router
from app.api.v1.worker_errors import router as worker_errors_router
from app.api.v1.worker_sync import router as worker_sync_router
from app.api.v1.worker_containers import router as worker_containers_router
from app.api.v1.worker_credential_pools import router as worker_credential_pools_router
from app.api.v1.worker_credentials import router as worker_credentials_router

from app.api.v1.profiles import router as profiles_router
from app.api.v1.permissions import router as permissions_router
from app.api.v1.calendars import router as calendars_router
from app.api.v1.events import router as events_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.env_variables import router as env_variables_router
from app.api.v1.runner_logs import router as runner_logs_router
from app.api.v1.integration import router as integration_router
from app.api.v1.settings import router as settings_router
from app.api.v1.sync import router as sync_router
from app.api.v1.dbstatus import router as dbstatus_router
from app.api.v1.azure_inventory import router as azure_inventory_router
from app.api.v1.api_tokens import admin_router as user_api_tokens_router
from app.api.v1.api_tokens import router as api_tokens_router
from app.api.v1.worker_runner_logs import router as worker_runner_logs_router

from app.api.v1.worker_telemetry import router as worker_telemetry_router
from app.api.v1.worker_package import router as worker_package_router
from app.api.v1.worker_parameters import router as worker_parameters_router
from app.api.v1.worker_runtime_events import router as worker_runtime_events_router

# 🔥 NOVO IMPORT
from app.api.v1.worker_screenshot import router as worker_screenshot_router

from app.api.v1.public_downloads import router as public_downloads_router
from app.api.v1.telemetry_ingest import router as telemetry_ingest_router
from app.api.v1.ai_usage import router as ai_usage_router


api_router = APIRouter()

public_router = APIRouter()
public_router.include_router(health_router)
public_router.include_router(auth_router)
public_router.include_router(public_downloads_router)
public_router.include_router(releases_public_router)
# Telemetria do Claude Code: token próprio (só envia), sem login de usuário. Fica no painel (Azure) e no servidor completo.
public_router.include_router(telemetry_ingest_router)

protected_router = APIRouter(
    # block_viewer_writes já inclui o login (get_current_user) e barra alteração de quem tem perfil só de leitura.
    dependencies=[Depends(get_current_user), Depends(block_viewer_writes), Depends(module_permission_guard), Depends(token_scope_guard)]
)
protected_router.include_router(users_router)
protected_router.include_router(repositories_router)
protected_router.include_router(runners_router)
protected_router.include_router(bots_router)
protected_router.include_router(bot_versions_router)
protected_router.include_router(automations_router)
protected_router.include_router(queue_router)
protected_router.include_router(input_triggers_router)
protected_router.include_router(automation_health_router)
protected_router.include_router(schedules_router)
protected_router.include_router(tasks_router)
protected_router.include_router(task_logs_router)
protected_router.include_router(task_errors_router)
protected_router.include_router(credentials_router)
protected_router.include_router(credential_pools_router)
protected_router.include_router(containers_router)
protected_router.include_router(access_releases_router)
protected_router.include_router(releases_router)
protected_router.include_router(dashboard_router)
protected_router.include_router(maintenance_router)
protected_router.include_router(permissions_router)
protected_router.include_router(notifications_router)
protected_router.include_router(events_router)
protected_router.include_router(calendars_router)
protected_router.include_router(env_variables_router)
protected_router.include_router(runner_logs_router)
protected_router.include_router(integration_router)
protected_router.include_router(settings_router)
protected_router.include_router(sync_router)
protected_router.include_router(dbstatus_router)
protected_router.include_router(azure_inventory_router)
protected_router.include_router(api_tokens_router)
protected_router.include_router(ops_router)
protected_router.include_router(audit_events_router)
protected_router.include_router(user_api_tokens_router)
protected_router.include_router(ai_usage_router)

worker_router = APIRouter()
worker_router.include_router(worker_registration_router, dependencies=[Depends(token_scope_guard)])
worker_router.include_router(worker_auth_router)
worker_router.include_router(worker_heartbeat_router)
worker_router.include_router(worker_tasks_router)
worker_router.include_router(worker_logs_router)
worker_router.include_router(worker_errors_router)
worker_router.include_router(worker_sync_router)
worker_router.include_router(worker_credentials_router)
worker_router.include_router(worker_credential_pools_router)
worker_router.include_router(worker_containers_router)
worker_router.include_router(worker_telemetry_router)
worker_router.include_router(worker_parameters_router)
worker_router.include_router(worker_package_router)

# 🔥 NOVO ROUTER
worker_router.include_router(worker_screenshot_router)
worker_router.include_router(worker_runtime_events_router)
worker_router.include_router(worker_runner_logs_router)

# IMPORTANTE: todos os sub-routers devem ser montados ANTES de include no api_router
# (include_router copia as rotas no momento da chamada).
api_router.include_router(public_router)
api_router.include_router(protected_router)
# Rotas das máquinas (worker): desligáveis na cópia "só painel" (ENABLE_WORKER_API=false).
if settings.enable_worker_api:
    api_router.include_router(worker_router)
api_router.include_router(profiles_router, dependencies=[Depends(token_scope_guard)])
