"""Mascara tokens do Git (https://usuario:TOKEN@host/...) que ficaram gravados em mensagens antigas de tasks e erros.

Por padrão só mostra quantas mensagens parecem ter o token (prévia). Para mascarar de verdade use --executar.

    .venv\\Scripts\\python.exe scripts\\mascarar_tokens_antigos.py
    .venv\\Scripts\\python.exe scripts\\mascarar_tokens_antigos.py --executar

Cobre tasks.final_message, task_errors.message/stacktrace e os logs das tasks encontradas. Lotes de 50 linhas, pausa e um
commit por lote; pode ser repetido (--lotes até 50). IMPORTANTE: mascarar aqui não invalida o token. Revogue no Azure DevOps
os tokens que apareceram, pois eles já foram vistos.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.services import maintenance_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Mascara tokens do Git em mensagens antigas")
    parser.add_argument("--executar", action="store_true", help="mascara de verdade (sem isto só mostra a prévia)")
    parser.add_argument("--lotes", type=int, default=maintenance_service.HARD_MAX_BATCHES, help="máximo de lotes (padrão 50)")
    args = parser.parse_args()

    with SessionLocal() as db:
        preview = maintenance_service.preview_old_tokens(db)
        print(f"Mensagens que parecem ter usuário:token em URL: {preview}")
        if not args.executar:
            print("Prévia apenas. Use --executar para mascarar.")
            return 0
        result = maintenance_service.mask_old_tokens(db, max_batches=args.lotes)
        print(f"Mascaradas: {result}", "Terminou." if result["finished"] else "Ainda sobrou: rode de novo.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
