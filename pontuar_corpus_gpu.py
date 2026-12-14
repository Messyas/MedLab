"""Pontua checkpoints completos e retoma automaticamente após interrupções."""
import argparse
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN = ROOT / 'data/runs_v3/medlab_g3_full_local_v3'
OUT = RUN / 'pontuacoes_gpu'
OUT.mkdir(exist_ok=True)
os.environ.setdefault('HF_HOME', str(ROOT / 'data/cache/huggingface'))

import torch
from transformers import pipeline

MODEL = 'MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7'
REV = 'b5113eb38ab63efdd7f280f8c144ea8b13f978ce'


def completed(marker):
    summary = OUT / marker.name
    scores = OUT / (marker.stem + '.jsonl')
    if not summary.is_file() or not scores.is_file() or not scores.stat().st_size:
        return False
    try:
        source_meta = json.loads(marker.read_text(encoding='utf-8'))
        meta = json.loads(summary.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return (meta.get('source_sha256') == source_meta['sha256'] and meta.get('model') == MODEL
            and meta.get('revision') == REV and meta.get('records') == source_meta['kept_before_dedup'])


def main(once=False):
    if not torch.cuda.is_available():
        raise RuntimeError('GPU CUDA indisponível; interrompendo em vez de usar CPU.')
    classifier = None
    batch_size = 16
    while True:
        pending = [p for p in sorted((RUN / 'units/finetranslations').glob('*.json'))
                   if not completed(p)]
        if not pending:
            if once:
                print('Classificação concluída para todos os checkpoints coletados.', flush=True)
                return
            print('Aguardando novos checkpoints da coleta.', flush=True)
            time.sleep(60)
            continue
        if classifier is None:
            classifier = pipeline('zero-shot-classification', model=MODEL, revision=REV, device=0)
            print('Modelo carregado em', torch.cuda.get_device_name(0), flush=True)
        for marker in pending:
            meta = json.loads(marker.read_text(encoding='utf-8'))
            source = marker.parent / meta['file']
            if source.stat().st_size != meta['bytes']:
                raise IOError(f'Checkpoint incompleto: {source}')
            temp = OUT / (marker.stem + '.jsonl.part')
            result = OUT / (marker.stem + '.jsonl')
            start = time.monotonic()
            count = 0
            tokens = 0
            with source.open(encoding='utf-8') as inp, temp.open('w', encoding='utf-8') as out:
                while True:
                    batch = []
                    for _ in range(batch_size):
                        line = inp.readline()
                        if not line:
                            break
                        batch.append(json.loads(line))
                    if not batch:
                        break
                    while True:
                        try:
                            predictions = classifier([r['text'] for r in batch],
                                candidate_labels=['doenças infecciosas', 'outros assuntos'],
                                hypothesis_template='Este texto trata de {}.', multi_label=False,
                                truncation=True, batch_size=batch_size)
                            break
                        except torch.cuda.OutOfMemoryError:
                            if batch_size == 1:
                                raise
                            batch_size //= 2
                        torch.cuda.empty_cache()
                        print(f'Lote reduzido para {batch_size} por falta de memória na GPU.', flush=True)
                    for record, pred in zip(batch, predictions):
                        score = dict(zip(pred['labels'], pred['scores']))['doenças infecciosas']
                        out.write(json.dumps({'record_id': record['record_id'], 'score': score,
                                              'reference_tokens': record['reference_tokens']}) + '\n')
                        count += 1
                        tokens += record['reference_tokens']
                    if count % 800 == 0:
                        print(f'{marker.stem}: {count} registros, {time.monotonic()-start:.0f}s', flush=True)
            if count != meta['kept_before_dedup']:
                raise IOError(f'Contagem de pontuações inesperada: {marker.stem}')
            (OUT / marker.name).unlink(missing_ok=True)
            temp.replace(result)
            summary = {'unit': marker.stem, 'source_sha256': meta['sha256'], 'model': MODEL,
                       'revision': REV, 'records': count, 'reference_tokens': tokens,
                       'seconds': round(time.monotonic()-start, 2), 'truncation': True}
            summary_temp = OUT / (marker.stem + '.json.part')
            summary_temp.write_text(json.dumps(summary, indent=2), encoding='utf-8')
            summary_temp.replace(OUT / marker.name)
            print('Concluído:', json.dumps(summary), flush=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='encerra quando os checkpoints atuais estiverem pontuados')
    main(parser.parse_args().once)
