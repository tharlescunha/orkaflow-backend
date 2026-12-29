"""Dez/2026: Azure > Serviços (inventário e custo estimado). Tudo sem rede: o Azure e a tabela de preços são simulados."""
import unittest
from types import SimpleNamespace
from unittest import mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1 import azure_inventory as api
from app.azure_inventory import service
from app.models.azure_resource_note import AzureResourceNote

SUB = "/subscriptions/s1"
FARM_ID = f"{SUB}/resourceGroups/GR_ELO/providers/Microsoft.Web/serverfarms/ASP-ELO"
SITE_ID = f"{SUB}/resourceGroups/GR_ELO/providers/Microsoft.Web/sites/elo-api"
DB_ID = f"{SUB}/resourceGroups/BD/providers/Microsoft.Sql/servers/srv/databases/db1"
DB_POOL_ID = f"{SUB}/resourceGroups/BD/providers/Microsoft.Sql/servers/srv/databases/db2"
DBS = [  # como o Database Status descobre os bancos
    {"id": DB_ID, "server": "srv", "name": "db1", "sku": "Standard", "tier": "Standard", "dtuModel": True, "dtuLimit": 20, "pool": None},
    {"id": DB_POOL_ID, "server": "srv", "name": "db2", "sku": "Standard", "tier": "Standard", "dtuModel": True, "dtuLimit": 50, "pool": "pool1"},
]


def _fake_arm(path):
    if path.startswith("/subscriptions?"):
        return {"value": [{"subscriptionId": "s1", "displayName": "Azure subscription 1", "state": "Enabled"}]}
    if "/resources?" in path:
        return {"value": [
            {"id": FARM_ID, "name": "ASP-ELO", "type": "Microsoft.Web/serverFarms", "location": "brazilsouth", "sku": {"name": "B1"}},
            {"id": SITE_ID, "name": "elo-api", "type": "Microsoft.Web/sites", "location": "brazilsouth", "kind": "app,linux"},
            {"id": f"{SUB}/resourceGroups/GR_X/providers/Microsoft.Web/staticSites/site-free", "name": "site-free",
             "type": "Microsoft.Web/staticSites", "location": "eastus2", "sku": {"name": "Free"}},
            {"id": f"{SUB}/resourceGroups/GR_X/providers/Microsoft.Web/staticSites/site-std", "name": "site-std",
             "type": "Microsoft.Web/staticSites", "location": "eastus2", "sku": {"name": "Standard"}},
            {"id": f"{SUB}/resourceGroups/GR_X/providers/Microsoft.Storage/storageAccounts/stg1", "name": "stg1",
             "type": "Microsoft.Storage/storageAccounts", "location": "brazilsouth", "sku": {"name": "Standard_LRS"}},
            {"id": DB_ID, "name": "srv/db1", "type": "Microsoft.Sql/servers/databases", "location": "brazilsouth", "sku": {"name": "Standard"}},
            {"id": DB_POOL_ID, "name": "srv/db2", "type": "Microsoft.Sql/servers/databases", "location": "brazilsouth", "sku": {"name": "Standard"}},
            {"id": f"{SUB}/resourceGroups/BD/providers/Microsoft.Sql/servers/srv", "name": "srv", "type": "Microsoft.Sql/servers", "location": "brazilsouth"},
            {"id": f"{SUB}/resourceGroups/GR_X/providers/Microsoft.ManagedIdentity/userAssignedIdentities/mi", "name": "mi",
             "type": "Microsoft.ManagedIdentity/userAssignedIdentities", "location": "brazilsouth"},
        ]}
    if "serverfarms?" in path:
        return {"value": [{"id": FARM_ID, "sku": {"name": "B1", "capacity": 1}, "properties": {"reserved": True, "numberOfSites": 1}}]}
    if "/sites?" in path:
        return {"value": [{"id": SITE_ID, "kind": "app,linux", "properties": {"serverFarmId": FARM_ID, "state": "Running", "defaultHostName": "elo-api.azurewebsites.net"}}]}
    raise AssertionError(path)


class EstimativaTests(unittest.TestCase):
    def setUp(self):
        service.clear_cache()
        self.addCleanup(service.clear_cache)

    def _inventory(self, hourly=0.018):
        with mock.patch.object(service, "_arm_get", _fake_arm), mock.patch.object(service, "plan_hourly_price", return_value=hourly), \
                mock.patch("app.dbstatus.service.databases", return_value=DBS):
            return {i["name"]: i for i in service.get_inventory(refresh=True)["items"]}

    def test_plano_pago_vira_preco_por_hora_vezes_730(self):
        plano = self._inventory(0.018)["ASP-ELO"]
        self.assertEqual(plano["cost_kind"], "fixo")
        self.assertAlmostEqual(plano["cost_usd"], round(0.018 * 730, 2))
        self.assertEqual(plano["plan"], "B1 (Linux)")
        self.assertTrue(plano["paid"])
        self.assertEqual(plano["apps_count"], 1)

    def test_aplicativo_web_nao_soma_custo_e_aponta_o_plano(self):
        app = self._inventory()["elo-api"]
        self.assertEqual(app["cost_kind"], "dentro_do_plano")
        self.assertEqual(app["cost_usd"], 0.0)
        self.assertEqual(app["parent_plan"], "ASP-ELO")
        self.assertEqual(app["url"], "https://elo-api.azurewebsites.net")

    def test_site_estatico_free_e_standard(self):
        itens = self._inventory()
        self.assertEqual(itens["site-free"]["cost_kind"], "gratis")
        self.assertEqual(itens["site-std"]["cost_usd"], 9.0)

    def test_armazenamento_e_variavel(self):
        itens = self._inventory()
        self.assertEqual(itens["stg1"]["cost_kind"], "variavel")
        self.assertIsNone(itens["stg1"]["cost_usd"])

    def test_banco_usa_o_mesmo_preco_da_tela_database(self):
        from app.dbstatus.service import LADDER

        banco = self._inventory()["srv/db1"]
        preco_s1 = next(r[2] for r in LADDER["dtu"] if r[0] == 20)
        self.assertEqual(banco["cost_kind"], "fixo")
        self.assertEqual(banco["cost_usd"], preco_s1)
        self.assertEqual(banco["plan"], "S1 (20 DTU)")

    def test_banco_em_pool_nao_soma_e_servidor_nao_cobra(self):
        itens = self._inventory()
        self.assertEqual(itens["srv/db2"]["cost_kind"], "ver_database")
        self.assertIsNone(itens["srv/db2"]["cost_usd"])
        self.assertEqual(itens["srv"]["cost_kind"], "gratis")

    def test_banco_master_do_servidor_e_gratis(self):
        est = service._estimate_database({"type": "Microsoft.Sql/servers/databases", "name": "srv/master"}, None, "GP_SYSTEM")
        self.assertEqual(est["cost_kind"], "gratis")

    def test_banco_premium_ou_fora_da_tabela_fica_sem_preco(self):
        est = service._estimate_database({"type": "Microsoft.Sql/servers/databases"},
                                         {"sku": "Premium", "tier": "Premium", "dtuModel": True, "dtuLimit": 125, "pool": None}, "Premium")
        self.assertEqual(est["cost_kind"], "desconhecido")
        self.assertIsNone(est["cost_usd"])

    def test_identidade_nao_tem_custo(self):
        self.assertEqual(self._inventory()["mi"]["cost_kind"], "gratis")

    def test_preco_nao_encontrado_nao_inventa_valor(self):
        plano = self._inventory(hourly=None)["ASP-ELO"]
        self.assertEqual(plano["cost_kind"], "desconhecido")
        self.assertIsNone(plano["cost_usd"])

    def test_total_soma_so_o_que_tem_valor_de_tabela(self):
        itens = list(self._inventory(0.018).values())
        resumo = service.summarize(itens)
        from app.dbstatus.service import LADDER

        preco_s1 = next(r[2] for r in LADDER["dtu"] if r[0] == 20)
        self.assertAlmostEqual(resumo["total_usd"], round(0.018 * 730, 2) + 9.0 + preco_s1)
        self.assertEqual(resumo["resources"], len(itens))
        self.assertEqual(resumo["without_description"], len(itens))

    def test_nome_do_nivel_para_a_tabela_de_precos(self):
        self.assertEqual(service._plan_sku_for_prices("P1v3"), "P1 v3")
        self.assertEqual(service._plan_sku_for_prices("B2"), "B2")

    def test_plano_gratuito_nao_consulta_preco(self):
        with mock.patch.object(service, "plan_hourly_price") as price:
            est = service._estimate({"type": "Microsoft.Web/serverFarms", "sku": {"name": "F1"}, "location": "brazilsouth"}, {})
        price.assert_not_called()
        self.assertEqual(est["cost_kind"], "gratis")


class RotasTests(unittest.TestCase):
    def setUp(self):
        service.clear_cache()
        self.addCleanup(service.clear_cache)
        engine = create_engine("sqlite://")
        AzureResourceNote.__table__.create(engine)
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)
        self.admin = SimpleNamespace(email="admin@exemplo.com")

    def _settings(self, enabled=True):
        return mock.patch.object(api, "get_settings", return_value=SimpleNamespace(azure_inventory_enabled=enabled, azure_usd_brl=5.5))

    def test_desligado_por_padrao_recusa(self):
        with self._settings(False):
            with self.assertRaises(api.AzureInventoryDisabled):
                api.list_resources(db=self.db, _=self.admin)
            with self.assertRaises(api.AzureInventoryDisabled):
                api.save_note(api.NotePayload(resource_id=FARM_ID), db=self.db, user=self.admin)

    def test_nota_aparece_na_lista_e_e_gravada_sem_depender_de_maiusculas(self):
        with self._settings(), mock.patch.object(service, "_arm_get", _fake_arm), mock.patch.object(service, "plan_hourly_price", return_value=0.018), \
                mock.patch("app.dbstatus.service.databases", return_value=DBS):
            api.save_note(api.NotePayload(resource_id=FARM_ID, description="  Plano do ELO  ", owner="Tharles"), db=self.db, user=self.admin)
            resposta = api.list_resources(refresh=True, db=self.db, _=self.admin)
        plano = next(i for i in resposta["items"] if i["name"] == "ASP-ELO")
        self.assertEqual(plano["description"], "Plano do ELO")
        self.assertEqual(plano["owner"], "Tharles")
        self.assertTrue(resposta["estimate"])
        self.assertEqual(resposta["usd_brl"], 5.5)
        self.assertEqual(resposta["summary"]["without_description"], len(resposta["items"]) - 1)

    def test_nota_vazia_apaga_e_nao_altera_o_cache_do_inventario(self):
        with self._settings(), mock.patch.object(service, "_arm_get", _fake_arm), mock.patch.object(service, "plan_hourly_price", return_value=0.018), \
                mock.patch("app.dbstatus.service.databases", return_value=DBS):
            api.save_note(api.NotePayload(resource_id=FARM_ID, description="x"), db=self.db, user=self.admin)
            api.save_note(api.NotePayload(resource_id=FARM_ID, description="  "), db=self.db, user=self.admin)
            resposta = api.list_resources(refresh=True, db=self.db, _=self.admin)
            self.assertIsNone(next(i for i in resposta["items"] if i["name"] == "ASP-ELO")["description"])
            self.assertNotIn("description", service.get_inventory()["items"][0])

    def test_falha_do_azure_vira_erro_502_legivel(self):
        with self._settings(), mock.patch.object(service, "_arm_get", side_effect=RuntimeError("ARM 403: sem permissão")):
            with self.assertRaises(api.OrkaFlowException) as ctx:
                api.list_resources(refresh=True, db=self.db, _=self.admin)
        self.assertIn("sem permissão", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class UsoTests(unittest.TestCase):
    def setUp(self):
        service.clear_cache()
        self.addCleanup(service.clear_cache)

    def test_veredito_do_plano_pela_carga(self):
        self.assertEqual(service.verdict_for([5, 8, 10, 7, 6, 9, 12, 8]), "sobrando")
        self.assertEqual(service.verdict_for([40, 45, 50, 42, 48, 44, 46]), "bom")
        self.assertEqual(service.verdict_for([90, 92, 95, 91, 93, 94, 96]), "no_limite")
        self.assertEqual(service.verdict_for([10, 20]), "sem_dados")

    def test_armazenamento_vira_valor_calculado_pelo_uso(self):
        item = {"id": "/s/stg", "type": "Microsoft.Storage/storageAccounts", "location": "brazilsouth", "plan": "Standard_LRS",
                "cost_kind": "variavel", "cost_usd": None, "cost_note": "", "paid": True}
        gb = 10 * 1024 ** 3
        with mock.patch.object(service, "_metrics", return_value={"UsedCapacity": [{"average": gb}]}), \
                mock.patch.object(service, "storage_gb_price", return_value=0.03):
            service._enrich_by_usage([item])
        self.assertEqual(item["cost_kind"], "calculado")
        self.assertAlmostEqual(item["cost_usd"], 0.3)
        self.assertIn("10,00 GB", item["usage_hint"])

    def test_cofre_e_insights_pequenos_ficam_calculados_com_valor_perto_de_zero(self):
        cofre = {"id": "/s/kv", "type": "Microsoft.KeyVault/vaults", "location": "brazilsouth", "plan": "", "cost_kind": "variavel",
                 "cost_usd": None, "cost_note": "", "paid": True}
        with mock.patch.object(service, "_metrics", return_value={"ServiceApiHit": [{"total": 200}, {"total": 100}]}):
            service._enrich_by_usage([cofre])
        self.assertEqual(cofre["cost_kind"], "calculado")
        self.assertAlmostEqual(cofre["cost_usd"], 0.0009, places=4)

    def test_sem_metrica_continua_variavel_e_nao_quebra(self):
        item = {"id": "/s/stg", "type": "Microsoft.Storage/storageAccounts", "location": "brazilsouth", "plan": "Standard_LRS",
                "cost_kind": "variavel", "cost_usd": None, "cost_note": "x", "paid": True}
        with mock.patch.object(service, "_metrics", return_value={}):
            service._enrich_by_usage([item])
        self.assertEqual(item["cost_kind"], "variavel")
        self.assertIsNone(item["cost_usd"])

    def test_uso_do_plano_junta_cpu_e_memoria(self):
        pts = lambda v: [{"average": x, "maximum": x + 5} for x in v]  # noqa: E731
        got = {"CpuPercentage": pts([10] * 8), "MemoryPercentage": pts([40] * 8)}
        with mock.patch.object(service, "_metrics", return_value=got):
            uso = service._plan_usage({"id": "/s/plan"})
        self.assertEqual(uso["series"], [40] * 8)  # vale o maior entre CPU e memória
        self.assertEqual(uso["verdict"], "bom")
