"""Coleta uma faixa final em área isolada e publica unidades concluídas."""
import json
import os
import shutil
from pathlib import Path

import nbformat
from IPython.core.interactiveshell import InteractiveShell

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ.setdefault('TIKTOKEN_CACHE_DIR', str(ROOT / 'data/cache/tiktoken'))
os.environ.setdefault('HF_HOME', str(ROOT / 'data/cache/huggingface'))
book = nbformat.read(ROOT / 'MedLab_Group3_V3_Local.ipynb', as_version=4)
shell = InteractiveShell.instance()
for index in (3, 5, 7, 8, 9, 10, 11, 13, 24):
    code = book.cells[index].source
    if index == 3:
        code = code.replace('RUN_ID = "medlab_g3_full_local_v3"', 'RUN_ID = "medlab_g3_paralelo_v3"')
    result = shell.run_cell(code, store_history=False)
    if result.error_before_exec or result.error_in_exec:
        raise RuntimeError(f'Falha ao carregar célula {index}') from (result.error_before_exec or result.error_in_exec)

ns = shell.user_ns
ns['FINE_DOWNLOAD_DEADLINE'] = 14400  # Permite downloads lentos sem interromper após dez minutos.
main = ROOT / 'data/runs_v3/medlab_g3_full_local_v3'
manifest = json.loads((main / 'fine_manifest.json').read_text(encoding='utf-8'))
files = manifest['files']
main_units = main / 'units/finetranslations'
target = os.environ.get('MEDLAB_SHARD_ALVO')
selected = [x for x in files if Path(x['path']).stem == target] if target else reversed(files[-25:])
for info in selected:
    unit = Path(info['path']).stem
    remaining = sum(not (main_units / (Path(x['path']).stem + '.json')).exists() for x in files)
    if not target and remaining <= 30:
        print('Parando para evitar encontro com trabalhador principal.', flush=True)
        break
    if (main_units / (unit + '.json')).exists():
        continue
    print(f'Processando {unit} em área isolada; faltam {remaining} unidades no principal', flush=True)
    path = ns['fetch_parquet'](info, manifest['revision'])
    ok = ns['audit_unit']('finetranslations', unit, lambda: ns['fine_rows'](path, info, manifest['revision']), fail_atomic=True)
    if not ok:
        raise RuntimeError(f'Falha na unidade {unit}')
    marker = ns['RUN'] / 'units/finetranslations' / (unit + '.json')
    meta = json.loads(marker.read_text(encoding='utf-8'))
    src = marker.parent / meta['file']
    dest = main_units / meta['file']
    tmp = main_units / (meta['file'] + '.parallel.part')
    shutil.copyfile(src, tmp)
    tmp.replace(dest)
    # A criação exclusiva impede substituir um marcador já existente.
    try:
        os.link(marker, main_units / marker.name)
    except FileExistsError:
        print(f'Marcador já existe: {unit}; preservado.', flush=True)
    path.unlink(missing_ok=True)
    print(f'Publicado {unit}', flush=True)
