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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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

    cost_kind: fixo (valor de tabela por mês), calculado (pelo uso medido dos últimos 30 dias), gratis, variavel (sem como medir), ver_database,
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


# --------------------------------------------------------------------------- Azure Monitor (somente leitura)
def _metrics(resource_id: str, names: list[str], aggregation: str, days: int, interval: str) -> dict[str, list[dict]]:
    """Pontos de métrica do Azure Monitor: {nome: [{"timeStamp":..., "average":..., ...}]}. Falha vira {} (a tela segue)."""
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=days)
    span = f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}"
    path = (f"{resource_id}/providers/Microsoft.Insights/metrics?api-version=2018-01-01&metricnames={','.join(names)}"
            f"&aggregation={aggregation}&timespan={span}&interval={interval}")
    try:
        data = _arm_get(path)
    except RuntimeError:
        return {}
    out: dict[str, list[dict]] = {}
    for m in data.get("value") or []:
        points: list[dict] = []
        for ts in m.get("timeseries") or []:
            points.extend(ts.get("data") or [])
        out[(m.get("name") or {}).get("value", "")] = points
    return out


def _last(points: list[dict], field: str) -> float | None:
    for p in reversed(points):
        if p.get(field) is not None:
            return float(p[field])
    return None


def _total(points: list[dict]) -> float:
    return sum(float(p.get("total") or 0) for p in points)


STORAGE_SKU_METER = {"lrs": "Hot LRS", "grs": "Hot GRS", "ragrs": "Hot RA-GRS", "zrs": "Hot ZRS", "gzrs": "Hot GZRS", "ragzrs": "Hot RA-GZRS"}
STORAGE_GB_FALLBACK_USD = 0.0326  # Hot LRS, Brasil Sul (tabela); usado só se a consulta de preços falhar


def storage_gb_price(sku_name: str, region: str) -> float | None:
    """US$ por GB por mês de dados guardados (camada quente, blob de uso geral v2) na região."""
    redundancy = (sku_name or "").split("_")[-1].lower()
    meter = STORAGE_SKU_METER.get(redundancy)
    if not meter:
        return None
    key = f"storageprice|{meter}|{region}"
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]  # type: ignore[return-value]
    flt = (f"serviceName eq 'Storage' and armRegionName eq '{region}' and priceType eq 'Consumption' "
           f"and productName eq 'General Block Blob v2' and meterName eq '{meter} Data Stored'")
    price = None
    req = Request(f"{PRICES_URL}?{urlencode({'$filter': flt})}", headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=20) as r:
            tiers = json.loads(r.read().decode("utf-8")).get("Items") or []
        tiers = [t for t in tiers if t.get("unitOfMeasure") == "1 GB/Month" and t.get("currencyCode") == "USD"]
        if tiers:
            price = float(min(tiers, key=lambda t: float(t.get("tierMinimumUnits") or 0)).get("retailPrice") or 0) or None
    except (URLError, OSError, ValueError):
        price = None
    if price is None and redundancy == "lrs":
        price = STORAGE_GB_FALLBACK_USD
    if price is not None:
        with _lock:
            _cache[key] = (time.time() + PRICES_TTL, price)
    return price


KEYVAULT_USD_PER_10K_OPS = 0.03
APPINSIGHTS_USD_PER_GB = 2.30
APPINSIGHTS_FREE_GB = 5.0
APPINSIGHTS_KB_PER_EVENT = 1.0  # estimativa média de um evento (requisição, dependência, log) no Application Insights
METRIC_ALERT_USD = 0.10  # por série monitorada por mês


def _usage_cost(item: dict) -> dict | None:
    """Custo CALCULADO pelo uso dos últimos 30 dias, para o que a tabela de preços não fixa. None = deixa como estava."""
    rtype = (item["type"] or "").lower()
    rid = item["id"]
    region = (item["location"] or "").replace(" ", "").lower()
    if rtype == "microsoft.storage/storageaccounts":
        points = _metrics(rid, ["UsedCapacity"], "Average", 2, "PT6H").get("UsedCapacity") or []
        used = _last(points, "average")
        price = storage_gb_price(item["plan"], region)
        if used is None or price is None:
            return None
        gb = used / (1024 ** 3)
        return {"cost_usd": round(gb * price, 4), "usage_hint": f"{gb:,.2f} GB guardados".replace(",", "X").replace(".", ",").replace("X", "."),
                "cost_note": f"Calculado: {gb:.2f} GB guardados x US$ {price:.4f} por GB/mês. Não inclui transações e tráfego."}
    if rtype == "microsoft.keyvault/vaults":
        points = _metrics(rid, ["ServiceApiHit"], "Total", 30, "P1D").get("ServiceApiHit") or []
        if not points:
            return None
        ops = _total(points)
        return {"cost_usd": round(ops / 10_000 * KEYVAULT_USD_PER_10K_OPS, 4), "usage_hint": f"{int(ops):,} operações em 30 dias".replace(",", "."),
                "cost_note": f"Calculado: {int(ops)} operações em 30 dias x US$ {KEYVAULT_USD_PER_10K_OPS} por 10 mil (cofre padrão)."}
    if rtype == "microsoft.insights/components":
        names = ["requests/count", "dependencies/count", "traces/count", "exceptions/count", "pageViews/count"]
        got = _metrics(rid, names, "Total", 30, "P1D")
        if not got:
            return None
        events = sum(_total(pts) for pts in got.values())
        gb = events * APPINSIGHTS_KB_PER_EVENT / (1024 * 1024)
        cost = max(gb - APPINSIGHTS_FREE_GB, 0) * APPINSIGHTS_USD_PER_GB
        return {"cost_usd": round(cost, 4), "usage_hint": f"{int(events):,} eventos em 30 dias (~{gb:.2f} GB)".replace(",", "."),
                "cost_note": f"Calculado: ~{gb:.2f} GB em 30 dias (1 KB por evento, estimativa), {APPINSIGHTS_FREE_GB:.0f} GB grátis por mês, "
                             f"excedente a US$ {APPINSIGHTS_USD_PER_GB}/GB."}
    if rtype == "microsoft.insights/metricalerts":
        return {"cost_usd": METRIC_ALERT_USD, "usage_hint": None, "cost_note": f"US$ {METRIC_ALERT_USD} por série monitorada por mês (tabela)."}
    if rtype == "microsoft.insights/activitylogalerts":
        return {"cost_usd": 0.0, "kind": "gratis", "usage_hint": None, "cost_note": "Alertas do log de atividade não têm custo."}
    return None


def _enrich_by_usage(items: list[dict]) -> None:
    """Troca "varia com o uso" por um valor calculado, quando o Azure Monitor dá o uso. Falha de um recurso não derruba o resto."""
    todo = [i for i in items if i["cost_kind"] == "variavel"]
    for i in items:
        i.setdefault("usage_hint", None)
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda i: _safe(_usage_cost, i), todo))
    for item, res in zip(todo, results):
        if not res:
            continue
        item["cost_usd"] = res["cost_usd"]
        item["cost_kind"] = res.get("kind") or "calculado"
        item["cost_note"] = res["cost_note"]
        item["usage_hint"] = res.get("usage_hint")
        item["paid"] = res["cost_usd"] > 0


def _safe(fn, arg):
    try:
        return fn(arg)
    except Exception:  # um recurso sem métrica ou com erro não pode quebrar a lista
        return None


# --------------------------------------------------------------------------- uso (gráfico pequeno)
USAGE_TTL = 15 * 60


def _percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round((len(ordered) - 1) * p)))]


def verdict_for(load: list[float]) -> str:
    """sobrando / bom / no_limite / sem_dados, pela carga (CPU, memória ou DTU, em %) dos últimos 7 dias."""
    values = [v for v in load if v is not None]
    if len(values) < 6:
        return "sem_dados"
    p95, mean = _percentile(values, 0.95), sum(values) / len(values)
    if p95 >= 85 or mean >= 75:
        return "no_limite"
    if p95 < 30 and max(values) < 60:
        return "sobrando"
    return "bom"


def _plan_usage(item: dict) -> dict | None:
    got = _metrics(item["id"], ["CpuPercentage", "MemoryPercentage"], "Average,Maximum", 7, "PT6H")
    cpu, mem = got.get("CpuPercentage") or [], got.get("MemoryPercentage") or []
    n = max(len(cpu), len(mem))
    if not n:
        return None
    avg, peak = [], []
    for i in range(n):
        c_avg = cpu[i].get("average") if i < len(cpu) else None
        m_avg = mem[i].get("average") if i < len(mem) else None
        c_max = cpu[i].get("maximum") if i < len(cpu) else None
        m_max = mem[i].get("maximum") if i < len(mem) else None
        avg.append(max([v for v in (c_avg, m_avg) if v is not None], default=None))
        peak.append(max([v for v in (c_max, m_max) if v is not None], default=None))
    cpu_avg = [p.get("average") for p in cpu if p.get("average") is not None]
    mem_avg = [p.get("average") for p in mem if p.get("average") is not None]
    return {"label": "CPU e memória", "series": avg, "peak": peak, "verdict": verdict_for(avg),
            "detail": f"CPU média {sum(cpu_avg) / len(cpu_avg):.0f}%" if cpu_avg else "" , "detail2": f"memória média {sum(mem_avg) / len(mem_avg):.0f}%" if mem_avg else ""}


def _db_usage(item: dict, db: dict | None) -> dict | None:
    if not db:
        return None
    from app.dbstatus.service import fetch_metrics

    m = fetch_metrics(db, "7d")
    metric = (m.get("m") or {}).get("dtu_consumption_percent") or (m.get("m") or {}).get("cpu_percent")
    if not metric:
        return None
    avg = [v for v in (metric.get("avg") or [])]
    peak = [v for v in (metric.get("max") or [])]
    label = "DTU" if (m.get("m") or {}).get("dtu_consumption_percent") else "CPU"
    return {"label": label, "series": avg, "peak": peak, "verdict": verdict_for(avg), "detail": "", "detail2": ""}


def _usage_one(item: dict, dbs: dict[str, dict]) -> dict | None:
    rtype = (item["type"] or "").lower()
    if rtype == "microsoft.web/serverfarms":
        return _plan_usage(item)
    if rtype == "microsoft.sql/servers/databases":
        return _db_usage(item, dbs.get(item["id"].lower()))
    return None


def _round_series(values: list) -> list:
    return [None if v is None else round(float(v), 1) for v in values]


def _load_usage(items: list[dict]) -> dict:
    try:
        from app.dbstatus.service import databases

        dbs = {(d.get("id") or "").lower(): d for d in databases()}
    except Exception:
        dbs = {}
    targets = [i for i in items if (i["type"] or "").lower() in ("microsoft.web/serverfarms", "microsoft.sql/servers/databases")]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda i: _safe(lambda x: _usage_one(x, dbs), i), targets))
    out: dict[str, dict] = {}
    for item, res in zip(targets, results):
        if not res:
            continue
        values = [v for v in res["series"] if v is not None]
        peaks = [v for v in res["peak"] if v is not None]
        out[item["id"]] = {
            "label": res["label"], "series": _round_series(res["series"]), "avg": round(sum(values) / len(values), 1) if values else None,
            "p95": round(_percentile(values, 0.95), 1) if values else None, "max": round(max(peaks), 1) if peaks else None,
            "verdict": res["verdict"], "detail": res.get("detail", ""), "detail2": res.get("detail2", ""),
        }
    return {"usage": out, "generated_at": time.time()}


def get_usage(items: list[dict], refresh: bool = False) -> dict:
    if refresh:
        with _lock:
            _cache.pop("usage", None)
    return _cached("usage", USAGE_TTL, lambda: _load_usage(items))  # type: ignore[return-value]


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
    _enrich_by_usage(items)
    items.sort(key=lambda i: (-(i["cost_usd"] or 0), i["group"], i["name"] or ""))
    return {"items": items, "generated_at": time.time()}


def get_inventory(refresh: bool = False) -> dict:
    if refresh:
        with _lock:
            _cache.pop("inventory", None)
    return _cached("inventory", RESOURCES_TTL, _load_inventory)  # type: ignore[return-value]


def summarize(items: list[dict]) -> dict:
    """Totais do topo da tela. Só soma o que tem valor de tabela; o resto fica contado à parte."""
    total = round(sum(i["cost_usd"] or 0 for i in items if i["cost_kind"] in ("fixo", "calculado")), 2)
    by_kind: dict[str, int] = {}
    for i in items:
        by_kind[i["cost_kind"]] = by_kind.get(i["cost_kind"], 0) + 1
    by_group: dict[str, float] = {}
    for i in items:
        if i["cost_kind"] in ("fixo", "calculado"):
            by_group[i["group"]] = round(by_group.get(i["group"], 0) + (i["cost_usd"] or 0), 2)
    return {"total_usd": total, "resources": len(items), "by_cost_kind": by_kind, "cost_by_group": by_group,
            "without_description": sum(1 for i in items if not (i.get("description") or "").strip())}
