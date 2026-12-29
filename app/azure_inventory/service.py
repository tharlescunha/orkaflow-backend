"""Azure > Serviços: inventário dos recursos da assinatura e custo mensal ESTIMADO. Somente leitura.

Usa o mesmo acesso do Database Status (identidade gerenciada no App Service, `az` na máquina do desenvolvedor).
O custo é estimado pelo preço de tabela público do Azure (API de preços de varejo, sem login) na região do recurso.
Não é a fatura: o custo real depende da permissão "Cost Management Reader" e entra em outra etapa.

Regra de ouro: nenhuma chamada aqui altera nada no Azure (só GET e a consulta pública de preços).
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HOURS_PER_MONTH = 730
PRICES_URL = "https://prices.azure.com/api/retail/prices"
RESOURCES_TTL = 30 * 60  # lista de recursos: 30 min
PRICES_TTL = 24 * 3600  # preço de tabela muda raramente

# Tipo do Azure (em minúsculas) -> (nome em português, grupo na tela)
TYPE_LABELS: dict[str, tuple[str, str]] = {
    "microsoft.web/serverfarms": ("Plano de hospedagem", "Hospedagem"),
    "microsoft.web/sites": ("Aplicativo web", "Hospedagem"),
    "microsoft.web/staticsites": ("Site estático", "Hospedagem"),
    "microsoft.web/certificates": ("Certificado", "Segurança"),
    "microsoft.storage/storageaccounts": ("Armazenamento (blob)", "Dados"),
    "microsoft.sql/servers": ("Servidor SQL", "Dados"),
    "microsoft.sql/servers/databases": ("Banco SQL", "Dados"),
    "microsoft.cache/redisenterprise": ("Cache Redis", "Dados"),
    "microsoft.cache/redis": ("Cache Redis", "Dados"),
    "microsoft.keyvault/vaults": ("Cofre de segredos", "Segurança"),
    "microsoft.managedidentity/userassignedidentities": ("Identidade gerenciada", "Segurança"),
    "microsoft.network/dnszones": ("Zona de DNS", "Rede"),
    "microsoft.insights/components": ("Application Insights", "Monitoramento"),
    "microsoft.insights/actiongroups": ("Grupo de alertas", "Monitoramento"),
    "microsoft.insights/metricalerts": ("Alerta de métrica", "Monitoramento"),
    "microsoft.insights/activitylogalerts": ("Alerta de atividade", "Monitoramento"),
    "microsoft.portal/dashboards": ("Painel do portal", "Monitoramento"),
}

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def _cached(key: str, ttl: int, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now + ttl, value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# --------------------------------------------------------------------------- Azure (somente GET)
def _arm_get(path: str):
    from app.dbstatus.service import arm_get  # import tardio: o módulo do Database Status só carrega onde está ligado

    return arm_get(path)


def _arm_list(path: str) -> list[dict]:
    """GET com paginação (`nextLink`)."""
    items: list[dict] = []
    data = _arm_get(path)
    while True:
        items.extend(data.get("value") or [])
        nxt = data.get("nextLink")
        if not nxt:
            return items
        data = _arm_get(nxt)


def _resource_group(resource_id: str) -> str:
    m = re.search(r"/resourcegroups/([^/]+)", resource_id, re.IGNORECASE)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------- preço de tabela
def _plan_sku_for_prices(sku_name: str) -> str:
    """`P1v3` no recurso é `P1 v3` na tabela de preços."""
    return re.sub(r"^([A-Za-z]+\d)(v\d)$", r"\1 \2", (sku_name or "").strip())


def _fetch_plan_price(sku: str, region: str, linux: bool) -> float | None:
    flt = (
        f"serviceName eq 'Azure App Service' and armRegionName eq '{region}' "
        f"and priceType eq 'Consumption' and skuName eq '{sku}'"
    )
    req = Request(f"{PRICES_URL}?{urlencode({'$filter': flt})}", headers={"Accept": "application/json"})
    items: list[dict] = []
    for attempt in range(3):  # a API pública de preços às vezes responde "muitos pedidos"; tenta de novo
        try:
            with urlopen(req, timeout=20) as r:
                items = json.loads(r.read().decode("utf-8")).get("Items") or []
            break
        except (URLError, OSError, ValueError):
            if attempt == 2:
                return None
            time.sleep(1.5 * (attempt + 1))
    prices = []
    for item in items:
        product = item.get("productName") or ""
        if item.get("unitOfMeasure") != "1 Hour" or item.get("currencyCode") != "USD":
            continue
        if ("Linux" in product) != linux:
            continue
        prices.append(float(item.get("retailPrice") or 0))
    prices = [p for p in prices if p > 0]
    return min(prices) if prices else None


def plan_hourly_price(sku_name: str, region: str, linux: bool) -> float | None:
    sku = _plan_sku_for_prices(sku_name)
    key = f"price|{sku}|{region}|{linux}"
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]  # type: ignore[return-value]
    price = _fetch_plan_price(sku, region, linux)
    if price is not None:  # falha de rede não fica em cache
        with _lock:
            _cache[key] = (time.time() + PRICES_TTL, price)
    return price


def _estimate_database(resource: dict, db: dict | None, sku_name: str) -> dict:
    """Banco SQL: mesmo preço da tela Database (tabela por DTU, `LADDER` do Database Status), para os números baterem."""
    plan = (db or {}).get("sku") or sku_name
    if (resource.get("name") or "").lower().endswith("/master"):
        return {"plan": plan, "paid": False, "cost_usd": 0.0, "cost_kind": "gratis", "cost_note": "Banco de sistema do servidor, sem custo."}
    if not db:
        return {"plan": plan, "paid": True, "cost_usd": None, "cost_kind": "ver_database", "cost_note": "Veja o custo na tela Database."}
    if db.get("pool"):
        return {"plan": f"{plan} (pool {db['pool']})", "paid": True, "cost_usd": None, "cost_kind": "ver_database",
                "cost_note": "Banco em pool elástico: o custo é do pool, não do banco."}
    from app.dbstatus.service import LADDER  # mesma tabela que a tela Database usa

    if db.get("dtuModel") and db.get("tier") != "Premium":
        row = next((r for r in LADDER["dtu"] if r[0] == db.get("dtuLimit")), None)
        if row and row[2] is not None:
            return {"plan": f"{row[1]} ({row[0]} DTU)", "paid": True, "cost_usd": float(row[2]), "cost_kind": "fixo",
                    "cost_note": "Mesma tabela por DTU da tela Database (inclui até o limite de armazenamento do nível)."}
    return {"plan": plan, "paid": True, "cost_usd": None, "cost_kind": "desconhecido",
            "cost_note": "Nível sem preço na tabela da tela Database (Premium, vCore ou serverless)."}


# --------------------------------------------------------------------------- estimativa por recurso
FREE_PLAN_SKUS = {"F1", "FREE", "D1"}


def _estimate(resource: dict, details: dict) -> dict:
    """Devolve {plan, paid, cost_usd, cost_kind, cost_note} para um recurso.

    cost_kind: fixo (valor de tabela por mês), gratis, variavel (depende do uso, sem valor fixo), ver_database,
    dentro_do_plano (aplicativo web: quem cobra é o plano), desconhecido (não consegui o preço).
    """
    rtype = (resource.get("type") or "").lower()
    sku = (resource.get("sku") or {}) if isinstance(resource.get("sku"), dict) else {}
    sku_name = sku.get("name") or sku.get("tier") or ""
    region = (resource.get("location") or "").replace(" ", "").lower()

    if rtype == "microsoft.web/serverfarms":
        sku_name = sku_name or (details.get("sku") or {}).get("name") or ""
        capacity = int((details.get("sku") or {}).get("capacity") or sku.get("capacity") or 1)
        if sku_name.upper() in FREE_PLAN_SKUS:
            return {"plan": sku_name, "paid": False, "cost_usd": 0.0, "cost_kind": "gratis", "cost_note": "Plano gratuito."}
        # a lista de planos pode vir sem `reserved`; o `kind` ("linux") do recurso confirma o sistema
        linux = bool(details.get("reserved")) or "linux" in (resource.get("kind") or "").lower()
        hourly = plan_hourly_price(sku_name, region, linux)
        if hourly is None:
            return {"plan": sku_name, "paid": True, "cost_usd": None, "cost_kind": "desconhecido",
                    "cost_note": "Não achei o preço de tabela deste plano."}
        cost = round(hourly * HOURS_PER_MONTH * max(capacity, 1), 2)
        so = "Linux" if linux else "Windows"
        return {"plan": f"{sku_name} ({so})" + (f" x{capacity}" if capacity > 1 else ""), "paid": True, "cost_usd": cost,
                "cost_kind": "fixo", "cost_note": f"US$ {hourly:.3f}/h x {HOURS_PER_MONTH} h" + (f" x {capacity} instâncias" if capacity > 1 else "") + f" (tabela, {region})."}

    if rtype == "microsoft.web/sites":
        return {"plan": details.get("plan_name") or "", "paid": None, "cost_usd": 0.0, "cost_kind": "dentro_do_plano",
                "cost_note": "O custo é do plano de hospedagem em que o aplicativo roda."}

    if rtype == "microsoft.web/staticsites":
        if sku_name.lower() == "free" or not sku_name:
            return {"plan": sku_name or "Free", "paid": False, "cost_usd": 0.0, "cost_kind": "gratis", "cost_note": "Plano gratuito."}
        return {"plan": sku_name, "paid": True, "cost_usd": 9.0, "cost_kind": "fixo",
                "cost_note": "Plano Standard: US$ 9 por site por mês (tabela), mais tráfego acima da franquia."}

    if rtype == "microsoft.storage/storageaccounts":
        return {"plan": sku_name, "paid": True, "cost_usd": None, "cost_kind": "variavel",
                "cost_note": "Varia com o volume guardado e as transações; em contas pequenas costuma ser centavos."}

    if rtype == "microsoft.sql/servers":
        return {"plan": "", "paid": False, "cost_usd": 0.0, "cost_kind": "gratis",
                "cost_note": "O servidor SQL não cobra por si; o custo está em cada banco."}

    if rtype == "microsoft.sql/servers/databases":
        return _estimate_database(resource, details.get("db"), sku_name)

    if rtype in ("microsoft.cache/redisenterprise", "microsoft.cache/redis"):
        return {"plan": sku_name, "paid": True, "cost_usd": None, "cost_kind": "desconhecido",
                "cost_note": "Cache Redis é cobrado por hora; confira o preço do nível no portal."}

    if rtype == "microsoft.network/dnszones":
        return {"plan": "", "paid": True, "cost_usd": 0.5, "cost_kind": "fixo", "cost_note": "US$ 0,50 por zona por mês (tabela), mais consultas."}

    if rtype in ("microsoft.keyvault/vaults", "microsoft.insights/components", "microsoft.insights/metricalerts",
                 "microsoft.insights/activitylogalerts"):
        return {"plan": sku_name, "paid": True, "cost_usd": None, "cost_kind": "variavel",
                "cost_note": "Cobrado por uso (operações, dados ou avaliações); em geral pouco."}

    # certificados gerenciados, identidades, grupos de alertas, painéis do portal
    return {"plan": sku_name, "paid": False, "cost_usd": 0.0, "cost_kind": "gratis", "cost_note": "Sem custo próprio."}


# --------------------------------------------------------------------------- inventário
def _load_inventory() -> dict:
    subs = [s for s in _arm_get("/subscriptions?api-version=2020-01-01").get("value", []) if s.get("state") == "Enabled"]
    resources: list[dict] = []
    farms: dict[str, dict] = {}
    sites: dict[str, dict] = {}
    for sub in subs:
        sid = sub["subscriptionId"]
        for r in _arm_list(f"/subscriptions/{sid}/resources?api-version=2021-04-01"):
            r["_subscription"] = sub.get("displayName") or sid
            resources.append(r)
        for f in _arm_list(f"/subscriptions/{sid}/providers/Microsoft.Web/serverfarms?api-version=2022-03-01"):
            farms[(f.get("id") or "").lower()] = {"sku": f.get("sku") or {}, "reserved": bool((f.get("properties") or {}).get("reserved")),
                                                  "apps": int((f.get("properties") or {}).get("numberOfSites") or 0)}
        for s in _arm_list(f"/subscriptions/{sid}/providers/Microsoft.Web/sites?api-version=2022-03-01"):
            p = s.get("properties") or {}
            sites[(s.get("id") or "").lower()] = {"farm_id": (p.get("serverFarmId") or "").lower(), "state": p.get("state"),
                                                  "host": p.get("defaultHostName"), "kind": s.get("kind") or ""}

    names = {(r.get("id") or "").lower(): r.get("name") for r in resources}  # nome com as maiúsculas originais
    try:
        from app.dbstatus.service import databases  # mesmos bancos e níveis da tela Database

        dbs = {(d.get("id") or "").lower(): d for d in databases()}
    except Exception:  # sem isso o banco só perde o valor, a tela continua
        dbs = {}
    items = []
    for r in resources:
        rid = r.get("id") or ""
        key = rid.lower()
        rtype = (r.get("type") or "").lower()
        label, group = TYPE_LABELS.get(rtype, (r.get("type") or "Outro", "Outros"))
        details: dict = {}
        parent = None
        url = None
        state = None
        if rtype == "microsoft.web/serverfarms":
            details = farms.get(key, {})
        elif rtype == "microsoft.sql/servers/databases":
            details = {"db": dbs.get(key)}
        elif rtype == "microsoft.web/sites":
            s = sites.get(key, {})
            farm_name = names.get(s.get("farm_id") or "") or (s.get("farm_id") or "").rsplit("/", 1)[-1]
            details = {"plan_name": farm_name}
            parent = farm_name or None
            url = f"https://{s['host']}" if s.get("host") else None
            state = s.get("state")
        est = _estimate(r, details)
        items.append({
            "id": rid, "name": r.get("name"), "type": r.get("type"), "type_label": label, "group": group,
            "resource_group": _resource_group(rid), "location": r.get("location"), "subscription": r.get("_subscription"),
            "plan": est["plan"], "paid": est["paid"], "cost_usd": est["cost_usd"], "cost_kind": est["cost_kind"],
            "cost_note": est["cost_note"], "parent_plan": parent, "url": url, "state": state,
            "apps_count": (details.get("apps") if rtype == "microsoft.web/serverfarms" else None),
        })
    items.sort(key=lambda i: (-(i["cost_usd"] or 0), i["group"], i["name"] or ""))
    return {"items": items, "generated_at": time.time()}


def get_inventory(refresh: bool = False) -> dict:
    if refresh:
        with _lock:
            _cache.pop("inventory", None)
    return _cached("inventory", RESOURCES_TTL, _load_inventory)  # type: ignore[return-value]


def summarize(items: list[dict]) -> dict:
    """Totais do topo da tela. Só soma o que tem valor de tabela; o resto fica contado à parte."""
    total = round(sum(i["cost_usd"] or 0 for i in items if i["cost_kind"] == "fixo"), 2)
    by_kind: dict[str, int] = {}
    for i in items:
        by_kind[i["cost_kind"]] = by_kind.get(i["cost_kind"], 0) + 1
    by_group: dict[str, float] = {}
    for i in items:
        if i["cost_kind"] == "fixo":
            by_group[i["group"]] = round(by_group.get(i["group"], 0) + (i["cost_usd"] or 0), 2)
    return {"total_usd": total, "resources": len(items), "by_cost_kind": by_kind, "cost_by_group": by_group,
            "without_description": sum(1 for i in items if not (i.get("description") or "").strip())}
