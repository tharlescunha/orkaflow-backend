"""Telemetria do Claude Code: projeto pela pasta de trabalho e catálogo dos campos que chegam (17/12/2026).

- Sessão sem repositório git (pasta-pai de vários repositórios) usa o nome da pasta de `workspace.host_paths`
  como projeto; com repositório, o repositório vence. Só o último trecho do caminho é guardado.
- O catálogo `KEY_CATALOG` guarda só os NOMES e tipos dos campos que chegam (nunca valores) e diz se o Regente usa cada um.
"""
import json
import unittest
from datetime import UTC, datetime

from app.api.v1.ai_usage import ai_usage_seen_keys
from app.models.ai_usage import AiUsageCall
from app.services.telemetry_ingest_service import KEY_CATALOG, TelemetryIngestService, _workspace_folder

from tests.test_concurrency_watchdog import Fixture
from tests.test_telemetry_ingest import api_request, log, logs_payload

T0 = datetime(2026, 12, 8, 15, 0, 0, tzinfo=UTC)
SEM_REPOSITORIO = {"vcs.repository.name": "", "vcs.repository.url.full": ""}


def com_pastas(record, valor):
    """Acrescenta workspace.host_paths ao registro. `valor` é a lista (arrayValue) ou um texto."""
    if isinstance(valor, list):
        item = {"key": "workspace.host_paths", "value": {"arrayValue": {"values": [{"stringValue": v} for v in valor]}}}
    else:
        item = {"key": "workspace.host_paths", "value": {"stringValue": valor}}
    record["attributes"].append(item)
    return record


class PastaComoProjetoTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = TelemetryIngestService(self.db)
        KEY_CATALOG.reset()

    def tearDown(self):
        self.db.close()

    def _projeto(self, record):
        self.svc.ingest_logs(logs_payload(record))
        return self.db.query(AiUsageCall).one().repo_name

    def test_sem_repositorio_usa_o_nome_da_pasta(self):
        record = com_pastas(api_request(T0, 1, **SEM_REPOSITORIO), ["C:\\Projetos\\Sistema ELO"])
        self.assertEqual(self._projeto(record), "Sistema ELO")

    def test_com_repositorio_o_repositorio_vence_a_pasta(self):
        record = com_pastas(api_request(T0, 1), ["C:\\Projetos\\Sistema ELO"])
        self.assertEqual(self._projeto(record), "orkaflow-backend")

    def test_sem_repositorio_e_sem_pasta_continua_sem_projeto(self):
        self.assertIsNone(self._projeto(api_request(T0, 1, **SEM_REPOSITORIO)))

    def test_nunca_guarda_o_caminho_inteiro(self):
        record = com_pastas(api_request(T0, 1, **SEM_REPOSITORIO), ["C:\\Users\\alguem\\Projetos\\Esteira PPI"])
        self.svc.ingest_logs(logs_payload(record))
        row = self.db.query(AiUsageCall).one()
        self.assertEqual(row.repo_name, "Esteira PPI")
        self.assertNotIn("alguem", " ".join(str(v) for v in row.__dict__.values()))


class NomeDaPastaTests(unittest.TestCase):
    def test_formatos_aceitos(self):
        casos = {
            "lista": (["C:\\Projetos\\Sistema ELO", "C:\\outra"], "Sistema ELO"),
            "barra normal": (["/home/ana/projetos/esteira"], "esteira"),
            "barra no fim": (["C:\\Projetos\\Esteira PPI\\"], "Esteira PPI"),
            "json em texto": ('["C:\\\\Projetos\\\\ELO", "D:\\\\x"]', "ELO"),
            "texto simples": ("C:\\Projetos\\ELO", "ELO"),
            "varios com ponto e virgula": ("C:\\Projetos\\ELO;D:\\x", "ELO"),
            "pula a raiz do disco": (["C:\\", "C:\\Projetos\\ELO"], "ELO"),
        }
        for nome, (entrada, esperado) in casos.items():
            with self.subTest(nome):
                self.assertEqual(_workspace_folder(entrada), esperado)

    def test_vazio_ou_so_a_raiz_nao_e_projeto(self):
        for entrada in (None, "", "   ", [], ["C:\\"], ["C:/"], 12, {"a": 1}):
            with self.subTest(entrada=entrada):
                self.assertIsNone(_workspace_folder(entrada))

    def test_nome_longo_e_cortado(self):
        self.assertEqual(len(_workspace_folder(["C:\\" + "a" * 500])), 200)


class CatalogoDeCamposTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.svc = TelemetryIngestService(self.db)
        KEY_CATALOG.reset()

    def tearDown(self):
        self.db.close()

    def _chaves(self):
        return {(k["source"], k["name"], k["key"]): k for k in KEY_CATALOG.snapshot()["keys"]}

    def test_campos_usados_e_ignorados_aparecem_marcados(self):
        record = api_request(T0, 1, campo_novo_do_futuro=7)
        self.svc.ingest_logs(logs_payload(record))
        chaves = self._chaves()
        self.assertTrue(chaves[("log", "api_request", "model")]["used"])
        self.assertTrue(chaves[("log", "api_request", "input_tokens")]["used"])
        novo = chaves[("log", "api_request", "campo_novo_do_futuro")]
        self.assertTrue(novo["used"])  # tudo que chega é guardado, menos texto de conteúdo
        self.assertEqual((novo["kind"], novo["count"]), ("int", 1))

    def test_pasta_de_trabalho_conta_como_usada_e_tem_tipo_lista(self):
        record = com_pastas(api_request(T0, 1), ["C:\\Projetos\\ELO"])
        self.svc.ingest_logs(logs_payload(record))
        campo = self._chaves()[("log", "api_request", "workspace.host_paths")]
        self.assertTrue(campo["used"])
        self.assertEqual(campo["kind"], "lista")

    def test_so_registro_sem_nome_e_ignorado(self):
        self.svc.ingest_logs(logs_payload(log("evento_novo_do_futuro", T0, 1), {"attributes": []}))
        ignorados = {(i["source"], i["name"]): i["count"] for i in KEY_CATALOG.snapshot()["ignored_events"]}
        self.assertEqual(ignorados, {("log", "(sem nome)"): 1})

    def test_prompt_e_guardado_so_pelo_tamanho(self):
        self.svc.ingest_logs(logs_payload(log("user_prompt", T0, 1, prompt="SEGREDO-PROMPT", prompt_length=14)))
        chaves = self._chaves()
        self.assertTrue(chaves[("log", "user_prompt", "prompt_length")]["used"])  # tamanho entra
        self.assertFalse(chaves[("log", "user_prompt", "prompt")]["used"])

    def test_catalogo_nunca_guarda_valores(self):
        self.svc.ingest_logs(logs_payload(
            log("user_prompt", T0, 1, prompt="SEGREDO-PROMPT", prompt_length=14),
            log("api_error", T0, 2, error="SEGREDO-ERRO", status_code=429, attempt=1),
        ))
        self.assertNotIn("SEGREDO", json.dumps(KEY_CATALOG.snapshot()))

    def test_rota_devolve_o_catalogo(self):
        self.svc.ingest_logs(logs_payload(api_request(T0, 1)))
        resposta = ai_usage_seen_keys(_admin=object())
        self.assertIn("since", resposta)
        self.assertTrue(any(k["key"] == "model" and k["used"] for k in resposta["keys"]))


if __name__ == "__main__":
    unittest.main()
