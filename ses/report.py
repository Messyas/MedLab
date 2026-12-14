"""Geração de manifestos (CSV/JSONL), rotas por UF e resumo consolidado."""

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from ses.config import DATA_ROOT, UF_PORTALS
from ses.state import StateStore, utc_now

MANIFEST_COLUMNS = [
    "doc_id",
    "uf",
    "orgao_emissor",
    "titulo",
    "tipo",
    "origem",
    "pagina_descoberta",
    "url_original",
    "url_canonica",
    "url_final",
    "data_publicacao",
    "edicao",
    "obra_pai",
    "relacao_obra",
    "data_coleta",
    "caminho_local",
    "formato",
    "tamanho",
    "sha256",
    "estado_download",
    "estado_extracao",
    "paginas",
    "evidencia_uso",
    "status_dedup",
    "dedup_motivo",
    "dedup_referencia",
    "sobreposicao_base",
    "adiciona_texto_novo",
    "observacoes",
]


def _clean_row(doc: dict) -> dict:
    row = {}
    for col in MANIFEST_COLUMNS:
        val = doc.get(col)
        if val is None or val == "":
            if col in ("dedup_motivo", "dedup_referencia", "observacoes"):
                row[col] = ""
            else:
                row[col] = "desconhecido"
        else:
            row[col] = val
    return row


def generate_reports(store: StateStore, ufs: list[str] | None = None) -> dict:
    """Exporta manifesto CSV/JSONL, rotas de descoberta e resumo por UF."""
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    target_ufs = ufs or sorted(UF_PORTALS.keys())
    all_docs = store.get_documents()
    cleaned_docs = [_clean_row(d) for d in all_docs]

    # Manifesto CSV & JSONL
    csv_path = DATA_ROOT / "manifesto.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_COLUMNS)
        writer.writeheader()
        writer.writerows(cleaned_docs)

    jsonl_path = DATA_ROOT / "manifesto.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for r in cleaned_docs:
            print(json.dumps(r, ensure_ascii=False), file=fh)

    # Contagens por UF a partir do corpus_candidato.jsonl
    corpus_pages_by_uf: Counter[str] = Counter()
    corpus_tokens_by_uf: Counter[str] = Counter()
    corpus_docs_by_uf: dict[str, set[str]] = defaultdict(set)
    corpus_path = DATA_ROOT / "corpus_candidato.jsonl"
    if corpus_path.is_file():
        with corpus_path.open(encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                corpus_pages_by_uf[r["uf"]] += 1
                corpus_tokens_by_uf[r["uf"]] += int(r.get("reference_tokens") or 0)
                corpus_docs_by_uf[r["uf"]].add(r["doc_id"])

    by_uf: dict[str, list[dict]] = defaultdict(list)
    for d in all_docs:
        by_uf[d["uf"]].append(d)

    routes_report = {}
    uf_summaries = []
    for uf in target_ufs:
        docs = by_uf.get(uf, [])
        routes = store.get_routes(uf)
        pages = store.get_pages_for_uf(uf)
        blocked_pages = [p for p in pages if p["status"] == "blocked"]
        error_pages = [p for p in pages if p["status"] == "error"]

        routes_used = [f"{r}:{info['status']}({info['items_found']})" for r, info in sorted(routes.items())]
        pending_notes = []
        for r, info in sorted(routes.items()):
            if info["status"] in ("blocked", "error"):
                pending_notes.append(f"{r}:{info['status']} - {info['detail']}")
        for bp in blocked_pages[:5]:
            pending_notes.append(f"pagina_bloqueada({bp['url_original']}): {bp['error_detail']}")
        for d in docs:
            if d["estado_download"] == "bloqueio_acesso":
                pending_notes.append(f"doc_bloqueado({d['url_original']}): {d['ultimo_erro']}")

        routes_report[uf] = {
            "portal": UF_PORTALS[uf]["urls"],
            "rotas": routes,
            "paginas_visitadas": len(pages),
            "paginas_bloqueadas": len(blocked_pages),
            "paginas_com_erro": len(error_pages),
            "pendencias_e_evidencias": pending_notes[:20],
        }

        validated = sum(1 for d in docs if d["estado_download"] in ("baixado", "existente"))
        unicos = sum(1 for d in docs if d["status_dedup"] in ("unico", "duvida_edicao_preservada"))
        dup_fed = sum(1 for d in docs if d["status_dedup"] == "republicacao_federal")
        dup_loc = sum(1 for d in docs if d["status_dedup"] in ("duplicata_local", "duplicata_capitulo_livro"))
        livros_vols = sum(
            1
            for d in docs
            if d["estado_download"] in ("baixado", "existente")
            and (d["tipo"] in ("livro", "coletanea", "volume", "capitulo", "suplemento", "errata") or d["relacao_obra"] in ("obra_completa", "volume", "capitulo", "suplemento", "errata"))
        )
        mat_adm = sum(1 for d in docs if d["status_dedup"] == "material_administrativo")
        falhas_dl = sum(1 for d in docs if d["estado_download"] in ("falha_transitoria", "invalido_ou_erro"))
        falhas_ext = sum(1 for d in docs if d["estado_extracao"] in ("falha_extracao", "sem_texto"))
        pend_acesso = sum(1 for d in docs if d["estado_download"] == "bloqueio_acesso") + len(blocked_pages)
        novos_txt = sum(1 for d in docs if d["adiciona_texto_novo"] in ("sim", "parcial") and d["doc_id"] in corpus_docs_by_uf.get(uf, set()))

        uf_summaries.append(
            {
                "uf": uf,
                "candidatos_encontrados": len(docs),
                "downloads_validados": validated,
                "itens_unicos": unicos,
                "duplicatas_federais": dup_fed,
                "duplicatas_locais": dup_loc,
                "livros_e_volumes": livros_vols,
                "material_administrativo": mat_adm,
                "falhas_download": falhas_dl,
                "falhas_extracao": falhas_ext,
                "pendencias_acesso": pend_acesso,
                "docs_adicionam_texto_novo": novos_txt,
                "paginas_corpus": corpus_pages_by_uf.get(uf, 0),
                "tokens_referencia": corpus_tokens_by_uf.get(uf, 0),
                "rotas_usadas": " | ".join(routes_used) if routes_used else "nenhuma",
            }
        )

    (DATA_ROOT / "rotas_descoberta.json").write_text(
        json.dumps(routes_report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (DATA_ROOT / "resumo_ufs.json").write_text(
        json.dumps(uf_summaries, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    with (DATA_ROOT / "resumo_ufs.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        cols = list(uf_summaries[0].keys())
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        writer.writerows(uf_summaries)

    cruz_path = DATA_ROOT / "cruzamento_bases.json"
    cruz = json.loads(cruz_path.read_text(encoding="utf-8")) if cruz_path.is_file() else {}

    md_lines = [
        "# Relatório de Coleta das 27 Secretarias Estaduais de Saúde (MedLab)",
        "",
        f"Gerado em: {utc_now()}",
        "",
        "## Resumo por UF",
        "",
        "| UF | Candidatos | Validados | Únicos | Dup. Fed. | Dup. Locais | Livros/Vols | Mat. Adm. | Falhas DL | Falhas Ext. | Pend. Acesso | Docs Texto Novo | Págs. Corpus | Tokens Ref. |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    totals = Counter()
    for row in uf_summaries:
        for k, v in row.items():
            if isinstance(v, int):
                totals[k] += v
        md_lines.append(
            f"| {row['uf']} | {row['candidatos_encontrados']} | {row['downloads_validados']} | {row['itens_unicos']} | "
            f"{row['duplicatas_federais']} | {row['duplicatas_locais']} | {row['livros_e_volumes']} | {row['material_administrativo']} | "
            f"{row['falhas_download']} | {row['falhas_extracao']} | {row['pendencias_acesso']} | {row['docs_adicionam_texto_novo']} | "
            f"{row['paginas_corpus']} | {row['tokens_referencia']:,} |"
        )
    md_lines.append(
        f"| **TOTAL** | **{totals['candidatos_encontrados']}** | **{totals['downloads_validados']}** | **{totals['itens_unicos']}** | "
        f"**{totals['duplicatas_federais']}** | **{totals['duplicatas_locais']}** | **{totals['livros_e_volumes']}** | **{totals['material_administrativo']}** | "
        f"**{totals['falhas_download']}** | **{totals['falhas_extracao']}** | **{totals['pendencias_acesso']}** | **{totals['docs_adicionam_texto_novo']}** | "
        f"**{totals['paginas_corpus']}** | **{totals['tokens_referencia']:,}** |"
    )
    if cruz:
        md_lines.extend(
            [
                "",
                "## Cruzamento com Bases Existentes",
                "",
                "```json",
                json.dumps(cruz, indent=2, ensure_ascii=False),
                "```",
            ]
        )
    (DATA_ROOT / "relatorio_coleta.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return {"totais": dict(totals), "uf_summaries": uf_summaries, "cruzamento": cruz}

