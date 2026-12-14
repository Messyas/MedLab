"""Recria a base geral a partir dos PDFs locais."""

import subprocess
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[1]


def run(step):
    subprocess.run(
        [sys.executable, "-X", "utf8", str(repo / "pcdt" / step)], cwd=repo, check=True
    )


if __name__ == "__main__":
    try:
        run("extracao/pdf.py")
        run("anonimizacao/entidades.py")
        run("limpeza/preparar.py")
        run("deduplicacao/paginas.py")
        run("tokenizacao/bpe.py")
        run("tokenizacao/verificar.py")
    finally:
        for name in ["bruto", "candidatos", "limpo"]:
            (repo / "data/pcdt_processado" / f"{name}.local.jsonl").unlink(
                missing_ok=True
            )
