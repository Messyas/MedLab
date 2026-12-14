"""Executa as seções de coleta e relatório do notebook V3, sem exportar treino."""
import os
from pathlib import Path

import nbformat
from IPython.core.interactiveshell import InteractiveShell

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(ROOT / "data" / "cache" / "tiktoken"))
os.environ.setdefault("HF_HOME", str(ROOT / "data" / "cache" / "huggingface"))
notebook = nbformat.read(ROOT / "MedLab_Group3_V3_Local.ipynb", as_version=4)
shell = InteractiveShell.instance()
for index in range(3, 27):
    cell = notebook.cells[index]
    if cell.cell_type != "code":
        continue
    print(f"\n=== Célula {index} ===", flush=True)
    result = shell.run_cell(cell.source, store_history=False)
    error = result.error_before_exec or result.error_in_exec
    if error:
        raise RuntimeError(f"Falha na célula {index}") from error
print("\nColeta e relatório concluídos. Verifique o ledger para falhas.", flush=True)
