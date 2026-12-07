"""Gera (só imprime, não executa nada) o T-SQL de menor privilégio para o usuário da aplicação do Regente (S8).

Uso (PowerShell, na pasta do backend):
    .venv\\Scripts\\python.exe scripts\\sql_menor_privilegio.py --usuario regente_app
    .venv\\Scripts\\python.exe scripts\\sql_menor_privilegio.py --usuario regente_app --tabelas      # só lista as tabelas do Regente

O resultado é para um administrador do banco REVISAR e rodar. A aplicação só mexe nas tabelas dos modelos do Regente
(lista tirada dos próprios modelos, não de um chute): nenhuma tabela de negócio (`tbl_*`) é lida ou gravada por ela.
O usuário da aplicação NÃO recebe DDL; quem roda as migrações (Alembic) deve ser outro usuário, usado só no deploy.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,60}$")


def regente_tables() -> list[tuple[str, str]]:
    """(schema, tabela) de tudo que os modelos do Regente criam, mais a tabela de versão do Alembic."""
    import app.models  # noqa: F401  (registra todos os modelos no metadata)
    from app.models.base import Base

    tables = sorted({(t.schema or "dbo", t.name) for t in Base.metadata.tables.values()})
    return tables + [("dbo", "alembic_version")]


def build_script(user: str, tables: list[tuple[str, str]] | None = None) -> str:
    if not NAME_RE.match(user):
        raise ValueError("Nome de usuário inválido: use só letras, números e sublinhado.")
    tables = tables if tables is not None else regente_tables()
    lines = [
        "-- Menor privilégio para o usuário da aplicação do Regente. REVISE antes de rodar, como administrador do banco.",
        f"-- Crie o login no servidor antes (CREATE LOGIN [{user}] WITH PASSWORD = '...') ou use o usuário do Entra.",
        f"CREATE USER [{user}] FOR LOGIN [{user}];",
        "",
        "-- Dados: ler e gravar só as tabelas do Regente.",
    ]
    for schema, table in tables:
        if table == "alembic_version":
            lines.append(f"GRANT SELECT ON OBJECT::[{schema}].[{table}] TO [{user}];")
        else:
            lines.append(f"GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::[{schema}].[{table}] TO [{user}];")
    lines += [
        "",
        "-- Tela de status do banco (DatabaseStatus): só leitura das visões de diagnóstico.",
        f"GRANT VIEW DATABASE STATE TO [{user}];",
        "",
        "-- Não conceder: db_owner, db_datareader/db_datawriter (dariam acesso às tabelas de negócio) nem DDL.",
        "-- Migrações (Alembic): rodar com outro usuário, só no deploy.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--usuario", default="regente_app", help="nome do usuário do banco (padrão: regente_app)")
    parser.add_argument("--tabelas", action="store_true", help="só lista as tabelas do Regente")
    args = parser.parse_args()
    if args.tabelas:
        for schema, table in regente_tables():
            print(f"{schema}.{table}")
        return 0
    try:
        print(build_script(args.usuario))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
