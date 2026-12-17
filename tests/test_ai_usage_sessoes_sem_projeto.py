"""AI Usage: listar sessões sem repositório Git e ligá-las a um projeto (só onde não há repositório)."""
import unittest
from datetime import UTC, datetime, timedelta

from app.api.deps import require_admin
from app.api.v1 import ai_usage as ai_usage_routes
from app.core.exceptions import ValidationException
from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageSession, AiUsageToolCall
from app.services.ai_usage_service import AiUsageService
from app.services.telemetry_ingest_service import TelemetryIngestService

from tests.test_ai_usage_filtros import of
from tests.test_concurrency_watchdog import Fixture
from tests.test_telemetry_ingest import api_request, log, logs_payload

T0 = datetime(2026, 12, 8, 13, 0, 0, tzinfo=UTC)


class SessoesSemProjetoTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = AiUsageService(self.db)
        ingest = TelemetryIngestService(self.db)
        ingest.ingest_logs(logs_payload(
            api_request(T0, 1, "SEMGIT", output_tokens=1000, input_tokens=0),
            api_request(T0 + timedelta(minutes=5), 2, "SEMGIT", output_tokens=500, input_tokens=0, model="claude-sonnet-5-5"),
            log("tool_result", T0, 3, "SEMGIT", tool_name="Read", success="true", duration_ms=5, tool_result_size_bytes=10),
            log("api_error", T0, 4, "SEMGIT", status_code=500, attempt=1),
            api_request(T0 + timedelta(hours=1), 5, "COMGIT", output_tokens=700, input_tokens=0),
            of(api_request(T0 + timedelta(hours=2), 6, "OUTRO", output_tokens=300, input_tokens=0), "bia@empresa.com.br"),
        ))
        # Sessões SEMGIT e OUTRO chegaram de pasta sem Git: sem nome e sem endereço de repositório.
        for model in (AiUsageCall, AiUsageToolCall, AiUsageEvent):
            self.db.query(model).filter(model.session_id.in_(["SEMGIT", "OUTRO"])).update(
                {"repo_name": None, **({"repo_url": None})}, synchronize_session=False
            )
        self.db.commit()
        self.now = T0 + timedelta(hours=6)

    def _list(self, **kw):
        return self.svc.unassigned_sessions(days=7, now=self.now, **kw)

    def test_lista_so_sessoes_sem_repositorio_git(self):
        data = self._list()
        self.assertEqual(sorted(s["session_id"] for s in data["sessions"]), ["OUTRO", "SEMGIT"])
        self.assertEqual(data["total"], 2)
        semgit = next(s for s in data["sessions"] if s["session_id"] == "SEMGIT")
        self.assertEqual((semgit["calls"], semgit["tokens"]), (2, 1500))
        self.assertEqual(semgit["email"], "ana@empresa.com.br")
        self.assertEqual(semgit["model"], "claude-opus-5-5")  # o de mais tokens
        self.assertIn("orkaflow-backend", data["known_projects"])

    def test_filtro_de_pessoa_e_paginacao(self):
        self.assertEqual([s["session_id"] for s in self._list(email="bia@empresa.com.br")["sessions"]], ["OUTRO"])
        pagina = self._list(limit=1)
        self.assertEqual((len(pagina["sessions"]), pagina["total"]), (1, 2))
        self.assertEqual(pagina["sessions"][0]["session_id"], "OUTRO")  # a mais recente primeiro

    def test_atribuir_grava_nas_tabelas_e_some_da_lista(self):
        out = self.svc.assign_project(["SEMGIT"], "  Sistema   ELO ")
        self.assertEqual(out["repo_name"], "Sistema ELO")
        self.assertEqual(out["rows_changed"]["ai_usage_calls"], 2)
        self.assertEqual(out["rows_changed"]["ai_usage_tool_calls"], 1)
        self.assertEqual(out["rows_changed"]["ai_usage_events"], 1)
        self.assertEqual({c.repo_name for c in self.db.query(AiUsageCall).filter_by(session_id="SEMGIT")}, {"Sistema ELO"})
        self.assertEqual([s["session_id"] for s in self._list()["sessions"]], ["OUTRO"])
        # com include_assigned a sessão volta, já com o nome
        voltou = next(s for s in self._list(include_assigned=True)["sessions"] if s["session_id"] == "SEMGIT")
        self.assertEqual(voltou["repo_name"], "Sistema ELO")
        self.assertIn("Sistema ELO", self._list()["known_projects"])

    def test_nao_mexe_em_sessao_com_repositorio_git(self):
        out = self.svc.assign_project(["COMGIT"], "Outro nome")
        self.assertEqual(out["rows_total"], 0)
        self.assertEqual(self.db.query(AiUsageCall).filter_by(session_id="COMGIT").one().repo_name, "orkaflow-backend")

    def test_repetir_nao_muda_e_trocar_ou_limpar_funciona(self):
        self.svc.assign_project(["SEMGIT"], "A")
        self.svc.assign_project(["SEMGIT"], "A")
        self.svc.assign_project(["SEMGIT"], "B")
        self.assertEqual({c.repo_name for c in self.db.query(AiUsageCall).filter_by(session_id="SEMGIT")}, {"B"})
        self.svc.assign_project(["SEMGIT"], "")
        self.assertEqual({c.repo_name for c in self.db.query(AiUsageCall).filter_by(session_id="SEMGIT")}, {None})
        self.assertEqual(len(self._list()["sessions"]), 2)

    def test_nao_altera_outras_sessoes_nem_sessao_de_inicio(self):
        self.svc.assign_project(["SEMGIT"], "A")
        self.assertIsNone(self.db.query(AiUsageCall).filter_by(session_id="OUTRO").one().repo_name)
        self.assertEqual(self.db.query(AiUsageSession).filter(AiUsageSession.repo_name == "A").count(), 0)

    def test_valida_nome_e_quantidade(self):
        for ruim in ("?? C--Users-temp", "x" * 201, "ola\x07mundo"):
            with self.assertRaises(ValidationException):
                self.svc.assign_project(["SEMGIT"], ruim)
        with self.assertRaises(ValidationException):
            self.svc.assign_project([], "A")
        with self.assertRaises(ValidationException):
            self.svc.assign_project([f"s{i}" for i in range(201)], "A")
        self.assertIsNone(self.db.query(AiUsageCall).filter_by(session_id="SEMGIT").first().repo_name)

    def test_rotas_exigem_administrador(self):
        wanted = {"/ai-usage/unassigned-sessions": "GET", "/ai-usage/assign-project": "POST"}
        found = 0
        for route in ai_usage_routes.router.routes:
            if route.path in wanted and wanted[route.path] in route.methods:
                found += 1
                self.assertTrue(any(dep.call is require_admin for dep in route.dependant.dependencies), route.path)
        self.assertEqual(found, 2)


if __name__ == "__main__":
    unittest.main()
