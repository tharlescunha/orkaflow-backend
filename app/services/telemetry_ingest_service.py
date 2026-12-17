"""Recebimento da telemetria do Claude Code (OTLP/HTTP em JSON) e gravação em tabelas ai_usage_*.

Regras:
- Só números e nomes técnicos são gravados. Texto de pedidos/respostas, parâmetros e conteúdo de ferramentas são descartados
  aqui, mesmo que a máquina os envie (ver SAFE_EVENT_ATTRS e _file_path_from).
- Reenvio do mesmo lote não duplica: cada linha tem `dedupe_key` (hash do evento).
- Campo novo ou evento desconhecido (a telemetria do Claude Code é beta) é ignorado, nunca derruba o recebimento.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ai_usage import AiUsageCall, AiUsageEvent, AiUsageMetric, AiUsageSession, AiUsageToolCall

logger = logging.getLogger(__name__)

MAX_RECORDS_PER_REQUEST = 20_000
_IN_CHUNK = 500  # o SQL Server aceita ~2100 parâmetros por consulta

# Eventos guardados na tabela genérica e os únicos campos que entram em `attrs`.
SAFE_EVENT_ATTRS: dict[str, tuple[str, ...]] = {
    "compaction": ("trigger", "success", "duration_ms", "pre_tokens", "post_tokens"),
    "api_error": ("status_code", "attempt", "duration_ms", "query_source"),
    "api_retries_exhausted": ("status_code", "total_attempts", "total_retry_duration_ms"),
    "subagent_completed": ("agent_type", "is_built_in", "is_async", "total_tokens", "total_tool_uses", "duration_ms"),
    "tool_decision": ("tool_name", "decision", "source", "tool_source"),
    # Só o tamanho do pedido. O texto (`prompt`) NUNCA entra: não está na lista.
    "user_prompt": ("prompt_length",),
}

# Métricas guardadas (tokens e custo já vêm por chamada, nos eventos `api_request`).
STORED_METRICS = {
    "lines_of_code.count": "type",
    "commit.count": None,
    "pull_request.count": None,
    "active_time.total": "type",
    "code_edit_tool.decision": "decision",
}


class TelemetryPayloadError(ValueError):
    pass


def _value(raw: dict | None) -> Any:
    """Valor de um atributo OTLP ({"stringValue": ...}, {"intValue": "12"}...)."""
    if not isinstance(raw, dict):
        return None
    if "stringValue" in raw:
        return raw["stringValue"]
    if "intValue" in raw:
        try:
            return int(raw["intValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in raw:
        try:
            return float(raw["doubleValue"])
        except (TypeError, ValueError):
            return None
    if "boolValue" in raw:
        return bool(raw["boolValue"])
    if "arrayValue" in raw:  # ex.: workspace.host_paths vem como lista
        values = (raw["arrayValue"] or {}).get("values") or []
        return [_value(v) for v in values if isinstance(v, dict)]
    return None


def _attrs(items: Iterable[dict] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or []:
        key = item.get("key") if isinstance(item, dict) else None
        if key:
            out[key] = _value(item.get("value"))
    return out


def _to_int(value: Any) -> int | None:
    try:
        return None if value is None or value == "" else int(float(value))
    except (TypeError, ValueError):
        return None


def _to_bool_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return int(value.lower() == "true")
    return None


def _cut(value: Any, size: int) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text[:size] if text else None


def _when(nano: Any, fallback: Any = None) -> datetime:
    for candidate in (nano, fallback):
        try:
            if candidate not in (None, "", "0", 0):
                if isinstance(candidate, str) and "T" in candidate:
                    parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
                    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
                return datetime.fromtimestamp(int(candidate) / 1_000_000_000, tz=UTC)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return datetime.now(UTC)


def _hash(*parts: Any) -> str:
    return hashlib.sha256("|".join("" if p is None else str(p) for p in parts).encode("utf-8")).hexdigest()


def _workspace_folder(value: Any) -> str | None:
    """Nome da pasta de trabalho da sessão (`workspace.host_paths`), só o último trecho; nunca o caminho inteiro.

    Serve de projeto quando a pasta não é um repositório git (ex.: uma pasta-pai com vários repositórios).
    Aceita lista, texto JSON de lista ou texto simples (vários caminhos separados por `;` ou quebra de linha).
    """
    paths: list[str] = []
    if isinstance(value, list):
        paths = [str(p) for p in value if p]
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.startswith("["):
            try:
                data = json.loads(text)
                if isinstance(data, list):
                    paths = [str(p) for p in data if p]
            except ValueError:
                pass
        if not paths:
            paths = [part.strip() for part in text.replace("\n", ";").split(";") if part.strip()]
    for path in paths:
        name = path.replace("\\", "/").rstrip("/").split("/")[-1].strip()
        if name and not name.endswith(":"):  # "C:" (raiz do disco) não é nome de projeto
            return name[:200]
    return None


# --------------------------------------------------------------------------- o que a máquina envia (só os nomes)
# Guarda, em memória, QUAIS campos chegam e se o Regente os usa. Nunca o valor: só o nome do campo e o tipo.
# Zera quando o servidor reinicia e se enche de novo em minutos (a telemetria chega o tempo todo).
_IDENTITY_USED = {
    "user.email", "user.id", "session.id", "vcs.repository.name", "vcs.repository.url.full", "app.version",
    "service.version", "app.entrypoint", "workspace.host_paths",
}
_LOG_COMMON_USED = {"event.name", "event.timestamp", "event.sequence", "prompt.id"}
_API_REQUEST_USED = {
    "request_id", "model", "query_source", "effort", "speed", "input_tokens", "output_tokens", "cache_read_tokens",
    "cache_creation_tokens", "cache_creation_5m_tokens", "cache_creation_1h_tokens", "cost_usd_micros",
    "duration_ms", "ttft_ms",
}
_TOOL_RESULT_USED = {
    "tool_name", "success", "duration_ms", "tool_input_size_bytes", "tool_result_size_bytes", "tool_input",
    "tool_parameters",
}
_MAX_CATALOG = 3000


class _KeyCatalog:
    def __init__(self):
        self._lock = threading.Lock()
        self._since = datetime.now(UTC)
        self._keys: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._ignored: dict[tuple[str, str], int] = {}

    def observe(self, source: str, name: str, attrs: dict[str, Any]) -> None:
        with self._lock:
            for key, value in attrs.items():
                slot = (source, name, str(key))
                entry = self._keys.get(slot)
                if entry is None:
                    if len(self._keys) >= _MAX_CATALOG:
                        continue
                    entry = self._keys[slot] = {"kind": _kind(value), "count": 0}
                entry["count"] += 1

    def ignored(self, source: str, name: str) -> None:
        with self._lock:
            slot = (source, name or "(sem nome)")
            if slot in self._ignored or len(self._ignored) < _MAX_CATALOG:
                self._ignored[slot] = self._ignored.get(slot, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            keys = [
                {"source": s, "name": n, "key": k, "kind": e["kind"], "count": e["count"], "used": _is_used(s, n, k)}
                for (s, n, k), e in sorted(self._keys.items())
            ]
            ignored = [{"source": s, "name": n, "count": c} for (s, n), c in sorted(self._ignored.items(), key=lambda i: -i[1])]
            return {"since": self._since.isoformat(), "keys": keys, "ignored_events": ignored}

    def reset(self) -> None:
        with self._lock:
            self._since = datetime.now(UTC)
            self._keys.clear()
            self._ignored.clear()


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, list):
        return "lista"
    if isinstance(value, str):
        return "texto"
    return "vazio"


def _is_used(source: str, name: str, key: str) -> bool:
    """O campo é lido e gravado pelo Regente (inclusive só como parte da identidade ou do cálculo da chave)?"""
    if key in _IDENTITY_USED:
        return True
    if source == "resource":
        return key == "service.version"
    if source == "log":
        if key in _LOG_COMMON_USED:
            return True
        if name == "api_request":
            return key in _API_REQUEST_USED
        if name == "tool_result":
            return key in _TOOL_RESULT_USED
        return key in SAFE_EVENT_ATTRS.get(name, ()) or key == "model" and name in SAFE_EVENT_ATTRS
    if source == "metric":
        if name == "session.count":
            return key == "start_type"
        if name in STORED_METRICS:
            return key == "model" or key == STORED_METRICS[name]
    return False


KEY_CATALOG = _KeyCatalog()


def _file_path_from(attrs: dict[str, Any]) -> str | None:
    """Caminho do arquivo, só se a máquina enviou os detalhes da ferramenta. O resto do conteúdo é descartado."""
    for key in ("tool_input", "tool_parameters"):
        raw = attrs.get(key)
        if not isinstance(raw, str) or not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict):
            path = data.get("file_path") or data.get("path")
            if isinstance(path, str) and path:
                return path[:500]
    return None


def _identity(resource: dict[str, Any], attrs: dict[str, Any], occurred_at: datetime) -> dict[str, Any]:
    merged = {**resource, **attrs}
    return {
        "occurred_at": occurred_at,
        "user_email": _cut((merged.get("user.email") or "").lower() or None, 200),
        "session_id": _cut(merged.get("session.id"), 64),
        # Projeto: o repositório git quando vem; senão o nome da pasta de trabalho (pasta-pai de vários repositórios).
        "repo_name": _cut(merged.get("vcs.repository.name"), 200) or _workspace_folder(merged.get("workspace.host_paths")),
        "repo_url": _cut(merged.get("vcs.repository.url.full"), 400),
        "app_version": _cut(merged.get("app.version") or resource.get("service.version"), 32),
        "entrypoint": _cut(merged.get("app.entrypoint"), 40),
    }


def _user_key(resource: dict[str, Any], attrs: dict[str, Any]) -> str:
    merged = {**resource, **attrs}
    return str(merged.get("user.id") or merged.get("user.email") or "")


class TelemetryIngestService:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------ logs (eventos)
    def ingest_logs(self, payload: dict) -> dict[str, int]:
        rows: list[Any] = []
        ignored = 0
        seen = 0
        for resource_logs in payload.get("resourceLogs") or []:
            resource = _attrs((resource_logs.get("resource") or {}).get("attributes"))
            KEY_CATALOG.observe("resource", "", resource)
            for scope in resource_logs.get("scopeLogs") or []:
                for record in scope.get("logRecords") or []:
                    seen += 1
                    if seen > MAX_RECORDS_PER_REQUEST:
                        raise TelemetryPayloadError("Lote grande demais.")
                    attrs = _attrs(record.get("attributes"))
                    name = str(attrs.get("event.name") or "").removeprefix("claude_code.")
                    KEY_CATALOG.observe("log", name, attrs)
                    occurred_at = _when(record.get("timeUnixNano") or record.get("observedTimeUnixNano"), attrs.get("event.timestamp"))
                    key = _hash("log", _user_key(resource, attrs), attrs.get("session.id"), attrs.get("event.sequence"), name, int(occurred_at.timestamp() * 1000))
                    base = {**_identity(resource, attrs, occurred_at), "dedupe_key": key}
                    row = self._log_row(name, attrs, base)
                    if row is None:
                        ignored += 1
                    else:
                        rows.append(row)
        return self._save(rows, ignored)

    def _log_row(self, name: str, attrs: dict[str, Any], base: dict[str, Any]):
        if name == "api_request":
            return AiUsageCall(
                **base,
                prompt_id=_cut(attrs.get("prompt.id"), 64),
                request_id=_cut(attrs.get("request_id"), 80),
                model=_cut(attrs.get("model"), 80),
                query_source=_cut(attrs.get("query_source"), 40),
                effort=_cut(attrs.get("effort"), 16),
                speed=_cut(attrs.get("speed"), 16),
                input_tokens=_to_int(attrs.get("input_tokens")) or 0,
                output_tokens=_to_int(attrs.get("output_tokens")) or 0,
                cache_read_tokens=_to_int(attrs.get("cache_read_tokens")) or 0,
                cache_creation_tokens=_to_int(attrs.get("cache_creation_tokens")) or 0,
                cache_creation_5m_tokens=_to_int(attrs.get("cache_creation_5m_tokens")) or 0,
                cache_creation_1h_tokens=_to_int(attrs.get("cache_creation_1h_tokens")) or 0,
                cost_usd_micros=_to_int(attrs.get("cost_usd_micros")) or 0,
                duration_ms=_to_int(attrs.get("duration_ms")),
                ttft_ms=_to_int(attrs.get("ttft_ms")),
            )
        if name == "tool_result":
            tool = _cut(attrs.get("tool_name"), 80)
            if not tool:
                return None
            return AiUsageToolCall(
                **base,
                prompt_id=_cut(attrs.get("prompt.id"), 64),
                tool_name=tool,
                success=_to_bool_int(attrs.get("success")),
                duration_ms=_to_int(attrs.get("duration_ms")),
                input_size_bytes=_to_int(attrs.get("tool_input_size_bytes")),
                result_size_bytes=_to_int(attrs.get("tool_result_size_bytes")),
                file_path=_file_path_from(attrs),
            )
        allowed = SAFE_EVENT_ATTRS.get(name)
        if allowed is None:
            KEY_CATALOG.ignored("log", name)
            return None
        safe = {k: attrs[k] for k in allowed if attrs.get(k) is not None}
        return AiUsageEvent(**base, event_name=name, model=_cut(attrs.get("model"), 80), attrs=json.dumps(safe, ensure_ascii=False) if safe else None)

    # ------------------------------------------------------------------ metrics
    def ingest_metrics(self, payload: dict) -> dict[str, int]:
        rows: list[Any] = []
        ignored = 0
        seen = 0
        for resource_metrics in payload.get("resourceMetrics") or []:
            resource = _attrs((resource_metrics.get("resource") or {}).get("attributes"))
            KEY_CATALOG.observe("resource", "", resource)
            for scope in resource_metrics.get("scopeMetrics") or []:
                for metric in scope.get("metrics") or []:
                    name = str(metric.get("name") or "").removeprefix("claude_code.")
                    is_session = name == "session.count"
                    kind_key = STORED_METRICS.get(name)
                    if not is_session and name not in STORED_METRICS:
                        ignored += 1
                        KEY_CATALOG.ignored("metric", name)
                        for series in ("sum", "gauge"):  # os nomes dos campos também, mesmo da métrica ignorada
                            for point in ((metric.get(series) or {}).get("dataPoints") or [])[:1]:
                                KEY_CATALOG.observe("metric", name, _attrs(point.get("attributes")))
                        continue
                    for series in ("sum", "gauge"):
                        for point in (metric.get(series) or {}).get("dataPoints") or []:
                            seen += 1
                            if seen > MAX_RECORDS_PER_REQUEST:
                                raise TelemetryPayloadError("Lote grande demais.")
                            attrs = _attrs(point.get("attributes"))
                            KEY_CATALOG.observe("metric", name, attrs)
                            occurred_at = _when(point.get("timeUnixNano"))
                            raw_value = point.get("asDouble", point.get("asInt"))
                            try:
                                value = float(raw_value)
                            except (TypeError, ValueError):
                                ignored += 1
                                continue
                            stable = json.dumps({k: attrs[k] for k in sorted(attrs)}, sort_keys=True, default=str)
                            key = _hash("metric", name, _user_key(resource, attrs), point.get("startTimeUnixNano"), point.get("timeUnixNano"), stable)
                            base = {**_identity(resource, attrs, occurred_at), "dedupe_key": key}
                            if is_session:
                                rows.append(AiUsageSession(**base, start_type=_cut(attrs.get("start_type"), 24)))
                            else:
                                rows.append(
                                    AiUsageMetric(
                                        **base,
                                        metric=name,
                                        kind=_cut(attrs.get(kind_key), 40) if kind_key else None,
                                        model=_cut(attrs.get("model"), 80),
                                        value=value,
                                    )
                                )
        return self._save(rows, ignored)

    # ------------------------------------------------------------------ gravação sem duplicar
    def _save(self, rows: list[Any], ignored: int) -> dict[str, int]:
        counts = {"calls": 0, "tool_calls": 0, "sessions": 0, "events": 0, "metrics": 0, "duplicates": 0, "ignored": ignored}
        label = {AiUsageCall: "calls", AiUsageToolCall: "tool_calls", AiUsageSession: "sessions", AiUsageEvent: "events", AiUsageMetric: "metrics"}
        # Dentro do mesmo lote, a mesma chave só entra uma vez.
        unique: dict[tuple[type, str], Any] = {}
        for row in rows:
            unique.setdefault((type(row), row.dedupe_key), row)
        counts["duplicates"] += len(rows) - len(unique)

        by_model: dict[type, list[Any]] = {}
        for (model, _key), row in unique.items():
            by_model.setdefault(model, []).append(row)

        fresh: list[Any] = []
        for model, items in by_model.items():
            existing = self._existing_keys(model, [r.dedupe_key for r in items])
            for row in items:
                if row.dedupe_key in existing:
                    counts["duplicates"] += 1
                else:
                    fresh.append(row)

        try:
            self.db.add_all(fresh)
            self.db.commit()
            inserted = fresh
        except IntegrityError:
            # Outro envio idêntico gravou no meio do caminho: regrava linha a linha, pulando o que já existe.
            self.db.rollback()
            inserted = []
            for row in fresh:
                try:
                    with self.db.begin_nested():
                        self.db.add(row)
                    inserted.append(row)
                except IntegrityError:
                    counts["duplicates"] += 1
            self.db.commit()
        for row in inserted:
            counts[label[type(row)]] += 1
        return counts

    def _existing_keys(self, model: type, keys: list[str]) -> set[str]:
        found: set[str] = set()
        for start in range(0, len(keys), _IN_CHUNK):
            chunk = keys[start : start + _IN_CHUNK]
            found.update(self.db.execute(select(model.dedupe_key).where(model.dedupe_key.in_(chunk))).scalars())
        return found
