"""Exporta o corpus do curso a partir dos checkpoints e pontuações locais."""

import argparse
import csv
import hashlib
import heapq
import json
import math
import os
import re
from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import numpy as np
import tiktoken
from datasketch import LeanMinHash, MinHash, MinHashLSH
from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

ROOT = Path(__file__).resolve().parent
RUN = ROOT / 'data/runs_v3/medlab_g3_full_local_v3'
OUT = RUN / 'resultado_local'
FINE = 'finetranslations'
EVALUATION = RUN / 'analise/20261208T223751_940584Z'
PROSE = {'pcdt', 'conitec_bulas', FINE, 'synthetic'}
WORDS = re.compile(r'\w+')
PII = {
    'EMAIL': re.compile(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b'),
    'CPF': re.compile(r'\b\d{3}\.\d{3}\.\d{3}-\d{2}\b'),
    'IP': re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b'),
    'TELEFONE': re.compile(r'(?<!\w)(?:\+55\s?)?(?:\(\d{2}\)\s*|\d{2}\s+)?9?\d{4}[-. ]\d{4}\b'),
}
SAMPLE_SIZE = 2400


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def select_units(evaluation, preview):
    expected = {Path(row['path']).stem for row in read_json(RUN / 'fine_manifest.json')['files']}
    selected = []
    available = set()
    markers = sorted((RUN / 'units').glob('*/*.json'), key=lambda p: (p.parent.name == FINE, str(p)))
    for marker in markers:
        meta = read_json(marker)
        source = marker.parent / meta['file']
        if source.stat().st_size != meta['bytes']:
            raise ValueError(f'Tamanho inválido: {source}')
        scores_path = None
        if meta['dataset'] == FINE:
            prefix = RUN / 'pontuacoes_gpu' / marker.stem
            summary = prefix.with_suffix('.json')
            if marker.stem not in expected or not summary.is_file():
                continue
            score_meta = read_json(summary)
            if (score_meta['source_sha256'] != meta['sha256'] or score_meta['model'] != evaluation['modelo']
                    or score_meta['revision'] != evaluation['revision_resolvida']
                    or score_meta['records'] != meta['kept_before_dedup']):
                raise ValueError(f'Checkpoint de pontuação incompatível: {marker.stem}')
            scores_path = prefix.with_suffix('.jsonl')
            available.add(marker.stem)
        selected.append((meta, source, scores_path))
    missing = sorted(expected - available)
    if missing and not preview:
        raise RuntimeError(f'Faltam {len(missing)} arquivos pontuados: {", ".join(missing[:8])}')
    return selected, len(expected), missing


def records(meta, source, scores_path):
    digest = hashlib.sha256()
    count = 0
    with ExitStack() as stack:
        raw = stack.enter_context(source.open('rb'))
        if scores_path:
            scores = stack.enter_context(scores_path.open(encoding='utf-8'))
            pairs = zip(raw, scores, strict=True)
        else:
            pairs = ((line, None) for line in raw)
        for line, scored in pairs:
            digest.update(line)
            count += 1
            record = json.loads(line)
            score = None
            if scored is not None:
                prediction = json.loads(scored)
                if (prediction['record_id'] != record['record_id']
                        or prediction['reference_tokens'] != record['reference_tokens']):
                    raise ValueError(f'Pontuação fora de ordem: {source}')
                score = float(prediction['score'])
                if not math.isfinite(score) or not 0 <= score <= 1:
                    raise ValueError(f'Pontuação inválida: {source}')
            yield record, score
    if digest.hexdigest() != meta['sha256'] or count != meta['kept_before_dedup']:
        raise ValueError(f'Checkpoint alterado ou incompleto: {source}')


def reserved_ids():
    ids = set()
    for name in ('amostra_revisao_rotulada_revisada.csv', 'amostra_validacao_adicional.csv'):
        with (EVALUATION / name).open(encoding='utf-8-sig', newline='') as handle:
            ids.update(row['id'] for row in csv.DictReader(handle, delimiter=';') if row['id'])
    return ids


def benchmark_ngrams():
    grams = set()
    paths = sorted(p for p in (ROOT / 'data/inputs/benchmarks').glob('*')
                   if p.is_file() and p.suffix in {'.jsonl', '.txt'})
    for path in paths:
        with path.open(encoding='utf-8-sig') as lines:
            for line in lines:
                if line.strip():
                    text = json.loads(line)['text'] if path.suffix == '.jsonl' else line
                    words = WORDS.findall(text.casefold())
                    grams.update(tuple(words[i:i+13]) for i in range(len(words) - 12))
    return grams, [p.name for p in paths]


def signature(words, hashfunc=None, permutations=None):
    if len(words) < 5:
        return None
    shingles = list({' '.join(words[i:i+5]).encode() for i in range(len(words) - 4)})
    value = MinHash(num_perm=64, seed=42, hashfunc=hashfunc, permutations=permutations,
                    scheme='affine32' if permutations is not None else None)
    for offset in range(0, len(shingles), 4096):
        value.update_batch(shingles[offset:offset+4096])
    return LeanMinHash(value)


def split_number(digest):
    return int.from_bytes(digest[:8], 'big')


def prepare(units, stage, cutoff, preview, collect_tokenizer_sample=True):
    reference = tiktoken.get_encoding('cl100k_base')
    seen = set()
    reserved = reserved_ids()
    grams, benchmarks = benchmark_ngrams()
    near = None if preview else MinHashLSH(threshold=.8, num_perm=64)
    signatures = {}
    stats = defaultdict(Counter)
    masks = Counter()
    slices = Counter()
    sample = []
    files = {}
    with ExitStack() as stack:
        for meta, path, scores in units:
            dataset = meta['dataset']
            totals = stats[dataset]
            for record, score in records(meta, path, scores):
                totals['lidos'] += 1
                if record['record_id'] in reserved:
                    totals['reservados_para_avaliacao'] += 1
                    continue
                if score is not None and score < cutoff:
                    totals['abaixo_do_corte'] += 1
                    continue
                clean = record['text']
                for name, pattern in PII.items():
                    clean, count = pattern.subn(f'<{name}>', clean)
                    masks[name] += count
                key = hashlib.sha256(' '.join(clean.casefold().split()).encode()).digest()
                if key in seen:
                    totals['duplicatas_exatas'] += 1
                    continue
                words = WORDS.findall(clean.casefold()) if grams or (near is not None and dataset in PROSE) else []
                if grams and any(tuple(words[i:i+13]) in grams for i in range(len(words) - 12)):
                    totals['removidos_por_benchmark'] += 1
                    continue
                if near is not None and dataset in PROSE:
                    sig = signature(words)
                    if sig is not None:
                        if any(sig.jaccard(signatures[k]) >= .8 for k in near.query(sig)):
                            totals['quase_duplicatas'] += 1
                            continue
                        near.insert(key, sig)
                        signatures[key] = sig
                seen.add(key)
                split = 'val' if split_number(key) % 100 == 0 else 'train'
                clean_record = {'text': clean, 'record_id': record['record_id'], 'dataset': dataset,
                                'source': record.get('source'), 'license': record.get('license'),
                                'license_approved': bool(record.get('license_approved')), 'split': split}
                if score is not None:
                    clean_record['score'] = score
                if record.get('language'):
                    clean_record['language'] = record['language']
                # Reconta os textos que serão realmente entregues, após o mascaramento.
                n_tokens = len(reference.encode_ordinary(clean))
                totals['mantidos'] += 1
                totals['tokens_referencia'] += n_tokens
                if clean_record['license_approved']:
                    totals['mantidos_com_licenca_aprovada'] += 1
                    totals['tokens_com_licenca_aprovada'] += n_tokens
                relative = output_path(meta)
                if relative not in files:
                    (stage / relative.parent).mkdir(exist_ok=True)
                    files[relative] = stack.enter_context((stage / relative).open('w', encoding='utf-8', newline='\n'))
                files[relative].write(json.dumps(clean_record, ensure_ascii=False) + '\n')
                slices[(relative.as_posix(), split)] += 1
                if collect_tokenizer_sample and not preview and split == 'train':
                    rank = int.from_bytes(key[8:16], 'big')
                    if len(sample) < SAMPLE_SIZE or -rank > sample[0][0]:
                        item = (-rank, key, clean[:8192])
                        if len(sample) < SAMPLE_SIZE:
                            heapq.heappush(sample, item)
                        else:
                            heapq.heapreplace(sample, item)
            print(f'{dataset}/{meta["unit"]} | lidos da fonte: {totals["lidos"]:,} | mantidos: {totals["mantidos"]:,}', flush=True)
    return sorted(files), stats, masks, benchmarks, sample, slices


def output_path(meta):
    dataset = meta['dataset']
    category = 'minhas_fontes_terminologia' if dataset in {'terminologies', 'mesh_bilingual'} else 'minhas_fontes'
    name = f'{dataset}_{meta["unit"]}' if dataset == 'terminologies' else dataset
    return Path(category) / f'medlab_g3_{name}.jsonl'


@contextmanager
def export_lock(work):
    with (work / 'exportacao.lock').open('a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f'Já há uma exportação usando {work}.') from exc
        yield


def initialize_worker(grams, hash_name):
    global worker_grams, worker_reference, worker_hash, worker_permutations
    worker_grams = grams
    worker_reference = tiktoken.get_encoding('cl100k_base')
    worker_hash = None
    if hash_name == 'xxh32':
        from xxhash import xxh32_intdigest
        worker_hash = xxh32_intdigest
    worker_permutations = MinHash(num_perm=64, seed=42, scheme='affine32').permutations


def prepare_batch(batch, use_minhash):
    masks = Counter()
    candidates = []
    for record, score in batch:
        clean = record['text']
        for name, pattern in PII.items():
            clean, count = pattern.subn(f'<{name}>', clean)
            masks[name] += count
        folded = clean.casefold()
        key = hashlib.sha256(' '.join(folded.split()).encode()).digest()
        words = WORDS.findall(folded) if worker_grams or use_minhash else []
        blocked = worker_grams and any(tuple(words[i:i+13]) in worker_grams for i in range(len(words) - 12))
        if blocked:
            candidates.append((key, True, None, 0, None))
            continue
        sig = signature(words, worker_hash, worker_permutations) if use_minhash else None
        split = 'val' if split_number(key) % 100 == 0 else 'train'
        clean_record = {'text': clean, 'record_id': record['record_id'], 'dataset': record['dataset'],
                        'source': record.get('source'), 'license': record.get('license'),
                        'license_approved': bool(record.get('license_approved')), 'split': split}
        if score is not None:
            clean_record['score'] = score
        if record.get('language'):
            clean_record['language'] = record['language']
        candidates.append((key, False, sig, len(worker_reference.encode_ordinary(clean)), clean_record))
    return masks, candidates


def batches(unit, cutoff, reserved, totals):
    meta, path, scores = unit
    batch = []
    for record, score in records(meta, path, scores):
        totals['lidos'] += 1
        if record['record_id'] in reserved:
            totals['reservados_para_avaliacao'] += 1
            continue
        if score is not None and score < cutoff:
            totals['abaixo_do_corte'] += 1
            continue
        record['dataset'] = meta['dataset']
        batch.append((record, score))
        if len(batch) == 32:
            yield batch
            batch = []
    if batch:
        yield batch


def ordered_batches(pool, source, use_minhash, workers):
    if pool is None:
        for batch in source:
            yield prepare_batch(batch, use_minhash)
        return
    pending = deque()
    for batch in source:
        pending.append(pool.submit(prepare_batch, batch, use_minhash))
        if len(pending) >= workers * 2:
            yield pending.popleft().result()
    for future in pending:
        yield future.result()


def restore_size(path, size):
    if not path.exists():
        if size:
            raise ValueError(f'Arquivo de retomada ausente: {path}')
        return
    with path.open('r+b') as handle:
        current = path.stat().st_size
        if current < size:
            raise ValueError(f'Arquivo de retomada truncado: {path}')
        if current > size:
            handle.truncate(size)


def restore_index(index_path, size, near):
    restore_size(index_path, size)
    seen, signatures = set(), {}
    if size:
        with index_path.open('rb') as index:
            while key := index.read(32):
                flag = index.read(1)
                if len(key) != 32 or flag not in {b'\x00', b'\x01'}:
                    raise ValueError('Índice de retomada inválido.')
                seen.add(key)
                if flag == b'\x01':
                    values = np.frombuffer(index.read(256), dtype='<u4')
                    if len(values) != 64:
                        raise ValueError('Assinatura de retomada incompleta.')
                    sig = LeanMinHash(seed=42, hashvalues=values, scheme='affine32')
                    near.insert(key, sig)
                    signatures[key] = sig
    return seen, signatures


def save_checkpoint(path, checkpoint):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as handle:
        json.dump(checkpoint, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


def prepare_resumable(units, stage, work, cutoff, workers, hash_name):
    if version('datasketch') != '2.0.0':
        raise RuntimeError('Instale datasketch==2.0.0 para a exportação com retomada.')
    reserved = reserved_ids()
    grams, benchmarks = benchmark_ngrams()
    conditions = hashlib.sha256()
    for item in sorted(reserved):
        conditions.update(json.dumps(item).encode() + b'\n')
    for gram in sorted(grams):
        conditions.update(json.dumps(gram).encode() + b'\n')
    for meta, path, scores in units:
        score_stat = scores.stat() if scores else None
        identity = [meta['dataset'], meta['unit'], path.name, meta['sha256'],
                    [score_stat.st_size, score_stat.st_mtime_ns] if score_stat else None]
        conditions.update(json.dumps(identity).encode() + b'\n')
    config = {'formato': 1, 'corte': cutoff, 'hash': hash_name, 'entradas': conditions.hexdigest(),
              'tiktoken': version('tiktoken'), 'xxhash': version('xxhash') if hash_name == 'xxh32' else None}
    checkpoint_path = work / 'progresso.json'
    index_path = work / 'indice.bin'
    checkpoint = (read_json(checkpoint_path) if checkpoint_path.exists()
                  else {'config': config, 'arquivo': 0, 'indice': 0, 'saidas': {},
                        'stats': {}, 'masks': {}, 'splits': {}})
    if checkpoint['config'] != config:
        raise ValueError(f'Os dados ou parâmetros mudaram desde o checkpoint em {work}.')
    stage.mkdir(exist_ok=True)
    relative_paths = {output_path(unit[0]) for unit in units}
    for relative in relative_paths:
        restore_size(stage / relative, checkpoint['saidas'].get(relative.as_posix(), 0))
    near = MinHashLSH(threshold=.8, num_perm=64)
    seen, signatures = restore_index(index_path, checkpoint['indice'], near)
    start = checkpoint['arquivo']
    stats = {name: Counter(counts) for name, counts in checkpoint['stats'].items()}
    masks = Counter(checkpoint['masks'])
    slices = {name: Counter(counts) for name, counts in checkpoint['splits'].items()}
    print(f'Retomada: {start}/{len(units)} arquivos gravados. Processos: {workers}. Hash: {hash_name}.', flush=True)

    if workers == 1:
        initialize_worker(grams, hash_name)
    pool_context = (ProcessPoolExecutor(max_workers=workers, initializer=initialize_worker,
                                        initargs=(grams, hash_name)) if workers > 1 else nullcontext())
    with pool_context as pool, index_path.open('ab') as index:
        for number, unit in enumerate(units[start:], start + 1):
            meta = unit[0]
            dataset = meta['dataset']
            totals = stats.setdefault(dataset, Counter())
            relative = output_path(meta)
            relative_name = relative.as_posix()
            split_counts = slices.setdefault(relative_name, Counter())
            source = batches(unit, cutoff, reserved, totals)
            with ExitStack() as output:
                handle = None
                for batch_masks, candidates in ordered_batches(pool, source, dataset in PROSE, workers):
                    masks.update(batch_masks)
                    for key, blocked, sig, n_tokens, row in candidates:
                        if key in seen:
                            totals['duplicatas_exatas'] += 1
                            continue
                        if blocked:
                            totals['removidos_por_benchmark'] += 1
                            continue
                        if sig is not None:
                            if any(sig.jaccard(signatures[k]) >= .8 for k in near.query(sig)):
                                totals['quase_duplicatas'] += 1
                                continue
                            near.insert(key, sig)
                            signatures[key] = sig
                        seen.add(key)
                        index.write(key + (b'\x00' if sig is None else b'\x01' + sig.hashvalues.astype('<u4').tobytes()))
                        if handle is None:
                            (stage / relative.parent).mkdir(exist_ok=True)
                            handle = output.enter_context((stage / relative).open('ab'))
                        handle.write((json.dumps(row, ensure_ascii=False) + '\n').encode())
                        totals['mantidos'] += 1
                        totals['tokens_referencia'] += n_tokens
                        if row['license_approved']:
                            totals['mantidos_com_licenca_aprovada'] += 1
                            totals['tokens_com_licenca_aprovada'] += n_tokens
                        split_counts[row['split']] += 1
                if handle is not None:
                    handle.flush()
                    os.fsync(handle.fileno())
                    checkpoint['saidas'][relative_name] = handle.tell()
            index.flush()
            os.fsync(index.fileno())
            checkpoint.update(arquivo=number, indice=index.tell(), stats=stats, masks=masks, splits=slices)
            save_checkpoint(checkpoint_path, checkpoint)
            print(f'[{number}/{len(units)}] {dataset}/{meta["unit"]} | lidos da fonte: {totals["lidos"]:,}'
                  f' | mantidos: {totals["mantidos"]:,}', flush=True)
    for relative in relative_paths:
        path = stage / relative
        if path.exists() and relative.as_posix() not in checkpoint['saidas']:
            path.unlink()
    counts = {(name, split): count for name, splits in slices.items() for split, count in splits.items()}
    return stats, masks, benchmarks, counts


def export_tokens(stage, files, sample):
    folder = stage / 'tokens_provisorios'
    folder.mkdir()
    tok = Tokenizer(models.BPE(unk_token='<unk>'))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    trainer = trainers.BpeTrainer(vocab_size=32000, min_frequency=2, show_progress=False,
                                  special_tokens=['<pad>', '<unk>', '<eos>'],
                                  initial_alphabet=pre_tokenizers.ByteLevel.alphabet())
    print(f'Treinando BPE provisório com {len(sample)} trechos do conjunto de treino.', flush=True)
    tok.train_from_iterator((item[2] for item in sorted(sample)), trainer=trainer, length=len(sample))
    tok.save(str(folder / 'tokenizer.json'))
    eos = tok.token_to_id('<eos>')
    if eos is None or tok.get_vocab_size() > 65536:
        raise ValueError('Tokenizador incompatível com o formato uint16.')
    counts = defaultdict(Counter)
    with ExitStack() as stack:
        bins = {s: stack.enter_context((folder / f'{s}.bin').open('wb')) for s in ('train', 'val')}
        for relative in files:
            with (stage / relative).open(encoding='utf-8') as lines:
                batch = []
                for line in lines:
                    batch.append(json.loads(line))
                    if len(batch) == 64:
                        write_token_batch(tok, batch, eos, bins, counts[relative.as_posix()])
                        batch.clear()
                if batch:
                    write_token_batch(tok, batch, eos, bins, counts[relative.as_posix()])
            print(f'Tokens exportados: {relative}', flush=True)
    total = Counter()
    for counts_for_file in counts.values():
        total.update(counts_for_file)
    for split in ('train', 'val'):
        if (folder / f'{split}.bin').stat().st_size != 2 * total[split]:
            raise ValueError(f'Tamanho de binário inválido: {split}')
    return {'formato': 'uint16 little-endian, um EOS por documento', 'eos_id': eos,
            'vocabulario': tok.get_vocab_size(), 'trechos_treino_tokenizador': len(sample),
            'sha256_tokenizer': hashlib.sha256((folder / 'tokenizer.json').read_bytes()).hexdigest(),
            'contagem_por_arquivo_e_split': counts, 'contagem_por_split': total}


def write_token_batch(tok, batch, eos, bins, counts):
    encodings = tok.encode_batch([r['text'] for r in batch], add_special_tokens=False)
    for row, enc in zip(batch, encodings, strict=True):
        split = row['split']
        sequence = np.asarray([*enc.ids, eos], dtype='<u2')
        bins[split].write(sequence.tobytes())
        counts[split] += sequence.size


def main(preview, text_only=False, cutoff=None, workers=3, hash_name='sha1'):
    evaluation = read_json(EVALUATION / 'zero_shot_resultado.json')
    cutoff = float(evaluation['corte']) if cutoff is None else cutoff
    if not 0 <= cutoff <= 1:
        raise ValueError('O corte deve estar entre 0 e 1.')
    units, expected, missing = select_units(evaluation, preview)
    destination = OUT / ('previa' if preview else f'texto_curado_corte_{cutoff}' if text_only else 'final')
    resumable = text_only and not preview
    work = OUT / f'.{destination.name}.retomada'
    if resumable:
        work.mkdir(parents=True, exist_ok=True)
    with export_lock(work) if resumable else nullcontext():
        if destination.exists():
            raise FileExistsError(f'Resultado já publicado: {destination}')
        if resumable:
            stage = work / 'corpus'
            stats, masks, benchmarks, slices = prepare_resumable(units, stage, work, cutoff, workers, hash_name)
            bpe = None
        else:
            stage = OUT / f'.{destination.name}_{datetime.now():%Y%m%d_%H%M%S_%f}.part'
            stage.mkdir(parents=True)
            files, stats, masks, benchmarks, sample, slices = prepare(
                units, stage, cutoff, preview, collect_tokenizer_sample=not text_only)
            bpe = None if preview else export_tokens(stage, files, sample)
        publish(stage, destination, evaluation, expected, missing, cutoff, preview, bpe,
                stats, masks, benchmarks, slices, hash_name if resumable else 'sha1')
        if resumable:
            (work / 'indice.bin').unlink()


def publish(stage, destination, evaluation, expected, missing, cutoff, preview, bpe,
            stats, masks, benchmarks, slices, hash_name):
    totals = Counter()
    for counts in stats.values():
        totals.update(counts)
    result = {'fase': destination.name, 'arquivos_fine_pontuados': expected - len(missing),
              'arquivos_fine_total': expected, 'pendentes': missing, 'corte_fine': cutoff,
              'avaliacao_do_modelo': evaluation, 'totais': totals, 'por_fonte': stats,
              'mascaramentos': masks, 'benchmarks_locais': benchmarks,
              'deduplicacao_prosa_minhash': None if preview else {
                  'limiar': .8, 'permutacoes': 64, 'hash': hash_name, 'datasketch': version('datasketch')},
              'documentos_por_arquivo': [{'arquivo': f, 'split': s, 'registros': n} for (f, s), n in sorted(slices.items())],
              'tokenizador_referencia': 'cl100k_base', 'exportacao_bpe_local_provisoria': bpe}
    write_json(stage / 'resumo.json', result)
    status = 'Prévia com deduplicação exata' if preview else 'Exportação local com deduplicação exata e MinHash em prosa'
    (stage / 'LEIA-ME.md').write_text(
        f'# MedLab Grupo 3\n\n{status}.\n\n'
        f'FineTranslations pontuado em {expected - len(missing)} de {expected} arquivos. '
        f'O corte aplicado foi {cutoff:.9f}. A avaliação anexada em resumo.json foi feita '
        f'com corte {float(evaluation["corte"]):.9f} em trechos rotulados. '
        'O classificador também trunca as entradas no corpus.\n\n'
        f'O resultado contém {totals["mantidos"]:,} registros e {totals["tokens_referencia"]:,} tokens de referência. '
        f'Desses, {totals["mantidos_com_licenca_aprovada"]:,} registros têm aprovação registrada. '
        'Os JSONL incluem candidatos com licenças pendentes. FineTranslations contém português e inglês. '
        'Os padrões de mascaramento cobrem formatos comuns de e-mail, CPF, IP e telefone e exigem revisão para uso externo.\n\n'
        + ('A pasta `tokens_provisorios` contém os binários e o BPE local. O grupo ainda precisa confirmar o tokenizador oficial.\n\n' if bpe else '')
        + ('Foram usados benchmarks locais para descontaminação.\n' if benchmarks else 'A descontaminação externa depende dos benchmarks do grupo.\n'),
        encoding='utf-8')
    stage.rename(destination)
    print(f'Resultado publicado em {destination}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previa', action='store_true', help='exporta somente os arquivos já pontuados, sem BPE ou MinHash')
    parser.add_argument('--somente-texto', action='store_true', help='exporta JSONL sem treinar BPE nem gerar IDs')
    parser.add_argument('--corte', type=float, help='limiar para selecionar registros do FineTranslations')
    parser.add_argument('--workers', type=int, default=3, help='processos de preparação em --somente-texto')
    parser.add_argument('--hash-minhash', choices=('sha1', 'xxh32'), default='sha1',
                        help='hash dos trechos usados no MinHash em --somente-texto')
    args = parser.parse_args()
    if not 1 <= args.workers <= 61:
        parser.error('--workers deve estar entre 1 e 61')
    main(args.previa, args.somente_texto, args.corte, args.workers, args.hash_minhash)
