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
        self.assertFalse(svc.should_audit("GET", "/api/v1/runners/2/token-rotation"))  # só consulta o estado, sem segredo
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

    def _call(self, app, method, path, body=b"", headers=None, content_length=True):
        sent = []
        hdrs = [(b"content-type", b"application/json")] + ([(b"content-length", str(len(body)).encode())] if content_length else []) + (headers or [])

        state = {"sent": False}

        async def receive():
            if not state["sent"]:
                state["sent"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.sleep(0.05)
            return {"type": "http.disconnect"}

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
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            status, payload = self._call(self._app(), "POST", "/api/v1/things/5/go", b'{"a": 1, "password": "x"}')
        self.assertEqual(200, status)
        self.assertEqual({"echo": {"a": 1, "password": "x"}}, json.loads(payload))
        self.assertEqual(1, len(captured))
        ev = captured[0]
        self.assertEqual(("carla", "things", 5, "go", "painel"), (ev["user_login"], ev["entity"], ev["entity_id"], ev["action"], ev["source"]))
        self.assertNotIn('"x"', ev["detail"])

    def test_leitura_nao_gera_evento(self):
        captured = []
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            status, _ = self._call(self._app(), "GET", "/api/v1/things")
        self.assertEqual(200, status)
        self.assertEqual([], captured)

    def test_falha_na_auditoria_nao_derruba_a_requisicao(self):
        with mock.patch.object(svc, "build_event", side_effect=RuntimeError("boom")):
            status, payload = self._call(self._app(), "POST", "/api/v1/things/5/go", b'{"a": 1}')
        self.assertEqual(200, status)
        self.assertEqual({"echo": {"a": 1}}, json.loads(payload))


class MiddlewareExtraTests(MiddlewareTests):
    def test_streaming_e_desconexao_nao_quebram(self):
        from starlette.responses import StreamingResponse

        app = self._app()

        @app.post("/api/v1/things/stream")
        async def stream(request: Request):
            await request.body()

            async def gen():
                yield b"a"
                yield b"b"

            return StreamingResponse(gen())

        with mock.patch.object(svc, "submit"):
            status, payload = self._call(app, "POST", "/api/v1/things/stream", b'{"a": 1}')
        self.assertEqual((200, b"ab"), (status, payload))

    def test_sem_content_length_nao_le_corpo_mas_rota_recebe(self):
        captured = []
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            status, payload = self._call(self._app(), "POST", "/api/v1/things/5/go", b'{"a": 1}', content_length=False)
        self.assertEqual(200, status)
        self.assertEqual({"echo": {"a": 1}}, json.loads(payload))
        self.assertIn("corpo não gravado", captured[0]["detail"])

    def test_corpo_grande_nao_e_lido_pelo_middleware(self):
        big = json.dumps({"pad": "a" * 70000}).encode()
        captured = []
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            status, _ = self._call(self._app(), "POST", "/api/v1/things/5/go", big)
        self.assertEqual(200, status)
        self.assertIn("corpo não gravado", captured[0]["detail"])

    def test_erro_500_tambem_e_registrado(self):
        app = self._app()

        @app.delete("/api/v1/things/{tid}")
        async def boom(tid: int, request: Request):
            request.state.audit_user_id = 7
            request.state.audit_login = "carla"
            raise RuntimeError("estourou")

        captured = []
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            try:
                self._call(app, "DELETE", "/api/v1/things/5")
            except Exception:  # noqa: BLE001
                pass
        self.assertEqual(1, len(captured))
        self.assertEqual(500, captured[0]["status_code"])


class HardeningTests(unittest.TestCase):
    def setUp(self):
        svc._login_seen.clear()
        svc._disabled_until = 0.0

    def test_cadastro_de_maquina_nao_e_ignorado(self):
        self.assertTrue(svc.should_audit("POST", "/api/v1/worker/registration/"))
        self.assertFalse(svc.should_audit("POST", "/api/v1/worker/heartbeat"))

    def test_login_recusado_repetido_vira_uma_linha_e_429_nenhuma(self):
        kw = dict(path="/api/v1/auth/login", state={"audit_login": "joao"})
        self.assertIsNotNone(_event(status_code=401, **kw))
        self.assertIsNone(_event(status_code=401, **kw))  # mesmo IP+login em seguida
        self.assertIsNone(_event(status_code=429, **kw))
        self.assertIsNotNone(_event(status_code=200, **kw))  # sucesso sempre

    def test_login_com_caminho_parecido_nao_conta(self):
        self.assertIsNone(_event(path="/api/v1/auth/login-foo", state={"audit_login": "x"}, status_code=404))

    def test_csv_nao_vira_formula(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        db = Session()
        db.add(AuditEvent(user_login="=cmd|' /C calc'!A0", source="login", method="POST", path="/auth/login"))
        db.commit()
        out = svc.export_csv(db)
        self.assertIn(";'=cmd", out)
        self.assertNotIn(";=cmd", out)

    def test_segredo_em_texto_livre_e_chaves_novas_mascarados(self):
        out = svc.summarize_body(json.dumps({"description": "password=hunter2 api_key=abc", "dsn": "x", "jwt": "y", "note": "Bearer abc.def"}).encode())
        for leak in ("hunter2", "abc", '"x"', '"y"'):
            self.assertNotIn(leak, out)

    def test_login_sanitizado(self):
        ev = _event(path="/api/v1/auth/login", status_code=200, state={"audit_login": "a" + chr(0) + "b" + chr(10) + "z" * 200})
        self.assertLessEqual(len(ev["user_login"]), 100)
        self.assertNotIn(chr(0), ev["user_login"])
        self.assertNotIn(chr(10), ev["user_login"])

    def test_fila_cheia_descarta_e_conta_sem_levantar(self):
        before = svc.stats()["dropped"]
        with mock.patch.object(svc, "_pending", svc.MAX_QUEUE):
            svc.submit(_event())
        self.assertEqual(before + 1, svc.stats()["dropped"])

    def test_cinco_falhas_seguidas_pausam(self):
        svc._consecutive_failures = 0
        with mock.patch("app.core.database.SessionLocal", side_effect=RuntimeError("banco fora")):
            for _ in range(5):
                svc.write_event(_event())
        self.assertGreater(svc.stats()["paused_seconds"], 0)
        svc._disabled_until = 0.0

    def test_filtro_escapa_curinga(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        db.add(AuditEvent(user_login="ana", source="painel", method="POST", path="/x", detail="100% certo"))
        db.add(AuditEvent(user_login="bia", source="painel", method="POST", path="/y", detail="outro"))
        db.commit()
        self.assertEqual(1, svc.list_events(db, text="100%")[1])
        self.assertEqual(0, svc.list_events(db, user="%")[1])
        self.assertEqual(1, svc.list_events(db, user="an")[1])

    def test_token_read_tambem_nao_alcanca_a_auditoria(self):
        from types import SimpleNamespace

        from app.core.exceptions import ForbiddenException

        for scope in ("read", "operate"):
            req = SimpleNamespace(state=SimpleNamespace(token_scope=scope), method="GET", url=SimpleNamespace(path="/api/v1/audit/events"))
            with self.assertRaises(ForbiddenException):
                deps.token_scope_guard(req, current_user=object())


class NomeEIdTests(unittest.TestCase):
    def test_nome_lido_antes_de_apagar(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _f(conn, _r):
            from datetime import UTC, datetime

            conn.create_function("sysdatetimeoffset", 0, lambda: datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"))

        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine, expire_on_commit=False)
        from app.models.repository import Repository

        db = Session()
        repo = Repository(name="Repo do Auditor")
        db.add(repo)
        db.commit()
        with mock.patch("app.core.database.SessionLocal", Session):
            self.assertEqual("Repo do Auditor", svc.lookup_label(f"/api/v1/repositories/{repo.id}"))
            self.assertIsNone(svc.lookup_label("/api/v1/repositories/999"))
            self.assertIsNone(svc.lookup_label("/api/v1/things/1"))  # rota desconhecida: sem nome, sem erro

    def test_evento_leva_nome_e_id_criado(self):
        ev = _event(path="/api/v1/bots/", label=None, created={"id": 42, "name": "Bot Novo"})
        self.assertEqual((42, "Bot Novo"), (ev["entity_id"], ev["entity_label"]))
        ev = _event(method="DELETE", path="/api/v1/bots/7", label="Bot Velho")
        self.assertEqual((7, "Bot Velho"), (ev["entity_id"], ev["entity_label"]))

    def test_resposta_de_criacao_chega_igual_e_o_id_e_gravado(self):
        captured = []
        from app.main import log_requests

        app = FastAPI()
        app.middleware("http")(log_requests)

        @app.post("/api/v1/bots/")
        async def create(request: Request):
            request.state.audit_user_id = 1
            request.state.audit_login = "ana"
            return {"id": 9, "name": "Bot Criado"}

        mw = MiddlewareTests()
        with mock.patch.object(svc, "submit", side_effect=captured.append):
            status, payload = mw._call(app, "POST", "/api/v1/bots/", b'{"name": "Bot Criado"}')
        self.assertEqual((200, {"id": 9, "name": "Bot Criado"}), (status, json.loads(payload)))
        self.assertEqual((9, "Bot Criado"), (captured[0]["entity_id"], captured[0]["entity_label"]))

    def test_role_invalida_e_recusada(self):
        from pydantic import ValidationError

        from app.schemas.user import UserUpdate

        with self.assertRaises(ValidationError):
            UserUpdate(role="user")
        self.assertEqual("viewer", UserUpdate(role="viewer").role)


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
