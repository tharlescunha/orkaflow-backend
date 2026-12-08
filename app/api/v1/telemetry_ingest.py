"""Recebimento da telemetria do Claude Code (OTLP/HTTP em JSON).

O Claude Code de cada analista envia sozinho, pelas configurações gerenciadas da conta Team, para
`<endereço da API>/api/v1/telemetry/otlp` (ele acrescenta `/v1/metrics` e `/v1/logs`). Autenticação própria:
`Authorization: Bearer <TELEMETRY_INGEST_TOKEN>`, que só permite ENVIAR telemetria. Guia: docs/INTEGRACAO_TELEMETRIA_CLAUDE.md.
"""
import hmac
import json
import zlib

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import UnauthorizedException
from app.services.telemetry_ingest_service import TelemetryIngestService, TelemetryPayloadError

router = APIRouter(prefix="/telemetry/otlp", tags=["Telemetry"])


def _check_token(authorization: str | None) -> None:
    expected = get_settings().telemetry_ingest_token
    if not expected:
        raise HTTPException(status_code=503, detail="Recebimento de telemetria desligado (TELEMETRY_INGEST_TOKEN não definido).")
    scheme, _, given = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), expected.encode()):
        raise UnauthorizedException("Token de telemetria inválido.")


def _gunzip(body: bytes, limit: int) -> bytes:
    """Descompacta com teto de tamanho (protege contra arquivo compactado gigante)."""
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decoder.decompress(body, limit + 1)
    except (zlib.error, OSError, EOFError) as exc:
        raise HTTPException(status_code=400, detail="Corpo gzip inválido.") from exc
    if len(data) > limit:
        raise HTTPException(status_code=413, detail="Corpo grande demais.")
    return data


async def _read_json(request: Request) -> dict:
    limit = get_settings().telemetry_ingest_max_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="Corpo grande demais.")
    content_type = request.headers.get("content-type", "").lower()
    if "protobuf" in content_type:
        raise HTTPException(
            status_code=415,
            detail="Só OTLP em JSON é aceito. Configure OTEL_EXPORTER_OTLP_PROTOCOL=http/json.",
        )
    body = await request.body()
    if len(body) > limit:
        raise HTTPException(status_code=413, detail="Corpo grande demais.")
    if request.headers.get("content-encoding", "").lower() == "gzip":
        body = _gunzip(body, limit)
    try:
        data = json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="JSON inválido.") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="O corpo precisa ser um objeto JSON.")
    return data


@router.post("/v1/logs")
async def receive_logs(request: Request, authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    """Eventos do Claude Code (chamadas ao modelo, ferramentas, compactação, erros)."""
    _check_token(authorization)
    data = await _read_json(request)
    try:
        await run_in_threadpool(TelemetryIngestService(db).ingest_logs, data)
    except TelemetryPayloadError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    return {}


@router.post("/v1/metrics")
async def receive_metrics(request: Request, authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    """Métricas do Claude Code (sessões, linhas de código, commits, tempo ativo)."""
    _check_token(authorization)
    data = await _read_json(request)
    try:
        await run_in_threadpool(TelemetryIngestService(db).ingest_metrics, data)
    except TelemetryPayloadError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    return {}
