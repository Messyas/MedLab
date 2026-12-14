"""Orquestrador CLI do processamento completo da base SES (etapas 0 a 6)."""

import argparse
import json
from pathlib import Path

from ses_proc import (
    etapa0_pre_e_layout,
    etapa1_anonimizacao,
    etapa2_cv_ocr,
    etapa3_limpeza,
    etapa4_deduplicacao,
    etapa5_tokenizacao,
    etapa6_verificar,
)
from ses_proc.config import OUT_ROOT


def _cleanup_temps() -> None:
    for name in ("tmp_etapa0.jsonl", "tmp_etapa1.jsonl", "tmp_etapa2.jsonl", "limpo.local.jsonl"):
        p = OUT_ROOT / name
        if p.exists():
            p.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Processa a base SES estadual para o corpus MedLab.")
    parser.add_argument("--etapa", type=int, choices=range(0, 7), help="Executa somente uma etapa específica (0..6)")
    parser.add_argument("--de", type=int, default=0, help="Etapa inicial (0..6)")
    parser.add_argument("--ate", type=int, default=6, help="Etapa final (0..6)")
    parser.add_argument("--teste-ocr", type=int, default=0, help="Na Etapa 2, executa piloto CV-OCR em N páginas e para")
    parser.add_argument("--workers", type=int, default=6, help="Processos paralelos em etapas CPU")
    parser.add_argument("--manter-temporarios", action="store_true", help="Não remove arquivos tmp_etapa* após Etapa 6")
    args = parser.parse_args(argv)

    start_step = args.etapa if args.etapa is not None else args.de
    end_step = args.etapa if args.etapa is not None else args.ate

    ran_full_to_6 = False
    try:
        for step in range(start_step, end_step + 1):
            if step == 0:
                etapa0_pre_e_layout.run(workers=args.workers)
            elif step == 1:
                etapa1_anonimizacao.run(workers=args.workers)
            elif step == 2:
                res = etapa2_cv_ocr.run(test_limit=args.teste_ocr, workers=args.workers)
                if args.teste_ocr > 0:
                    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
                    return 0
            elif step == 3:
                etapa3_limpeza.run()
            elif step == 4:
                etapa4_deduplicacao.run(workers=args.workers)
            elif step == 5:
                etapa5_tokenizacao.run(workers=args.workers)
            elif step == 6:
                etapa6_verificar.run()
                ran_full_to_6 = True
    finally:
        if ran_full_to_6 and not args.manter_temporarios:
            _cleanup_temps()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

