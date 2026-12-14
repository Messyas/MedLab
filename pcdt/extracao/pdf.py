import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf


def extract(path):
    with pymupdf.open(path) as doc:
        pages = [p.get_text("text", sort=True) for p in doc]
    return {"source": path.relative_to("data/pcdt_geral").as_posix(), "pages": pages}


if __name__ == "__main__":
    root = Path("data/pcdt_processado")
    root.mkdir(exist_ok=True)
    files = sorted(Path("data/pcdt_geral").glob("*/*.pdf"))
    with (
        ProcessPoolExecutor(5) as pool,
        (root / "bruto.local.jsonl").open("w", encoding="utf8") as out,
    ):
        for doc in pool.map(extract, files):
            print(json.dumps(doc, ensure_ascii=False), file=out, flush=True)
    print(len(files))
