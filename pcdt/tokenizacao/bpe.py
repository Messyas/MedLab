import json
import re
from collections import Counter
from pathlib import Path

import numpy as np
from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

root = Path("data/pcdt_processado")
out = root / "bpe_local"
out.mkdir(exist_ok=True)
markers = [
    "<pad>",
    "<unk>",
    "<eos>",
    "[PESSOA]",
    "[CPF]",
    "[EMAIL]",
    "[TELEFONE]",
    "[REGISTRO]",
]
rows = list(
    map(json.loads, (root / "corpus.jsonl").read_text(encoding="utf8").splitlines())
)
sizes = Counter()
for r in rows:
    sizes[r["source"]] += len(r["text"])
    if re.search(r"(?i)https?[:/]|www\.|[\w.+-]+@[\w.-]+\.\w+", r["text"]):
        raise ValueError((r["source"], r["page"]))
val = min(sizes, key=lambda s: abs(sizes[s] - sum(sizes.values()) * 0.01))
tok = Tokenizer(models.BPE(unk_token="<unk>"))
tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
tok.decoder = decoders.ByteLevel()
trainer = trainers.BpeTrainer(
    vocab_size=32000,
    min_frequency=2,
    initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
    special_tokens=markers,
    show_progress=False,
)
tok.train_from_iterator((r["text"] for r in rows if r["source"] != val), trainer)
tok.save(str(out / "tokenizer.json"))
tok = Tokenizer.from_file(str(out / "tokenizer.json"))
ids = {m: tok.token_to_id(m) for m in markers}
assert all(tok.encode(m).ids == [v] for m, v in ids.items())
stats = {
    "documentos": len(sizes),
    "paginas": len(rows),
    "validacao": val,
    "vocabulario": tok.get_vocab_size(),
    "ids": ids,
    "tokens": {},
    "marcadores": Counter(),
    "limpeza": json.loads((root / "extracao.json").read_text()),
    "duplicatas": Counter(
        json.loads(l)["reason"]
        for l in (root / "duplicatas.jsonl").read_text(encoding="utf8").splitlines()
    ),
}
with (out / "indice.jsonl").open("w", encoding="utf8") as index:
    for split in ["train", "val"]:
        pos = 0
        part = [r for r in rows if (r["source"] == val) == (split == "val")]
        with (out / f"{split}.bin").open("wb") as f:
            for i in range(0, len(part), 64):
                batch = part[i : i + 64]
                for r, enc in zip(
                    batch, tok.encode_batch([r["text"] for r in batch]), strict=True
                ):
                    seq = enc.ids + [ids["<eos>"]]
                    for m in markers[3:]:
                        assert seq.count(ids[m]) == r["text"].count(m)
                        stats["marcadores"][m] += seq.count(ids[m])
                    f.write(np.asarray(seq, dtype="<u2").tobytes())
                    print(
                        json.dumps(
                            {
                                "source": r["source"],
                                "page": r["page"],
                                "split": split,
                                "offset": pos,
                                "length": len(seq),
                            },
                            ensure_ascii=False,
                        ),
                        file=index,
                    )
                    pos += len(seq)
        assert (out / f"{split}.bin").stat().st_size == 2 * pos
        stats["tokens"][split] = pos
print(stats)
(out / "resumo.json").write_text(
    json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf8"
)
