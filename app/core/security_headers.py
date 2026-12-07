"""S6: cabeçalhos de segurança extras, só com `SECURITY_HEADERS_STRICT=true` (desligado por padrão).

- `Content-Security-Policy: frame-ancestors 'self' <origens do painel>`: quem pode embutir uma página nossa. Em vez do
  X-Frame-Options (que só aceita "mesma origem" e quebraria o Database Status embutido no painel, que fica em outro
  endereço), lista o próprio servidor e as origens do front (`CORS_ORIGINS`).
- `Strict-Transport-Security`: só em resposta de requisição HTTPS (direta ou por proxy com `X-Forwarded-Proto: https`).
  Nunca em HTTP (o servidor Linux ainda atende em http://), para não travar o navegador em HTTPS onde ele não existe.
  Sem `includeSubDomains` e sem `preload`, de propósito: só este endereço.
"""
from __future__ import annotations

HSTS_VALUE = "max-age=31536000"


def strict_headers(scheme: str, forwarded_proto: str | None, allowed_origins: list[str]) -> dict[str, str]:
    origins = " ".join(o for o in allowed_origins if o and o != "*")
    headers = {"Content-Security-Policy": f"frame-ancestors 'self' {origins}".strip()}
    proto = (forwarded_proto or "").split(",")[0].strip().lower() or (scheme or "").lower()
    if proto == "https":
        headers["Strict-Transport-Security"] = HSTS_VALUE
    return headers
