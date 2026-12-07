"""Segunda rodada de correções (relatório do teste de estresse): liberação guardada, corrida de enfileirar, S10, e-mail em rajada."""
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ValidationException
from app.domain.enums import TaskStatus
from app.models.queue_item import QueueItem
from app.models.runner_token_state import RunnerTokenState
from app.services.graph_client import GraphClient
from app.services.input_trigger_service import InputTriggerService
from app.services.queue_service import QueueService
from app.services.token_rotation_service import TokenRotationService

from tests.test_concurrency_watchdog import Fixture
from tests.test_input_triggers import T0, FakeGraph, mail


def _items(*refs):
    return [SimpleNamespace(ref=r, payload={"n": r}) for r in refs]


class QueueGuardTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = QueueService(self.db)

    def test_liberar_task_antiga_nao_apaga_reserva_da_task_nova(self):
        antiga = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(antiga)
        nova = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        # a liberação da antiga devolve o item e a nova já o reservou antes de a primeira terminar o commit
        item = self.db.query(QueueItem).one()
        item.task_id = nova.id  # reserva da nova
        self.db.commit()
        self.svc.release_task_items(antiga.id, finished_ok=False)
        item = self.db.query(QueueItem).one()
        self.assertEqual((nova.id, "processing"), (item.task_id, item.status))

    def test_liberacao_devolve_ou_encerra_conforme_tentativas(self):
        t = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A", "B"))
        self.svc.claim_for_task(t)
        b = self.db.query(QueueItem).filter_by(ref="B").one()
        b.attempts = 99
        self.db.commit()
        self.svc.release_task_items(t.id, finished_ok=False)
        st = {q.ref: (q.status, q.task_id) for q in self.db.query(QueueItem).all()}
        self.assertEqual(("pending", None), st["A"])
        self.assertEqual("system_error", st["B"][0])

    def test_terminou_ok_sem_reportar_vira_erro_de_sistema(self):
        t = self.fx.task(self.auto, self.version, status=TaskStatus.RUNNING, runner=self.runner)
        self.svc.enqueue(self.auto.id, _items("A"))
        self.svc.claim_for_task(t)
        self.svc.release_task_items(t.id, finished_ok=True)
        self.assertEqual("system_error", self.db.query(QueueItem).one().status)

    def test_corrida_de_enfileirar_nao_duplica_nem_estoura(self):
        self.db.commit()  # o rollback do retry não pode levar a fixture junto
        original = self.svc._enqueue_once
        calls = []

        def corrida(automation_id, items):
            calls.append(1)
            if len(calls) == 1:
                raise IntegrityError("insert", {}, Exception("uq_queue_items_open_ref"))
            return original(automation_id, items)

        with mock.patch.object(self.svc, "_enqueue_once", side_effect=corrida):
            out = self.svc.enqueue(self.auto.id, _items("A"))
        self.assertEqual(2, len(calls))
        self.assertEqual(1, out["added"])
        self.assertEqual(1, self.db.query(QueueItem).count())

    def test_indice_unico_barra_ref_aberto_repetido_mas_nao_o_encerrado(self):
        self.svc.enqueue(self.auto.id, _items("A"))
        self.db.add(QueueItem(automation_id=self.auto.id, ref="A", status="pending", payload="{}"))
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()
        q = self.db.query(QueueItem).one()
        q.status = "success"
        self.db.commit()
        self.assertEqual(1, self.svc.enqueue(self.auto.id, _items("A"))["added"])  # já encerrado: pode entrar de novo


class RotationRaceTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.svc = TokenRotationService(self.db)

    def test_rotate_sem_pedido_nao_cria_linha(self):
        with self.assertRaises(ValidationException):
            self.svc.rotate(self.runner, "x" * 48)
        self.assertEqual(0, self.db.query(RunnerTokenState).count())

    def test_criacao_simultanea_do_estado_usa_a_linha_do_outro(self):
        self.svc.request(self.runner.id)
        self.assertEqual(1, self.db.query(RunnerTokenState).count())
        self.assertEqual(1, self.svc.request(self.runner.id) and self.db.query(RunnerTokenState).count())


class MailBurstTests(unittest.TestCase):
    def test_rajada_maior_que_uma_pagina_e_lida_inteira(self):
        fx = Fixture()
        db = fx.db
        runner = fx.runner()
        auto, _ = fx.automation(runners=(runner,))
        http = FakeGraph()
        graph = GraphClient("t", "c", "segredo", http=http)
        svc = InputTriggerService(db)
        trig = svc.create(dict(automation_id=auto.id, kind="mail", name="Caixa", mailbox="fiscal@alz.com.br"))
        svc.poll_one(graph, trig, now=T0)
        prox = "https://graph.microsoft.com/v1.0/users/x/mailFolders/inbox/messages?$skiptoken=2"
        http.routes.update(
            {
                "skiptoken=2": (200, {"value": [mail("C", 1), mail("D", 1)]}),
                "/messages": (200, {"value": [mail("A", 1), mail("B", 1)], "@odata.nextLink": prox}),
            }
        )
        self.assertEqual(4, svc.poll_one(graph, trig, now=T0 + timedelta(minutes=3)))


if __name__ == "__main__":
    unittest.main()
