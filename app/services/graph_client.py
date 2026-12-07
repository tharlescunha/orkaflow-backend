"""Cliente mínimo do Microsoft Graph (P5), só leitura, só biblioteca padrão.

Autentica como **aplicativo** (client credentials) com o segredo guardado em variável de ambiente do servidor.
Nunca grava nem registra o segredo ou o token; mensagens de erro saem sem eles.
Sem as três variáveis (`GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`) o cliente fica "não configurado".
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
LOGIN_BASE = "https://login.microsoftonline.com"
SCOPE = "https://graph.microsoft.com/.default"
HTTP_TIMEOUT = 20


class GraphError(Exception):
    """Erro ao falar com o Graph; a mensagem é segura para gravar e mostrar."""


def _default_http(method: str, url: str, headers: dict, data: bytes | None) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310 (hosts fixos da Microsoft)
            body = response.read()
            return response.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read() or b"{}")
        except Exception:  # noqa: BLE001
            body = {}
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        raise GraphError(f"Sem conexão com a Microsoft: {type(exc).__name__}") from exc


class GraphClient:
    def __init__(self, tenant_id, client_id, client_secret, http: Callable = _default_http, now: Callable = time.time):
        self.tenant_id, self.client_id, self._secret = tenant_id, client_id, client_secret
        self._http, self._now = http, now
        self._token: str | None = None
        self._expires_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.tenant_id and self.client_id and self._secret)

    def _error_text(self, status: int, body: dict) -> str:
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            code, msg = err.get("code", ""), err.get("message", "")
        else:
            code, msg = (err or ""), (body.get("error_description", "") if isinstance(body, dict) else "")
        return f"HTTP {status} {code}: {str(msg)[:200]}".strip()

    def _get_token(self) -> str:
        if self._token and self._now() < self._expires_at - 60:
            return self._token
        form = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self._secret, "scope": SCOPE}
        ).encode()
        status, body = self._http(
            "POST",
            f"{LOGIN_BASE}/{urllib.parse.quote(str(self.tenant_id))}/oauth2/v2.0/token",
            {"Content-Type": "application/x-www-form-urlencoded"},
            form,
        )
        if status != 200 or "access_token" not in body:
            raise GraphError("Falha ao obter acesso na Microsoft (" + self._error_text(status, body) + ")")
        self._token = body["access_token"]
        self._expires_at = self._now() + int(body.get("expires_in", 3600))
        return self._token

    def get(self, path: str, params: dict | None = None) -> dict:
        url = GRAPH_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        return self._get_full(url)

    def get_url(self, url: str) -> dict:
        """Segue um `@odata.nextLink`: só endereços do próprio Graph (o token nunca vai para outro host)."""
        if not url.startswith(GRAPH_BASE + "/"):
            raise GraphError("Endereço de paginação fora do Microsoft Graph recusado.")
        return self._get_full(url)

    def _get_full(self, url: str) -> dict:
        if not self.configured:
            raise GraphError("Microsoft Graph não configurado no servidor.")
        status, body = self._http("GET", url, {"Authorization": f"Bearer {self._get_token()}", "Accept": "application/json"}, None)
        if status == 401:
            self._token = None  # token vencido antes da hora: tenta uma vez de novo
            status, body = self._http(
                "GET", url, {"Authorization": f"Bearer {self._get_token()}", "Accept": "application/json"}, None
            )
        if status != 200:
            raise GraphError(self._error_text(status, body))
        return body
