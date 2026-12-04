"""Limpa os prints de erro antigos (task_errors.error_screenshot), sem apagar o registro do erro.

Por padrão só mostra quantos seriam limpos (prévia). Para limpar de verdade use --executar.

    .venv\\Scripts\\python.exe scripts\\limpar_prints.py                 (prévia, 3 dias)
    .venv\\Scripts\\python.exe scripts\\limpar_prints.py --dias 3 --executar
    .venv\\Scripts\\python.exe scripts\\limpar_prints.py --dias 3 --executar --lotes 50

Cada lote tem 200 linhas, com pausa e um commit por lote; --lotes limita quantos lotes por execução (até 50).
Rode fora do horário de pico em uma base grande; pode ser repetido até a prévia chegar a zero.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.services import maintenance_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Limpa prints de erro antigos")
    parser.add_argument("--dias", type=int, default=3, help="guarda os prints dos últimos N dias (padrão 3)")
    parser.add_argument("--executar", action="store_true", help="limpa de verdade (sem isto só mostra a prévia)")
    parser.add_argument("--lotes", type=int, default=maintenance_service.HARD_MAX_BATCHES, help="máximo de lotes (padrão 50)")
    args = parser.parse_args()

    with SessionLocal() as db:
        preview = maintenance_service.preview_old_screenshots(db, args.dias)
        sufixo = "+" if preview["more_than_limit"] else ""
        print(f"Prints de erro com mais de {args.dias} dias: {preview['prints_to_clear']}{sufixo}")
        if not args.executar:
            print("Prévia apenas. Use --executar para limpar.")
            return 0
        result = maintenance_service.clear_old_screenshots(db, args.dias, max_batches=args.lotes)
        print(f"Limpos: {result['cleared']} em {result['batches']} lote(s).", "Terminou." if result["finished"] else "Ainda sobrou: rode de novo.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
