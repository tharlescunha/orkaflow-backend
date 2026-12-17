"""Gatilhos de entrada (P5): lê e-mail novo (Outlook) ou arquivo novo (SharePoint) e entrega à fila da automação (P6).

Tudo é opt-in e à prova de falha: sem as variáveis do Graph nada roda; erro de um gatilho vira `last_error` dele e não afeta
os outros nem o ciclo do watchdog. O primeiro ciclo de um gatilho só fixa a marca d'água em "agora" (não importa histórico).
"""
from __future__ import annotations

import hashlib
import logging
import urllib.parse
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, true
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException, ValidationException
from app.domain.enums import ExecutionMode, TaskStatus
from app.models.automation import Automation
from app.models.input_trigger import TRIGGER_KINDS, InputTrigger
from app.models.queue_item import QueueItem
from app.models.task import Task
from app.schemas.queue import QueueItemIn
from app.services.graph_client import GraphClient, GraphError
from app.services.queue_service import QueueService

logger = logging.getLogger(__name__)

PAGE_SIZE = 50
OPEN_BEFORE_START = (TaskStatus.WAITING, TaskStatus.SCHEDULED, TaskStatus.READY)
SHAREPOINT_MAX_PAGES = 10
MAIL_MAX_PAGES = 10  # até 500 e-mails por gatilho por ciclo
REF_MAX = 200
TEXT_MAX = 500


def _safe_ref(ref: str) -> str:
    """Ref longa demais (limite da fila: 200) vira prefixo + hash estável, em vez de travar o gatilho inteiro."""
    ref = (ref or "").strip()
    if len(ref) <= REF_MAX:
        return ref
    return ref[: REF_MAX - 17] + "~" + hashlib.sha1(ref.encode("utf-8")).hexdigest()[:16]


def _clip(value, size: int = TEXT_MAX):
    return value[:size] if isinstance(value, str) else value


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _parse(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return _utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _iso(value: datetime) -> str:
    return _utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _contains(text: str | None, needle: str | None) -> bool:
    return not needle or needle.lower() in (text or "").lower()


class InputTriggerService:
    def __init__(self, db: Session):
        self.db = db

    # ----- cadastro (painel/API) -----
    def _validate(self, data: dict) -> None:
        kind = data.get("kind")
        if kind not in TRIGGER_KINDS:
            raise ValidationException("Tipo inválido. Use `mail` ou `sharepoint`.")
        if kind == "mail" and not (data.get("mailbox") or "").strip():
            raise ValidationException("Informe a caixa de e-mail (`mailbox`).")
        if kind == "sharepoint" and not (data.get("site_id") or "").strip():
            raise ValidationException("Informe o site do SharePoint (`site_id`).")
        if self.db.get(Automation, data["automation_id"]) is None:
            raise NotFoundException("Automação não encontrada.")

    def create(self, data: dict, created_by: int | None = None) -> InputTrigger:
        self._validate(data)
        trigger = InputTrigger(**{k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()}, created_by=created_by)
        self.db.add(trigger)
        self.db.commit()
        self.db.refresh(trigger)
        return trigger

    def get(self, trigger_id: int) -> InputTrigger:
        trigger = self.db.get(InputTrigger, trigger_id)
        if trigger is None:
            raise NotFoundException("Gatilho não encontrado.")
        return trigger

    def list(self, automation_id: int | None = None) -> list[InputTrigger]:
        stmt = select(InputTrigger).order_by(InputTrigger.id)
        if automation_id is not None:
            stmt = stmt.where(InputTrigger.automation_id == automation_id)
        return list(self.db.execute(stmt).scalars())

    def update(self, trigger_id: int, data: dict) -> InputTrigger:
        trigger = self.get(trigger_id)
        merged = {**{c: getattr(trigger, c) for c in ("automation_id", "kind", "mailbox", "site_id")}, **data}
        self._validate(merged)
        locais = {"mailbox", "site_id", "folder_path", "kind"}
        reativado = data.get("active") is True and not trigger.active
        for key, value in data.items():
            setattr(trigger, key, value.strip() if isinstance(value, str) else value)
        if (locais & set(data)) or reativado:
            trigger.cursor_at = None  # mudou o lugar a vigiar: recomeça de "agora", sem importar histórico
            trigger.last_error = None
        self.db.commit()
        self.db.refresh(trigger)
        return trigger

    def delete(self, trigger_id: int) -> None:
        self.db.delete(self.get(trigger_id))
        self.db.commit()

    # ----- leitura no Graph -----
    def _fetch_mail(self, graph: GraphClient, trigger: InputTrigger, since: datetime) -> list[dict]:
        path = f"/users/{urllib.parse.quote(trigger.mailbox or '')}/mailFolders/inbox/messages"
        body = graph.get(
            path,
            {
                "$filter": f"receivedDateTime ge {_iso(since)}",
                "$orderby": "receivedDateTime asc",
                "$top": str(PAGE_SIZE),
                "$select": "id,subject,from,receivedDateTime,hasAttachments,webLink",
            },
        )
        messages = list(body.get("value", []))
        pages = 1
        # Rajada (muitos e-mails no mesmo segundo) ou fila grande: segue as páginas em vez de travar na primeira.
        while body.get("@odata.nextLink") and pages < MAIL_MAX_PAGES:
            body = graph.get_url(body["@odata.nextLink"])
            messages.extend(body.get("value", []))
            pages += 1
        found = []
        for msg in messages:
            sender = ((msg.get("from") or {}).get("emailAddress") or {}).get("address", "")
            found.append(
                {
                    "at": _parse(msg.get("receivedDateTime")),
                    "ref": msg.get("id", ""),
                    "match": _contains(msg.get("subject"), trigger.subject_contains) and _contains(sender, trigger.sender_contains),
                    "payload": {
                        "origem": "email",
                        "caixa": trigger.mailbox,
                        "assunto": _clip(msg.get("subject")),
                        "remetente": _clip(sender),
                        "recebido_em": msg.get("receivedDateTime"),
                        "tem_anexo": bool(msg.get("hasAttachments")),
                        "link": msg.get("webLink"),
                        "message_id": msg.get("id"),
                    },
                }
            )
        return found

    def _fetch_sharepoint(self, graph: GraphClient, trigger: InputTrigger, since: datetime) -> list[dict]:
        site = urllib.parse.quote(trigger.site_id or "", safe=":,/")
        folder = (trigger.folder_path or "").strip("/")
        base = f"/sites/{site}/drive/root"
        path = f"{base}:/{urllib.parse.quote(folder)}:/children" if folder else f"{base}/children"
        body = graph.get(path, {"$top": "200", "$select": "id,name,size,createdDateTime,webUrl,file"})
        values = list(body.get("value", []))
        pages = 1
        while body.get("@odata.nextLink") and pages < SHAREPOINT_MAX_PAGES:
            body = graph.get_url(body["@odata.nextLink"])
            values.extend(body.get("value", []))
            pages += 1
        found = []
        for item in values:
            if "file" not in item:
                continue  # pasta
            at = _parse(item.get("createdDateTime"))
            if at is None or at < since:
                continue
            found.append(
                {
                    "at": at,
                    "ref": item.get("id", ""),
                    "match": _contains(item.get("name"), trigger.subject_contains),
                    "payload": {
                        "origem": "sharepoint",
                        "site": trigger.site_id,
                        "pasta": trigger.folder_path,
                        "arquivo": _clip(item.get("name")),
                        "tamanho": item.get("size"),
                        "criado_em": item.get("createdDateTime"),
                        "link": item.get("webUrl"),
                        "item_id": item.get("id"),
                    },
                }
            )
        found.sort(key=lambda f: f["at"])
        return found[:PAGE_SIZE]

    def _fetch(self, graph: GraphClient, trigger: InputTrigger, since: datetime) -> list[dict]:
        if trigger.kind == "mail":
            return self._fetch_mail(graph, trigger, since)
        return self._fetch_sharepoint(graph, trigger, since)

    # ----- ciclo -----
    def _known_refs(self, automation_id: int, refs: list[str]) -> set[str]:
        if not refs:
            return set()
        return set(
            self.db.execute(
                select(QueueItem.ref).where(QueueItem.automation_id == automation_id, QueueItem.ref.in_(refs))
            ).scalars()
        )

    def _has_task_waiting(self, automation_id: int) -> bool:
        """Task ainda por começar (inclusive agendada): ela reserva a fila quando iniciar. O sistema só admite uma task
        aberta por automação, então não há como criar outra enquanto ela existir."""
        return (
            self.db.execute(
                select(Task.id).where(Task.automation_id == automation_id, Task.status.in_(OPEN_BEFORE_START)).limit(1)
            ).first()
            is not None
        )

    def _pending_count(self, automation_id: int) -> int:
        return int(
            self.db.execute(
                select(func.count(QueueItem.id)).where(QueueItem.automation_id == automation_id, QueueItem.status == "pending")
            ).scalar_one()
            or 0
        )

    def _ensure_task(self, trigger: InputTrigger) -> None:
        """Cria uma task para consumir a fila se não houver uma ainda por começar (ela reserva os itens ao iniciar)."""
        if self._has_task_waiting(trigger.automation_id):
            trigger.needs_task = False
            return
        from app.repositories.task_repository import TaskRepository

        if TaskRepository(self.db).get_open_task_for_automation(trigger.automation_id, lock=False) is not None:
            # Há uma task em execução: ela já reservou a fila ao iniciar. Cria a próxima assim que terminar.
            trigger.needs_task = True
            return
        from app.schemas.task import TaskCreate
        from app.services.task_service import TaskService

        try:
            TaskService(self.db).create_manual_task(
                TaskCreate(automation_id=trigger.automation_id, execution_mode=ExecutionMode.API, correlation_id=f"input-trigger-{trigger.id}")
            )
            trigger.needs_task = False
            trigger.last_error = None
        except Exception as exc:  # noqa: BLE001 (automação inativa, credencial inválida...: tenta de novo no próximo ciclo)
            self.db.rollback()
            trigger = self.db.get(InputTrigger, trigger.id)
            trigger.needs_task = True
            trigger.last_error = f"Itens na fila, mas a task não foi criada: {str(exc)[:300]}"

    def poll_one(self, graph: GraphClient, trigger: InputTrigger, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        trigger.last_checked_at = now
        if trigger.cursor_at is None:
            trigger.cursor_at = now
            trigger.last_error = None
            self.db.commit()
            return 0
        added = 0
        if graph.configured:
            since = _utc(trigger.cursor_at)
            found = self._fetch(graph, trigger, since)
            for f in found:
                f["ref"] = _safe_ref(f["ref"])
            known = self._known_refs(trigger.automation_id, [f["ref"] for f in found])
            fresh = [f for f in found if f["match"] and f["ref"] and f["ref"] not in known]
            if fresh:
                result = QueueService(self.db).enqueue(
                    trigger.automation_id, [QueueItemIn(ref=f["ref"], payload=f["payload"]) for f in fresh]
                )
                added = int(result.get("added", 0))
                if added:
                    trigger.needs_task = True
            if found:
                latest = max(f["at"] for f in found if f["at"] is not None)
                trigger.cursor_at = max(latest, since)
            trigger.last_error = None
        if not trigger.needs_task and graph.configured and self._pending_count(trigger.automation_id) > 0:
            # Sobra na fila (mais de 200 de uma vez, task que caiu): garante uma task para consumir, sem esperar novo e-mail.
            trigger.needs_task = True
        if trigger.needs_task:
            self._ensure_task(trigger)
        self.db.commit()
        return added

    def poll_all(self, graph: GraphClient) -> dict:
        """Um ciclo sobre todos os gatilhos ativos. Nunca levanta: erro de um gatilho fica nele."""
        total = errors = 0
        if not graph.configured:
            return {"triggers": 0, "added": 0, "errors": 0, "configured": False}
        triggers = list(self.db.execute(select(InputTrigger).where(InputTrigger.active == true())).scalars())
        for trigger in triggers:
            trigger_id = trigger.id
            try:
                total += self.poll_one(graph, trigger)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                self.db.rollback()
                try:
                    fresh = self.db.get(InputTrigger, trigger_id)
                    fresh.last_error = (str(exc) if isinstance(exc, GraphError) else f"Erro inesperado: {type(exc).__name__}")[:500]
                    fresh.last_checked_at = datetime.now(UTC)
                    self.db.commit()
                except Exception:  # noqa: BLE001
                    self.db.rollback()
                logger.warning("Gatilho de entrada #%s falhou: %s", trigger_id, exc)
        return {"triggers": len(triggers), "added": total, "errors": errors, "configured": True}

    def test(self, graph: GraphClient, trigger_id: int) -> dict:
        """Lê (sem enfileirar nem mexer na marca d'água) o que chegou nas últimas 24 h: serve para a TI/usuário validar o acesso."""
        trigger = self.get(trigger_id)
        if not graph.configured:
            return {"ok": False, "message": "Microsoft Graph não configurado no servidor (GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET)."}
        try:
            from datetime import timedelta

            found = self._fetch(graph, trigger, datetime.now(UTC) - timedelta(hours=24))
        except GraphError as exc:
            return {"ok": False, "message": str(exc)}
        matching = [f for f in found if f["match"]]
        return {
            "ok": True,
            "message": f"Acesso funcionando. Últimas 24 h: {len(found)} item(ns), {len(matching)} dentro do filtro.",
            "amostra": [f["payload"] for f in matching[:3]],
        }
