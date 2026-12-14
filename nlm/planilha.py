"""Exporta planilha Excel (.xlsx) compartilhável a partir de resumo.json e estado.sqlite."""

import json
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nlm.config import BOOKSHELF_BASE_URL, DATA_DIR, RESUMO_JSON, ensure_dirs
from nlm.estado import get_conn
from nlm.relatorio import INFECTO_ESPS, TITLE_INF_RE, _classify_row_status

OUT_XLSX = DATA_DIR / "resumo_nlm_medlab.xlsx"

LIC_COMERCIAL = {"Domínio público", "CC0", "CC BY", "CC BY-SA"}

HEADER_FILL = PatternFill("solid", fgColor="0F4C81")
SUBHDR_FILL = PatternFill("solid", fgColor="0E7490")
ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10.5)
TITLE_FONT = Font(color="0F172A", bold=True, size=13)
BOLD_FONT = Font(bold=True, size=10.5)
LINK_FONT = Font(color="0369A1", underline="single", size=10)
BASE_FONT = Font(size=10)

ILLEGAL_XL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_cell(v: Any) -> Any:
    if isinstance(v, str):
        return ILLEGAL_XL_RE.sub("", v)
    return v


def _style_table_sheet(ws, *, freeze: str = "A2", col_widths: dict[int, int] | None = None, int_cols: set[int] | None = None, link_cols: set[int] | None = None) -> None:
    ws.freeze_panes = freeze
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"
    for c in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 24

    for r in range(2, ws.max_row + 1):
        fill = ZEBRA_FILL if r % 2 == 0 else None
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            if fill is not None:
                cell.fill = fill
            if int_cols and c in int_cols:
                cell.number_format = "#,##0"
                cell.font = BASE_FONT
                cell.alignment = Alignment(horizontal="right", vertical="top")
            elif link_cols and c in link_cols and isinstance(cell.value, str) and cell.value.startswith("http"):
                url = cell.value
                cell.hyperlink = url
                cell.font = LINK_FONT
                cell.alignment = Alignment(horizontal="left", vertical="top")
            else:
                cell.font = BASE_FONT
                cell.alignment = Alignment(horizontal="left", vertical="top")

    if col_widths:
        for col_idx, width in col_widths.items():
            ws.column_dimensions[get_column_letter(col_idx)].width = width


def generate_xlsx(out_path: Path = OUT_XLSX) -> Path:
    """Cria planilha Excel completa com resumo executivo, infectologia, livros e catálogo completo."""
    ensure_dirs()
    if not RESUMO_JSON.is_file():
        raise FileNotFoundError(f"resumo.json não encontrado em {RESUMO_JSON}")
    resumo = json.loads(RESUMO_JSON.read_text(encoding="utf-8"))

    with get_conn() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM publicacoes WHERE versao_corrente = 1 ORDER BY tokens_liquidos DESC, lote, nbk"
            ).fetchall()
        ]

    wb = Workbook()

    # ---------------- ABA 1: Resumo Geral ----------------
    ws_res = wb.active
    ws_res.title = "Resumo Geral"
    ws_res["A1"] = "MedLab · Grupo 3 — Auditoria NLM Bookshelf (LitArch Open Access)"
    ws_res["A1"].font = TITLE_FONT
    ws_res["A2"] = f"Catálogo: {resumo['catalogo']['arquivo']} | Gerado em: {resumo['gerado_utc']}"
    ws_res["A2"].font = Font(color="475569", italic=True, size=10)

    t = resumo["totais_gerais"]
    g = resumo["governanca"]
    pt = resumo["planejamento_traducao"]
    cat = resumo["catalogo"]

    kpis = [
        ("Indicador", "Valor", "Observação"),
        ("Publicações no catálogo NLM", t["publicacoes_catalogadas"], f"Lote A: {cat['lote_a_inicial']} | Lote B: {cat['lote_b_restante']}"),
        ("Publicações baixadas e verificadas", t["publicacoes_baixadas"], f"{t['bytes_transferidos_tar'] / (1024**3):.2f} GiB transferidos"),
        ("Obras aproveitadas (tokens > 0)", t["publicacoes_aproveitadas"], f"{t['taxa_aproveitamento_obras_pct']}% das baixadas"),
        ("Capítulos extraídos", t["capitulos_extraidos"], "Membros XML / <book-part> aproveitáveis"),
        ("Seções únicas no corpus final", t["secoes_corpus_liquido"], f"Além de {t['secoes_revisao']:,} em revisão e {t['secoes_duplicadas']:,} duplicadas"),
        ("Palavras líquidas", t["palavras_liquidas"], "Após limpeza e deduplicação"),
        ("Tokens brutos (BPE 32k SES)", t["tokens_brutos_bpe"], f"{t['tokens_brutos_cl100k']:,} em cl100k_base"),
        ("Tokens limpos pré-dedup (BPE 32k)", t["tokens_limpos_bpe"], "Qualidade OK antes da deduplicação"),
        ("Tokens líquidos BPE 32k (sem EOS)", t["tokens_liquidos_bpe"], "Corpus final corpus_candidato.jsonl.gz"),
        ("Tokens líquidos BPE 32k (com EOS)", t["tokens_liquidos_bpe_com_eos"], "+1 <eos> por seção"),
        ("Tokens líquidos cl100k_base", t["tokens_liquidos_cl100k"], "Referência comparativa com PCDT e SES"),
        ("Infectologia — Obras aproveitadas", t["infectologia_obras"], "Lote A + especialidade/tema Infectologia"),
        ("Infectologia — Tokens BPE 32k líquidos", t["infectologia_tokens_bpe"], f"{t['infectologia_tokens_cl100k']:,} cl100k_base"),
        ("Governança — Licença comercial (BPE)", g["comercial_bpe"], "Domínio público, CC0, CC BY, CC BY-SA"),
        ("Governança — Restrição não comercial (BPE)", g["nao_comercial_bpe"], "CC BY-NC, CC BY-NC-SA"),
        ("Governança — Sem derivação / Outras (BPE)", g["sem_derivacao_ou_outras_bpe"], "CC BY-ND e Outras licenças"),
        ("Governança — Pendente / Desconhecida (BPE)", g["desconhecida_ou_conflito_bpe"], "Exige revisão antes de redistribuição"),
        ("Elegíveis para tradução (total BPE)", g["elegivel_traducao_bpe"], f"{g['elegivel_traducao_cl100k']:,} cl100k_base"),
        ("Inglês elegível p/ tradução (BPE)", pt["ingles_elegivel_licenca_bpe"], f"{pt['ingles_elegivel_obras']:,} obras com licença compatível"),
        ("Inglês total líquido (BPE)", pt["ingles_total_bpe"], f"Infectologia: {pt['ingles_infectologia_bpe']:,} | Geral: {pt['ingles_medicina_geral_bpe']:,}"),
        ("Espaço ocupado em data/nlm/ (bytes)", t["tamanho_disco_data_nlm_bytes"], f"{t['tamanho_disco_data_nlm_bytes'] / (1024**3):.2f} GiB"),
    ]
    start_row = 4
    for idx, (k, v, obs) in enumerate(kpis):
        r_num = start_row + idx
        c1, c2, c3 = ws_res.cell(r_num, 1, k), ws_res.cell(r_num, 2, v), ws_res.cell(r_num, 3, obs)
        if idx == 0:
            for c in (c1, c2, c3):
                c.fill = HEADER_FILL
                c.font = HEADER_FONT
        else:
            c1.font = BOLD_FONT
            c2.number_format = "#,##0"
            c2.alignment = Alignment(horizontal="right")
            if idx % 2 == 0:
                for c in (c1, c2, c3):
                    c.fill = ZEBRA_FILL

    # Bloco funil por lote
    f_start = start_row + len(kpis) + 2
    lA = resumo["por_lote"].get("A_infectologia", {})
    lB = resumo["por_lote"].get("B_restante", {})
    funnel_rows = [
        ("Funil por Lote", "Lote A (Infecto)", "Lote B (Restante)", "Total"),
        ("No catálogo NLM", lA.get("total_catalogo", 0), lB.get("total_catalogo", 0), t["publicacoes_catalogadas"]),
        ("Selecionadas (pós-extração)", lA.get("sel_selecionado", 0), lB.get("sel_selecionado", 0), resumo["por_selecao"].get("selecionado", 0)),
        ("Extraídas com XML válido", lA.get("ext_concluido", 0) + lA.get("ext_concluido_com_avisos", 0), lB.get("ext_concluido", 0) + lB.get("ext_concluido_com_avisos", 0), resumo["por_extracao"].get("concluido", 0)),
        ("Obras aproveitadas (tokens > 0)", lA.get("obras_aproveitadas", 0), lB.get("obras_aproveitadas", 0), t["publicacoes_aproveitadas"]),
        ("Tokens líquidos BPE 32k", lA.get("tokens_liquidos", 0), lB.get("tokens_liquidos", 0), t["tokens_liquidos_bpe"]),
    ]
    for idx, row_vals in enumerate(funnel_rows):
        rn = f_start + idx
        for ci, val in enumerate(row_vals, 1):
            c = ws_res.cell(rn, ci, val)
            if idx == 0:
                c.fill = SUBHDR_FILL
                c.font = HEADER_FONT
            elif ci > 1:
                c.number_format = "#,##0"

    ws_res.column_dimensions["A"].width = 42
    ws_res.column_dimensions["B"].width = 22
    ws_res.column_dimensions["C"].width = 58
    ws_res.column_dimensions["D"].width = 20

    # ---------------- ABA 2: Agregações ----------------
    ws_agg = wb.create_sheet("Agregacoes")
    agg_sections = [
        ("Especialidade médica", resumo["por_especialidade"], True),
        ("Licença identificada", resumo["por_licenca"], True),
        ("Idioma", resumo["por_idioma"], True),
        ("Tipo de publicação", resumo["por_tipo"], False),
        ("Top 30 Editoras", dict(sorted(resumo["por_editora"].items(), key=lambda x: -x[1]["tokens_liquidos"])[:30]), False),
    ]
    cur_r = 1
    for title, mapping, has_cl in agg_sections:
        headers = [title, "Obras aproveitadas", "Tokens líquidos (BPE 32k)"] + (["Tokens cl100k_base"] if has_cl else [])
        for ci, h in enumerate(headers, 1):
            c = ws_agg.cell(cur_r, ci, h)
            c.fill = HEADER_FILL
            c.font = HEADER_FONT
        cur_r += 1
        for k, v in sorted(mapping.items(), key=lambda x: -x[1]["tokens_liquidos"]):
            ws_agg.cell(cur_r, 1, _clean_cell(k))
            c2 = ws_agg.cell(cur_r, 2, int(v.get("obras", 0)))
            c3 = ws_agg.cell(cur_r, 3, int(v.get("tokens_liquidos", 0)))
            c2.number_format = "#,##0"
            c3.number_format = "#,##0"
            if has_cl:
                c4 = ws_agg.cell(cur_r, 4, int(v.get("tokens_cl100k", 0)))
                c4.number_format = "#,##0"
            cur_r += 1
        cur_r += 1
    ws_agg.column_dimensions["A"].width = 54
    ws_agg.column_dimensions["B"].width = 20
    ws_agg.column_dimensions["C"].width = 24
    ws_agg.column_dimensions["D"].width = 22

    # ---------------- ABA 3: Focados em Infectologia ----------------
    ws_inf = wb.create_sheet("Focados Infectologia")
    inf_headers = [
        "NBK", "Lote", "Foco / Especialidade", "Licença", "Comercial OK", "Elegível Tradução",
        "Ano", "Capítulos", "Tokens BPE Líq.", "Tokens cl100k Líq.", "Editora", "Título", "Link NLM"
    ]
    ws_inf.append(inf_headers)
    for r in rows:
        tok = int(r.get("tokens_liquidos") or 0)
        if tok <= 0:
            continue
        tit = r.get("titulo") or ""
        is_inf_focus = (r.get("lote") == "A_infectologia") or bool(TITLE_INF_RE.search(tit))
        if not is_inf_focus:
            continue
        lic = r.get("licenca_categoria") or "Licença desconhecida"
        ws_inf.append([
            r["nbk"],
            "Lote A" if r["lote"] == "A_infectologia" else "Lote B",
            r.get("especialidade") or "",
            lic,
            "Sim" if lic in LIC_COMERCIAL else "Não",
            "Sim" if int(r.get("elegivel_traducao") or 0) == 1 else "Não",
            r.get("ano") or "",
            int(r.get("n_capitulos") or 0),
            tok,
            int(r.get("tokens_cl100k_liquidos") or 0),
            _clean_cell(r.get("editora") or ""),
            _clean_cell(tit),
            f"{BOOKSHELF_BASE_URL}{r['nbk']}/",
        ])
    _style_table_sheet(
        ws_inf,
        col_widths={1: 13, 2: 9, 3: 24, 4: 20, 5: 13, 6: 16, 7: 8, 8: 11, 9: 16, 10: 16, 11: 34, 12: 64, 13: 42},
        int_cols={8, 9, 10},
        link_cols={13},
    )

    # ---------------- ABA 4: Livros e Tratados ----------------
    ws_bk = wb.create_sheet("Livros e Tratados")
    bk_headers = [
        "NBK", "Tipo", "Foco Infecto", "Especialidade", "Licença", "Comercial OK", "Elegível Tradução",
        "Ano", "Capítulos", "Tokens BPE Líq.", "Tokens cl100k Líq.", "Editora", "Título", "Link NLM"
    ]
    ws_bk.append(bk_headers)
    for r in rows:
        tok = int(r.get("tokens_liquidos") or 0)
        if tok <= 0:
            continue
        tp = r.get("tipo_publicacao") or "outro"
        n_cap = int(r.get("n_capitulos") or 0)
        if not (tp == "livro" or ((n_cap >= 5 or tok >= 250000) and tp != "revisao_sistematica_ats")):
            continue
        esp = r.get("especialidade") or "indefinido"
        tit = r.get("titulo") or ""
        lic = r.get("licenca_categoria") or "Licença desconhecida"
        is_inf = (r.get("lote") == "A_infectologia") or (esp in INFECTO_ESPS) or bool(TITLE_INF_RE.search(tit))
        ws_bk.append([
            r["nbk"],
            tp,
            "Sim" if is_inf else "Não",
            esp,
            lic,
            "Sim" if lic in LIC_COMERCIAL else "Não",
            "Sim" if int(r.get("elegivel_traducao") or 0) == 1 else "Não",
            r.get("ano") or "",
            n_cap,
            tok,
            int(r.get("tokens_cl100k_liquidos") or 0),
            _clean_cell(r.get("editora") or ""),
            _clean_cell(tit),
            f"{BOOKSHELF_BASE_URL}{r['nbk']}/",
        ])
    _style_table_sheet(
        ws_bk,
        col_widths={1: 13, 2: 18, 3: 12, 4: 26, 5: 20, 6: 13, 7: 16, 8: 8, 9: 11, 10: 16, 11: 16, 12: 34, 13: 64, 14: 42},
        int_cols={9, 10, 11},
        link_cols={14},
    )

    # ---------------- ABA 5: Catálogo Completo (9.778) ----------------
    ws_all = wb.create_sheet("Catalogo Completo")
    all_headers = [
        "NBK", "Lote", "Situação", "Tipo", "Ano", "Idioma", "Especialidade", "Licença",
        "Comercial OK", "Elegível Tradução", "Capítulos", "Seções Válidas", "Palavras Líq.",
        "Tokens Brutos BPE", "Tokens Líquidos BPE", "Tokens cl100k Líq.", "Editora", "Título", "Link NLM", "Motivo / Erro"
    ]
    ws_all.append(all_headers)
    for r in rows:
        lic = r.get("licenca_categoria") or "Licença desconhecida"
        sit = _classify_row_status(r)
        ws_all.append([
            r["nbk"],
            "Lote A" if r["lote"] == "A_infectologia" else "Lote B",
            sit,
            r.get("tipo_publicacao") or "",
            r.get("ano") or "",
            r.get("idioma") or "",
            r.get("especialidade") or "",
            lic,
            "Sim" if lic in LIC_COMERCIAL else "Não",
            "Sim" if int(r.get("elegivel_traducao") or 0) == 1 else "Não",
            int(r.get("n_capitulos") or 0),
            int(r.get("n_secoes_validas") or 0),
            int(r.get("n_palavras") or 0),
            int(r.get("tokens_brutos") or 0),
            int(r.get("tokens_liquidos") or 0),
            int(r.get("tokens_cl100k_liquidos") or 0),
            _clean_cell(r.get("editora") or ""),
            _clean_cell(r.get("titulo") or ""),
            f"{BOOKSHELF_BASE_URL}{r['nbk']}/",
            _clean_cell(r.get("erro") or r.get("motivo_selecao") or ""),
        ])
    _style_table_sheet(
        ws_all,
        col_widths={
            1: 13, 2: 9, 3: 15, 4: 20, 5: 8, 6: 10, 7: 26, 8: 20, 9: 13, 10: 16,
            11: 11, 12: 14, 13: 14, 14: 16, 15: 17, 16: 16, 17: 34, 18: 64, 19: 42, 20: 36,
        },
        int_cols={11, 12, 13, 14, 15, 16},
        link_cols={19},
    )

    tmp_xlsx = out_path.with_suffix(".xlsx.part")
    wb.save(tmp_xlsx)
    tmp_xlsx.replace(out_path)
    return out_path


if __name__ == "__main__":
    p = generate_xlsx()
    print(f"Planilha gerada: {p} ({p.stat().st_size:,} bytes)")

