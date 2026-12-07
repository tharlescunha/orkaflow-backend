"""P5: gatilhos de entrada (e-mail do Outlook e arquivo do SharePoint) -> fila da automação (P6) -> task. Graph simulado."""
import unittest
from datetime import UTC, datetime, timedelta

from app.core.exceptions import NotFoundException, ValidationException
from app.domain.enums import TaskStatus
from app.models.input_trigger import InputTrigger
from app.models.queue_item import QueueItem
from app.models.task import Task
from app.services.graph_client import GraphClient, GraphError
from app.services.input_trigger_service import InputTriggerService

from tests.test_concurrency_watchdog import Fixture

T0 = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)


def iso(minutes):
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGraph:
    """http simulado: login + respostas por trecho da URL."""

    def __init__(self):
        self.routes = {}  # trecho da url -> (status, corpo)
        self.calls = []
        self.logins = 0
        self.first_get_401 = False

    def __call__(self, method, url, headers, data):
        self.calls.append((method, url))
        if "oauth2/v2.0/token" in url:
            self.logins += 1
            return 200, {"access_token": f"tok{self.logins}", "expires_in": 3600}
        if self.first_get_401:
            self.first_get_401 = False
            return 401, {"error": {"code": "InvalidAuthenticationToken", "message": "expirou"}}
        for trecho, resp in self.routes.items():
            if trecho in url:
                return resp
        return 404, {"error": {"code": "NotFound", "message": "sem rota"}}


def mail(id_, minutes, subject="Pedido 1", sender="cliente@x.com"):
    return {"id": id_, "subject": subject, "from": {"emailAddress": {"address": sender}}, "receivedDateTime": iso(minutes),
            "hasAttachments": True, "webLink": "https://outlook/" + id_}


def arquivo(id_, minutes, name="nota.xlsx", pasta=False):
    item = {"id": id_, "name": name, "size": 10, "createdDateTime": iso(minutes), "webUrl": "https://sp/" + id_}
    item["folder" if pasta else "file"] = {}
    return item


class InputTriggerTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.http = FakeGraph()
        self.graph = GraphClient("tenant", "client", "segredo", http=self.http)
        self.svc = InputTriggerService(self.db)

    def _trigger(self, **kw):
        data = dict(automation_id=self.auto.id, kind="mail", name="Caixa fiscal", mailbox="fiscal@alz.com.br")
        data.update(kw)
        return self.svc.create(data)

    def _tasks(self):
        return self.db.query(Task).filter(Task.automation_id == self.auto.id).count()

    def _refs(self):
        return [q.ref for q in self.db.query(QueueItem).filter_by(automation_id=self.auto.id).order_by(QueueItem.id)]

    # ----- cliente Graph -----
    def test_nao_configurado_nao_chama_a_rede(self):
        g = GraphClient(None, None, None, http=self.http)
        self.assertFalse(g.configured)
        with self.assertRaises(GraphError):
            g.get("/x")
        self.assertEqual([], self.http.calls)
        self.assertEqual(0, self.svc.poll_all(g)["triggers"])

    def test_token_em_cache_e_renovado_no_401(self):
        self.http.routes["/ping"] = (200, {"ok": 1})
        self.graph.get("/ping")
        self.graph.get("/ping")
        self.assertEqual(1, self.http.logins)
        self.http.first_get_401 = True
        self.graph.get("/ping")
        self.assertEqual(2, self.http.logins)

    def test_erro_do_graph_nao_vaza_segredo(self):
        self.http.routes["/ping"] = (403, {"error": {"code": "Authorization_RequestDenied", "message": "sem permissao"}})
        with self.assertRaises(GraphError) as ctx:
            self.graph.get("/ping")
        self.assertIn("403", str(ctx.exception))
        self.assertNotIn("segredo", str(ctx.exception))

    # ----- cadastro -----
    def test_validacoes_do_cadastro(self):
        with self.assertRaises(ValidationException):
            self._trigger(mailbox=None)
        with self.assertRaises(ValidationException):
            self._trigger(kind="sharepoint", site_id=None)
        with self.assertRaises(NotFoundException):
            self._trigger(automation_id=99999)

    def test_trocar_o_lugar_recomeca_a_marca_dagua(self):
        t = self._trigger()
        t.cursor_at = T0
        self.db.commit()
        self.svc.update(t.id, {"name": "Outro nome"})
        self.assertIsNotNone(self.db.get(InputTrigger, t.id).cursor_at)
        self.svc.update(t.id, {"mailbox": "outra@alz.com.br"})
        self.assertIsNone(self.db.get(InputTrigger, t.id).cursor_at)

    # ----- e-mail -----
    def test_primeiro_ciclo_so_fixa_a_marca_dagua(self):
        t = self._trigger()
        self.http.routes["/messages"] = (200, {"value": [mail("A", 5)]})
        self.assertEqual(0, self.svc.poll_one(self.graph, t, now=T0))
        self.assertEqual([], self._refs())
        self.assertEqual([], [c for c in self.http.calls if "/messages" in c[1]])

    def test_email_novo_vira_item_e_task_uma_vez_so(self):
        t = self._trigger(sender_contains="cliente@", subject_contains="pedido")
        self.svc.poll_one(self.graph, t, now=T0)
        self.http.routes["/messages"] = (
            200,
            {"value": [mail("A", 1), mail("B", 2, subject="Propaganda"), mail("C", 3, sender="outro@y.com"), mail("D", 4, subject="PEDIDO 9")]},
        )
        antes = self._tasks()
        self.assertEqual(2, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=5)))
        self.assertEqual(["A", "D"], self._refs())
        self.assertEqual(antes + 1, self._tasks())
        item = self.db.query(QueueItem).filter_by(ref="A").one()
        self.assertIn("Pedido 1", item.payload)
        self.assertIn("cliente@x.com", item.payload)
        t = self.db.get(InputTrigger, t.id)
        self.assertEqual(iso(4), t.cursor_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertFalse(t.needs_task)
        # mesma resposta de novo (limite `ge` repete o último): sem duplicar item nem task
        self.assertEqual(0, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=6)))
        self.assertEqual(["A", "D"], self._refs())
        self.assertEqual(antes + 1, self._tasks())

    def test_nao_cria_segunda_task_se_ja_ha_uma_por_comecar(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        antes = self._tasks()
        self.http.routes["/messages"] = (200, {"value": [mail("A", 1)]})
        self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=2))
        self.assertEqual(antes, self._tasks())
        self.assertEqual(["A"], self._refs())

    def test_task_nao_criada_deixa_pendente_e_tenta_de_novo(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        self.auto.active = False
        self.db.commit()
        self.http.routes["/messages"] = (200, {"value": [mail("A", 1)]})
        antes = self._tasks()
        self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=2))
        t = self.db.get(InputTrigger, t.id)
        self.assertTrue(t.needs_task)
        self.assertIn("task não foi criada", t.last_error)
        self.assertEqual(["A"], self._refs())
        self.assertEqual(antes, self._tasks())
        self.auto.active = True
        self.db.commit()
        self.http.routes["/messages"] = (200, {"value": []})
        self.svc.poll_one(self.graph, self.db.get(InputTrigger, t.id), now=T0 + timedelta(minutes=3))
        self.assertEqual(antes + 1, self._tasks())
        self.assertFalse(self.db.get(InputTrigger, t.id).needs_task)

    # ----- SharePoint -----
    def test_sharepoint_so_arquivos_novos(self):
        t = self._trigger(kind="sharepoint", mailbox=None, site_id="alz.sharepoint.com:/sites/Fiscal:", folder_path="Entrada", subject_contains=".xlsx")
        self.svc.poll_one(self.graph, t, now=T0)
        self.http.routes["/children"] = (
            200,
            {"value": [arquivo("F0", -30), arquivo("F1", 2), arquivo("F2", 3, name="foto.png"), arquivo("P1", 4, pasta=True), arquivo("F3", 5, name="b.xlsx")]},
        )
        self.assertEqual(2, self.svc.poll_one(self.graph, t, now=T0 + timedelta(minutes=6)))
        self.assertEqual(["F1", "F3"], self._refs())
        url = [c[1] for c in self.http.calls if "/children" in c[1]][0]
        self.assertIn("/sites/alz.sharepoint.com:/sites/Fiscal:/drive/root:/Entrada:/children", url)

    # ----- ciclo geral -----
    def test_erro_de_um_gatilho_nao_para_os_outros(self):
        quebrado = self._trigger(name="quebrado", mailbox="ruim@alz.com.br")
        bom = self._trigger(name="bom", mailbox="bom@alz.com.br")
        for t in (quebrado, bom):
            self.svc.poll_one(self.graph, t, now=T0)
        self.http.routes["ruim%40alz.com.br"] = (403, {"error": {"code": "ErrorAccessDenied", "message": "negado"}})
        self.http.routes["bom%40alz.com.br"] = (200, {"value": [mail("A", 1)]})
        resumo = self.svc.poll_all(self.graph)
        self.assertEqual((2, 1, 1), (resumo["triggers"], resumo["added"], resumo["errors"]))
        self.assertIn("403", self.db.get(InputTrigger, quebrado.id).last_error)
        self.assertEqual(["A"], self._refs())

    def test_inativo_nao_e_lido(self):
        t = self._trigger()
        self.svc.poll_one(self.graph, t, now=T0)
        self.svc.update(t.id, {"active": False})
        self.http.calls.clear()
        self.assertEqual(0, self.svc.poll_all(self.graph)["triggers"])
        self.assertEqual([], self.http.calls)

    def test_teste_le_sem_enfileirar(self):
        t = self._trigger()
        self.http.routes["/messages"] = (200, {"value": [mail("A", 1)]})
        res = self.svc.test(self.graph, t.id)
        self.assertTrue(res["ok"])
        self.assertEqual(1, len(res["amostra"]))
        self.assertEqual([], self._refs())
        self.assertIsNone(self.db.get(InputTrigger, t.id).cursor_at)
        self.http.routes["/messages"] = (403, {"error": {"code": "ErrorAccessDenied", "message": "negado"}})
        res = self.svc.test(self.graph, t.id)
        self.assertFalse(res["ok"])
        self.assertIn("403", res["message"])
        self.assertFalse(self.svc.test(GraphClient(None, None, None, http=self.http), t.id)["ok"])


if __name__ == "__main__":
    unittest.main()
