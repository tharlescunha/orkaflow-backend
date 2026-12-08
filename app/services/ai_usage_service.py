"""Totais do consumo do Claude Code (telemetria recebida) para a tela AI Usage.

Entrega números brutos por pessoa, projeto e modelo, mais duas leituras que dependem da ordem das chamadas:
- carga fixa: o que a primeira chamada de cada sessão carregou;
- cache recriado após pausa: cache criado depois de uma pausa maior que a validade do cache (5 min, ou 1 h quando
  a chamada anterior usou o cache de 1 h).
A divisão "exploração do projeto / mesmo arquivo lido de novo" da tela exige os detalhes das ferramentas e vem numa etapa seguinte.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ai_usage import AiUsageCall, AiUsageMetric, AiUsageSession, AiUsageToolCall

NO_EMAIL = "(sem e-mail)"
NO_REPO = "(sem projeto)"
CACHE_TTL_SECONDS = 300
CACHE_TTL_1H_SECONDS = 3600
READ_TOOLS = ("Read", "Glob", "Grep")


def _email(value: str | None) -> str:
    return value or NO_EMAIL


class AiUsageService:
    def __init__(self, db: Session):
        self.db = db

    def summary(self, days: int = 30, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        since = now - timedelta(days=days)

        calls = self.db.execute(
            select(AiUsageCall).where(AiUsageCall.occurred_at >= since).order_by(AiUsageCall.session_id, AiUsageCall.occurred_at)
        ).scalars().all()

        people: dict[str, dict] = defaultdict(self._empty_person)
        projects: dict[str, dict] = defaultdict(lambda: {"tokens": 0, "by_person": defaultdict(int)})
        models: dict[str, dict] = defaultdict(lambda: {"tokens": 0, "calls": 0})
        sessions_of: dict[str, set[str]] = defaultdict(set)

        previous: AiUsageCall | None = None
        for call in calls:
            who = _email(call.user_email)
            tokens = call.input_tokens + call.output_tokens + call.cache_read_tokens + call.cache_creation_tokens
            row = people[who]
            row["tokens"] += tokens
            row["input_tokens"] += call.input_tokens
            row["output_tokens"] += call.output_tokens
            row["cache_read_tokens"] += call.cache_read_tokens
            row["cache_creation_tokens"] += call.cache_creation_tokens
            row["calls"] += 1
            if call.session_id:
                sessions_of[who].add(call.session_id)

            project = projects[call.repo_name or NO_REPO]
            project["tokens"] += tokens
            project["by_person"][who] += tokens
            model = models[call.model or "desconhecido"]
            model["tokens"] += tokens
            model["calls"] += 1

            same_session = previous is not None and call.session_id and previous.session_id == call.session_id
            if not same_session:
                row["fixed_tokens"] += call.input_tokens + call.cache_creation_tokens
            elif previous is not None and call.cache_creation_tokens > 0:
                ttl = CACHE_TTL_1H_SECONDS if previous.cache_creation_1h_tokens > 0 else CACHE_TTL_SECONDS
                if (call.occurred_at - previous.occurred_at).total_seconds() > ttl:
                    row["pause_recreated_tokens"] += call.cache_creation_tokens
            previous = call

        for who, ids in sessions_of.items():
            people[who]["sessions"] = len(ids)

        self._add_session_types(people, since)
        self._add_reading(people, since)
        self._add_metrics(people, since)

        ranked = sorted(people.items(), key=lambda item: item[1]["tokens"], reverse=True)
        return {
            "days": days,
            "since": since.isoformat(),
            "total_tokens": sum(p["tokens"] for p in people.values()),
            "calls": len(calls),
            "people": [{"email": email, **data} for email, data in ranked],
            "projects": sorted(
                ({"repo_name": name, "tokens": d["tokens"], "by_person": dict(d["by_person"])} for name, d in projects.items()),
                key=lambda p: p["tokens"],
                reverse=True,
            ),
            "models": sorted(({"model": name, **d} for name, d in models.items()), key=lambda m: m["tokens"], reverse=True),
        }

    @staticmethod
    def _empty_person() -> dict:
        return {
            "tokens": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0,
            "calls": 0, "sessions": 0, "new_sessions": 0, "resumed_sessions": 0, "fixed_tokens": 0,
            "pause_recreated_tokens": 0, "read_tool_bytes": 0, "lines_added": 0, "commits": 0, "active_cli_seconds": 0,
        }

    def _add_session_types(self, people: dict[str, dict], since: datetime) -> None:
        for email, start_type in self.db.execute(
            select(AiUsageSession.user_email, AiUsageSession.start_type).where(AiUsageSession.occurred_at >= since)
        ):
            row = people[_email(email)]
            if start_type == "fresh":
                row["new_sessions"] += 1
            else:
                row["resumed_sessions"] += 1

    def _add_reading(self, people: dict[str, dict], since: datetime) -> None:
        for email, size in self.db.execute(
            select(AiUsageToolCall.user_email, AiUsageToolCall.result_size_bytes).where(
                AiUsageToolCall.occurred_at >= since, AiUsageToolCall.tool_name.in_(READ_TOOLS)
            )
        ):
            people[_email(email)]["read_tool_bytes"] += size or 0

    def _add_metrics(self, people: dict[str, dict], since: datetime) -> None:
        for email, metric, kind, value in self.db.execute(
            select(AiUsageMetric.user_email, AiUsageMetric.metric, AiUsageMetric.kind, AiUsageMetric.value).where(
                AiUsageMetric.occurred_at >= since
            )
        ):
            row = people[_email(email)]
            if metric == "lines_of_code.count" and kind == "added":
                row["lines_added"] += int(value)
            elif metric == "commit.count":
                row["commits"] += int(value)
            elif metric == "active_time.total" and kind == "cli":
                row["active_cli_seconds"] += int(value)
