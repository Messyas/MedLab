"""Etapa 6: verificação integral dos binários BPE, ausência de vazamento e integridade PII."""

import json
import re

import numpy as np
from tokenizers import Tokenizer

from ses_proc.config import CPF_RE, MARKERS, OUT_ROOT

RAW_LEAK_RE = re.compile(r"(?i)https?[:/]|www\.|[A-Za-z0-9_%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+")


def run() -> dict:
    """Decodifica 100% de train.bin e val.bin e valida igualdade estrita com corpus.jsonl."""
    bpe_dir = OUT_ROOT / "bpe_local"
    tok = Tokenizer.from_file(str(bpe_dir / "tokenizer.json"))
    eos_id = tok.token_to_id("<eos>")
    ids = {m: tok.token_to_id(m) for m in MARKERS}
    assert all(tok.encode(m).ids == [v] for m, v in ids.items()), "IDs especiais inválidos no tokenizer.json"

    data = {s: np.fromfile(bpe_dir / f"{s}.bin", dtype="<u2") for s in ("train", "val")}
    rows: dict[tuple[str, int], str] = {}
    with (OUT_ROOT / "corpus.jsonl").open("rb") as f:
        for line in f:
            r = json.loads(line)
            txt = r["text"]
            assert not RAW_LEAK_RE.search(txt), f"Vazamento URL/email em {r['source']} p.{r['page']}"
            assert not CPF_RE.search(txt), f"Vazamento CPF em {r['source']} p.{r['page']}"
            rows[(r["source"], int(r["page"]))] = txt

    splits: dict[str, str] = {}
    pos = {"train": 0, "val": 0}
    total_pages_verified = 0

    with (bpe_dir / "indice.jsonl").open("rb") as f:
        for line in f:
            r = json.loads(line)
            s = r["split"]
            assert splits.setdefault(r["source"], s) == s, f"Documento dividido entre splits: {r['source']}"
            assert r["offset"] == pos[s], f"Offset divergente em {r['source']} p.{r['page']}"
            seq = data[s][pos[s] : pos[s] + r["length"]].tolist()
            pos[s] += r["length"]
            assert seq[-1] == eos_id, f"EOS ausente no fim de {r['source']} p.{r['page']}"
            decoded = tok.decode(seq[:-1], skip_special_tokens=False)
            expected = rows.pop((r["source"], int(r["page"])))
            assert decoded == expected, f"Decodificação divergente em {r['source']} p.{r['page']}"
            total_pages_verified += 1

    assert not rows, f"Restaram {len(rows)} páginas não indexadas"
    assert all(pos[s] == len(data[s]) for s in data), "Tamanho dos binários difere do índice"

    summary = {
        "documentos_verificados": len(splits),
        "paginas_verificadas": total_pages_verified,
        "tokens_verificados": sum(pos.values()),
        "train_tokens": pos["train"],
        "val_tokens": pos["val"],
        "status": "ok",
    }
    print(f"[Etapa 6] VERIFICACAO 100% OK: {summary}", flush=True)
    return summary

