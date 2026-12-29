"""Carga de projetos do AI Usage: liga ao projeto as sessões que chegaram "sem projeto identificado".

Por que existe: o Claude Code só manda o nome do projeto quando a pasta é um repositório git. Em pasta sem git a
sessão chega sem projeto. Mas o Claude Code guarda cada sessão neste computador, em
`~/.claude/projects/<pasta-codificada>/<id-da-sessao>.jsonl`; a pasta codificada diz em que pasta a sessão rodou.
Este script casa o id da sessão com essa pasta e grava o nome do projeto no banco do Regente.

Só enxerga as sessões que rodaram NESTE computador. Sessões de outras pessoas ficam sem projeto até elas rodarem
o script nos computadores delas (ou até a pasta virar repositório git).

Como usar (precisa do Azure CLI logado: `az login`):
    .venv\\Scripts\\python.exe -I scripts\\carga_projetos_ia.py            # só mostra o que mudaria
    .venv\\Scripts\\python.exe -I scripts\\carga_projetos_ia.py --gravar   # grava

Só mexe em linhas com repo_name vazio; nunca troca um projeto que já existe. Cada gravação salva um arquivo
`carga_projetos_ia_desfazer_<data>.json` na pasta atual, com os ids das sessões alteradas.
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys
from datetime import datetime

import pyodbc

SERVIDOR = "alzbdsqlbi.database.windows.net"
BANCO = "REGENTE"
RAIZ_PROJETOS = r"C:\Projetos"
BASE_CLAUDE = os.path.join(os.path.expanduser("~"), ".claude", "projects")
TABELAS = ("ai_usage_calls", "ai_usage_tool_calls", "ai_usage_sessions", "ai_usage_events", "ai_usage_metrics")
# Pastas temporárias conhecidas (marca no fim do nome codificado) -> projeto. As demais pastas fora de C:\Projetos são ignoradas.
PASTAS_ESPECIAIS = {"teste-plugin-sis-teste-ppi": "Teste do plugin PPI"}


def az_exe() -> str:
    candidato = os.path.join(os.path.expanduser("~"), "azcli", "Scripts", "az.bat")
    return candidato if os.path.exists(candidato) else "az"


def codificar(texto: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", texto)


def nome_do_projeto(pasta: str, reais: dict[str, str]) -> str | None:
    for marca, nome in PASTAS_ESPECIAIS.items():
        if pasta.endswith(marca):
            return nome
    pasta = pasta.split("--claude-worktrees-")[0]  # worktree do Claude Code conta como o projeto de origem
    return reais.get(pasta)


def conectar():
    saida = subprocess.run([az_exe(), "account", "get-access-token", "--resource", "https://database.windows.net/",
                            "--query", "accessToken", "-o", "tsv"], capture_output=True, text=True, timeout=120)
    if saida.returncode != 0:
        sys.exit("Não consegui o token do Azure. Rode `az login` e tente de novo.")
    token = saida.stdout.strip().encode("utf-16-le")
    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={SERVIDOR};DATABASE={BANCO};Encrypt=yes;TrustServerCertificate=no;APP=Regente-carga-projetos",
        attrs_before={1256: struct.pack(f"<I{len(token)}s", len(token), token)},
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gravar", action="store_true", help="grava no banco (sem isso só mostra o que mudaria)")
    args = ap.parse_args()

    reais = {codificar(os.path.join(RAIZ_PROJETOS, n)): n for n in os.listdir(RAIZ_PROJETOS)
             if os.path.isdir(os.path.join(RAIZ_PROJETOS, n))}
    local: dict[str, str] = {}
    for pasta in os.listdir(BASE_CLAUDE):
        cam = os.path.join(BASE_CLAUDE, pasta)
        if os.path.isdir(cam):
            for arq in os.listdir(cam):
                if arq.endswith(".jsonl"):
                    local[arq[:-6]] = pasta

    cn = conectar()
    cur = cn.cursor()
    cur.execute("SELECT DISTINCT session_id FROM orkaflow.ai_usage_calls WHERE repo_name IS NULL AND session_id IS NOT NULL")
    sem_projeto = [r[0] for r in cur.fetchall()]

    por_projeto: dict[str, list[str]] = {}
    for sid in sem_projeto:
        pasta = local.get(sid)
        nome = nome_do_projeto(pasta, reais) if pasta else None
        if nome:
            por_projeto.setdefault(nome, []).append(sid)
    ligadas = sum(len(v) for v in por_projeto.values())
    print(f"Sessões sem projeto no banco: {len(sem_projeto)}")
    print(f"Dá para ligar neste computador: {ligadas}; ficam sem projeto: {len(sem_projeto) - ligadas} (de outros computadores ou pasta desconhecida)")
    for nome, sids in sorted(por_projeto.items()):
        print(f"  {nome}: {len(sids)} sessões")
    if not por_projeto:
        return

    cn.autocommit = False
    cur = cn.cursor()
    total = 0
    for tabela in TABELAS:
        n = 0
        for nome, sids in por_projeto.items():
            for i in range(0, len(sids), 500):
                lote = sids[i:i + 500]
                ph = ",".join("?" * len(lote))
                if args.gravar:
                    cur.execute(f"UPDATE orkaflow.{tabela} SET repo_name=? WHERE repo_name IS NULL AND session_id IN ({ph})", [nome] + lote)
                    n += cur.rowcount
                else:
                    cur.execute(f"SELECT COUNT(*) FROM orkaflow.{tabela} WHERE repo_name IS NULL AND session_id IN ({ph})", lote)
                    n += cur.fetchone()[0]
        total += n
        print(f"  {tabela:22} {n} linhas {'gravadas' if args.gravar else 'mudariam'}")
    if args.gravar:
        cn.commit()
        arquivo = f"carga_projetos_ia_desfazer_{datetime.now():%Y-%m-%d_%H%M}.json"
        with open(arquivo, "w", encoding="utf-8") as f:
            json.dump(por_projeto, f, ensure_ascii=False, indent=1)
        print(f"Gravado ({total} linhas). Para desfazer, as sessões alteradas estão em {arquivo}")
    else:
        cn.rollback()
        print("Nada foi gravado. Rode de novo com --gravar para aplicar.")
    cn.close()


if __name__ == "__main__":
    main()
