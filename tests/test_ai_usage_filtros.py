"""AI Usage: filtro por data (dia de Brasília), filtro por pessoa e o detalhe completo de uma pessoa."""
import unittest
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects import mssql

from app.models.ai_usage import AiUsageCall, AiUsageToolCall
from app.services.ai_usage_service import AiUsageService
from app.services.telemetry_ingest_service import TelemetryIngestService

from tests.test_concurrency_watchdog import Fixture
from tests.test_telemetry_ingest import api_request, attr, log, logs_payload, who

# 10:00 em Brasília (UTC-3) do dia 08/12/2026 = 13:00 UTC; o dia anterior termina às 03:00 UTC do dia 08.
HOJE = datetime(2026, 12, 8, 13, 0, 0, tzinfo=UTC)


def of(record, email):
    record["attributes"] = [a for a in record["attributes"] if a["key"] != "user.email"] + [attr("user.email", email)]
    return record


class FiltrosTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.ingest = TelemetryIngestService(self.db)
        self.svc = AiUsageService(self.db)
        # Ana trabalhou hoje e ontem; Bia só ontem.
        self.ingest.ingest_logs(logs_payload(
            api_request(HOJE, 1, "A", output_tokens=1000, input_tokens=0),
            api_request(HOJE - timedelta(days=1), 2, "A", output_tokens=500, input_tokens=0),
            of(api_request(HOJE - timedelta(days=1), 3, "B", output_tokens=300, input_tokens=0), "bia@empresa.com.br"),
        ))
        self.now = HOJE + timedelta(hours=4)

    def test_so_hoje_mostra_apenas_quem_trabalhou_hoje(self):
        data = self.svc.summary(date_from=date(2026, 12, 8), now=self.now)
        self.assertEqual([p["email"] for p in data["people"]], ["ana@empresa.com.br"])
        self.assertEqual(data["total_tokens"], 1000)
        self.assertEqual(data["all_people"], ["ana@empresa.com.br"])
        self.assertIsNotNone(data["until"])

    def test_intervalo_de_dois_dias(self):
        data = self.svc.summary(date_from=date(2026, 12, 7), date_to=date(2026, 12, 8), now=self.now)
        self.assertEqual(data["total_tokens"], 1800)
        self.assertEqual(data["all_people"], ["ana@empresa.com.br", "bia@empresa.com.br"])
        self.assertEqual(data["days"], 2)

    def test_dia_vai_ate_a_meia_noite_de_brasilia(self):
        # 02:59 UTC de 09/12 ainda é 23:59 de 08/12 em Brasília; 03:00 UTC já é 09/12.
        self.ingest.ingest_logs(logs_payload(
            api_request(datetime(2026, 12, 9, 2, 59, tzinfo=UTC), 7, "A", output_tokens=7, input_tokens=0),
            api_request(datetime(2026, 12, 9, 3, 0, tzinfo=UTC), 8, "A", output_tokens=70, input_tokens=0),
        ))
        data = self.svc.summary(date_from=date(2026, 12, 8), now=datetime(2026, 12, 10, tzinfo=UTC))
        self.assertEqual(data["total_tokens"], 1000 + 7)

    def test_filtro_por_pessoa_mantem_a_lista_completa_para_o_seletor(self):
        data = self.svc.summary(date_from=date(2026, 12, 7), date_to=date(2026, 12, 8), email="bia@empresa.com.br", now=self.now)
        self.assertEqual([p["email"] for p in data["people"]], ["bia@empresa.com.br"])
        self.assertEqual(data["total_tokens"], 300)
        self.assertEqual(data["all_people"], ["ana@empresa.com.br", "bia@empresa.com.br"])
        self.assertEqual([r["email"] for r in data["risk"]], ["bia@empresa.com.br"])

    def test_sem_filtros_continua_igual(self):
        data = self.svc.summary(30, now=self.now)
        self.assertEqual(data["total_tokens"], 1800)
        self.assertIsNone(data["until"])

    def test_sql_compila_para_sql_server(self):
        since, until = self.svc.day_range(date(2026, 12, 8))
        for model in (AiUsageCall, AiUsageToolCall):
            sql = str(select(model).where(*self.svc._scope(model, since, until, None)).compile(dialect=mssql.dialect()))
            self.assertIn("occurred_at", sql)
        sem_email = str(select(AiUsageCall).where(*self.svc._scope(AiUsageCall, since, until, "(sem e-mail)")).compile(dialect=mssql.dialect()))
        self.assertIn("IS NULL", sem_email)


class DetalheDaPessoaTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.ingest = TelemetryIngestService(self.db)
        self.svc = AiUsageService(self.db)
        self.ingest.ingest_logs(logs_payload(
            api_request(HOJE, 1, "A", output_tokens=1000, input_tokens=5, cache_read_tokens=200),
            api_request(HOJE + timedelta(minutes=5), 2, "A", output_tokens=300, input_tokens=0),
            log("tool_result", HOJE, 9, "A", tool_name="Read", success="true", duration_ms=120, tool_result_size_bytes=4000),
            log("tool_result", HOJE, 10, "A", tool_name="Read", success="false", duration_ms=80, tool_result_size_bytes=0),
            log("tool_result", HOJE, 11, "A", tool_name="Edit", success="true", duration_ms=30, tool_result_size_bytes=100),
            log("api_error", HOJE, 12, "A", status_code=429, attempt=1),
            of(api_request(HOJE, 3, "B", output_tokens=9999, input_tokens=0), "bia@empresa.com.br"),
        ))
        self.now = HOJE + timedelta(hours=2)

    def test_traz_o_que_foi_gravado_so_da_pessoa(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
        self.assertEqual(d["calls_total"], 2)
        self.assertEqual(len(d["calls"]), 2)
        self.assertTrue(all(c["session_id"] == "A" for c in d["calls"]))
        self.assertEqual(d["calls"][0]["output_tokens"], 300)  # mais recente primeiro
        self.assertEqual(d["calls"][0]["model"], "claude-opus-5-5")
        self.assertEqual(d["sessions"][0]["calls"], 2)
        self.assertEqual(d["sessions"][0]["tokens"], 5 + 1000 + 200 + 300)

    def test_ferramentas_agrupadas_com_falhas_e_bytes(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
        tools = {t["tool_name"]: t for t in d["tools"]}
        self.assertEqual((tools["Read"]["uses"], tools["Read"]["failures"], tools["Read"]["result_bytes"]), (2, 1, 4000))
        self.assertEqual(tools["Edit"]["failures"], 0)
        self.assertEqual(len(d["tool_calls"]), 3)

    def test_eventos_e_contagem(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
        self.assertIn({"event_name": "api_error", "count": 1}, d["event_counts"])
        self.assertEqual(d["events"][0]["event_name"], "api_error")

    def test_limite_corta_as_listas_mas_nao_o_total(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), limit=1, now=self.now)
        self.assertEqual(len(d["calls"]), 1)
        self.assertEqual(d["calls_total"], 2)

    def test_paginacao_com_offset_e_totais(self):
        primeira = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), limit=1, now=self.now)
        segunda = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), limit=1, offset=1, now=self.now)
        self.assertEqual((len(primeira["calls"]), len(segunda["calls"])), (1, 1))
        self.assertNotEqual(primeira["calls"][0]["at"], segunda["calls"][0]["at"])
        self.assertEqual(segunda["calls"][0]["output_tokens"], 1000)  # a segunda mais recente
        self.assertEqual((segunda["offset"], segunda["calls_total"], segunda["tool_calls_total"], segunda["events_total"]), (1, 2, 3, 1))

    def test_section_consulta_so_uma_aba(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now, section="events")
        self.assertEqual(len(d["events"]), 1)
        self.assertEqual((d["calls"], d["tool_calls"], d["sessions"], d["metrics"], d["tools"]), ([], [], [], [], []))
        tools = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now, section="tools")
        self.assertEqual((len(tools["tools"]), len(tools["tool_calls"]), tools["tool_calls_total"], tools["events"]), (2, 3, 3, []))
        sessions = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now, section="sessions", limit=10)
        self.assertEqual((len(sessions["sessions"]), sessions["sessions_total"]), (1, 1))

    def test_pessoa_sem_dados_volta_vazio(self):
        d = self.svc.person_detail("ninguem@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
        self.assertEqual((d["calls_total"], d["calls"], d["tools"], d["sessions"], d["metrics"]), (0, [], [], [], []))

    def test_todas_as_consultas_compilam_para_sql_server(self):
        compiled: list[str] = []
        original = self.db.execute

        def spy(statement, *args, **kwargs):
            compiled.append(str(statement.compile(dialect=mssql.dialect())))
            return original(statement, *args, **kwargs)

        self.db.execute = spy
        try:
            self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
            self.svc.summary(date_from=date(2026, 12, 8), email="ana@empresa.com.br", now=self.now)
        finally:
            self.db.execute = original
        self.assertGreaterEqual(len(compiled), 12)
        self.assertTrue(any("GROUP BY" in sql for sql in compiled))

    def test_nao_expoe_texto_de_pedido_nem_resposta(self):
        d = self.svc.person_detail("ana@empresa.com.br", date_from=date(2026, 12, 8), now=self.now)
        text = str(d).lower()
        for banned in ("prompt_text", "tool_input", "response_body"):
            self.assertNotIn(banned, text)


if __name__ == "__main__":
    unittest.main()
