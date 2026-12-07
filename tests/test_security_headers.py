"""S6: cabeçalhos de segurança extras (CSP frame-ancestors e HSTS) só com SECURITY_HEADERS_STRICT ligado."""
import asyncio
import unittest

from app.core.security_headers import HSTS_VALUE, strict_headers


def _get(strict: bool, headers=None):
    """Chama o app pelo ASGI (sem httpx) e devolve os cabeçalhos da resposta em minúsculas."""
    from app.main import app, settings

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": "/", "raw_path": b"/", "query_string": b"", "root_path": "", "server": ("testserver", 80),
        "client": ("127.0.0.1", 1234),
        "headers": [(b"host", b"testserver")] + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    saida = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            saida.update({k.decode().lower(): v.decode() for k, v in msg["headers"]})

    antigo = settings.security_headers_strict
    settings.security_headers_strict = strict
    try:
        asyncio.run(app(scope, receive, send))
    finally:
        settings.security_headers_strict = antigo
    return saida


class SecurityHeadersTest(unittest.TestCase):
    def test_https_direto_recebe_hsts_e_csp(self):
        h = strict_headers("https", None, ["https://painel.exemplo.com"])
        self.assertEqual(HSTS_VALUE, h["Strict-Transport-Security"])
        self.assertEqual("frame-ancestors 'self' https://painel.exemplo.com", h["Content-Security-Policy"])

    def test_http_nunca_recebe_hsts(self):
        h = strict_headers("http", None, ["http://localhost:5173"])
        self.assertNotIn("Strict-Transport-Security", h)
        self.assertIn("frame-ancestors", h["Content-Security-Policy"])

    def test_proxy_https_recebe_hsts(self):
        self.assertIn("Strict-Transport-Security", strict_headers("http", "https", []))
        self.assertIn("Strict-Transport-Security", strict_headers("http", "https, http", []))
        self.assertNotIn("Strict-Transport-Security", strict_headers("https", "http", []))

    def test_curinga_de_origem_e_ignorado(self):
        h = strict_headers("http", None, ["*"])
        self.assertEqual("frame-ancestors 'self'", h["Content-Security-Policy"])

    def test_desligado_nao_muda_nada(self):
        r = _get(False, {"x-forwarded-proto": "https"})
        self.assertNotIn("content-security-policy", r)
        self.assertNotIn("strict-transport-security", r)
        self.assertNotIn("x-frame-options", r)
        self.assertEqual("nosniff", r["x-content-type-options"])

    def test_ligado_aplica_cabecalhos(self):
        r = _get(True, {"x-forwarded-proto": "https"})
        self.assertTrue(r["content-security-policy"].startswith("frame-ancestors 'self'"))
        self.assertEqual(HSTS_VALUE, r["strict-transport-security"])
        self.assertNotIn("strict-transport-security", _get(True))


if __name__ == "__main__":
    unittest.main()
