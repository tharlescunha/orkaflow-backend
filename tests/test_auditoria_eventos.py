"""Auditoria automática (audit_events): montagem do evento, máscara de segredos, gravação, consulta e middleware."""
import asyncio
import json
import unittest
from unittest import mock

from fastapi import FastAPI, Request
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import deps
from app.core.database import Base
from app.integration.api_guide import GUIDE
from app.models.audit_event import AuditEvent
from app.services import audit_event_service as svc


def _event(**over):
    base = dict(
        method="POST", path="/api/v1/automations/12/stop", status_code=200, duration_ms=5, ip="1.1.1.1",
        user_agent="ua", state={"audit_user_id": 1, "audit_login": "ana"}, body=None,
    )
    base.update(over)
    return svc.build_event(**base)


class BuildEventTests(unittest.TestCase):
    def test_split_path_entidade_id_e_acao(self):
        self.assertEqual(("automations", 12, "stop"), svc.split_path("/api/v1/automations/12/stop", "POST"))
        self.assertEqual(("users", None, "create"), svc.split_path("/api/v1/users", "POST"))
        self.assertEqual(("users", 3, "delete"), svc.split_path("/api/v1/users/3", "DELETE"))
        self.assertEqual(("users", 3, "update"), svc.split_path("/api/v1/users/3", "PUT"))

    def test_so_grava_alteracoes_e_fora_worker_e_health(self):
        self.assertTrue(svc.should_audit("POST", "/api/v1/tasks"))
        self.assertTrue(svc.should_audit("DELETE", "/api/v1/tasks/1"))
        self.assertFalse(svc.should_audit("GET", "/api/v1/tasks"))
        self.assertFalse(svc.should_audit("POST", "/api/v1/worker/heartbeat"))
        self.assertFalse(svc.should_audit("POST", "/api/v1/health/x"))

    def test_consulta_sigilosa_e_gravada_e_leitura_comum_nao(self):
        self.assertTrue(svc.should_audit("GET", "/api/v1/credentials/5/items/3/reveal"))
        self.assertTrue(svc.should_audit("GET", "/api/v1/runners/2/token-rotation"))
        self.assertTrue(svc.should_audit("GET", "/api/v1/tasks/9/parameters"))
        self.assertTrue(svc.should_audit("GET", "/api/v1/audit/events/export"))
        self.assertFalse(svc.should_audit("GET", "/api/v1/credentials/5"))
        self.assertFalse(svc.should_audit("GET", "/api/v1/tasks/9"))
        ev = _event(method="GET", path="/api/v1/credentials/5/items/3/reveal")
        self.assertEqual(("credentials", 5, "GET"), (ev["entity"], ev["entity_id"], ev["method"]))
        self.assertTrue(ev["action"].endswith("reveal"))

    def test_segredos_mascarados_e_texto_cortado(self):
        body = json.dumps({"name": "x", "password": "abc", "nested": {"api_token": "t", "ok": 1}, "big": "a" * 500}).encode()
        out = svc.summarize_body(body)
        self.assertNotIn("abc", out)
        self.assertNotIn('"t"', out)
        data = json.loads(out)
        self.assertEqual("***", data["password"])
        self.assertEqual("***", data["nested"]["api_token"])
        self.assertEqual(1, data["nested"]["ok"])
        self.assertLessEqual(len(data["big"]), 201)
        self.assertIsNone(svc.summarize_body(b"nao e json"))

    def test_detalhe_tem_teto(self):
        body = json.dumps({f"k{i}": "v" * 150 for i in range(40)}).encode()
        self.assertLessEqual(len(svc.summarize_body(body)), svc.MAX_DETAIL_CHARS + 1)

    def test_anonimo_nao_e_gravado(self):
        self.assertIsNone(_event(state={}, status_code=401))

    def test_painel_e_token(self):
        self.assertEqual("painel", _event()["source"])
        ev = _event(state={"audit_user_id": 1, "audit_login": "ana", "audit_source": "token", "audit_token_prefix": "ork_abcdefgh"})
        self.assertEqual("token", ev["source"])
        self.assertEqual("ork_abcdefgh", ev["token_prefix"])

    def test_login_recusado_e_gravado_sem_usuario_e_sem_senha(self):
        ev = _event(path="/api/v1/auth/login", status_code=401, state={"audit_login": "joao"}, body=b'{"login":"joao","password":"segredo"}')
        self.assertEqual("login", ev["source"])
        self.assertEqual("joao", ev["user_login"])
        self.assertIn("recusado", ev["detail"])
        self.assertNotIn("segredo", ev["detail"])

    def test_mcp_so_com_ferramenta_de_escrita(self):
        self.assertIsNone(_event(path="/api/v1/mcp", state={"audit_user_id": 1, "audit_login": "a", "audit_source": "mcp"}))
        ev = _event(path="/api/v1/mcp", state={"audit_user_id": 1, "audit_login": "a", "audit_source": "mcp", "audit_mcp_tools": ["parar_task {\"task_id\": 4}"]})
        self.assertEqual("mcp", ev["source"])
        self.assertIn("parar_task", ev["detail"])

    def test_desligado_por_configuracao(self):
        with mock.patch.object(svc.settings, "audit_events_enabled", False):
            self.assertFalse(svc.should_audit("POST", "/api/v1/tasks"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _f(conn, _r):
            from datetime import UTC, datetime

            conn.create_function("sysdatetimeoffset", 0, lambda: datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"))

        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)
        self.engine = engine
        svc._disabled_until = 0.0

    def test_grava_lista_filtra_e_exporta(self):
        with mock.patch("app.core.database.SessionLocal", self.Session):
            svc.write_event(_event())
            svc.write_event(_event(state={"audit_user_id": 2, "audit_login": "bia", "audit_source": "token", "audit_token_prefix": "ork_x"}, status_code=500))
            svc.write_event(_event(path="/api/v1/users", method="DELETE", state={"audit_user_id": 1, "audit_login": "ana"}))
        db = self.Session()
        rows, total = svc.list_events(db)
        self.assertEqual(3, total)
        self.assertEqual("users", rows[0].entity)  # mais nova primeiro
        self.assertEqual(1, svc.list_events(db, user="bia")[1])
        self.assertEqual(1, svc.list_events(db, source="token")[1])
        self.assertEqual(1, svc.list_events(db, status="erro")[1])
        self.assertEqual(2, svc.list_events(db, status="ok")[1])
        self.assertEqual(1, svc.list_events(db, method="delete")[1])
        self.assertEqual(2, svc.list_events(db, entity="automations")[1])
        self.assertEqual(2, svc.list_events(db, limit=2)[0].__len__())
        self.assertEqual(1, len(svc.list_events(db, skip=2)[0]))
        csv_text = svc.export_csv(db, user="bia")
        lines = csv_text.strip().splitlines()
        self.assertEqual(2, len(lines))
        self.assertTrue(lines[0].startswith("data_hora;usuario;origem"))
        self.assertIn("bia", lines[1])

    def test_sem_tabela_nao_levanta_e_pausa(self):
        AuditEvent.__table__.drop(self.engine)
        with mock.patch("app.core.database.SessionLocal", self.Session):
            svc.write_event(_event())  # não levanta
            self.assertGreater(svc._disabled_until, 0)
            calls = []
            with mock.patch("app.core.database.SessionLocal", side_effect=lambda: calls.append(1)):
                svc.write_event(_event())
            self.assertEqual([], calls)  # pausada: nem tenta
        svc._disabled_until = 0.0


class MiddlewareTests(unittest.TestCase):
    """O middleware real: a rota ainda recebe o corpo e o evento sai com o usuário que a dependência identificou."""

    def _call(self, app, method, path, body=b"", headers=None):
        sent = []
        hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())] + (headers or [])

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            sent.append(msg)

        scope = {
            "type": "http", "http_version": "1.1", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
            "headers": hdrs, "client": ("9.9.9.9", 1), "server": ("t", 80), "scheme": "http", "root_path": "",
        }

        async def run():
            await app(scope, receive, send)
            await asyncio.sleep(0.2)  # deixa o executor gravar

        asyncio.run(run())
        status = next(m["status"] for m in sent if m["type"] == "http.response.start")
        payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return status, payload

    def _app(self):
        from app.main import log_requests

        app = FastAPI()
        app.middleware("http")(log_requests)

        @app.post("/api/v1/things/{tid}/go")
        async def go(tid: int, request: Request):
            request.state.audit_user_id = 7
            request.state.audit_login = "carla"
            return {"echo": await request.json()}

        @app.get("/api/v1/things")
        async def lst():
            return {"ok": True}

        return app

    def test_rota_recebe_o_corpo_e_o_evento_e_gravado(self):
        captured = []
        with mock.patch.object(svc, "write_event", side_effect=captured.append):
            status, payload = self._call(self._app(), "POST", "/api/v1/things/5/go", b'{"a": 1, "password": "x"}')
        self.assertEqual(200, status)
        self.assertEqual({"echo": {"a": 1, "password": "x"}}, json.loads(payload))
        self.assertEqual(1, len(captured))
        ev = captured[0]
        self.assertEqual(("carla", "things", 5, "go", "painel"), (ev["user_login"], ev["entity"], ev["entity_id"], ev["action"], ev["source"]))
        self.assertNotIn('"x"', ev["detail"])

    def test_leitura_nao_gera_evento(self):
        captured = []
        with mock.patch.object(svc, "write_event", side_effect=captured.append):
            status, _ = self._call(self._app(), "GET", "/api/v1/things")
        self.assertEqual(200, status)
        self.assertEqual([], captured)

    def test_falha_na_auditoria_nao_derruba_a_requisicao(self):
        with mock.patch.object(svc, "build_event", side_effect=RuntimeError("boom")):
            status, payload = self._call(self._app(), "POST", "/api/v1/things/5/go", b'{"a": 1}')
        self.assertEqual(200, status)
        self.assertEqual({"echo": {"a": 1}}, json.loads(payload))


class ProtecaoTests(unittest.TestCase):
    def test_token_restrito_nao_alcanca_a_auditoria(self):
        self.assertIn("/audit", deps.SCOPED_BLOCKED_PREFIXES)

    def test_rotas_de_auditoria_estao_no_guia(self):
        self.assertIn("GET /api/v1/audit/events", GUIDE)
        self.assertIn("GET /api/v1/audit/events/export", GUIDE)

    def test_rotas_exigem_admin(self):
        from app.api.v1.audit_events import router

        self.assertTrue(router.dependencies)


if __name__ == "__main__":
    unittest.main()
