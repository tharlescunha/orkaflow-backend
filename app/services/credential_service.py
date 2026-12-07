from sqlalchemy.orm import Session

from app.core.exceptions import ConflictException, NotFoundException
from app.core.security import (
    build_masked_preview,
    decrypt_credential_value,
    encrypt_credential_value,
)
from app.repositories.credential_repository import CredentialRepository
from app.services.credential_health_service import CredentialHealthService
from app.repositories.repository_repository import RepositoryRepository
from app.schemas.credential import (
    CredentialCreate,
    CredentialItemCreate,
    CredentialItemUpdate,
    CredentialUpdate,
)


class CredentialExpirationService:
    """F2: data de vencimento da senha da credencial (tabela própria; o aviso sai pelo evento "Credencial perto de vencer")."""

    def __init__(self, db):
        self.db = db

    @staticmethod
    def _read(row, credential, today) -> dict:
        days_left = (row.expires_on - today).days
        warn = row.warn_days or 7
        return {
            "credential_id": row.credential_id,
            "credential_label": credential.label if credential else None,
            "expires_on": row.expires_on,
            "warn_days": warn,
            "days_left": days_left,
            "status": "vencida" if days_left < 0 else "vence_em_breve" if days_left <= warn else "ok",
        }

    def list(self) -> list[dict]:
        from datetime import UTC, datetime

        from sqlalchemy import select

        from app.models.credential import Credential
        from app.models.credential_expiration import CredentialExpiration

        today = datetime.now(UTC).date()
        rows = self.db.scalars(select(CredentialExpiration).order_by(CredentialExpiration.expires_on)).all()
        return [self._read(r, self.db.get(Credential, r.credential_id), today) for r in rows]

    def set(self, credential_id: int, expires_on, warn_days: int) -> dict:
        from datetime import UTC, datetime

        from sqlalchemy import select

        from app.core.exceptions import NotFoundException
        from app.models.credential import Credential
        from app.models.credential_expiration import CredentialExpiration

        credential = self.db.get(Credential, credential_id)
        if credential is None:
            raise NotFoundException("Credencial não encontrada.")
        from sqlalchemy.exc import IntegrityError

        for attempt in (1, 2):
            row = self.db.scalar(select(CredentialExpiration).where(CredentialExpiration.credential_id == credential_id))
            if row is None:
                row = CredentialExpiration(credential_id=credential_id, expires_on=expires_on, warn_days=warn_days)
                self.db.add(row)
            else:
                if row.expires_on != expires_on:
                    row.notified_stage = None  # data nova: o aviso recomeça
                row.expires_on, row.warn_days = expires_on, warn_days
            try:
                self.db.commit()
                break
            except IntegrityError:
                self.db.rollback()  # duas chamadas criaram ao mesmo tempo: relê e atualiza a que ganhou
                if attempt == 2:
                    raise
        return self._read(row, credential, datetime.now(UTC).date())

    def clear(self, credential_id: int) -> dict:
        from sqlalchemy import select

        from app.models.credential_expiration import CredentialExpiration

        row = self.db.scalar(select(CredentialExpiration).where(CredentialExpiration.credential_id == credential_id))
        if row is not None:
            self.db.delete(row)
            self.db.commit()
        return {"ok": True}


class CredentialService:
    def __init__(self, db: Session):
        self.repo = CredentialRepository(db)
        self.repository_repo = RepositoryRepository(db)

    def list(
        self,
        skip: int = 0,
        limit: int = 100,
        active: bool | None = None,
        repository_id: int | None = None,
    ):
        return self.repo.list_all(
            skip=skip,
            limit=limit,
            active=active,
            repository_id=repository_id,
        )

    def get(self, credential_id: int):
        credential = self.repo.get_by_id(credential_id)
        if not credential:
            raise NotFoundException("Credencial não encontrada.")
        return credential

    def create(self, data: CredentialCreate):
        repository = self.repository_repo.get_by_id(data.repository_id)
        if not repository:
            raise NotFoundException("Repositório não encontrado.")

        existing = self.repo.get_by_label(data.label)
        if existing:
            raise ConflictException("Já existe uma credencial com esse label.")

        return self.repo.create(**data.model_dump())

    def update(self, credential_id: int, data: CredentialUpdate):
        credential = self.get(credential_id)
        update_data = data.model_dump(exclude_unset=True)

        if "repository_id" in update_data:
            repository = self.repository_repo.get_by_id(update_data["repository_id"])
            if not repository:
                raise NotFoundException("Repositório não encontrado.")

        if "label" in update_data and update_data["label"] != credential.label:
            existing = self.repo.get_by_label(update_data["label"])
            if existing:
                raise ConflictException("Já existe uma credencial com esse label.")

        return self.repo.update(credential, **update_data)

    def delete(self, credential_id: int):
        credential = self.get(credential_id)
        return self.repo.soft_delete(credential)

    def list_items(self, credential_id: int, active: bool | None = None):
        self.get(credential_id)
        items = self.repo.list_items(credential_id)
        return items

    def get_item(self, credential_id: int, item_id: int):
        self.get(credential_id)
        item = self.repo.get_item_by_id(item_id)
        if not item or item.credential_id != credential_id:
            raise NotFoundException("Item da credencial não encontrado.")
        return item

    def create_item(self, credential_id: int, data: CredentialItemCreate):
        self.get(credential_id)

        existing = self.repo.get_item_by_key(credential_id, data.key)
        if existing:
            raise ConflictException("Já existe um item com essa chave nesta credencial.")

        encrypted_value = encrypt_credential_value(data.value)
        masked_preview = build_masked_preview(data.value)

        payload = {
            "credential_id": credential_id,
            "key_name": data.key,
            "encrypted_value": encrypted_value,
            "value_type": data.value_type,
            "masked_preview": masked_preview,
        }

        item = self.repo.create_item(**payload)
        self._back_to_unverified(credential_id)
        return item

    def update_item(self, credential_id: int, item_id: int, data: CredentialItemUpdate):
        item = self.get_item(credential_id, item_id)
        update_data = data.model_dump(exclude_unset=True)

        if "key" in update_data and update_data["key"] != item.key_name:
            existing = self.repo.get_item_by_key(credential_id, update_data["key"])
            if existing:
                raise ConflictException("Já existe um item com essa chave nesta credencial.")

        payload = {}

        if "key" in update_data:
            payload["key_name"] = update_data["key"]

        if "value_type" in update_data:
            payload["value_type"] = update_data["value_type"]

        if "value" in update_data:
            raw_value = update_data["value"]
            if raw_value is not None:
                payload["encrypted_value"] = encrypt_credential_value(raw_value)
                payload["masked_preview"] = build_masked_preview(raw_value)

        updated = self.repo.update_item(item, **payload)
        if "encrypted_value" in payload:
            self._back_to_unverified(credential_id)
        return updated

    def _back_to_unverified(self, credential_id: int) -> None:
        """Trocou a senha: a credencial volta a 'não verificada' e os agendamentos pausados por ela voltam."""
        credential = self.repo.get_by_id(credential_id)
        if credential is None:
            return
        CredentialHealthService(self.repo.db).mark_unverified(credential)
        # Nov/2026: sem este commit o desbloqueio ficava só na sessão e era descartado ao fim da requisição
        # (a senha trocava, mas a credencial continuava bloqueada e os agendamentos pausados).
        self.repo.db.commit()

    def unblock(self, credential_id: int, user_id: int | None = None) -> dict:
        """Desbloqueio manual da credencial (ex.: o usuário foi liberado no SAP). 409 se não está bloqueada."""
        credential = self.get(credential_id)
        health = CredentialHealthService(self.repo.db)
        reactivated = health.unblock(credential, user_id=user_id)
        self.repo.db.commit()
        self.repo.db.refresh(credential)
        return {"id": credential.id, "status": credential.status, "schedules_reactivated": reactivated}

    def list_blocked(self) -> "list[dict]":  # `list` é o nome de um método desta classe
        return CredentialHealthService(self.repo.db).list_blocked()

    def delete_item(self, credential_id: int, item_id: int):
        item = self.get_item(credential_id, item_id)
        self.repo.delete_item(item)
        return item

    def reveal_item_secret(self, credential_id: int, item_id: int):
        item = self.get_item(credential_id, item_id)

        return {
            "id": item.id,
            "credential_id": item.credential_id,
            "key": item.key_name,
            "value_type": item.value_type,
            "value": decrypt_credential_value(item.encrypted_value),
        }
    