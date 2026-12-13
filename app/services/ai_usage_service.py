"""Totais do consumo do Claude Code (telemetria recebida) para a tela AI Usage.

Entrega números brutos por pessoa, projeto e modelo, mais duas leituras que dependem da ordem das chamadas:
- carga fixa: o que a primeira chamada de cada sessão carregou;
- cache recriado após pausa: cache criado depois de uma pausa maior que a validade do cache (5 min, ou 1 h quando
  a chamada anterior usou o cache de 1 h).
A divisão "exploração do projeto / mesmo arquivo lido de novo" da tela exige os detalhes das ferramentas e vem numa etapa seguinte.
"""
from __future__ import annotations

import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageMetric, AiUsageSession, AiUsageToolCall

NO_EMAIL = "(sem e-mail)"
NO_REPO = "(sem projeto)"
CACHE_TTL_SECONDS = 300
CACHE_TTL_1H_SECONDS = 3600
READ_TOOLS = ("Read", "Glob", "Grep")
WINDOW = timedelta(hours=5)  # janela de uso do plano
WEEK = timedelta(days=7)  # janela semanal: só para acompanhar, não muda a situação da pessoa
RISK_NEAR = 80
RISK_WATCH = 50


def _email(value: str | None) -> str:
    return value or NO_EMAIL


def _aware(value: datetime) -> datetime:
    """SQL Server devolve datas com fuso; o SQLite dos testes não. Sem fuso vale UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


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

            project = projects[unquote(call.repo_name) if call.repo_name else NO_REPO]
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
            "data_since": min(_aware(c.occurred_at) for c in calls).isoformat() if calls else None,
            "risk": self._risk(calls, since, now),
            "models_by_person": self._models_by_person(calls),
        }

    @staticmethod
    def _models_by_person(calls: list[AiUsageCall]) -> list[dict]:
        grid: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {"tokens": 0, "output_tokens": 0, "calls": 0}))
        for call in calls:
            cell = grid[_email(call.user_email)][call.model or "desconhecido"]
            cell["tokens"] += call.input_tokens + call.output_tokens + call.cache_read_tokens + call.cache_creation_tokens
            cell["output_tokens"] += call.output_tokens
            cell["calls"] += 1
        return [
            {"email": email, "models": sorted(({"model": m, **d} for m, d in by_model.items()), key=lambda x: x["tokens"], reverse=True)}
            for email, by_model in grid.items()
        ]

    def _risk(self, calls: list[AiUsageCall], since: datetime, now: datetime) -> list[dict]:
        """Perto do limite? O plano de cada pessoa não vem na telemetria, então a régua é o que ela já viveu:
        - teto observado: o que ela tinha gasto nas 5 h anteriores ao primeiro erro 429 (limite) registrado;
        - sem 429, a referência é o próprio recorde de 5 h dela no período.
        Tudo calculado em Python sobre as chamadas já lidas (só um SELECT simples de eventos)."""
        by_person: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
        for call in calls:
            tokens = call.input_tokens + call.output_tokens + call.cache_read_tokens + call.cache_creation_tokens
            by_person[_email(call.user_email)].append((_aware(call.occurred_at), tokens))

        hits: dict[str, list[datetime]] = defaultdict(list)
        for email, when, attrs in self.db.execute(
            select(AiUsageEvent.user_email, AiUsageEvent.occurred_at, AiUsageEvent.attrs).where(
                AiUsageEvent.occurred_at >= since, AiUsageEvent.event_name == "api_error"
            )
        ):
            try:
                status = json.loads(attrs or "{}").get("status_code")
            except (ValueError, AttributeError):
                continue
            if status == 429:
                hits[_email(email)].append(_aware(when))
                by_person.setdefault(_email(email), [])

        rows = []
        for email, items in by_person.items():
            items.sort(key=lambda item: item[0])
            peak, peak_at = self._peak(items)
            week_peak, week_peak_at = self._peak(items, WEEK)
            week_now = sum(tokens for when, tokens in items if when > now - WEEK)
            current = sum(tokens for when, tokens in items if when > now - WINDOW)
            person_hits = sorted(hits.get(email, []))
            ceiling = None
            if person_hits:
                first = person_hits[0]
                ceiling = sum(tokens for when, tokens in items if first - WINDOW < when <= first) or None
            week_ceiling = sum(tokens for when, tokens in items if person_hits and person_hits[0] - WEEK < when <= person_hits[0]) or None
            reference = ceiling or peak
            pct = round(current / reference * 100) if reference else 0
            peak_pct = round(peak / ceiling * 100) if ceiling else None
            limit_now = any(now - WINDOW <= when <= now for when in person_hits)
            base = "do ponto em que levou o limite" if ceiling else "do próprio recorde de 5 horas"
            if limit_now:
                level, reason = "hit", "Levou erro de limite (429) nas últimas 5 horas."
            elif ceiling and pct >= RISK_NEAR:
                level, reason = "near", f"Nas últimas 5 horas já gastou {pct}% {base}."
            elif ceiling and pct >= RISK_WATCH:
                level, reason = "watch", f"Nas últimas 5 horas está em {pct}% {base}."
            elif not ceiling and pct >= RISK_NEAR:
                # Sem 429 não há teto conhecido: estar no próprio recorde é só um aviso, não "perto do limite".
                level, reason = "watch", f"No próprio recorde de 5 horas ({pct}%). Ainda não levou limite, então não há teto conhecido."
            else:
                level, reason = "ok", f"Consumo atual baixo: {pct}% {base}."
            rows.append({
                "email": email, "level": level, "reason": reason, "current_5h_tokens": current, "peak_5h_tokens": peak,
                "peak_5h_at": peak_at.isoformat() if peak_at else None, "limit_hits": len(person_hits),
                "last_limit_hit_at": person_hits[-1].isoformat() if person_hits else None,
                "observed_ceiling_tokens": ceiling, "current_pct_of_reference": pct, "peak_pct_of_ceiling": peak_pct,
                "reference": "teto observado (429)" if ceiling else "recorde de 5 h do período",
                "current_7d_tokens": week_now, "peak_7d_tokens": week_peak,
                "peak_7d_at": week_peak_at.isoformat() if week_peak_at else None, "week_ceiling_tokens": week_ceiling,
            })
        order = {"hit": 0, "near": 1, "watch": 2, "ok": 3}
        return sorted(rows, key=lambda r: (order[r["level"]], -r["current_pct_of_reference"], -r["peak_5h_tokens"]))

    @staticmethod
    def _peak(items: list[tuple[datetime, int]], span: timedelta = WINDOW) -> tuple[int, datetime | None]:
        """Maior soma de tokens numa janela (5 h por padrão) terminando em cada chamada (duas pontas, ordem de tempo)."""
        window: deque[tuple[datetime, int]] = deque()
        total = best = 0
        best_at: datetime | None = None
        for when, tokens in items:
            window.append((when, tokens))
            total += tokens
            while window and window[0][0] <= when - span:
                total -= window.popleft()[1]
            if total > best:
                best, best_at = total, when
        return best, best_at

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
