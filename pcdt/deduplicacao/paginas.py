import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

root = Path("data/pcdt_processado")


def dedup():
    seen = {}
    index = defaultdict(list)
    sets = {}
    stats = Counter()
    with (
        (root / "limpo.local.jsonl").open(encoding="utf8") as f,
        (root / "corpus.jsonl").open("w", encoding="utf8") as out,
        (root / "duplicatas.jsonl").open("w", encoding="utf8") as log,
    ):
        for row in map(json.loads, f):
            t = " ".join(row["text"].casefold().split())
            key = hashlib.sha256(t.encode()).hexdigest()
            ref = seen.get(key)
            reason = "exata"
            if not ref:
                words = t.split()
                grams = {hash(tuple(words[i : i + 5])) for i in range(len(words) - 4)}
                prefix = sorted(grams)[: int(len(grams) * 0.1) + 1]
                numbers = tuple(re.findall(r"\d+(?:[.,]\d+)?", t))
                for candidate in {k for g in prefix for k in index[g]}:
                    other, nums = sets[candidate]
                    if nums == numbers and len(grams & other) >= 0.9 * len(
                        grams | other
                    ):
                        ref = seen[candidate]
                        reason = "similar"
                        break
            if ref:
                stats[reason] += 1
                print(
                    json.dumps(
                        {
                            "source": row["source"],
                            "page": row["page"],
                            "kept": ref,
                            "reason": reason,
                        },
                        ensure_ascii=False,
                    ),
                    file=log,
                )
                continue
            seen[key] = (row["source"], row["page"])
            sets[key] = (grams, numbers)
            for g in prefix:
                index[g].append(key)
            stats["mantidas"] += 1
            print(json.dumps(row, ensure_ascii=False), file=out)
    print(stats)


if __name__ == "__main__":
    dedup()
