"""Telemetria do Claude Code: recebimento OTLP (JSON), privacidade, reenvio sem duplicar, totais e autenticação da rota."""
import asyncio
import gzip
import json
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from app.api.v1 import telemetry_ingest
from app.core.exceptions import UnauthorizedException
from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageMetric, AiUsageSession, AiUsageToolCall
from app.services.ai_usage_service import AiUsageService
from app.services.telemetry_ingest_service import TelemetryIngestService

from tests.test_concurrency_watchdog import Fixture

T0 = datetime(2026, 12, 8, 15, 0, 0, tzinfo=UTC)


def nano(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1_000_000_000))


def attr(key, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def attrs(**kv):
    return [attr(k.replace("__", "."), v) for k, v in kv.items()]


RESOURCE = {"attributes": [attr("service.name", "claude-code"), attr("service.version", "2.1.310")]}


def who(session="s1", email="Ana@Empresa.com.br"):
    return {"user.email": email, "user.id": "u-ana", "session.id": session, "vcs.repository.name": "orkaflow-backend",
            "vcs.repository.url.full": "https://github.com/x/orkaflow-backend", "app.entrypoint": "cli"}


def log(event, when, seq, session="s1", **extra):
    base = who(session)
    base.update({"event.name": event, "event.sequence": seq, "prompt.id": "p1"})
    base.update(extra)
    return {"timeUnixNano": nano(when), "attributes": [attr(k, v) for k, v in base.items()]}


def logs_payload(*records):
    return {"resourceLogs": [{"resource": RESOURCE, "scopeLogs": [{"logRecords": list(records)}]}]}


def api_request(when, seq, session="s1", **tokens):
    values = {"model": "claude-opus-5-5", "input_tokens": 2, "output_tokens": 10, "cache_read_tokens": 0, "cache_creation_tokens": 0,
              "cache_creation_5m_tokens": 0, "cache_creation_1h_tokens": 0, "cost_usd_micros": 500, "duration_ms": 900,
              "ttft_ms": 400, "request_id": f"req_{session}_{seq}", "query_source": "sdk", "effort": "medium", "speed": "normal"}
    values.update(tokens)
    return log("api_request", when, seq, session, **values)


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = TelemetryIngestService(self.db)

    def count(self, model):
        return self.db.query(model).count()

    def test_api_request_is_saved_with_tokens_person_and_project(self):
        out = self.svc.ingest_logs(logs_payload(api_request(T0, 1, cache_creation_tokens=51374, cache_creation_1h_tokens=51374)))
        self.assertEqual(out["calls"], 1)
        call = self.db.query(AiUsageCall).one()
        self.assertEqual((call.input_tokens, call.output_tokens, call.cache_creation_tokens, call.cache_creation_1h_tokens), (2, 10, 51374, 51374))
        self.assertEqual(call.user_email, "ana@empresa.com.br")  # e-mail em minúsculas
        self.assertEqual(call.repo_name, "orkaflow-backend")
        self.assertEqual(call.model, "claude-opus-5-5")
        self.assertEqual(call.occurred_at.replace(tzinfo=UTC), T0)

    def test_resending_the_same_batch_does_not_duplicate(self):
        payload = logs_payload(api_request(T0, 1), api_request(T0 + timedelta(seconds=5), 2))
        first = self.svc.ingest_logs(payload)
        second = self.svc.ingest_logs(payload)
        self.assertEqual((first["calls"], first["duplicates"]), (2, 0))
        self.assertEqual((second["calls"], second["duplicates"]), (0, 2))
        self.assertEqual(self.count(AiUsageCall), 2)

    def test_same_event_twice_inside_one_batch_is_saved_once(self):
        record = api_request(T0, 1)
        out = self.svc.ingest_logs(logs_payload(record, record))
        self.assertEqual((out["calls"], out["duplicates"]), (1, 1))

    def test_tool_result_keeps_numbers_and_only_the_file_path(self):
        tool_input = json.dumps({"file_path": "C:/proj/app/main.py", "content": "SEGREDO-NO-CONTEUDO"})
        self.svc.ingest_logs(logs_payload(
            log("tool_result", T0, 1, tool_name="Read", success="true", duration_ms=120, tool_input_size_bytes=60,
                tool_result_size_bytes=84000, tool_input=tool_input, tool_parameters='{"x": "SEGREDO-NO-PARAMETRO"}')
        ))
        row = self.db.query(AiUsageToolCall).one()
        self.assertEqual((row.tool_name, row.success, row.result_size_bytes, row.file_path), ("Read", 1, 84000, "C:/proj/app/main.py"))
        dump = " ".join(str(v) for v in row.__dict__.values())
        self.assertNotIn("SEGREDO", dump)

    def test_prompts_responses_and_error_text_are_never_stored(self):
        self.svc.ingest_logs(logs_payload(
            log("user_prompt", T0, 1, prompt="SEGREDO-PROMPT", prompt_text="SEGREDO-PROMPT", prompt_length=14),
            log("assistant_response", T0, 2, response="SEGREDO-RESPOSTA", response_length=16),
            log("api_error", T0, 3, status_code=429, attempt=2, error="SEGREDO-ERRO-COM-TRECHO", model="claude-opus-5-5"),
            log("api_request_body", T0, 4, body="SEGREDO-CORPO"),
        ))
        events = {e.event_name: e for e in self.db.query(AiUsageEvent).all()}
        # Os eventos entram com todos os campos, menos o texto: do pedido só o TAMANHO; da resposta idem; do erro, só o código.
        self.assertEqual(sorted(events), ["api_error", "api_request_body", "assistant_response", "user_prompt"])
        error = json.loads(events["api_error"].attrs)
        self.assertEqual((error["status_code"], error["attempt"]), (429, 2))
        self.assertNotIn("error", error)
        self.assertEqual(json.loads(events["user_prompt"].attrs)["prompt_length"], 14)
        self.assertEqual(json.loads(events["assistant_response"].attrs)["response_length"], 16)
        self.assertIsNone(events["api_request_body"].attrs and json.loads(events["api_request_body"].attrs).get("body"))
        for model in (AiUsageCall, AiUsageToolCall, AiUsageEvent, AiUsageMetric, AiUsageSession):
            for row in self.db.query(model).all():
                self.assertNotIn("SEGREDO", " ".join(str(v) for v in row.__dict__.values()))

    def test_unknown_events_and_fields_are_ignored_without_failing(self):
        out = self.svc.ingest_logs(logs_payload(log("evento_novo_do_futuro", T0, 1, campo_novo="x"), {"attributes": []}, api_request(T0, 2, campo_novo=1)))
        self.assertEqual(out["calls"], 1)
        self.assertEqual(out["ignored"], 1)  # só o registro sem nome; o evento novo é guardado com os campos dele
        self.assertEqual(json.loads(self.db.query(AiUsageEvent).one().attrs)["campo_novo"], "x")

    def test_metrics_save_sessions_lines_commits_and_active_time(self):
        def point(value, when, **kv):
            return {"startTimeUnixNano": nano(when - timedelta(seconds=60)), "timeUnixNano": nano(when), "asInt": str(value), "attributes": attrs(**{**who(), **kv})}

        payload = {"resourceMetrics": [{"resource": RESOURCE, "scopeMetrics": [{"metrics": [
            {"name": "claude_code.session.count", "sum": {"dataPoints": [point(1, T0, start_type="fresh")]}},
            {"name": "claude_code.lines_of_code.count", "sum": {"dataPoints": [point(40, T0, type="added"), point(5, T0, type="removed")]}},
            {"name": "claude_code.commit.count", "sum": {"dataPoints": [point(2, T0)]}},
            {"name": "claude_code.active_time.total", "sum": {"dataPoints": [{**point(0, T0, type="cli"), "asDouble": 61.5}]}},
            {"name": "claude_code.token.usage", "sum": {"dataPoints": [point(999, T0, type="input")]}},
        ]}]}]}
        out = self.svc.ingest_metrics(payload)
        self.assertEqual((out["sessions"], out["metrics"], out["ignored"]), (1, 5, 0))  # token.usage também é guardado (os totais vêm das chamadas)
        self.assertEqual(self.db.query(AiUsageSession).one().start_type, "fresh")
        added = self.db.query(AiUsageMetric).filter_by(metric="lines_of_code.count", kind="added").one()
        self.assertEqual(added.value, 40.0)
        self.assertEqual(self.db.query(AiUsageMetric).filter_by(metric="active_time.total").one().value, 61.5)
        again = self.svc.ingest_metrics(payload)
        self.assertEqual((again["sessions"], again["metrics"], again["duplicates"]), (0, 0, 6))

    def test_batch_over_the_limit_is_rejected(self):
        with mock.patch("app.services.telemetry_ingest_service.MAX_RECORDS_PER_REQUEST", 2):
            with self.assertRaises(Exception):
                self.svc.ingest_logs(logs_payload(*[api_request(T0, i) for i in range(5)]))


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = TelemetryIngestService(self.db)
        self.now = T0 + timedelta(days=1)

    def test_summary_totals_fixed_load_and_pause_recreation(self):
        base = T0
        self.svc.ingest_logs(logs_payload(
            # Sessão A (cache de 1 h): 1ª chamada = carga fixa; 2ª depois de 10 min NÃO recria (cache ainda vale);
            # 3ª depois de 2 h recria cache -> pausa.
            api_request(base, 1, "A", input_tokens=2, cache_creation_tokens=50_000, cache_creation_1h_tokens=50_000),
            api_request(base + timedelta(minutes=10), 2, "A", cache_read_tokens=50_000, cache_creation_tokens=1_000, cache_creation_1h_tokens=1_000),
            api_request(base + timedelta(hours=2, minutes=10), 3, "A", cache_creation_tokens=52_000, cache_creation_1h_tokens=52_000),
            # Sessão B (cache de 5 min): pausa de 7 min com cache criado -> pausa.
            api_request(base, 1, "B", input_tokens=3, cache_creation_tokens=40_000),
            api_request(base + timedelta(minutes=7), 2, "B", cache_creation_tokens=40_000),
        ))
        self.svc.ingest_logs(logs_payload(log("tool_result", base, 9, "A", tool_name="Read", success="true", tool_result_size_bytes=1000),
                                          log("tool_result", base, 10, "A", tool_name="Edit", success="true", tool_result_size_bytes=500)))
        data = AiUsageService(self.db).summary(30, now=self.now)
        ana = data["people"][0]
        self.assertEqual(ana["email"], "ana@empresa.com.br")
        self.assertEqual(ana["calls"], 5)
        self.assertEqual(ana["sessions"], 2)
        self.assertEqual(ana["fixed_tokens"], (2 + 50_000) + (3 + 40_000))
        self.assertEqual(ana["pause_recreated_tokens"], 52_000 + 40_000)
        self.assertEqual(ana["read_tool_bytes"], 1000)  # só Read/Glob/Grep contam como leitura do projeto
        self.assertEqual(data["total_tokens"], ana["tokens"])
        self.assertEqual(data["projects"][0]["repo_name"], "orkaflow-backend")
        self.assertEqual(data["models"][0]["model"], "claude-opus-5-5")

    def test_risk_uses_the_429_ceiling_and_the_own_peak(self):
        # Ana: 100 mil tokens a cada hora por 3 h, depois um 429 -> teto observado = 300 mil (3 chamadas nas 5 h antes).
        for hour in range(3):
            self.svc.ingest_logs(logs_payload(api_request(T0 + timedelta(hours=hour), hour + 1, "A", output_tokens=100_000, input_tokens=0)))
        self.svc.ingest_logs(logs_payload(log("api_error", T0 + timedelta(hours=3), 9, "A", status_code=429, attempt=1)))
        # Bia: sem 429, só uma chamada recente -> referência é o próprio recorde (100%).
        bia = who("B", "bia@empresa.com.br")
        record = log("api_request", T0 + timedelta(hours=6), 1, "B", model="claude-sonnet-5-5", output_tokens=50_000, input_tokens=0)
        record["attributes"] = [a for a in record["attributes"] if a["key"] != "user.email"] + [attr("user.email", bia["user.email"])]
        self.svc.ingest_logs(logs_payload(record))

        now = T0 + timedelta(hours=3, minutes=30)
        data = AiUsageService(self.db).summary(30, now=T0 + timedelta(hours=9))
        by = {row["email"]: row for row in data["risk"]}
        ana = by["ana@empresa.com.br"]
        self.assertEqual((ana["limit_hits"], ana["observed_ceiling_tokens"]), (1, 300_000))
        self.assertEqual((ana["current_7d_tokens"], ana["peak_7d_tokens"], ana["week_ceiling_tokens"]), (300_000, 300_000, 300_000))
        self.assertEqual(ana["level"], "ok")  # 429 foi há mais de 5 h e ela não gastou mais nada
        self.assertEqual(by["bia@empresa.com.br"]["level"], "watch")  # no próprio recorde, mas sem 429 não há teto: só aviso
        recent = AiUsageService(self.db).summary(30, now=now)
        self.assertEqual({r["email"]: r["level"] for r in recent["risk"]}["ana@empresa.com.br"], "hit")
        self.assertEqual(recent["data_since"], T0.isoformat())
        models = {row["email"]: row["models"][0]["model"] for row in data["models_by_person"]}
        self.assertEqual(models["bia@empresa.com.br"], "claude-sonnet-5-5")

    def test_summary_ignores_older_than_period(self):
        self.svc.ingest_logs(logs_payload(api_request(T0 - timedelta(days=40), 1)))
        self.assertEqual(AiUsageService(self.db).summary(30, now=self.now)["calls"], 0)


class FakeRequest:
    def __init__(self, body: bytes, headers: dict | None = None):
        self._body = body
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    async def body(self):
        return self._body


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.settings = SimpleNamespace(telemetry_ingest_token="segredo-de-teste", telemetry_ingest_max_bytes=5000)
        patcher = mock.patch.object(telemetry_ingest, "get_settings", return_value=self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)

        # Em produção a gravação roda numa thread do pool; o sqlite em memória dos testes só aceita a thread que o criou.
        async def inline(func, *args):
            return func(*args)

        pool = mock.patch.object(telemetry_ingest, "run_in_threadpool", inline)
        pool.start()
        self.addCleanup(pool.stop)
        self.body = json.dumps(logs_payload(api_request(T0, 1))).encode()

    def call(self, body=None, headers=None, auth="Bearer segredo-de-teste"):
        request = FakeRequest(self.body if body is None else body, {"content-type": "application/json", **(headers or {})})
        return asyncio.run(telemetry_ingest.receive_logs(request, authorization=auth, db=self.db))

    def test_valid_token_saves_and_answers_empty_object(self):
        self.assertEqual(self.call(), {})
        self.assertEqual(self.db.query(AiUsageCall).count(), 1)

    def test_gzip_body_is_accepted(self):
        self.assertEqual(self.call(body=gzip.compress(self.body), headers={"content-encoding": "gzip"}), {})
        self.assertEqual(self.db.query(AiUsageCall).count(), 1)

    def test_wrong_or_missing_token_is_401(self):
        for auth in (None, "Bearer errado", "Basic segredo-de-teste", "segredo-de-teste"):
            with self.assertRaises(UnauthorizedException):
                self.call(auth=auth)
        self.assertEqual(self.db.query(AiUsageCall).count(), 0)

    def test_route_is_off_without_a_configured_token(self):
        self.settings.telemetry_ingest_token = None
        with self.assertRaises(HTTPException) as ctx:
            self.call()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_protobuf_is_415_and_bad_json_is_400_and_big_body_is_413(self):
        with self.assertRaises(HTTPException) as ctx:
            self.call(headers={"content-type": "application/x-protobuf"})
        self.assertEqual(ctx.exception.status_code, 415)
        with self.assertRaises(HTTPException) as ctx:
            self.call(body=b"{nao e json")
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(HTTPException) as ctx:
            self.call(body=b"x" * 6000)
        self.assertEqual(ctx.exception.status_code, 413)
        with self.assertRaises(HTTPException) as ctx:
            self.call(body=gzip.compress(b"{" + b" " * 20000 + b"}"), headers={"content-encoding": "gzip"})
        self.assertEqual(ctx.exception.status_code, 413)


if __name__ == "__main__":
    unittest.main()
