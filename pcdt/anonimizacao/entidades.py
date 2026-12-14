import json
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path("data/pcdt_processado")
os.environ["OPENBLAS_NUM_THREADS"] = "1"


def init():
    global nlp
    sys.path.insert(0, "data/pcdt_tools")
    import pt_core_news_sm

    nlp = pt_core_news_sm.load(enable=["ner"])


def scan(doc):
    # Contexto de linhas com possíveis nomes compostos, assinaturas ou títulos.
    lines = [
        " ".join(line.split()) for page in doc["pages"] for line in page.splitlines()
    ]
    candidates = list(
        dict.fromkeys(
            l
            for l in lines
            if re.search(
                r"\b[A-ZÀ-Þ][a-zà-ÿA-ZÀ-Þ]{2,} (?:d[aeo]s? |e )?[A-ZÀ-Þ][a-zà-ÿA-ZÀ-Þ]{2,}\b|(?:Dr[a]?\.|Prof\.|Sr\.|Paciente:|Nome:)",
                l,
            )
        )
    )
    names = set()
    for parsed in nlp.pipe(candidates, batch_size=128):
        for ent in parsed.ents:
            if ent.label_ == "PER":
                names.add(ent.text)
    return [doc["source"], sorted(names)]


if __name__ == "__main__":
    with (
        (ROOT / "bruto.local.jsonl").open(encoding="utf8") as f,
        ProcessPoolExecutor(4, initializer=init) as pool,
        (ROOT / "candidatos.local.jsonl").open("w", encoding="utf8") as out,
    ):
        for i, result in enumerate(pool.map(scan, map(json.loads, f)), 1):
            print(json.dumps(result, ensure_ascii=False), file=out, flush=True)
            if i % 25 == 0:
                print(i, flush=True)
