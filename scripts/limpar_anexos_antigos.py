"""Apaga os anexos (arquivos do maestro.attach) de tasks terminadas há muito tempo. A task, o erro e os logs continuam.

Por padrão só mostra quantos arquivos e quantos MB seriam apagados (prévia). Para apagar de verdade use --executar. NÃO TEM VOLTA.

    .venv\\Scripts\\python.exe scripts\\limpar_anexos_antigos.py                       (prévia, 60 dias)
    .venv\\Scripts\\python.exe scripts\\limpar_anexos_antigos.py --dias 60 --executar
    .venv\\Scripts\\python.exe scripts\\limpar_anexos_antigos.py --dias 60 --executar --lotes 50

Mínimo de 30 dias. Anda 20 arquivos por lote, com pausa e um commit por lote; --lotes limita quantos lotes por execução
(até 50). Rode fora do horário de pico; repita até a prévia chegar a zero.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.services import maintenance_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Apaga anexos de tasks antigas")
    parser.add_argument("--dias", type=int, default=60, help="guarda os anexos dos últimos N dias (padrão 60, mínimo 30)")
    parser.add_argument("--executar", action="store_true", help="apaga de verdade (sem isto só mostra a prévia)")
    parser.add_argument("--lotes", type=int, default=maintenance_service.HARD_MAX_BATCHES, help="máximo de lotes (padrão 50)")
    args = parser.parse_args()

    with SessionLocal() as db:
        preview = maintenance_service.preview_old_attachments(db, args.dias)
        print(f"Anexos de tasks terminadas há mais de {args.dias} dias: {preview['attachments']} ({preview['megabytes']} MB)")
        if not args.executar:
            print("Prévia apenas. Use --executar para apagar.")
            return 0
        result = maintenance_service.purge_old_attachments(db, args.dias, max_batches=args.lotes)
        print(
            f"Apagados {result['deleted']} arquivos ({result['megabytes']} MB) em {result['batches']} lote(s).",
            "Terminou." if result["finished"] else "Ainda sobrou: rode de novo.",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
