"""Correções da revisão independente de 08/12/2026 (testador adversarial e revisor): fila, gatilhos, relatório, espera longa."""
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from pydantic import ValidationError

from app.domain.enums import TaskStatus
from app.models.input_trigger import InputTrigger
from app.models.queue_item import QueueItem
from app.models.task import Task
from app.schemas.input_trigger import InputTriggerUpdate
from app.services.graph_client import GraphClient, GraphError
from app.services.input_trigger_service import InputTriggerService, _safe_ref
from app.services.queue_service import QueueService
from app.services.task_report_service import STEP_RE, _cell

from tests.test_concurrency_watchdog import Fixture
from tests.test_input_triggers import T0, FakeGraph, arquivo, iso, mail


def _items(*refs):
    return [SimpleNamespace(ref=r, payload={"n": r}) for r in refs]


class QueueSweepTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = QueueService(self.db)

    def test_varredura_libera_itens_de_task_que_terminou_por_outro_caminho(self):
        task = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A", "B", "C"))
        self.svc.claim_for_task(task)
        task.status = TaskStatus.TIMEOUT  # watchdog/painel encerraram sem passar pelo finish_task
        self.db.commit()
        self.assertEqual(1, self.svc.release_all_orphans())
        self.assertEqual({"pending"}, {q.status for q in self.db.query(QueueItem).all()})
        self.assertEqual(0, self.svc.release_all_orphans())  # nada mais preso

    def test_varredura_nao_toca_task_em_andamento(self):
        task = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(task)
        self.assertEqual(0, self.svc.release_all_orphans())
        self.assertEqual("processing", self.db.query(QueueItem).one().status)


class TriggerFixesTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.http = FakeGraph()
        self.graph = GraphClient("t", "c", "segredo", http=self.http)
        self.svc = InputTriggerService(self.db)

    def _trigger(self, **kw):
        data = dict(automation_id=self.auto.id, kind="mail", name="Caixa", mailbox="fiscal@alz.com.br")
        data.update(kw)
        return self.svc.create(data)

    def _tasks(self):
        return self.db.query(Task).filter(Task.automation_id == self.auto.id).count()

    def test_task_agendada_consome_a_fila_na_hora_dela_sem_erro(self):
        # O sistema admite uma task aberta por automação: a agendada reserva os itens quando iniciar.
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        futura = self.fx.task(self.auto, self.version, status=TaskStatus.SCHEDULED)
        futura.requested_start_at = datetime.now(UTC) + timedelta(days=1)
        self.db.commit()
        antes = self._tasks()
        self.http.routes["/messages"] = (200, {"value": [mail("A", 1)]})
        self.assertEqual(1, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=2)))
        t = self.db.get(InputTrigger, t.id)
        self.assertEqual(antes, self._tasks())
        self.assertIsNone(t.last_error)
        self.assertFalse(t.needs_task)

    def test_task_em_execucao_nao_gera_erro_e_a_proxima_e_criada_depois(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        rodando = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.http.routes["/messages"] = (200, {"value": [mail("A", 1)]})
        antes = self._tasks()
        self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=2))
        t = self.db.get(InputTrigger, t.id)
        self.assertEqual(antes, self._tasks())
        self.assertIsNone(t.last_error)
        self.assertTrue(t.needs_task)
        rodando.status = TaskStatus.FINISHED
        self.db.commit()
        self.http.routes["/messages"] = (200, {"value": []})
        self.svc.poll_one(self.graph, self.db.get(InputTrigger, t.id), now=T0 + timedelta(minutes=3))
        self.assertEqual(antes + 1, self._tasks())

    def test_sobra_na_fila_sem_novo_email_ainda_ganha_task(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        QueueService(self.db).enqueue(self.auto.id, _items("X1", "X2"))  # sobra de uma task anterior
        antes = self._tasks()
        self.http.routes["/messages"] = (200, {"value": []})
        self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=2))
        self.assertEqual(antes + 1, self._tasks())

    def test_reativar_recomeca_de_agora(self):
        t = self._trigger()
        t.cursor_at = T0 - timedelta(days=30)
        self.db.commit()
        self.svc.update(t.id, {"active": False})
        self.assertIsNotNone(self.db.get(InputTrigger, t.id).cursor_at)
        self.svc.update(t.id, {"active": True})
        self.assertIsNone(self.db.get(InputTrigger, t.id).cursor_at)

    def test_ref_gigante_nao_trava_o_gatilho(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        longa = "AAMk" + "x" * 400
        self.http.routes["/messages"] = (200, {"value": [mail(longa, 1), mail("B", 2)]})
        self.assertEqual(2, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=3)))
        refs = [q.ref for q in self.db.query(QueueItem).all()]
        self.assertTrue(all(len(r) <= 200 for r in refs))
        self.assertEqual(_safe_ref(longa), _safe_ref(longa))
        self.assertNotEqual(_safe_ref(longa), _safe_ref(longa + "y"))
        self.assertIsNone(self.db.get(InputTrigger, t.id).last_error)

    def test_sharepoint_segue_a_paginacao(self):
        t = self._trigger(kind="sharepoint", mailbox=None, site_id="alz.sharepoint.com:/sites/F:")
        self.svc.poll_one(self.graph, t, now=T0)
        proxima = "https://graph.microsoft.com/v1.0/sites/x/drive/root/children?$skiptoken=2"
        paginas = {
            "skiptoken=2": (200, {"value": [arquivo("F2", 2)]}),
            "root/children": (200, {"value": [arquivo("F1", 1)], "@odata.nextLink": proxima}),
        }
        self.http.routes.update(paginas)
        self.assertEqual(2, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=3)))

    def test_paginacao_fora_do_graph_e_recusada(self):
        with self.assertRaises(GraphError):
            self.graph.get_url("https://evil.example.com/steal")
        self.assertEqual([], [c for c in self.http.calls if "evil" in c[1]])

    def test_patch_com_null_explicito_e_recusado(self):
        for campo in ("name", "active"):
            with self.assertRaises(ValidationError):
                InputTriggerUpdate(**{campo: None})
        self.assertEqual({"mailbox": None}, InputTriggerUpdate(mailbox=None).model_dump(exclude_unset=True))


class ReportFixesTests(unittest.TestCase):
    def test_etapa_com_milhares_de_digitos_nao_derruba(self):
        self.assertIsNone(STEP_RE.match("Etapa " + "9" * 5000 + ": x"))
        self.assertEqual("12", STEP_RE.match("Etapa 12 de 40: x").group(1))

    def test_caracteres_proibidos_no_xml_saem_da_celula(self):
        xml = _cell("A1", "ok￾￿\ud800fim")
        self.assertNotIn("￾", xml)
        self.assertNotIn("￿", xml)
        xml.encode("utf-8")  # surrogate solto daria UnicodeEncodeError


class LongPollRouteTests(unittest.TestCase):
    def test_cada_consulta_termina_com_commit(self):
        from app.api.v1 import worker_tasks

        db = mock.Mock()
        service = mock.Mock()
        service.get_next_task.return_value = {"found": False}
        payload = SimpleNamespace(wait_seconds=6)
        settings = SimpleNamespace(long_poll_max_seconds=6, long_poll_max_waiters=10)
        with mock.patch.object(worker_tasks, "WorkerService", return_value=service), \
             mock.patch.object(worker_tasks, "get_settings", return_value=settings), \
             mock.patch("app.services.long_poll.time.sleep"):
            ticks = iter([0.0, 0.0, 2.0, 4.0, 7.0, 9.0])
            with mock.patch("app.services.long_poll.time.monotonic", side_effect=lambda: next(ticks, 99.0)):
                worker_tasks.get_next_task(payload, db)
        self.assertEqual(service.get_next_task.call_count, db.commit.call_count)
        self.assertGreater(db.commit.call_count, 1)


if __name__ == "__main__":
    unittest.main()
