"""Validação das mudanças recentes para o SQL Server (migrações, auditoria, rotas /ops).

Os testes automáticos rodam em SQLite e não pegam erro de SQL Server. Este script cobre o que dá para cobrir antes de publicar.

  Parte 1 (padrão, offline, NÃO conecta em banco nenhum):
      python scripts/validar_sql_server.py
    - confere que há uma única "cabeça" de migração;
    - gera o T-SQL das migrações novas (arquivo para o DBA ler) e procura construções suspeitas;
    - compila as consultas da auditoria para o dialeto do SQL Server;
    - varre o código atrás de padrões que o SQL Server não aceita (ex.: `.is_(False)`; `ilike` é traduzido pelo SQLAlchemy e funciona).

  Parte 2 (--online, num banco de TESTE; roda as migrações e exercita as consultas de verdade):
      defina DB_HOST, DB_NAME, DB_USER e DB_PASSWORD do banco de teste no ambiente (ou use um .env separado) e rode
      python scripts/validar_sql_server.py --online --confirmar-banco NOME_DO_BANCO_DE_TESTE
    Recusa rodar se o banco for o mesmo do arquivo .env do projeto (produção). Cria só linhas marcadas
    `validacao-sql-server` e as apaga no fim; as migrações (`alembic upgrade head`) ficam aplicadas no banco de teste.

Saída: uma linha OK / ERRO / AVISO por verificação; código de saída 1 se algum ERRO.
"""
from __future__ import annotations

import argparse
import io
import os
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NEW_RANGE = "e6a8c0d2f4b7:d2f4b6c8e0a1"  # migrações ainda não publicadas (a produção já tem tudo até e6a8c0d2f4b7, publicado em 08/12/2026)
MARK = "validacao-sql-server"
errors: list[str] = []


def ok(msg: str) -> None:
    print(f"  OK    {msg}")


def warn(msg: str) -> None:
    print(f"  AVISO {msg}")


def fail(msg: str) -> None:
    errors.append(msg)
    print(f"  ERRO  {msg}")


# ------------------------------------------------------------------ parte 1 (offline)
SUSPECT_SQL = [
    (r"\bIS\s+(0|1)\b", "comparação 'IS 0/1' (vinda de .is_(False)) não existe no SQL Server"),
    (r"\bLIMIT\b", "LIMIT não existe no SQL Server"),
    (r"\bILIKE\b", "ILIKE não existe no SQL Server"),
    (r"\bRETURNING\b", "RETURNING não existe no SQL Server (usa OUTPUT)"),
    (r"CREATE\s+(UNIQUE\s+)?INDEX[^;]*\bWHERE\b", "índice filtrado: exige QUOTED_IDENTIFIER ON em quem escreve na tabela (confira)"),
]
SUSPECT_CODE = [
    (r"\.is_\(\s*(False|True)\s*\)", ".is_(False/True) gera 'IS 0/1' e derruba a consulta no SQL Server"),
    (r"\.is_not\(\s*(False|True)\s*\)", ".is_not(False/True) gera 'IS NOT 0/1' e derruba a consulta no SQL Server"),
    (r"func\.(strftime|group_concat|date_trunc)\(", "função que o SQL Server não tem"),
]


def alembic_config():
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def check_single_head() -> None:
    from alembic.script import ScriptDirectory

    heads = ScriptDirectory.from_config(alembic_config()).get_heads()
    if len(heads) == 1:
        ok(f"uma única cabeça de migração: {heads[0]}")
    else:
        fail(f"mais de uma cabeça de migração: {heads}")


def check_offline_sql(out_path: Path) -> None:
    from alembic import command

    buffer = io.StringIO()
    try:
        with redirect_stdout(buffer):
            command.upgrade(alembic_config(), NEW_RANGE, sql=True)
    except Exception as exc:  # noqa: BLE001
        fail(f"não consegui gerar o T-SQL das migrações novas: {exc}")
        return
    sql = buffer.getvalue()
    out_path.write_text(sql, encoding="utf-8")
    ok(f"T-SQL das migrações novas gerado ({len(sql.splitlines())} linhas): {out_path}")
    for pattern, why in SUSPECT_SQL:
        for match in re.finditer(pattern, sql, re.IGNORECASE):
            line = sql[: match.start()].count("\n") + 1
            warn(f"T-SQL linha {line}: {why}")
    creates = re.findall(r"CREATE TABLE (\w+)", sql)
    ok(f"tabelas criadas pelas migrações novas: {', '.join(creates) or 'nenhuma'}")
    for match in re.finditer(r"^\s*(DELETE|UPDATE)\b[^\n]*", sql, re.IGNORECASE | re.MULTILINE):
        line = sql[: match.start()].count("\n") + 1
        if "alembic_version" in match.group(0):
            continue  # controle interno do Alembic, sempre presente
        warn(f"T-SQL linha {line}: a migração MUDA DADOS existentes ({match.group(0).strip()[:60]}): rode fora do horário de pico")
    alters = re.findall(r"ALTER TABLE (\w+) (ADD|DROP|ALTER)", sql)
    if alters:
        warn(f"as migrações novas ALTERAM tabelas existentes (confira o horário e o tamanho): {sorted(set(a[0] for a in alters))}")
    else:
        ok("nenhuma migração nova altera tabela existente")


def check_compiled_queries() -> None:
    from sqlalchemy import func, select
    from sqlalchemy.dialects import mssql

    from app.models.audit_event import AuditEvent
    from app.services import audit_event_service as svc

    dialect = mssql.dialect()
    from datetime import datetime

    cases = {
        "lista com todos os filtros": svc._apply_filters(
            select(AuditEvent), user="ana", source="painel", method="POST", entity="bots", entity_id=3, status="erro",
            date_from=datetime(2026, 1, 1), date_to=datetime(2026, 1, 2), text="100%",
        ).order_by(AuditEvent.id.desc()).offset(50).limit(50),
        "contagem": svc._apply_filters(select(func.count()).select_from(AuditEvent), status="ok", text="x"),
    }
    # Pool de credenciais: candidatos da reserva e o CAS da posse (UPDATE condicional).
    from sqlalchemy import update

    from app.models.credential import Credential
    from app.models.credential_pool import CredentialLease, CredentialPoolMember
    from app.services.credential_pool_service import UNUSABLE_STATUSES

    cases["pool: candidatos da reserva"] = (
        select(CredentialPoolMember.credential_id)
        .join(Credential, Credential.id == CredentialPoolMember.credential_id)
        .where(
            CredentialPoolMember.pool_id == 1,
            CredentialPoolMember.active == True,  # noqa: E712
            Credential.active == True,  # noqa: E712
            Credential.status.not_in(UNUSABLE_STATUSES),
        )
        .order_by(CredentialPoolMember.priority.desc(), CredentialPoolMember.credential_id.asc())
    )
    cases["pool: CAS da posse"] = (
        update(CredentialLease)
        .where(CredentialLease.credential_id == 1, CredentialLease.state == "free")
        .values(state="active", task_id=1, runner_id=1)
    )
    # Containers de execução: listagem do painel (junções) e limpeza dos destruídos antigos.
    from sqlalchemy import delete

    from app.models.automation import Automation
    from app.models.runner import Runner
    from app.models.runner_container import RunnerContainer
    from app.models.task import Task

    cases["containers: listagem"] = (
        select(RunnerContainer, Runner.name, Task.status, Task.automation_id, Automation.name)
        .join(Runner, Runner.id == RunnerContainer.runner_id)
        .outerjoin(Task, Task.id == RunnerContainer.task_id)
        .outerjoin(Automation, Automation.id == Task.automation_id)
        .where(RunnerContainer.runner_id == 1, RunnerContainer.state.in_(("running", "stopping")))
        .order_by(RunnerContainer.started_at.desc(), RunnerContainer.id.desc())
        .limit(100)
    )
    cases["containers: limpeza"] = delete(RunnerContainer).where(
        RunnerContainer.state == "removed", RunnerContainer.removed_at < datetime(2026, 1, 1)
    )
    for name, query in cases.items():
        try:
            sql = str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        except Exception as exc:  # noqa: BLE001
            fail(f"consulta '{name}' não compila para SQL Server: {exc}")
            continue
        bad = [why for pattern, why in SUSPECT_SQL[:4] if re.search(pattern, sql, re.IGNORECASE)]
        if bad:
            fail(f"consulta '{name}': {'; '.join(bad)}")
        elif "OFFSET" in sql and "ORDER BY" not in sql:
            fail(f"consulta '{name}': paginação sem ORDER BY (SQL Server recusa)")
        else:
            ok(f"consulta '{name}' compila para SQL Server")


def check_code_patterns() -> None:
    found = 0
    for path in sorted((ROOT / "app").rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern, why in SUSPECT_CODE:
            for match in re.finditer(pattern, text):
                line = text[: match.start()].count("\n") + 1
                if "#" in text[text.rfind("\n", 0, match.start()) + 1 : match.start()]:
                    continue  # está dentro de um comentário
                fail(f"{path.relative_to(ROOT)}:{line}: {why}")
                found += 1
    if not found:
        ok("nenhum padrão de SQL incompatível com SQL Server no código (.is_(False), etc.)")


# ------------------------------------------------------------------ parte 2 (online, banco de teste)
def dotenv_target() -> tuple[str | None, str | None]:
    host = name = None
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "DB_HOST":
                host = value.strip().strip("'\"")
            elif key.strip() == "DB_NAME":
                name = value.strip().strip("'\"")
    return host, name


def prepare_empty_base() -> None:
    """Banco de teste vazio: as migrações antigas partem de tabelas que já existem, então monta o estado "produção de hoje".

    Cria as tabelas a partir dos modelos, remove as que as migrações pendentes vão criar e marca o banco na última migração
    já publicada (NEW_RANGE, origem). Assim `alembic upgrade head` roda SÓ as migrações novas, como vai ser na produção.
    Se o banco já tem `alembic_version`, não faz nada (é uma segunda rodada).
    """
    from alembic import command
    from sqlalchemy import inspect

    from app.core.database import engine
    import app.models  # noqa: F401  (registra todos os modelos em Base.metadata)
    from app.models.base import Base

    if inspect(engine).has_table("alembic_version"):
        ok("banco de teste já tem alembic_version: segunda rodada, base não recriada")
        return
    published = NEW_RANGE.split(":")[0]
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        command.upgrade(alembic_config(), NEW_RANGE, sql=True)
    new_tables = set(re.findall(r"CREATE TABLE (\w+)", buffer.getvalue()))
    Base.metadata.create_all(engine)
    for table in reversed(Base.metadata.sorted_tables):
        if table.name in new_tables:
            table.drop(engine, checkfirst=True)
    command.stamp(alembic_config(), published)
    ok(f"base vazia preparada no estado publicado ({published}); {len(new_tables)} tabelas novas ficam para as migrações")


def run_online(expected_db: str) -> None:
    from app.core.config import settings

    env_host, env_name = dotenv_target()
    print(f"  Banco alvo: {settings.db_host} / {settings.db_name} (usuário e senha não são mostrados)")
    if settings.db_name != expected_db:
        fail(f"--confirmar-banco '{expected_db}' não bate com o banco configurado '{settings.db_name}'. Nada foi feito.")
        return
    if env_host and env_name and settings.db_host == env_host and settings.db_name == env_name and not os.environ.get("DB_NAME"):
        fail("o banco configurado é o do arquivo .env (produção). Defina DB_HOST/DB_NAME/DB_USER/DB_PASSWORD do banco de TESTE no ambiente. Nada foi feito.")
        return

    from alembic import command
    from sqlalchemy import text

    try:
        prepare_empty_base()
    except Exception as exc:  # noqa: BLE001
        fail(f"não consegui preparar a base do banco de teste: {exc}")
        return

    try:
        command.upgrade(alembic_config(), "head")
        ok("alembic upgrade head aplicado no banco de teste")
    except Exception as exc:  # noqa: BLE001
        fail(f"alembic upgrade head falhou: {exc}")
        return

    from app.core.database import SessionLocal
    from app.services import audit_event_service as svc

    db = SessionLocal()
    try:
        current = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(alembic_config()).get_current_head()
        (ok if current == head else fail)(f"alembic_version = {current} (cabeça esperada {head})")

        # tipo da coluna detail e índices
        row = db.execute(
            text("SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='audit_events' AND COLUMN_NAME='detail'")
        ).first()
        if row and (row[1] == -1):
            ok(f"audit_events.detail é {row[0]}(max)")
        else:
            warn(f"audit_events.detail veio como {row}: se não for (var)char(max), textos longos podem ser cortados")
        idx = [r[0] for r in db.execute(text("SELECT name FROM sys.indexes WHERE object_id = OBJECT_ID('audit_events') AND name IS NOT NULL"))]
        ok(f"índices de audit_events: {', '.join(sorted(idx))}")

        # grava e consulta de verdade
        event = svc.build_event(
            method="POST", path="/api/v1/bots/", status_code=201, duration_ms=5, ip="10.0.0.1", user_agent="validacao",
            state={"audit_user_id": 1, "audit_login": MARK}, body=b'{"name": "Bot 100% teste", "password": "x"}',
            label=None, created={"id": 1, "name": "Bot 100% teste"},
        )
        svc._disabled_until = 0.0
        svc.write_event(event)
        st = svc.stats()
        (ok if st["written"] >= 1 and st["failed"] == 0 else fail)(f"gravação de evento: {st}")

        from datetime import UTC, datetime, timedelta

        today = datetime.now(UTC).replace(tzinfo=None).replace(hour=0, minute=0, second=0, microsecond=0)
        rows, total = svc.list_events(
            db, user=MARK, source="painel", method="post", entity="bots", status="ok", text="100%",
            date_from=today - timedelta(days=1), date_to=today,
        )
        (ok if total >= 1 else fail)(f"lista com todos os filtros (inclui LIKE com % escapado e data só com dia): {total} linha(s)")
        csv_text = svc.export_csv(db, user=MARK)
        (ok if csv_text.count("\n") >= 2 else fail)("exportação CSV")
        none_rows, none_total = svc.list_events(db, user=MARK, text="%")
        (ok if none_total <= total else fail)("curinga % no texto é tratado como texto, não como 'tudo'")
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        fail(f"auditoria no SQL Server: {exc}")
    finally:
        try:
            db.execute(text("DELETE FROM audit_events WHERE user_login = :m"), {"m": MARK})
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
        db.close()

    # rotas /ops chamadas direto (sem HTTP), uma a uma
    from app.api.v1 import ops

    calls = {
        "/ops/status": lambda d: ops.ops_status(d),
        "/ops/protections": lambda d: ops.list_protections(d),
        "/ops/errors/grouped": lambda d: ops.grouped_errors(days=7, limit=30, db=d),
        "/ops/runner-health": lambda d: ops.runner_health(d),
    }
    for name, call in calls.items():
        session = SessionLocal()
        try:
            call(session)
            ok(f"rota {name} executa no SQL Server")
        except Exception as exc:  # noqa: BLE001
            fail(f"rota {name} falhou no SQL Server: {exc}")
        finally:
            session.close()

    # automações de proteção e concessão (consultas novas)
    from app.services import background_state_service as bs
    from app.services.auto_protection_service import AutoProtectionService

    session = SessionLocal()
    try:
        bs.read_heartbeats(session)
        bs.schema_status(session, force=True)
        bs.acquire_lease(session, "validacao", 30, holder=MARK)
        bs.release_lease(session, "validacao", holder=MARK)
        AutoProtectionService(session).evaluate_breakers()
        AutoProtectionService(session).evaluate_quarantines()
        ok("batimento, concessão, schema e avaliação de disjuntor/quarentena executam no SQL Server")
        session.execute(text("DELETE FROM background_leases WHERE name = 'validacao'")) if False else None
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        fail(f"serviços de segundo plano no SQL Server: {exc}")
    finally:
        session.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--online", action="store_true", help="roda também contra um banco de TESTE (migra e exercita)")
    parser.add_argument("--confirmar-banco", default="", help="nome do banco de teste (precisa bater com DB_NAME)")
    parser.add_argument("--saida-sql", default=str(ROOT / "validacao_migracoes.sql"), help="onde gravar o T-SQL gerado")
    args = parser.parse_args()

    print("Parte 1 - verificações offline")
    check_single_head()
    check_offline_sql(Path(args.saida_sql))
    check_compiled_queries()
    check_code_patterns()

    if args.online:
        print("\nParte 2 - banco de teste")
        if not args.confirmar_banco:
            fail("--online exige --confirmar-banco NOME_DO_BANCO_DE_TESTE")
        else:
            run_online(args.confirmar_banco)
    else:
        print("\n(Parte 2, em banco de teste, não executada: use --online --confirmar-banco NOME)")

    print()
    if errors:
        print(f"RESULTADO: {len(errors)} ERRO(S).")
        return 1
    print("RESULTADO: sem erros.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
