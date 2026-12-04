import json
import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.repositories.audit_log_repository import AuditLogRepository


logger = logging.getLogger(__name__)


def record_safely(
    db: Session,
    *,
    entity_name: str,
    action: str,
    entity_id: int | None = None,
    actor_user_id: int | None = None,
    description: str | None = None,
    metadata: dict | None = None,
) -> bool:
    """Grava um registro de auditoria sem nunca atrapalhar a operação: se falhar, só avisa no log e devolve False.

    Faz o próprio commit (a operação auditada já terminou). Nunca coloque segredo em `description` nem em `metadata`.
    """
    try:
        AuditLogService(db).register(
            entity_name=entity_name,
            action=action,
            entity_id=entity_id,
            actor_user_id=actor_user_id,
            description=description,
            metadata=metadata,
        )
        db.commit()
        return True
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Falha ao gravar auditoria (%s/%s)", entity_name, action)
        return False


class AuditLogService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = AuditLogRepository(db)

    def list(
        self,
        *,
        skip: int = 0,
        limit: int = 100,
        entity_name: str | None = None,
        entity_id: int | None = None,
        action: str | None = None,
        actor_user_id: int | None = None,
    ):
        return self.repo.list_all(
            skip=skip,
            limit=limit,
            entity_name=entity_name,
            entity_id=entity_id,
            action=action,
            actor_user_id=actor_user_id,
        )

    def register(
        self,
        *,
        entity_name: str,
        action: str,
        entity_id: int | None = None,
        actor_user_id: int | None = None,
        description: str | None = None,
        metadata: dict | None = None,
    ):
        payload = {
            "entity_name": entity_name,
            "entity_id": entity_id,
            "action": action,
            "actor_user_id": actor_user_id,
            "description": description,
            "metadata_json": json.dumps(metadata, ensure_ascii=False) if metadata else None,
            "created_at": datetime.now(UTC),
        }
        return self.repo.create(payload)
    