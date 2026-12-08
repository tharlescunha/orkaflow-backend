"""Fila de entrada por automação (P6). Tudo aqui é opt-in: sem itens na fila, as tasks seguem como sempre.

As operações do worker (reservar ao iniciar, reconciliar ao terminar) nunca derrubam a task: erro vira log e segue.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictException, NotFoundException, ValidationException
from app.models.automation import Automation
from app.domain.enums import TaskStatus
from app.models.queue_item import MAX_ATTEMPTS, QUEUE_STATUSES, QueueItem
from app.models.task import Task

logger = logging.getLogger(__name__)

ENQUEUE_MAX_PER_CALL = 1000
PENDING_MAX_PER_AUTOMATION = 20000
PAYLOAD_MAX_BYTES = 20_000
CLAIM_MAX_PER_TASK = 200
RESULT_STATUSES = ("success", "business_error", "system_error")
BULK_MAX_PER_CALL = 5000  # ações em lote (recolocar erros) por chamada
SWEEP_GRACE_SECONDS = 300  # varredura só devolve itens de task encerrada há mais que isso
FINAL_TASK_STATUSES = ("finished", "error", "timeout", "forced_stop", "canceled")


def _like(value: str) -> str:
    esc = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")
    return f"%{esc}%"


class QueueService:
    def __init__(self, db: Session):
        self.db = db

    def _automation(self, automation_id: int) -> Automation:
        automation = self.db.get(Automation, automation_id)
        if automation is None:
            raise NotFoundException("Automação não encontrada.")
        return automation

    # ----- lado do painel / API -----
    def enqueue(self, automation_id: int, items: list) -> dict:
        try:
            return self._enqueue_once(automation_id, items)
        except IntegrityError:
            # Corrida: outro processo enfileirou o mesmo ref no meio. Relê o que já está aberto e refaz (sem duplicar).
            self.db.rollback()
            try:
                return self._enqueue_once(automation_id, items)
            except IntegrityError:
                self.db.rollback()
                raise ConflictException("Outro envio para esta fila aconteceu ao mesmo tempo. Tente de novo.")

    def _enqueue_once(self, automation_id: int, items: list) -> dict:
        self._automation(automation_id)
        if not items:
            raise ValidationException("Envie ao menos um item.")
        if len(items) > ENQUEUE_MAX_PER_CALL:
            raise ValidationException(f"No máximo {ENQUEUE_MAX_PER_CALL} itens por chamada.")

        # Comparação sem diferenciar maiúscula/minúscula: o índice único do SQL Server (collation padrão) não diferencia.
        open_refs = {
            r.casefold()
            for r in self.db.execute(
                select(QueueItem.ref).where(
                    QueueItem.automation_id == automation_id, QueueItem.status.in_(("pending", "processing"))
                )
            ).scalars()
        }
        pending_now = int(
            self.db.execute(
                select(func.count(QueueItem.id)).where(
                    QueueItem.automation_id == automation_id, QueueItem.status == "pending"
                )
            ).scalar_one()
            or 0
        )
        added = duplicated = 0
        for raw in items:
            ref = (raw.ref or "").strip()[:200]
            if not ref:
                raise ValidationException("Todo item precisa de `ref` (identificador do item).")
            payload = None
            if raw.payload is not None:
                payload = json.dumps(raw.payload, ensure_ascii=False)
                if len(payload.encode("utf-8")) > PAYLOAD_MAX_BYTES:
                    raise ValidationException(f"O item `{ref}` passa de {PAYLOAD_MAX_BYTES // 1000} KB.")
            if ref.casefold() in open_refs:
                duplicated += 1
                continue
            if pending_now + added >= PENDING_MAX_PER_AUTOMATION:
                raise ValidationException(f"A fila desta automação já tem {PENDING_MAX_PER_AUTOMATION} itens pendentes.")
            self.db.add(QueueItem(automation_id=automation_id, ref=ref, payload=payload, status="pending"))
            open_refs.add(ref.casefold())
            added += 1
        self.db.commit()
        return {"automation_id": automation_id, "added": added, "duplicated": duplicated}

    def list_items(
        self, automation_id: int, *, status: str | None = None, limit: int = 200, ref: str | None = None, offset: int = 0
    ) -> dict:
        self._automation(automation_id)
        counts = dict(
            self.db.execute(
                select(QueueItem.status, func.count(QueueItem.id))
                .where(QueueItem.automation_id == automation_id)
                .group_by(QueueItem.status)
            ).all()
        )
        conditions = [QueueItem.automation_id == automation_id]
        if status:
            if status.strip().lower() not in QUEUE_STATUSES:
                raise ValidationException("Status inválido.")
            conditions.append(QueueItem.status == status.strip().lower())
        term = (ref or "").strip()
        if term:
            # LIKE escapado (%, _ e [ são curingas no SQL Server); lower() dos dois lados para não diferenciar maiúscula.
            conditions.append(func.lower(QueueItem.ref).like(_like(term.lower()), escape="\\"))
        # Total com os filtros aplicados: a tela usa para paginar.
        total = int(self.db.execute(select(func.count(QueueItem.id)).where(*conditions)).scalar_one() or 0)
        rows = (
            self.db.execute(
                select(QueueItem)
                .where(*conditions)
                .order_by(QueueItem.id.asc())
                .offset(max(0, int(offset or 0)))
                .limit(max(1, min(limit, 1000)))
            )
            .scalars()
            .all()
        )
        return {
            "automation_id": automation_id,
            "counts": {s: int(counts.get(s, 0)) for s in QUEUE_STATUSES},
            "total": total,
            "items": [self._serialize(r) for r in rows],
        }

    def retry_errors(self, automation_id: int) -> dict:
        """Recoloca na fila os itens com erro (business_error/system_error) da automação, em uma transação só.

        Respeita o índice único de ref aberto: ref que já está pendente/em andamento, ou que repete dentro do lote
        (mais de um erro com a mesma ref), não é recolocado de novo e conta em `skipped`. Vale o erro mais recente.
        """
        self._automation(automation_id)
        try:
            open_refs = {
                r.casefold()
                for r in self.db.execute(
                    select(QueueItem.ref).where(
                        QueueItem.automation_id == automation_id, QueueItem.status.in_(("pending", "processing"))
                    )
                ).scalars()
            }
            pending_now = int(
                self.db.execute(
                    select(func.count(QueueItem.id)).where(
                        QueueItem.automation_id == automation_id, QueueItem.status == "pending"
                    )
                ).scalar_one()
                or 0
            )
            rows = self.db.execute(
                select(QueueItem.id, QueueItem.ref)
                .where(QueueItem.automation_id == automation_id, QueueItem.status.in_(("business_error", "system_error")))
                .order_by(QueueItem.id.desc())
                .limit(BULK_MAX_PER_CALL + 1)
            ).all()
            truncated = len(rows) > BULK_MAX_PER_CALL
            ids: list[int] = []
            skipped = 0
            for item_id, ref in rows[:BULK_MAX_PER_CALL]:
                key = (ref or "").casefold()
                if key in open_refs or pending_now + len(ids) >= PENDING_MAX_PER_AUTOMATION:
                    skipped += 1
                    continue
                open_refs.add(key)
                ids.append(item_id)
            for start in range(0, len(ids), 500):  # lotes pequenos: o SQL Server limita ~2100 parâmetros por comando
                chunk = ids[start : start + 500]
                self.db.execute(
                    update(QueueItem)
                    .where(
                        QueueItem.id.in_(chunk),
                        QueueItem.automation_id == automation_id,
                        QueueItem.status.in_(("business_error", "system_error")),
                    )
                    .values(status="pending", task_id=None, attempts=0, message=None)
                )
            self.db.commit()
            return {"automation_id": automation_id, "affected": len(ids), "skipped": skipped, "truncated": truncated}
        except IntegrityError:
            self.db.rollback()  # outro envio ao mesmo tempo ocupou uma ref: nada foi alterado
            raise ConflictException("Outro envio para esta fila aconteceu ao mesmo tempo. Tente de novo.")
        except Exception:
            self.db.rollback()
            raise

    def cancel_pending(self, automation_id: int) -> dict:
        """Retira da fila todos os itens pendentes da automação (viram `canceled`; não apaga). Um UPDATE só, atômico:
        item que uma task reservou no meio (processing) não é tocado."""
        self._automation(automation_id)
        try:
            result = self.db.execute(
                update(QueueItem)
                .where(QueueItem.automation_id == automation_id, QueueItem.status == "pending")
                .values(status="canceled")
            )
            self.db.commit()
            return {"automation_id": automation_id, "affected": int(result.rowcount or 0), "skipped": 0, "truncated": False}
        except Exception:
            self.db.rollback()
            raise

    def cancel(self, automation_id: int, item_id: int) -> dict:
        item = self._get(automation_id, item_id)
        if item.status != "pending":
            raise ValidationException("Só item pendente pode ser cancelado.")
        item.status = "canceled"
        self.db.commit()
        return self._serialize(item)

    def retry(self, automation_id: int, item_id: int) -> dict:
        item = self._get(automation_id, item_id)
        if item.status not in ("business_error", "system_error", "canceled"):
            raise ValidationException("Só item com erro ou cancelado volta para a fila.")
        clash = self.db.execute(
            select(func.count(QueueItem.id)).where(
                QueueItem.automation_id == automation_id,
                QueueItem.ref == item.ref,
                QueueItem.status.in_(("pending", "processing")),
            )
        ).scalar_one()
        if clash:
            raise ValidationException("Já existe um item pendente com esta referência.")
        item.status, item.task_id, item.attempts, item.message = "pending", None, 0, None
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()  # duas chamadas ao mesmo tempo: o índice único barrou a segunda
            raise ValidationException("Já existe um item pendente com esta referência.")
        return self._serialize(item)

    def _get(self, automation_id: int, item_id: int) -> QueueItem:
        item = self.db.get(QueueItem, item_id)
        if item is None or item.automation_id != automation_id:
            raise NotFoundException("Item da fila não encontrado.")
        return item

    @staticmethod
    def _serialize(row: QueueItem) -> dict:
        payload = None
        if row.payload:
            try:
                payload = json.loads(row.payload)
            except ValueError:
                payload = None
        return {
            "id": row.id,
            "ref": row.ref,
            "payload": payload,
            "status": row.status,
            "task_id": row.task_id,
            "attempts": row.attempts,
            "message": row.message,
            "created_at": row.created_at,
        }

    # ----- lado do worker (nunca derruba a task) -----
    def claim_for_task(self, task, limit: int = CLAIM_MAX_PER_TASK) -> list[dict]:
        """Reserva itens pendentes da automação da task. Repetir a chamada devolve os mesmos itens (idempotente)."""
        limit = max(1, min(int(limit or CLAIM_MAX_PER_TASK), CLAIM_MAX_PER_TASK))
        try:
            mine = self._processing_of(task.id)
            if mine:
                return [self._serialize(r) for r in mine]
            self._release_orphans(task.automation_id)
            ids = list(
                self.db.execute(
                    select(QueueItem.id)
                    .where(QueueItem.automation_id == task.automation_id, QueueItem.status == "pending")
                    .order_by(QueueItem.id.asc())
                    .limit(limit)
                ).scalars()
            )
            if not ids:
                return []
            # UPDATE condicional: se outra task pegou o item no meio, ele simplesmente não entra nesta.
            self.db.execute(
                update(QueueItem)
                .where(QueueItem.id.in_(ids), QueueItem.status == "pending")
                .values(status="processing", task_id=task.id, attempts=QueueItem.attempts + 1)
            )
            self.db.commit()
            return [self._serialize(r) for r in self._processing_of(task.id)]
        except Exception:  # noqa: BLE001
            logger.exception("Fila: falha ao reservar itens para a task #%s", getattr(task, "id", "?"))
            self.db.rollback()
            return []

    def _release_orphans(self, automation_id: int) -> None:
        """Itens presos em 'processing' por task que já acabou por outro caminho (parada manual, watchdog, timeout)."""
        stuck = self.db.execute(
            select(QueueItem.task_id)
            .join(Task, Task.id == QueueItem.task_id)
            .where(
                QueueItem.automation_id == automation_id,
                QueueItem.status == "processing",
                Task.status.in_([s for s in TaskStatus if s.value in FINAL_TASK_STATUSES]),
            )
            .distinct()
        ).scalars().all()
        for task_id in stuck:
            task = self.db.get(Task, task_id)
            self.release_task_items(task_id, finished_ok=bool(task and task.status == TaskStatus.FINISHED))

    def release_all_orphans(self, max_tasks: int = 200) -> int:
        """Varredura geral (watchdog): itens 'processing' cuja task já terminou por qualquer caminho (parada pelo painel,
        timeout, queda). Devolve quantas tasks tiveram itens liberados. Nunca levanta."""
        try:
            # Carência: o worker ainda pode mandar o resultado dos itens logo depois de a task ser encerrada (timeout/parada).
            grace = datetime.now(UTC) - timedelta(seconds=SWEEP_GRACE_SECONDS)
            stuck = self.db.execute(
                select(QueueItem.task_id)
                .join(Task, Task.id == QueueItem.task_id)
                .where(
                    QueueItem.status == "processing",
                    Task.status.in_([s for s in TaskStatus if s.value in FINAL_TASK_STATUSES]),
                    or_(Task.finished_at.is_(None), Task.finished_at <= grace),
                )
                .distinct()
                .limit(max_tasks)
            ).scalars().all()
            for task_id in stuck:
                task = self.db.get(Task, task_id)
                self.release_task_items(task_id, finished_ok=bool(task and task.status == TaskStatus.FINISHED))
            return len(stuck)
        except Exception:  # noqa: BLE001
            logger.exception("Fila: falha na varredura de itens presos")
            self.db.rollback()
            return 0

    def _processing_of(self, task_id: int) -> list[QueueItem]:
        return list(
            self.db.execute(
                select(QueueItem)
                .where(QueueItem.task_id == task_id, QueueItem.status == "processing")
                .order_by(QueueItem.id.asc())
            ).scalars()
        )

    def apply_task_item_results(self, task_id: int, results: list[tuple[str, str, str | None]]) -> None:
        """maestro.item(ref, status): fecha o item da fila reservado por esta task. Sem item correspondente, ignora."""
        try:
            for ref, status, message in results:
                if status not in RESULT_STATUSES:
                    continue
                self.db.execute(
                    update(QueueItem)
                    .where(QueueItem.task_id == task_id, QueueItem.ref == ref, QueueItem.status == "processing")
                    .values(status=status, message=(message or None))
                )
            self.db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Fila: falha ao fechar itens da task #%s", task_id)
            self.db.rollback()

    def release_task_items(self, task_id: int, finished_ok: bool) -> None:
        """Task terminou: o que ficou 'processing' sem resultado. Sucesso sem relatar -> system_error (visível, dá para
        recolocar); falha/parada -> volta para a fila até MAX_ATTEMPTS."""
        try:
            # UPDATEs guardados por (task_id, status='processing'): duas liberações simultâneas (finish_task, varredura do
            # watchdog, claim da próxima task) nunca apagam a reserva que outra task acabou de fazer.
            mine = and_(QueueItem.task_id == task_id, QueueItem.status == "processing")
            if finished_ok:
                self.db.execute(
                    update(QueueItem).where(mine).values(status="system_error", message="O robô terminou sem reportar este item.")
                )
            else:
                self.db.execute(
                    update(QueueItem)
                    .where(mine, QueueItem.attempts >= MAX_ATTEMPTS)
                    .values(status="system_error", message=f"A task caiu {MAX_ATTEMPTS} vezes com este item.")
                )
                self.db.execute(
                    update(QueueItem)
                    .where(mine, QueueItem.attempts < MAX_ATTEMPTS)
                    .values(status="pending", task_id=None, message="Devolvido à fila: a task terminou sem reportar.")
                )
            self.db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Fila: falha ao devolver itens da task #%s", task_id)
            self.db.rollback()
