"""Telemetria do Claude Code: tudo que chega é guardado (coluna `extra` / `attrs`), MENOS os campos de texto de conteúdo."""
import json
import unittest
from datetime import UTC, datetime

from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageMetric, AiUsageSession, AiUsageToolCall
from app.services.telemetry_ingest_service import KEY_CATALOG, TelemetryIngestService, _extra_json, _is_content

from tests.test_concurrency_watchdog import Fixture
from tests.test_telemetry_ingest import api_request, attrs, log, logs_payload, nano, who, RESOURCE

T0 = datetime(2026, 12, 8, 15, 0, 0, tzinfo=UTC)
SEGREDOS = ("SEGREDO-PEDIDO", "SEGREDO-RESPOSTA", "SEGREDO-PARAMETRO", "SEGREDO-SAIDA", "SEGREDO-ERRO", "SEGREDO-CORPO")


class GuardaTudoTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = TelemetryIngestService(self.db)
        KEY_CATALOG.reset()

    def tearDown(self):
        self.db.close()

    def test_chamada_guarda_plano_sistema_e_conta_no_extra(self):
        record = api_request(T0, 1, **{"anthropic.plan": "max", "anthropic.seat_type": "premium", "os.type": "windows",
                                       "terminal.type": "vscode", "organization.id": "org-1", "context_window_size": 200000})
        self.svc.ingest_logs(logs_payload(record))
        extra = json.loads(self.db.query(AiUsageCall).one().extra)
        self.assertEqual(extra["anthropic.plan"], "max")
        self.assertEqual(extra["os.type"], "windows")
        self.assertEqual(extra["context_window_size"], 200000)
        self.assertEqual(extra["service.name"], "claude-code")  # campo do recurso (resource)

    def test_extra_nao_repete_o_que_ja_tem_coluna(self):
        self.svc.ingest_logs(logs_payload(api_request(T0, 1)))
        extra = json.loads(self.db.query(AiUsageCall).one().extra or "{}")
        for coluna in ("model", "input_tokens", "output_tokens", "user.email", "session.id", "request_id"):
            self.assertNotIn(coluna, extra)

    def test_nenhum_texto_de_conteudo_e_guardado_em_lugar_nenhum(self):
        self.svc.ingest_logs(logs_payload(
            api_request(T0, 1, prompt="SEGREDO-PEDIDO", error="SEGREDO-ERRO"),
            log("user_prompt", T0, 2, prompt="SEGREDO-PEDIDO", prompt_text="SEGREDO-PEDIDO", prompt_length=14),
            log("assistant_response", T0, 3, response="SEGREDO-RESPOSTA", response_length=16),
            log("tool_result", T0, 4, tool_name="Bash", success="true", tool_parameters="SEGREDO-PARAMETRO",
                tool_input="SEGREDO-PARAMETRO", tool_output="SEGREDO-SAIDA", tool_result_size_bytes=10),
            log("tool_decision", T0, 5, tool_name="Bash", decision="accept", tool_parameters="SEGREDO-PARAMETRO"),
            log("api_error", T0, 6, status_code=500, error="SEGREDO-ERRO", message="SEGREDO-ERRO"),
            log("api_request_body", T0, 7, body="SEGREDO-CORPO", request_body="SEGREDO-CORPO"),
            log("hook_execution_complete", T0, 8, hook_name="x", stdout_chars="5", hook_output="SEGREDO-SAIDA"),
        ))
        total = 0
        for model in (AiUsageCall, AiUsageToolCall, AiUsageEvent, AiUsageMetric, AiUsageSession):
            for row in self.db.query(model).all():
                total += 1
                dump = " ".join(str(v) for v in row.__dict__.values())
                for segredo in SEGREDOS:
                    self.assertNotIn(segredo, dump, f"{segredo} vazou em {model.__name__}")
        self.assertGreaterEqual(total, 8)
        self.assertNotIn("SEGREDO", json.dumps(KEY_CATALOG.snapshot()))

    def test_tamanhos_e_ids_entram(self):
        self.svc.ingest_logs(logs_payload(log("assistant_response", T0, 1, response="SEGREDO-RESPOSTA", response_length=16, **{"message.uuid": "m-1"})))
        attrs_ = json.loads(self.db.query(AiUsageEvent).one().attrs)
        self.assertEqual(attrs_["response_length"], 16)
        self.assertEqual(attrs_["message.uuid"], "m-1")
        self.assertNotIn("response", attrs_)

    def test_eventos_de_hook_plugin_e_mcp_antes_descartados_agora_entram(self):
        self.svc.ingest_logs(logs_payload(
            log("hook_execution_start", T0, 1, hook_name="h", num_hooks="2"),
            log("plugin_loaded", T0, 2, **{"plugin.name": "superpowers", "has_hooks": True}),
            log("mcp_server_connection", T0, 3, status="connected", transport_type="stdio"),
            log("permission_mode_changed", T0, 4, from_mode="default", to_mode="plan"),
        ))
        nomes = sorted(e.event_name for e in self.db.query(AiUsageEvent).all())
        self.assertEqual(nomes, ["hook_execution_start", "mcp_server_connection", "permission_mode_changed", "plugin_loaded"])
        plugin = next(e for e in self.db.query(AiUsageEvent).all() if e.event_name == "plugin_loaded")
        self.assertEqual(json.loads(plugin.attrs)["plugin.name"], "superpowers")

    def test_metricas_de_custo_e_tokens_entram_mas_nao_mudam_os_totais(self):
        def point(value, **kv):
            return {"startTimeUnixNano": nano(T0), "timeUnixNano": nano(T0), "asInt": str(value), "attributes": attrs(**{**who(), **kv})}

        payload = {"resourceMetrics": [{"resource": RESOURCE, "scopeMetrics": [{"metrics": [
            {"name": "claude_code.cost.usage", "sum": {"dataPoints": [point(3, model="claude-opus-5-5")]}},
            {"name": "claude_code.token.usage", "sum": {"dataPoints": [point(999, type="input", model="claude-opus-5-5", **{"anthropic.plan": "max"})]}},
        ]}]}]}
        out = self.svc.ingest_metrics(payload)
        self.assertEqual((out["metrics"], out["ignored"]), (2, 0))
        token = self.db.query(AiUsageMetric).filter_by(metric="token.usage").one()
        self.assertEqual((token.kind, token.value), ("input", 999.0))
        self.assertEqual(json.loads(token.extra)["anthropic.plan"], "max")
        self.assertEqual(self.db.query(AiUsageCall).count(), 0)  # os totais por chamada não são tocados

    def test_sessao_guarda_campos_extras(self):
        def point():
            return {"startTimeUnixNano": nano(T0), "timeUnixNano": nano(T0), "asInt": "1", "attributes": attrs(**{**who(), "start_type": "resume", "os.type": "windows"})}

        self.svc.ingest_metrics({"resourceMetrics": [{"resource": RESOURCE, "scopeMetrics": [{"metrics": [
            {"name": "claude_code.session.count", "sum": {"dataPoints": [point()]}}]}]}]})
        sessao = self.db.query(AiUsageSession).one()
        self.assertEqual(sessao.start_type, "resume")
        self.assertEqual(json.loads(sessao.extra)["os.type"], "windows")


class ExtraJsonTests(unittest.TestCase):
    def test_texto_de_conteudo_e_reconhecido(self):
        for chave in ("prompt", "response", "error", "tool_parameters", "tool_input", "body", "prompt_text", "request_body", "hook_output"):
            self.assertTrue(_is_content(chave), chave)
        for chave in ("prompt_length", "response_length", "prompt.id", "message.uuid", "error_code", "output_tokens", "status_code"):
            self.assertFalse(_is_content(chave), chave)

    def test_valor_longo_e_cortado_e_o_total_tem_limite(self):
        saida = json.loads(_extra_json({"a": "x" * 5000}, {}, set()))
        self.assertEqual(len(saida["a"]), 300)
        muitos = {f"campo{i}": "y" * 300 for i in range(40)}
        self.assertLessEqual(len(_extra_json(muitos, {}, set())), 4000)

    def test_vazio_vira_none_e_lista_e_mantida(self):
        self.assertIsNone(_extra_json({"a": None}, {}, {"b"}))
        self.assertEqual(json.loads(_extra_json({"lista": ["a", "b"]}, {}, set())), {"lista": ["a", "b"]})


if __name__ == "__main__":
    unittest.main()
