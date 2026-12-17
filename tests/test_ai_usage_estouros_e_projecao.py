"""AI Usage: histórico de estouros de limite (429) e projeção de horas até o limite."""
import unittest
from datetime import UTC, datetime, timedelta

from app.services.ai_usage_service import AiUsageService
from app.services.telemetry_ingest_service import TelemetryIngestService

from tests.test_ai_usage_filtros import of
from tests.test_concurrency_watchdog import Fixture
from tests.test_telemetry_ingest import api_request, log, logs_payload

BASE = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)


class EstourosTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.ingest = TelemetryIngestService(self.db)
        self.svc = AiUsageService(self.db)

    def _summary(self, now):
        return self.svc.summary(days=7, now=now)

    def test_historico_traz_o_gasto_antes_do_429(self):
        hit = BASE + timedelta(hours=3)
        self.ingest.ingest_logs(logs_payload(
            api_request(BASE, 1, "A", output_tokens=1000, input_tokens=0),
            api_request(BASE + timedelta(hours=2), 2, "A", output_tokens=500, input_tokens=0),
            log("api_error", hit, 3, "A", status_code=429, attempt=1),
        ))
        data = self._summary(hit + timedelta(hours=1))
        self.assertEqual(len(data["limit_history"]), 1)
        item = data["limit_history"][0]
        self.assertEqual(item["email"], "ana@empresa.com.br")
        self.assertEqual(item["tokens_5h_before"], 1500)
        self.assertEqual(item["tokens_7d_before"], 1500)
        self.assertEqual(item["minutes_into_window"], 180)

    def test_historico_ignora_outros_erros_e_ordena_do_mais_recente(self):
        self.ingest.ingest_logs(logs_payload(
            api_request(BASE, 1, "A", output_tokens=100, input_tokens=0),
            log("api_error", BASE + timedelta(hours=1), 2, "A", status_code=429, attempt=1),
            log("api_error", BASE + timedelta(hours=2), 3, "A", status_code=500, attempt=1),
            log("api_error", BASE + timedelta(hours=6), 4, "A", status_code=429, attempt=1),
        ))
        data = self._summary(BASE + timedelta(hours=8))
        self.assertEqual([i["at"][:13] for i in data["limit_history"]], ["2026-12-08T16", "2026-12-08T11"])
        # No segundo 429 (16:00) a chamada de 10:00 já saiu da janela de 5 h.
        self.assertEqual(data["limit_history"][0]["tokens_5h_before"], 0)
        self.assertIsNone(data["limit_history"][0]["minutes_into_window"])

    def test_sem_429_historico_vazio(self):
        self.ingest.ingest_logs(logs_payload(api_request(BASE, 1, "A", output_tokens=100, input_tokens=0)))
        self.assertEqual(self._summary(BASE + timedelta(hours=1))["limit_history"], [])

    def test_historico_respeita_o_filtro_de_pessoa(self):
        self.ingest.ingest_logs(logs_payload(
            api_request(BASE, 1, "A", output_tokens=100, input_tokens=0),
            of(log("api_error", BASE + timedelta(hours=1), 2, "B", status_code=429, attempt=1), "bia@empresa.com.br"),
        ))
        data = self.svc.summary(days=7, now=BASE + timedelta(hours=2), email="ana@empresa.com.br")
        self.assertEqual(data["limit_history"], [])

    def test_projecao_so_para_quem_ja_levou_429(self):
        # O 429 foi há 20 h: o teto é conhecido (gasto das 5 h anteriores = 10.000) e o 429 já saiu da janela atual.
        hit = BASE
        now = BASE + timedelta(hours=20)
        self.ingest.ingest_logs(logs_payload(
            api_request(BASE - timedelta(hours=1), 1, "A", output_tokens=10_000, input_tokens=0),
            log("api_error", hit, 2, "A", status_code=429, attempt=1),
            # Hoje: 4.000 tokens na última hora (ritmo de 2.000/h nas últimas 2 h).
            api_request(now - timedelta(minutes=30), 3, "B", output_tokens=4000, input_tokens=0),
        ))
        row = next(r for r in self._summary(now)["risk"] if r["email"] == "ana@empresa.com.br")
        self.assertEqual(row["observed_ceiling_tokens"], 10_000)
        self.assertEqual(row["rate_per_hour_tokens"], 2000)
        # Faltam 6.000 de 10.000 (gastou 4.000 nas 5 h) a 2.000/h = 3 h.
        self.assertEqual(row["projected_hours_to_limit"], 3.0)

    def test_sem_teto_conhecido_nao_projeta(self):
        now = BASE + timedelta(hours=1)
        self.ingest.ingest_logs(logs_payload(api_request(BASE, 1, "A", output_tokens=5000, input_tokens=0)))
        row = self._summary(now)["risk"][0]
        self.assertEqual(row["rate_per_hour_tokens"], 2500)
        self.assertIsNone(row["projected_hours_to_limit"])


if __name__ == "__main__":
    unittest.main()
