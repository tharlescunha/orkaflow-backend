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
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationException
from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageMetric, AiUsageSession, AiUsageToolCall

BRT = ZoneInfo("America/Sao_Paulo")
NO_EMAIL = "(sem e-mail)"
NO_REPO = "(sem projeto)"
CACHE_TTL_SECONDS = 300
CACHE_TTL_1H_SECONDS = 3600
READ_TOOLS = ("Read", "Glob", "Grep")
WINDOW = timedelta(hours=5)  # janela de uso do plano
WEEK = timedelta(days=7)  # janela semanal: só para acompanhar, não muda a situação da pessoa
RISK_NEAR = 80
RISK_WATCH = 50
RATE_SPAN = timedelta(hours=2)  # janela do ritmo atual usada na projeção


def _email(value: str | None) -> str:
    return value or NO_EMAIL


def _aware(value: datetime) -> datetime:
    """SQL Server devolve datas com fuso; o SQLite dos testes não. Sem fuso vale UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class AiUsageService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def day_range(date_from: date, date_to: date | None = None) -> tuple[datetime, datetime]:
        """Do começo do primeiro dia ao fim do último (dias de Brasília), em UTC. `until` é exclusivo."""
        last = date_to or date_from
        if last < date_from:
            date_from, last = last, date_from
        since = datetime.combine(date_from, time.min, tzinfo=BRT).astimezone(UTC)
        until = datetime.combine(last + timedelta(days=1), time.min, tzinfo=BRT).astimezone(UTC)
        return since, until

    @staticmethod
    def _scope(model, since: datetime, until: datetime | None, email: str | None) -> list:
        """Condições comuns: período (until exclusivo) e pessoa. `(sem e-mail)` = linhas sem usuário."""
        conditions = [model.occurred_at >= since]
        if until is not None:
            conditions.append(model.occurred_at < until)
        if email:
            conditions.append(model.user_email.is_(None) if email == NO_EMAIL else model.user_email == email)
        return conditions

    def summary(
        self,
        days: int = 30,
        now: datetime | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        email: str | None = None,
    ) -> dict:
        now = now or datetime.now(UTC)
        until: datetime | None = None
        if date_from is not None:
            since, until = self.day_range(date_from, date_to)
            days = max(1, round((until - since).total_seconds() / 86400))
            now = min(now, until)
        else:
            since = now - timedelta(days=days)

        calls = self.db.execute(
            select(AiUsageCall).where(*self._scope(AiUsageCall, since, until, email)).order_by(AiUsageCall.session_id, AiUsageCall.occurred_at)
        ).scalars().all()
        everyone = self._emails_in(since, until)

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

        self._add_session_types(people, since, until, email)
        self._add_reading(people, since, until, email)
        self._add_metrics(people, since, until, email)

        ranked = sorted(people.items(), key=lambda item: item[1]["tokens"], reverse=True)
        risk, limit_history = self._risk(calls, since, now, until, email)
        return {
            "days": days,
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "all_people": everyone,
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
            "risk": risk,
            "limit_history": limit_history,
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

    def _emails_in(self, since: datetime, until: datetime | None) -> list[str]:
        """Quem tem chamadas no período, sem o filtro de pessoa (alimenta a lista do filtro)."""
        rows = self.db.execute(select(AiUsageCall.user_email).where(*self._scope(AiUsageCall, since, until, None)).distinct()).scalars().all()
        return sorted({_email(value) for value in rows})

    def _risk(self, calls: list[AiUsageCall], since: datetime, now: datetime, until: datetime | None = None, email: str | None = None) -> tuple[list[dict], list[dict]]:
        """Perto do limite? O plano de cada pessoa não vem na telemetria, então a régua é o que ela já viveu:
        - teto observado: o que ela tinha gasto nas 5 h anteriores ao primeiro erro 429 (limite) registrado;
        - sem 429, a referência é o próprio recorde de 5 h dela no período.
        Tudo calculado em Python sobre as chamadas já lidas (só um SELECT simples de eventos)."""
        by_person: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
        for call in calls:
            tokens = call.input_tokens + call.output_tokens + call.cache_read_tokens + call.cache_creation_tokens
            by_person[_email(call.user_email)].append((_aware(call.occurred_at), tokens))

        hits: dict[str, list[datetime]] = defaultdict(list)
        hit_rows: list[tuple[str, datetime, str | None, str | None]] = []
        for who, when, attrs, model, repo in self.db.execute(
            select(AiUsageEvent.user_email, AiUsageEvent.occurred_at, AiUsageEvent.attrs, AiUsageEvent.model, AiUsageEvent.repo_name).where(
                *self._scope(AiUsageEvent, since, until, email), AiUsageEvent.event_name == "api_error"
            )
        ):
            try:
                status = json.loads(attrs or "{}").get("status_code")
            except (ValueError, AttributeError):
                continue
            if status == 429:
                hits[_email(who)].append(_aware(when))
                hit_rows.append((_email(who), _aware(when), model, unquote(repo) if repo else None))
                by_person.setdefault(_email(who), [])
        limit_history = self._limit_history(hit_rows, by_person)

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
            recent = sum(tokens for when, tokens in items if when > now - RATE_SPAN)
            rate = round(recent / (RATE_SPAN.total_seconds() / 3600))
            hours_left = None
            if ceiling and not limit_now and rate > 0:
                hours_left = round(max(0, ceiling - current) / rate, 1)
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
                "rate_per_hour_tokens": rate, "projected_hours_to_limit": hours_left,
            })
        order = {"hit": 0, "near": 1, "watch": 2, "ok": 3}
        return sorted(rows, key=lambda r: (order[r["level"]], -r["current_pct_of_reference"], -r["peak_5h_tokens"])), limit_history

    @staticmethod
    def _limit_history(hit_rows: list[tuple[str, datetime, str | None, str | None]], by_person: dict[str, list[tuple[datetime, int]]]) -> list[dict]:
        """Um item por erro de limite (429), do mais recente ao mais antigo: o que a pessoa tinha gasto antes dele."""
        out = []
        for who, when, model, repo in hit_rows:
            items = by_person.get(who, [])
            in_5h = [(t, n) for t, n in items if when - WINDOW < t <= when]
            first = min((t for t, _ in in_5h), default=None)
            out.append({
                "email": who, "at": when.isoformat(), "model": model, "repo_name": repo or NO_REPO,
                "tokens_5h_before": sum(n for _, n in in_5h),
                "tokens_7d_before": sum(n for t, n in items if when - WEEK < t <= when),
                "minutes_into_window": round((when - first).total_seconds() / 60) if first else None,
            })
        return sorted(out, key=lambda r: r["at"], reverse=True)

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

    def _add_session_types(self, people: dict[str, dict], since: datetime, until: datetime | None = None, only: str | None = None) -> None:
        for email, start_type in self.db.execute(
            select(AiUsageSession.user_email, AiUsageSession.start_type).where(*self._scope(AiUsageSession, since, until, only))
        ):
            row = people[_email(email)]
            if start_type == "fresh":
                row["new_sessions"] += 1
            else:
                row["resumed_sessions"] += 1

    def _add_reading(self, people: dict[str, dict], since: datetime, until: datetime | None = None, only: str | None = None) -> None:
        for email, size in self.db.execute(
            select(AiUsageToolCall.user_email, AiUsageToolCall.result_size_bytes).where(
                *self._scope(AiUsageToolCall, since, until, only), AiUsageToolCall.tool_name.in_(READ_TOOLS)
            )
        ):
            people[_email(email)]["read_tool_bytes"] += size or 0

    def _add_metrics(self, people: dict[str, dict], since: datetime, until: datetime | None = None, only: str | None = None) -> None:
        for email, metric, kind, value in self.db.execute(
            select(AiUsageMetric.user_email, AiUsageMetric.metric, AiUsageMetric.kind, AiUsageMetric.value).where(
                *self._scope(AiUsageMetric, since, until, only)
            )
        ):
            row = people[_email(email)]
            if metric == "lines_of_code.count" and kind == "added":
                row["lines_added"] += int(value)
            elif metric == "commit.count":
                row["commits"] += int(value)
            elif metric == "active_time.total" and kind == "cli":
                row["active_cli_seconds"] += int(value)

    # ------------------------------------------------------------------ tudo de uma pessoa
    def person_detail(
        self,
        email: str,
        days: int = 30,
        date_from: date | None = None,
        date_to: date | None = None,
        limit: int = 300,
        now: datetime | None = None,
        offset: int = 0,
        section: str | None = None,
    ) -> dict:
        """Tudo que a telemetria guardou de uma pessoa no período: chamadas, ferramentas, sessões, eventos e contadores.

        Guarda-se tudo que a máquina envia, menos o texto de pedidos e respostas (que nunca é salvo).
        As listas trazem `limit` linhas a partir de `offset` (mais recentes primeiro); os totais e agrupamentos cobrem o período
        inteiro. Com `section` (calls, tools, sessions, events ou metrics) só aquela parte é consultada, para a tela pagar
        o custo de uma aba por vez.
        """
        def want(name: str) -> bool:
            return section is None or section == name

        now = now or datetime.now(UTC)
        until: datetime | None = None
        if date_from is not None:
            since, until = self.day_range(date_from, date_to)
        else:
            since = now - timedelta(days=days)

        def scope(model) -> list:
            return self._scope(model, since, until, email)

        def iso(value: datetime | None) -> str | None:
            return _aware(value).isoformat() if value else None

        def repo_of(value: str | None) -> str | None:
            return unquote(value) if value else None

        def page(model):
            return select(model).where(*scope(model)).order_by(model.occurred_at.desc(), model.id.desc()).offset(offset).limit(limit)

        def total(model) -> int:
            return self.db.execute(select(func.count()).select_from(model).where(*scope(model))).scalar_one()

        calls_total = total(AiUsageCall) if want("calls") else 0
        recent_calls = self.db.execute(page(AiUsageCall)).scalars().all() if want("calls") else []

        tools = [
            {
                "tool_name": name, "uses": uses, "failures": int(failures or 0), "avg_duration_ms": round(avg or 0),
                "input_bytes": int(in_bytes or 0), "result_bytes": int(out_bytes or 0),
            }
            for name, uses, failures, avg, in_bytes, out_bytes in self.db.execute(
                select(
                    AiUsageToolCall.tool_name, func.count(), func.sum(1 - func.coalesce(AiUsageToolCall.success, 1)),
                    func.avg(AiUsageToolCall.duration_ms), func.sum(AiUsageToolCall.input_size_bytes), func.sum(AiUsageToolCall.result_size_bytes),
                ).where(*scope(AiUsageToolCall)).group_by(AiUsageToolCall.tool_name).order_by(func.count().desc())
            )
        ] if want("tools") else []
        tool_calls_total = total(AiUsageToolCall) if want("tools") else 0
        recent_tools = self.db.execute(page(AiUsageToolCall)).scalars().all() if want("tools") else []

        starts_total = total(AiUsageSession) if want("sessions") else 0
        starts = self.db.execute(page(AiUsageSession)).scalars().all() if want("sessions") else []
        session_rows = []
        for sid, first, last, n_calls, total, repo in self.db.execute(
            select(
                AiUsageCall.session_id, func.min(AiUsageCall.occurred_at), func.max(AiUsageCall.occurred_at), func.count(),
                func.sum(AiUsageCall.input_tokens + AiUsageCall.output_tokens + AiUsageCall.cache_read_tokens + AiUsageCall.cache_creation_tokens),
                func.max(AiUsageCall.repo_name),
            ).where(*scope(AiUsageCall), AiUsageCall.session_id.is_not(None)).group_by(AiUsageCall.session_id)
        ) if want("sessions") else []:
            session_rows.append({
                "session_id": sid, "first_at": iso(first), "last_at": iso(last), "calls": n_calls, "tokens": int(total or 0),
                "repo_name": repo_of(repo),
            })
        sessions_total = len(session_rows)
        session_rows = sorted(session_rows, key=lambda row: row["last_at"] or "", reverse=True)[offset : offset + limit]

        event_counts = [
            {"event_name": name, "count": n}
            for name, n in self.db.execute(
                select(AiUsageEvent.event_name, func.count()).where(*scope(AiUsageEvent)).group_by(AiUsageEvent.event_name).order_by(func.count().desc())
            )
        ] if want("events") else []
        events_total = sum(item["count"] for item in event_counts)
        recent_events = self.db.execute(page(AiUsageEvent)).scalars().all() if want("events") else []
        metrics = [
            {"metric": metric, "kind": kind, "total": float(total or 0), "records": n}
            for metric, kind, total, n in self.db.execute(
                select(AiUsageMetric.metric, AiUsageMetric.kind, func.sum(AiUsageMetric.value), func.count())
                .where(*scope(AiUsageMetric)).group_by(AiUsageMetric.metric, AiUsageMetric.kind).order_by(AiUsageMetric.metric)
            )
        ] if want("metrics") else []

        return {
            "email": email,
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "limit": limit,
            "offset": offset,
            "calls_total": calls_total,
            "tool_calls_total": tool_calls_total,
            "sessions_total": sessions_total,
            "session_starts_total": starts_total,
            "events_total": events_total,
            "calls": [
                {
                    "at": iso(c.occurred_at), "model": c.model, "query_source": c.query_source, "effort": c.effort, "speed": c.speed,
                    "input_tokens": c.input_tokens, "output_tokens": c.output_tokens, "cache_read_tokens": c.cache_read_tokens,
                    "cache_creation_tokens": c.cache_creation_tokens, "cache_creation_1h_tokens": c.cache_creation_1h_tokens,
                    "cost_usd": round(c.cost_usd_micros / 1_000_000, 4), "duration_ms": c.duration_ms, "ttft_ms": c.ttft_ms,
                    "session_id": c.session_id, "repo_name": repo_of(c.repo_name), "app_version": c.app_version, "entrypoint": c.entrypoint,
                    "extra": c.extra,
                }
                for c in recent_calls
            ],
            "tools": tools,
            "tool_calls": [
                {
                    "at": iso(t.occurred_at), "tool_name": t.tool_name, "success": None if t.success is None else bool(t.success),
                    "duration_ms": t.duration_ms, "input_size_bytes": t.input_size_bytes, "result_size_bytes": t.result_size_bytes,
                    "file_path": t.file_path, "session_id": t.session_id, "extra": t.extra,
                }
                for t in recent_tools
            ],
            "sessions": session_rows,
            "session_starts": [
                {"at": iso(row.occurred_at), "start_type": row.start_type, "session_id": row.session_id, "repo_name": repo_of(row.repo_name), "extra": row.extra}
                for row in starts
            ],
            "event_counts": event_counts,
            "events": [
                {"at": iso(e.occurred_at), "event_name": e.event_name, "model": e.model, "attrs": e.attrs, "session_id": e.session_id}
                for e in recent_events
            ],
            "metrics": metrics,
        }

    # ------------------------------------------------------------------ sessões sem projeto
    MAX_ASSIGN_SESSIONS = 200
    PROJECT_MODELS = (AiUsageCall, AiUsageToolCall, AiUsageSession, AiUsageEvent, AiUsageMetric)

    def unassigned_sessions(
        self,
        days: int = 30,
        date_from: date | None = None,
        date_to: date | None = None,
        email: str | None = None,
        include_assigned: bool = False,
        limit: int = 25,
        offset: int = 0,
        now: datetime | None = None,
    ) -> dict:
        """Sessões que não vieram de um repositório Git (sem endereço do repositório) e podem ser ligadas a um projeto.

        Por padrão só as sem nome de projeto; com `include_assigned` entram também as que já receberam um nome à mão
        (para trocar ou limpar). Sessões com repositório Git nunca aparecem aqui."""
        now = now or datetime.now(UTC)
        until: datetime | None = None
        if date_from is not None:
            since, until = self.day_range(date_from, date_to)
        else:
            since = now - timedelta(days=days)

        having = [func.max(AiUsageCall.repo_url).is_(None)]
        if not include_assigned:
            having.append(func.max(AiUsageCall.repo_name).is_(None))
        grouped = (
            select(
                AiUsageCall.session_id, func.max(AiUsageCall.user_email), func.min(AiUsageCall.occurred_at),
                func.max(AiUsageCall.occurred_at), func.count(), func.max(AiUsageCall.repo_name), func.max(AiUsageCall.entrypoint),
                func.sum(AiUsageCall.input_tokens + AiUsageCall.output_tokens + AiUsageCall.cache_read_tokens + AiUsageCall.cache_creation_tokens),
            )
            .where(*self._scope(AiUsageCall, since, until, email), AiUsageCall.session_id.is_not(None))
            .group_by(AiUsageCall.session_id)
            .having(*having)
        )
        rows = self.db.execute(grouped).all()
        rows.sort(key=lambda r: _aware(r[3]), reverse=True)
        top_models = {}
        page = rows[offset : offset + limit]
        if page:
            ids = [r[0] for r in page]
            for sid, model, tokens in self.db.execute(
                select(AiUsageCall.session_id, AiUsageCall.model, func.sum(AiUsageCall.input_tokens + AiUsageCall.output_tokens
                       + AiUsageCall.cache_read_tokens + AiUsageCall.cache_creation_tokens))
                .where(AiUsageCall.session_id.in_(ids)).group_by(AiUsageCall.session_id, AiUsageCall.model)
            ):
                best = top_models.get(sid)
                if best is None or int(tokens or 0) > best[1]:
                    top_models[sid] = (model, int(tokens or 0))
        known = self.db.execute(
            select(AiUsageCall.repo_name).where(AiUsageCall.repo_name.is_not(None)).distinct()
        ).scalars().all()
        return {
            "total": len(rows),
            "limit": limit,
            "offset": offset,
            "tokens_total": sum(int(r[7] or 0) for r in rows),
            "sessions": [
                {
                    "session_id": sid, "email": _email(who), "first_at": _aware(first).isoformat(), "last_at": _aware(last).isoformat(),
                    "calls": n, "tokens": int(tokens or 0), "repo_name": unquote(repo) if repo else None, "entrypoint": entry,
                    "model": top_models.get(sid, (None, 0))[0],
                }
                for sid, who, first, last, n, repo, entry, tokens in page
            ],
            "known_projects": sorted({unquote(name) for name in known if name and not name.startswith("??")}, key=str.lower),
        }

    @staticmethod
    def clean_project_name(value: str | None) -> str | None:
        """Nome de projeto válido, ou None para limpar. Rejeita lixo de pasta temporária ("??") e caracteres de controle."""
        if value is None:
            return None
        name = " ".join(value.split())
        if not name:
            return None
        if len(name) > 200 or name.startswith("??") or any(ord(ch) < 32 for ch in value):
            raise ValidationException("Nome de projeto inválido: use até 200 caracteres, sem controle e sem começar com '??'.")
        return name

    def assign_project(self, session_ids: list[str], repo_name: str | None) -> dict:
        """Grava o nome do projeto nas linhas das sessões, só onde não há repositório Git (repo_url vazio).

        `repo_name` vazio limpa o nome (a sessão volta a "sem projeto"). Repetir a chamada não muda nada além do primeiro efeito."""
        ids = sorted({sid.strip() for sid in session_ids if sid and sid.strip()})
        if not ids:
            raise ValidationException("Informe pelo menos uma sessão.")
        if len(ids) > self.MAX_ASSIGN_SESSIONS:
            raise ValidationException(f"No máximo {self.MAX_ASSIGN_SESSIONS} sessões por vez.")
        name = self.clean_project_name(repo_name)

        changed: dict[str, int] = {}
        for model in self.PROJECT_MODELS:
            result = self.db.execute(
                update(model)
                .where(model.session_id.in_(ids), model.repo_url.is_(None))
                .values(repo_name=name)
                .execution_options(synchronize_session=False)
            )
            changed[model.__tablename__] = result.rowcount or 0
        self.db.commit()
        return {"repo_name": name, "sessions": len(ids), "rows_changed": changed, "rows_total": sum(changed.values())}
