"""Verificação cruzada de integridade entre estado.sqlite, manifesto.csv, corpus, resumo.json e HTML."""

import csv
import gzip
import json
import sys

from nlm.config import (
    CORPUS_CANDIDATO,
    DUPLICATAS_JSONL,
    MANIFEST_CSV,
    RELATORIO_HTML,
    RESUMO_JSON,
    REVISAO_JSONL,
)
from nlm.estado import get_conn


def verify_all() -> tuple[bool, list[str]]:
    """Executa verificações de consistência e retorna (ok, mensagens)."""
    msgs: list[str] = []
    ok = True

    required = [MANIFEST_CSV, CORPUS_CANDIDATO, REVISAO_JSONL, DUPLICATAS_JSONL, RESUMO_JSON, RELATORIO_HTML]
    for fp in required:
        if not fp.is_file():
            msgs.append(f"ERRO: arquivo obrigatório ausente: {fp}")
            ok = False
    if not ok:
        return False, msgs

    resumo = json.loads(RESUMO_JSON.read_text(encoding="utf-8"))
    tot = resumo["totais_gerais"]

    with get_conn() as conn:
        db_rows = conn.execute("SELECT * FROM publicacoes WHERE versao_corrente = 1").fetchall()
    db_nbks = [r["nbk"] for r in db_rows]
    db_unique_nbks = set(db_nbks)
    db_aprov = sum(1 for r in db_rows if int(r["tokens_liquidos"] or 0) > 0)
    db_tok_liq = sum(int(r["tokens_liquidos"] or 0) for r in db_rows)
    db_tok_cl = sum(int(r["tokens_cl100k_liquidos"] or 0) for r in db_rows)

    with MANIFEST_CSV.open("r", encoding="utf-8", newline="") as f:
        man_rows = list(csv.DictReader(f))
    man_nbks = [r["nbk"] for r in man_rows]

    corp_secs = 0
    corp_tok_bpe = 0
    corp_tok_cl = 0
    corp_nbks = set()
    with gzip.open(CORPUS_CANDIDATO, "rt", encoding="utf-8") as f:
        for ln in f:
            if not ln.strip():
                continue
            o = json.loads(ln)
            corp_secs += 1
            corp_tok_bpe += int(o["tokens_bpe_ses"])
            corp_tok_cl += int(o["tokens_cl100k"])
            corp_nbks.add(o["nbk"])

    rev_secs = sum(1 for ln in gzip.open(REVISAO_JSONL, "rt", encoding="utf-8") if ln.strip())

    def _chk(label: str, a: int, b: int) -> None:
        nonlocal ok
        if a != b:
            ok = False
            msgs.append(f"DIVERGENCIA {label}: {a} != {b}")
        else:
            msgs.append(f"OK {label}: {a}")

    _chk("publicacoes_unicas_db_vs_catalogo", len(db_nbks), len(db_unique_nbks))
    _chk("manifesto_vs_db", len(man_rows), len(db_rows))
    _chk("manifesto_nbks_unicos", len(set(man_nbks)), len(db_unique_nbks))
    _chk("resumo_publicacoes_vs_db", tot["publicacoes_catalogadas"], len(db_rows))
    _chk("obras_aproveitadas_db_vs_corpus", db_aprov, len(corp_nbks))
    _chk("obras_aproveitadas_resumo_vs_corpus", tot["publicacoes_aproveitadas"], len(corp_nbks))
    _chk("secoes_corpus_vs_resumo", corp_secs, tot["secoes_corpus_liquido"])
    _chk("secoes_revisao_vs_resumo", rev_secs, tot["secoes_revisao"])
    _chk("tokens_bpe_db_vs_corpus", db_tok_liq, corp_tok_bpe)
    _chk("tokens_bpe_resumo_vs_corpus", tot["tokens_liquidos_bpe"], corp_tok_bpe)
    _chk("tokens_cl100k_db_vs_corpus", db_tok_cl, corp_tok_cl)
    _chk("tokens_cl100k_resumo_vs_corpus", tot["tokens_liquidos_cl100k"], corp_tok_cl)

    html_txt = RELATORIO_HTML.read_text(encoding="utf-8")
    if 'id="nlm-data"' not in html_txt or str(corp_tok_bpe) not in html_txt:
        ok = False
        msgs.append("DIVERGENCIA relatorio_nlm.html não contém payload atualizado com tokens exatos.")
    else:
        msgs.append("OK relatorio_nlm.html alinhado com resumo.json e corpus_candidato.")

    # Verifica que cada ID corrente tem situação registrada
    sem_situacao = [r["nbk"] for r in db_rows if not r["estado_selecao"] or not r["estado_extracao"]]
    if sem_situacao:
        ok = False
        msgs.append(f"DIVERGENCIA {len(sem_situacao)} IDs sem estado completo.")
    else:
        msgs.append(f"OK todos os {len(db_rows)} IDs possuem estado registrado.")

    return ok, msgs


if __name__ == "__main__":
    success, report_msgs = verify_all()
    for m in report_msgs:
        print(m)
    sys.exit(0 if success else 1)

