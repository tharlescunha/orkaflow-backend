"""Fila de entrada: busca por ref, paginação, ações em lote e contadores/disjuntor na lista de automações."""
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

from app.core.exceptions import NotFoundException
from app.models.auto_protection import AutoProtection
from app.models.queue_item import QueueItem
from app.services.automation_service import AutomationService
from app.services.queue_service import QueueService

from tests.test_concurrency_watchdog import Fixture


def _items(*refs):
    return [SimpleNamespace(ref=r, payload=None) for r in refs]


class QueueBulkTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.auto, _ = self.fx.automation()
        self.other, _ = self.fx.automation()
        self.svc = QueueService(self.db)

    def _set(self, ref, status, automation=None):
        row = self.db.query(QueueItem).filter_by(ref=ref, automation_id=(automation or self.auto).id).order_by(QueueItem.id.desc()).first()
        row.status = status
        self.db.commit()

    def test_search_by_ref_is_case_insensitive_and_escapes_wildcards(self):
        self.svc.enqueue(self.auto.id, _items("PED-100", "ped-200", "A_B", "AXB", "100%", "[x]"))
        refs = lambda **kw: sorted(i["ref"] for i in self.svc.list_items(self.auto.id, **kw)["items"])
        self.assertEqual(refs(ref="PED"), ["PED-100", "ped-200"])
        self.assertEqual(refs(ref="a_b"), ["A_B"])  # _ não vira curinga
        self.assertEqual(refs(ref="%"), ["100%"])
        self.assertEqual(refs(ref="[x]"), ["[x]"])
        data = self.svc.list_items(self.auto.id, ref="ped")
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["counts"]["pending"], 6)  # counts continua sendo da fila inteira

    def test_pagination_with_offset_and_total(self):
        self.svc.enqueue(self.auto.id, _items(*[f"R{i}" for i in range(5)]))
        page = self.svc.list_items(self.auto.id, limit=2, offset=2)
        self.assertEqual([i["ref"] for i in page["items"]], ["R2", "R3"])
        self.assertEqual(page["total"], 5)

    def test_retry_errors_requeues_only_errors_and_respects_open_refs(self):
        self.svc.enqueue(self.auto.id, _items("A", "B", "C", "D"))
        self._set("A", "business_error")
        self._set("B", "system_error")
        self._set("C", "canceled")
        # "A" ganha um novo item aberto: o erro antigo não pode voltar (índice único de ref aberto).
        self.svc.enqueue(self.auto.id, _items("A"))
        result = self.svc.retry_errors(self.auto.id)
        self.assertEqual((result["affected"], result["skipped"]), (1, 1))
        self.assertEqual(self.db.query(QueueItem).filter_by(ref="B").one().status, "pending")
        self.assertEqual(self.db.query(QueueItem).filter_by(ref="C").one().status, "canceled")
        # Segunda chamada: não sobra o que recolocar além do conflito.
        again = self.svc.retry_errors(self.auto.id)
        self.assertEqual(again["affected"], 0)

    def test_retry_errors_dedupes_same_ref_in_batch(self):
        self.svc.enqueue(self.auto.id, _items("X"))
        self._set("X", "system_error")
        self.svc.enqueue(self.auto.id, _items("X"))
        self._set("X", "business_error")  # dois erros com a mesma ref
        result = self.svc.retry_errors(self.auto.id)
        self.assertEqual((result["affected"], result["skipped"]), (1, 1))
        open_count = self.db.query(QueueItem).filter_by(ref="X", status="pending").count()
        self.assertEqual(open_count, 1)

    def test_cancel_pending_only_touches_pending_of_this_automation(self):
        self.svc.enqueue(self.auto.id, _items("A", "B", "C"))
        self.svc.enqueue(self.other.id, _items("A"))
        self._set("C", "processing")
        result = self.svc.cancel_pending(self.auto.id)
        self.assertEqual(result["affected"], 2)
        self.assertEqual(self.svc.list_items(self.auto.id)["counts"]["processing"], 1)
        self.assertEqual(self.svc.list_items(self.other.id)["counts"]["pending"], 1)

    def test_bulk_unknown_automation(self):
        with self.assertRaises(NotFoundException):
            self.svc.retry_errors(99999)
        with self.assertRaises(NotFoundException):
            self.svc.cancel_pending(99999)


class AutomationListQueueTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.a, _ = self.fx.automation()
        self.b, _ = self.fx.automation()
        QueueService(self.db).enqueue(self.a.id, _items("1", "2", "3"))
        for ref, status in (("2", "business_error"), ("3", "system_error")):
            self.db.query(QueueItem).filter_by(ref=ref, automation_id=self.a.id).one().status = status
        self.db.add(AutoProtection(kind="breaker", target_id=self.a.id, state="open", opened_at=datetime.now(UTC), reason="3 falhas"))
        self.db.commit()
        self.db.expire_all()

    def test_counters_and_breaker_flag(self):
        with mock.patch("app.services.auto_protection_service.settings") as cfg:
            cfg.automation_breaker_failures = 3
            listed = {i["id"]: i for i in AutomationService.list(self.db)}
        self.assertEqual((listed[self.a.id]["queue_pending"], listed[self.a.id]["queue_errors"]), (1, 2))
        self.assertTrue(listed[self.a.id]["paused_by_system"])
        self.assertEqual(listed[self.a.id]["paused_reason"], "3 falhas")
        self.assertEqual((listed[self.b.id]["queue_pending"], listed[self.b.id]["queue_errors"]), (0, 0))
        self.assertFalse(listed[self.b.id]["paused_by_system"])

    def test_breaker_flag_off_when_breaker_disabled(self):
        listed = {i["id"]: i for i in AutomationService.list(self.db)}  # padrão: disjuntor desligado
        self.assertFalse(listed[self.a.id]["paused_by_system"])
        self.assertEqual(listed[self.a.id]["queue_errors"], 2)


if __name__ == "__main__":
    unittest.main()
