import json
from pathlib import Path

import numpy as np
from tokenizers import Tokenizer

root = Path("data/pcdt_processado")
out = root / "bpe_local"
tok = Tokenizer.from_file(str(out / "tokenizer.json"))
data = {s: np.fromfile(out / f"{s}.bin", dtype="<u2") for s in ("train", "val")}
rows = {
    (r["source"], r["page"]): r["text"]
    for r in map(
        json.loads, (root / "corpus.jsonl").read_text(encoding="utf8").splitlines()
    )
}
splits = {}
pos = {"train": 0, "val": 0}
with (out / "indice.jsonl").open(encoding="utf8") as f:
    for r in map(json.loads, f):
        s = r["split"]
        assert splits.setdefault(r["source"], s) == s
        assert r["offset"] == pos[s]
        seq = data[s][pos[s] : pos[s] + r["length"]].tolist()
        pos[s] += r["length"]
        assert seq[-1] == tok.token_to_id("<eos>")
        assert tok.decode(seq[:-1], skip_special_tokens=False) == rows.pop(
            (r["source"], r["page"])
        )
assert not rows and all(pos[s] == len(data[s]) for s in data)
print(len(splits), sum(pos.values()))
