"""Exporta um retrato dos checkpoints para JSONL e um resumo por fonte."""
import csv
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "data" / "runs_v3" / "medlab_g3_full_local_v3"


def main():
    marcadores = sorted((ROOT / "units").glob("*/*.json"))
    unidades = []
    for marcador in marcadores:
        meta = json.loads(marcador.read_text(encoding="utf-8"))
        arquivo = marcador.parent / meta["file"]
        if not arquivo.is_file() or arquivo.stat().st_size != meta["bytes"]:
            raise OSError(f"Checkpoint incompleto: {arquivo}")
        unidades.append((meta, arquivo))
    if not unidades:
        raise RuntimeError("Nenhum checkpoint encontrado.")

    destino = ROOT / "exportacoes" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    destino.mkdir(parents=True)
    db = sqlite3.connect(destino / "deduplicacao.sqlite")
    db.execute("CREATE TABLE vistos (id TEXT PRIMARY KEY) WITHOUT ROWID")
    totais = Counter()
    por_fonte = {}
    arquivos_saida = {}
    try:
        for meta, arquivo in unidades:
            fonte = meta["dataset"]
            if fonte not in arquivos_saida:
                arquivos_saida[fonte] = (destino / f"{fonte}.jsonl").open("w", encoding="utf-8")
            resultado = por_fonte.setdefault(fonte, Counter())
            digest = hashlib.sha256()
            with arquivo.open("rb") as entradas:
                for linha in entradas:
                    digest.update(linha)
                    registro = json.loads(linha)
                    resultado["registros_antes_deduplicacao"] += 1
                    if db.execute("INSERT OR IGNORE INTO vistos VALUES (?)", (registro["record_id"],)).rowcount == 0:
                        resultado["duplicatas"] += 1
                        continue
                    arquivos_saida[fonte].write(json.dumps(registro, ensure_ascii=False) + "\n")
                    resultado["registros"] += 1
                    resultado["tokens_referencia"] += registro["reference_tokens"]
                    resultado["registros_com_licenca_aprovada"] += bool(registro.get("license_approved"))
            if digest.hexdigest() != meta["sha256"]:
                raise IOError(f"Checksum inválido: {arquivo}")
            db.commit()
        with (destino / "resumo.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            campos = ["fonte", "registros_antes_deduplicacao", "duplicatas", "registros",
                      "tokens_referencia", "registros_com_licenca_aprovada"]
            escritor = csv.DictWriter(fh, fieldnames=campos, delimiter=";")
            escritor.writeheader()
            for fonte, counts in sorted(por_fonte.items()):
                escritor.writerow({"fonte": fonte, **{k: counts[k] for k in campos[1:]}})
                totais.update(counts)
        manifesto = {
            "gerado_utc": datetime.now(timezone.utc).isoformat(),
            "observacao": "Retrato dos checkpoints; verifique falhas, licenças e revisão antes da entrega.",
            "tokenizador": "cl100k_base (referência, não tokenizador acordado pelo grupo)",
            "finetranslations_inclui_portugues_e_ingles": True,
            "unidades": [meta for meta, _ in unidades],
            "total_tokens_referencia": totais["tokens_referencia"],
        }
        (destino / "manifesto.json").write_text(json.dumps(manifesto, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        for fh in arquivos_saida.values():
            fh.close()
        db.close()
    print(f"Exportação gerada em {destino}")


if __name__ == "__main__":
    main()
