"""Geração do relatório HTML interativo e offline (data/nlm/relatorio_nlm.html) a partir dos artefatos locais."""

import csv
import html
import json
import re
from pathlib import Path
from typing import Any

from nlm.config import BOOKSHELF_BASE_URL, MANIFEST_CSV, RELATORIO_HTML, RESUMO_JSON, ensure_dirs
from nlm.estado import get_conn

INFECTO_ESPS = {
    "Infectologia",
    "Medicina tropical",
    "Doenças negligenciadas",
    "Antimicrobianos",
    "Virologia",
    "Bacteriologia",
    "Micologia",
    "Parasitologia",
}
TITLE_INF_RE = re.compile(
    r"\b(?:infect|hiv|aids|tubercul|malaria|hepatit|sepsis|septic|meningit|mpox|monkeypox|covid|sars-cov|"
    r"influenza|ebola|marburg|dengue|chagas|leishman|syphilis|antimicrob|antibiotic|antiviral|antifungal|"
    r"antiretroviral|vaccine|immuniz|yellow fever|yellow book|travel health|tropical|microb|bacter|viral|virus|fungal|"
    r"parasit|candida|aspergill|schisto|leprosy|cholera|typhoid|zika|chikungunya|rabies|pneumonia|"
    r"staphylococc|streptococc|clostrid|herpes|std|sti|sexually transmitted|bovine tuberculosis)\b",
    re.I,
)


def _classify_row_status(r: dict[str, Any]) -> str:
    tok = int(r.get("tokens_liquidos") or 0)
    st_ext = r.get("estado_extracao") or ""
    st_sel = r.get("estado_selecao") or ""
    st_dedup = r.get("estado_dedup") or ""
    if tok > 0:
        return "aproveitado"
    if st_dedup == "duplicata_total":
        return "duplicata_total"
    if st_ext == "sem_xml_aproveitavel":
        return "sem_xml"
    if st_ext == "falha" or r.get("estado_transferencia") == "falha":
        return "falha"
    if st_sel in ("excluido_administrativo", "descartado_administrativo", "descartado_nao_medico"):
        return "excluido"
    if st_sel == "inconclusivo":
        return "inconclusivo"
    if st_ext in ("concluido", "concluido_com_avisos") and tok == 0:
        return "sem_texto_liquido"
    return "pendente"


def _load_manifest_rows() -> list[dict[str, Any]]:
    if MANIFEST_CSV.is_file():
        with MANIFEST_CSV.open("r", encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM publicacoes WHERE versao_corrente = 1 ORDER BY lote, nbk").fetchall()]


def generate_html_report(out_path: Path = RELATORIO_HTML) -> Path:
    """Lê resumo.json e manifesto.csv e gera o dashboard HTML autônomo offline."""
    ensure_dirs()
    if not RESUMO_JSON.is_file():
        raise FileNotFoundError(f"resumo.json não encontrado em {RESUMO_JSON}. Execute consolidação antes.")
    resumo = json.loads(RESUMO_JSON.read_text(encoding="utf-8"))
    manifest_rows = _load_manifest_rows()

    # Prepara array compacto de documentos para o explorador interativo
    docs_payload = []
    top30_candidates = []
    need_review_rows = []
    failed_rows = []

    for r in manifest_rows:
        nbk = r["nbk"]
        tit = (r.get("titulo") or "")[:180]
        ed = (r.get("editora") or "")[:90]
        ano = r.get("ano") or ""
        lang = r.get("idioma") or "desconhecido"
        esp = r.get("especialidade") or "indefinido"
        lic = r.get("licenca_categoria") or "Licença desconhecida"
        tp = r.get("tipo_publicacao") or "outro"
        lote = "Lote A" if r.get("lote") == "A_infectologia" else "Lote B"
        sit = _classify_row_status(r)
        tok_liq = int(r.get("tokens_liquidos") or 0)
        tok_cl = int(r.get("tokens_cl100k_liquidos") or 0)
        n_cap = int(r.get("n_capitulos") or 0)
        elig = int(r.get("elegivel_traducao") or 0)
        conflito = int(r.get("licenca_conflito") or 0)
        is_inf = 1 if (r.get("lote") == "A_infectologia" or esp in INFECTO_ESPS or bool(TITLE_INF_RE.search(tit))) else 0

        docs_payload.append([nbk, tit, ed, ano, lang, esp, lic, tp, lote, sit, tok_liq, tok_cl, n_cap, elig, is_inf])

        if tok_liq > 0:
            top30_candidates.append(
                {
                    "nbk": nbk,
                    "titulo": tit,
                    "editora": ed,
                    "ano": ano,
                    "idioma": lang,
                    "especialidade": esp,
                    "licenca": lic,
                    "lote": lote,
                    "n_capitulos": n_cap,
                    "tokens_bpe": tok_liq,
                    "tokens_cl100k": tok_cl,
                    "url": f"{BOOKSHELF_BASE_URL}{nbk}/",
                }
            )
        if (conflito == 1 or (sit == "aproveitado" and lic == "Licença desconhecida") or int(r.get("n_secoes_revisao") or 0) > 0) and len(need_review_rows) < 60:
            need_review_rows.append(
                {
                    "nbk": nbk,
                    "titulo": tit,
                    "licenca": lic,
                    "conflito": conflito,
                    "secoes_revisao": int(r.get("n_secoes_revisao") or 0),
                    "tokens_bpe": tok_liq,
                }
            )
        if sit in ("falha", "sem_xml") and len(failed_rows) < 100:
            failed_rows.append(
                {
                    "nbk": nbk,
                    "lote": lote,
                    "titulo": tit,
                    "sit": sit,
                    "erro": (r.get("erro") or "")[:140],
                }
            )

    top30 = sorted(top30_candidates, key=lambda x: -x["tokens_bpe"])[:30]

    # Contagens para a seção Livros e Tratados (inclui obras >= 5 capítulos ou >= 250k BPE, excluindo ATS)
    cnt_tipo_livro = 0
    tok_tipo_livro = 0
    cnt_extensas = 0
    tok_extensas = 0
    cnt_livros_infecto = 0
    tok_livros_infecto = 0
    for r in manifest_rows:
        tok_liq = int(r.get("tokens_liquidos") or 0)
        if tok_liq <= 0:
            continue
        tp = r.get("tipo_publicacao") or "outro"
        n_cap = int(r.get("n_capitulos") or 0)
        esp = r.get("especialidade") or "indefinido"
        tit = r.get("titulo") or ""
        if tp == "livro":
            cnt_tipo_livro += 1
            tok_tipo_livro += tok_liq
        is_bk = tp == "livro" or ((n_cap >= 5 or tok_liq >= 250000) and tp != "revisao_sistematica_ats")
        if is_bk:
            cnt_extensas += 1
            tok_extensas += tok_liq
            if r.get("lote") == "A_infectologia" or esp in INFECTO_ESPS or bool(TITLE_INF_RE.search(tit)):
                cnt_livros_infecto += 1
                tok_livros_infecto += tok_liq

    # Estado geral: concluído apenas se nenhuma publicação elegível estiver pendente de extração
    pendentes_baixar = sum(
        1
        for r in manifest_rows
        if r.get("estado_selecao") in ("selecionado", "elegivel") and r.get("estado_extracao") == "pendente"
    )
    inconc_rest = sum(1 for r in manifest_rows if r.get("estado_selecao") == "inconclusivo")
    estado_geral = "Concluído (todas as publicações elegíveis processadas)" if pendentes_baixar == 0 else f"Parcial ({pendentes_baixar} elegíveis pendentes)"

    data_bundle = {
        "resumo": resumo,
        "estado_geral": estado_geral,
        "pendentes_baixar": pendentes_baixar,
        "inconclusivos_restantes": inconc_rest,
        "top30": top30,
        "books_stats": {
            "tipo_livro_obras": cnt_tipo_livro,
            "tipo_livro_bpe": tok_tipo_livro,
            "extensas_obras": cnt_extensas,
            "extensas_bpe": tok_extensas,
            "infecto_obras": cnt_livros_infecto,
            "infecto_bpe": tok_livros_infecto,
        },
        "need_review": need_review_rows,
        "failed": failed_rows,
        "docs": docs_payload,
    }
    json_safe = json.dumps(data_bundle, ensure_ascii=False).replace("</", "<\\/")

    t = resumo["totais_gerais"]
    cat = resumo["catalogo"]

    html_doc = f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MedLab · Grupo 3 — Relatório de Coleta e Corpus NLM Bookshelf</title>
<style>
:root {{
  --bg: #f8fafc;
  --card: #ffffff;
  --ink: #0f172a;
  --muted: #64748b;
  --border: #e2e8f0;
  --primary: #0f4c81;
  --teal: #0e7490;
  --violet: #6d28d9;
  --ok: #047857;
  --warn: #b45309;
  --bad: #b91c1c;
}}
* {{ box-sizing: border-box; }}
code {{ overflow-wrap: anywhere; word-break: break-word; }}
body {{ margin: 0; font: 14.5px/1.52 system-ui, -apple-system, Segoe UI, Roboto, sans-serif; color: var(--ink); background: var(--bg); }}
header {{ background: linear-gradient(125deg, #0b132b, #1c2541 48%, #0e7490); color: #fff; padding: 30px 18px 26px; }}
.wrap {{ max-width: 1200px; margin: 0 auto; padding: 0 18px; width: 100%; }}
main.wrap {{ overflow-x: hidden; }}
.brand-row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }}
.badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #ffffff22; color: #e0f2fe; }}
.badge.status {{ background: #10b98133; color: #d1fae5; border: 1px solid #34d39955; }}
h1 {{ margin: 0 0 6px; font-size: 27px; letter-spacing: -0.02em; }}
header p {{ margin: 4px 0 0; color: #cbd5e1; max-width: 920px; }}
nav.top-nav {{ position: sticky; top: 0; z-index: 30; background: #ffffffeb; backdrop-filter: blur(8px); border-bottom: 1px solid var(--border); }}
nav.top-nav .wrap {{ display: flex; gap: 6px; overflow-x: auto; padding: 8px 18px; }}
nav.top-nav a {{ text-decoration: none; color: #334155; font-size: 13px; font-weight: 600; padding: 6px 11px; border-radius: 8px; white-space: nowrap; }}
nav.top-nav a:hover {{ background: #e0f2fe; color: #0369a1; }}
main {{ padding: 20px 18px 46px; }}
section {{ margin: 28px 0; scroll-margin-top: 56px; }}
h2 {{ font-size: 21px; margin: 0 0 12px; border-left: 6px solid var(--teal); padding-left: 10px; }}
h3 {{ font-size: 15.5px; margin: 0 0 8px; }}
h3 small {{ font-weight: 400; color: var(--muted); font-size: 12px; }}
.note-box {{ background: #ecfeff; border-left: 5px solid #06b6d4; padding: 12px 15px; border-radius: 8px; color: #155e75; margin: 12px 0; font-size: 13.5px; }}
.warn-box {{ background: #fffbeb; border-left: 5px solid #f59e0b; padding: 12px 15px; border-radius: 8px; color: #78350f; margin: 12px 0; font-size: 13.5px; }}
.kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 11px; margin: 12px 0; }}
.kpi {{ background: var(--card); border-radius: 11px; padding: 12px 14px; box-shadow: 0 1px 4px #0f172a12; border: 1px solid var(--border); min-width: 0; }}
.kv {{ font-size: 23px; font-weight: 800; color: var(--ink); line-height: 1.15; }}
.kt {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
.ks {{ font-size: 11.5px; color: #0e7490; margin-top: 2px; font-weight: 600; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(460px, 100%), 1fr)); gap: 14px; }}
.box {{ background: var(--card); border-radius: 11px; padding: 15px; box-shadow: 0 1px 4px #0f172a12; border: 1px solid var(--border); margin: 12px 0; overflow-x: auto; min-width: 0; max-width: 100%; }}
@media (max-width: 640px) {{
  .wrap {{ padding: 0 12px; }}
  h1 {{ font-size: 21px; }}
  .bar-row {{ grid-template-columns: 115px minmax(40px, 1fr) 92px; gap: 6px; font-size: 11.5px; }}
}}
.toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 10px 0; }}
.btn-group button {{ border: 1px solid var(--border); background: #fff; color: #334155; padding: 6px 12px; font-size: 13px; font-weight: 600; cursor: pointer; }}
.btn-group button:first-child {{ border-radius: 8px 0 0 8px; }}
.btn-group button:last-child {{ border-radius: 0 8px 8px 0; }}
.btn-group button.active {{ background: var(--teal); color: #fff; border-color: var(--teal); }}
.bar-row {{ display: grid; grid-template-columns: 185px 1fr 125px; gap: 8px; align-items: center; margin: 5px 0; font-size: 12.5px; }}
.bar-lbl {{ text-align: right; color: #1e293b; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.bar-track {{ background: #f1f5f9; border-radius: 5px; height: 16px; overflow: hidden; }}
.bar-fill {{ height: 100%; border-radius: 5px; transition: width 0.2s ease; }}
.bar-val {{ color: #475569; font-variant-numeric: tabular-nums; white-space: nowrap; font-size: 12px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 12.8px; }}
th, td {{ padding: 7px 8px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }}
th {{ background: #f1f5f9; font-weight: 700; color: #334155; white-space: nowrap; }}
th.sortable {{ cursor: pointer; user-select: none; }}
th.sortable:hover {{ background: #e2e8f0; }}
.pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
.p-ok {{ background: #dcfce7; color: #166534; }}
.p-warn {{ background: #fef3c7; color: #92400e; }}
.p-bad {{ background: #fee2e2; color: #991b1b; }}
.p-muted {{ background: #f1f5f9; color: #475569; }}
.p-blue {{ background: #e0f2fe; color: #075985; }}
.filters {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin-bottom: 12px; }}
.filters input, .filters select {{ width: 100%; padding: 7px 9px; border: 1px solid #cbd5e1; border-radius: 7px; font-size: 13px; background: #fff; }}
.pager {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-top: 10px; font-size: 13px; color: var(--muted); }}
.pager button {{ padding: 5px 11px; border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; cursor: pointer; }}
.pager button:disabled {{ opacity: 0.45; cursor: default; }}
footer {{ color: var(--muted); font-size: 12px; border-top: 1px solid var(--border); padding-top: 16px; margin-top: 32px; }}
</style>
</head>
<body>
<header>
  <div class="wrap">
    <div class="brand-row">
      <span class="badge">MedLab · Grupo 3</span>
      <span class="badge">Modelo Base Médico 1B · Pré-treino</span>
      <span class="badge status">{html.escape(estado_geral)}</span>
    </div>
    <h1>NLM Bookshelf (LitArch Open Access) — Auditoria Completa de Corpus</h1>
    <p>Catálogo de <b>{f"{cat.get('total_publicacoes', 0):,}".replace(",", ".")}</b> publicações ({html.escape(cat.get('baixado_utc', ''))}) · SHA-256 <code>{html.escape(cat.get('sha256', '')[:16])}…</code> · Tokenizador BPE 32k SES (<code>{html.escape(resumo['tokenizador']['sha256'][:12])}…</code>) + referência <code>cl100k_base</code>.</p>
  </div>
</header>

<nav class="top-nav">
  <div class="wrap">
    <a href="#visao-geral">Visão Geral</a>
    <a href="#composicao">Composição</a>
    <a href="#qualidade">Qualidade e Funil</a>
    <a href="#governanca">Governança</a>
    <a href="#traducao">Tradução</a>
    <a href="#top30">Top 30 Obras</a>
    <a href="#livros">Livros e Tratados</a>
    <a href="#explorador">Explorador de Documentos</a>
    <a href="#metodologia">Metodologia</a>
  </div>
</nav>

<main class="wrap">
  <div class="note-box">
    <b>Publicação vs. Capítulo vs. Seção:</b> Cada registro do catálogo (<code>NBK</code>) é uma <b>publicação</b> (livro, diretriz ou revisão). Livros completos são divididos em <b>capítulos</b> (arquivos ou <code>&lt;book-part&gt;</code>), e cada capítulo gera <b>seções</b> limpas gravadas uma única vez em <code>corpus_candidato.jsonl.gz</code> após deduplicação. Os totais abaixo refletem exclusivamente medições locais, sem extrapolar tokens traduzidos.
  </div>

  <section id="visao-geral">
    <h2>Visão Geral</h2>
    <div id="kpi-grid" class="kpis"></div>
  </section>

  <section id="composicao">
    <h2 style="border-color:var(--primary)">Composição do Dataset</h2>
    <div class="toolbar">
      <span>Métrica nos gráficos:</span>
      <div class="btn-group">
        <button id="btn-mode-tok" class="active" onclick="setChartMode('tok')">Tokens líquidos (BPE 32k)</button>
        <button id="btn-mode-obs" onclick="setChartMode('obras')">Publicações (obras)</button>
      </div>
      <span id="infecto-highlight" class="pill p-blue"></span>
    </div>
    <div class="grid">
      <div class="box"><h3>Especialidade médica <small>(prioridade infectologia e generalistas)</small></h3><div id="ch-esp"></div></div>
      <div class="box"><h3>Idioma <small>(declarado no XML vs. inferido)</small></h3><div id="ch-lang"></div></div>
      <div class="box"><h3>Licença identificada</h3><div id="ch-lic"></div></div>
      <div class="box"><h3>Tipo de publicação</h3><div id="ch-tipo"></div></div>
      <div class="box"><h3>Top 15 editoras</h3><div id="ch-pub"></div></div>
      <div class="box"><h3>Década / Período de publicação</h3><div id="ch-dec"></div></div>
    </div>
  </section>

  <section id="qualidade">
    <h2 style="border-color:var(--ok)">Qualidade do Corpus, Funil e Deduplicação</h2>
    <div class="grid">
      <div class="box">
        <h3>Funil de processamento (Lote A, Lote B e Total)</h3>
        <div id="tbl-funnel"></div>
      </div>
      <div class="box">
        <h3>Descartes, duplicatas e comparações externas</h3>
        <div id="tbl-dups"></div>
      </div>
    </div>
    <div class="box">
      <h3>Publicações com falha de acesso ou sem XML aproveitável <small>(amostra até 100 registros)</small></h3>
      <div id="tbl-failed"></div>
    </div>
  </section>

  <section id="governanca">
    <h2 style="border-color:var(--warn)">Governança de Licenças e Revisão</h2>
    <div id="gov-kpis" class="kpis"></div>
    <div class="box">
      <h3>Obras sinalizadas para revisão humana (conflito entre capítulos, licença desconhecida com texto ou trechos com flag PII/qualidade)</h3>
      <div id="tbl-review"></div>
    </div>
  </section>

  <section id="traducao">
    <h2 style="border-color:var(--violet)">Planejamento da Tradução (Inglês → Português)</h2>
    <div id="trad-kpis" class="kpis"></div>
    <div class="grid">
      <div class="box"><h3>Priorização do acervo em inglês elegível por licença</h3><div id="tbl-trad-prio"></div></div>
      <div class="box">
        <h3>Nota sobre estimativa de processamento local</h3>
        <p id="trad-note" style="margin:6px 0;color:#334155"></p>
      </div>
    </div>
  </section>

  <section id="top30">
    <h2>Ranking das 30 Maiores Obras por Tokens Líquidos</h2>
    <div class="box" id="tbl-top30"></div>
  </section>

  <section id="livros">
    <h2 style="border-color:var(--primary)">Livros, Tratados e Enciclopédias na Base (<span id="bk-total-hdr">0</span> obras)</h2>
    <div id="livros-kpis" class="kpis"></div>
    <div class="warn-box">
      <b>Nota sobre cobertura de livros clássicos:</b> Títulos famosos da NLM Web como <i>StatPearls</i>, <i>Endotext</i>, <i>Baron's Medical Microbiology</i>, <i>Holland-Frei Cancer Medicine</i>, <i>Molecular Biology of the Cell</i> e <i>Janeway's Immunobiology</i> <b>não</b> integram o subconjunto FTP Open Access (<code>file_list.csv</code>) por restrição de direitos autorais e não constam na base. Todos os livros abaixo possuem texto completo extraído com link direto para a página oficial na NLM.
    </div>
    <div class="box">
      <h3>Catálogo completo de livros e obras extensas (&ge;5 capítulos ou &ge;250 mil tokens BPE, excl. revisões ATS)</h3>
      <div class="filters">
        <input id="bk-q" type="search" placeholder="Buscar livro por NBK, título ou editora...">
        <select id="bk-foco">
          <option value="">Todos os livros e tratados</option>
          <option value="infecto">Foco: Infectologia / Tropical / Micro / Antimicrob.</option>
          <option value="comercial_infecto">Infectologia + Licença Comercial</option>
          <option value="nao_infecto">Demais especialidades médicas</option>
        </select>
        <select id="bk-esp"><option value="">Todas as especialidades</option></select>
        <select id="bk-lic">
          <option value="">Todas as licenças</option>
          <option value="__comercial__">Licença comercial (CC0 / CC BY / CC BY-SA / DP)</option>
          <option value="__traducao__">Elegível p/ tradução (Comercial + CC BY-NC/SA)</option>
        </select>
        <select id="bk-tipo"><option value="">Todos os tipos</option></select>
      </div>
      <table>
        <thead>
          <tr>
            <th class="sortable" onclick="sortBooks(0)">NBK / Link ↕</th>
            <th class="sortable" onclick="sortBooks(7)">Tipo ↕</th>
            <th class="sortable" onclick="sortBooks(12)">Cap. ↕</th>
            <th class="sortable" onclick="sortBooks(3)">Ano ↕</th>
            <th class="sortable" onclick="sortBooks(5)">Especialidade ↕</th>
            <th class="sortable" onclick="sortBooks(6)">Licença ↕</th>
            <th class="sortable" onclick="sortBooks(10)">Tokens BPE ↕</th>
            <th class="sortable" onclick="sortBooks(2)">Editora ↕</th>
            <th class="sortable" onclick="sortBooks(1)">Título ↕</th>
          </tr>
        </thead>
        <tbody id="bk-tbody"></tbody>
      </table>
      <div class="pager">
        <div>
          <span id="bk-info"></span> · Linhas/pág:
          <select id="bk-psize" style="padding:3px 6px;border-radius:6px;border:1px solid #cbd5e1">
            <option value="25">25</option><option value="50">50</option><option value="100">100</option>
          </select>
        </div>
        <div>
          <button id="bk-prev" onclick="changeBookPage(-1)">Anterior</button>
          <span id="bk-pg-num" style="margin:0 8px">1</span>
          <button id="bk-next" onclick="changeBookPage(1)">Próxima</button>
        </div>
      </div>
    </div>
  </section>

  <section id="explorador">
    <h2>Explorador de Documentos (<span id="exp-count">0</span> registros)</h2>
    <div class="box">
      <div class="filters">
        <input id="f-q" type="search" placeholder="Buscar NBK, título ou editora...">
        <select id="f-lote"><option value="">Todos os lotes</option><option value="Lote A">Lote A (Infectologia)</option><option value="Lote B">Lote B (Restante)</option></select>
        <select id="f-tipo"><option value="">Todos os tipos</option><option value="__extensas__">Livros e tratados (&ge;5 cap.)</option></select>
        <select id="f-esp"><option value="">Todas as especialidades</option></select>
        <select id="f-lic"><option value="">Todas as licenças</option></select>
        <select id="f-lang"><option value="">Todos os idiomas</option></select>
        <select id="f-sit">
          <option value="">Todas as situações</option>
          <option value="aproveitado">Aproveitado</option>
          <option value="excluido">Excluído (não médico/admin)</option>
          <option value="inconclusivo">Inconclusivo</option>
          <option value="sem_xml">Sem XML aproveitável</option>
          <option value="falha">Falha transferência/XML</option>
          <option value="duplicata_total">Duplicata total</option>
          <option value="pendente">Pendente</option>
        </select>
      </div>
      <table>
        <thead>
          <tr>
            <th class="sortable" onclick="sortBy(0)">NBK ↕</th>
            <th class="sortable" onclick="sortBy(1)">Título ↕</th>
            <th class="sortable" onclick="sortBy(2)">Editora ↕</th>
            <th class="sortable" onclick="sortBy(3)">Ano ↕</th>
            <th class="sortable" onclick="sortBy(4)">Idioma ↕</th>
            <th class="sortable" onclick="sortBy(5)">Especialidade ↕</th>
            <th class="sortable" onclick="sortBy(6)">Licença ↕</th>
            <th class="sortable" onclick="sortBy(9)">Situação ↕</th>
            <th class="sortable" onclick="sortBy(10)">Tokens BPE ↕</th>
          </tr>
        </thead>
        <tbody id="exp-tbody"></tbody>
      </table>
      <div class="pager">
        <div>
          <span id="exp-info"></span> · Linhas/pág:
          <select id="f-psize" style="padding:3px 6px;border-radius:6px;border:1px solid #cbd5e1">
            <option value="25">25</option><option value="50">50</option><option value="100">100</option>
          </select>
        </div>
        <div>
          <button id="pg-prev" onclick="changePage(-1)">Anterior</button>
          <span id="pg-num" style="margin:0 8px">1</span>
          <button id="pg-next" onclick="changePage(1)">Próxima</button>
        </div>
      </div>
    </div>
  </section>

  <section id="metodologia">
    <h2>Metodologia, Custos e Limitações</h2>
    <div class="box" id="box-metodologia"></div>
  </section>

  <footer>
    MedLab · Grupo 3 · Gerado offline em {html.escape(resumo.get('gerado_utc', ''))} a partir de <code>data/nlm/resumo.json</code> e <code>data/nlm/manifesto.csv</code>.
  </footer>
</main>

<script id="nlm-data" type="application/json">{json_safe}</script>
<script>
const D = JSON.parse(document.getElementById('nlm-data').textContent);
const R = D.resumo;
const T = R.totais_gerais;
let chartMode = 'tok';
let sortCol = 10;
let sortAsc = false;
let curPage = 1;
let filteredDocs = D.docs.slice();

const fmt = (n, d=0) => Number(n || 0).toLocaleString('pt-BR', {{minimumFractionDigits: d, maximumFractionDigits: d}});
const fmtM = (n) => n >= 1e6 ? fmt(n/1e6, 2) + ' M' : (n >= 1e3 ? fmt(n/1e3, 1) + ' k' : fmt(n));
const fmtBytes = (b) => b >= 1024**3 ? fmt(b/1024**3, 2) + ' GiB' : fmt(b/1024**2, 1) + ' MiB';
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));

function kpiCard(val, title, sub='') {{
  return `<div class="kpi"><div class="kv">${{esc(val)}}</div><div class="kt">${{esc(title)}}</div>${{sub ? `<div class="ks">${{esc(sub)}}</div>` : ''}}</div>`;
}}

function renderKPIs() {{
  const tempoTotal = (T.tempo_download_extracao_s || 0) + (T.tempo_consolidacao_s || 0);
  const pctInf = T.tokens_liquidos_bpe > 0 ? (T.infectologia_tokens_bpe * 100 / T.tokens_liquidos_bpe) : 0;
  document.getElementById('kpi-grid').innerHTML = [
    kpiCard(fmt(T.publicacoes_catalogadas), 'Publicações no catálogo', `Lote A: ${{fmt(R.catalogo.lote_a_inicial)}} · Lote B: ${{fmt(R.catalogo.lote_b_restante)}}`),
    kpiCard(fmt(T.publicacoes_baixadas), 'Publicações baixadas', fmtBytes(T.bytes_transferidos_tar) + ' transferidos'),
    kpiCard(fmt(T.publicacoes_aproveitadas), 'Obras aproveitadas', fmt(T.taxa_aproveitamento_obras_pct, 1) + '% das baixadas'),
    kpiCard(fmt(T.capitulos_extraidos), 'Capítulos extraídos', fmt(T.secoes_corpus_liquido) + ' seções únicas finais'),
    kpiCard(fmtM(T.palavras_liquidas), 'Palavras líquidas', fmt(T.palavras_liquidas) + ' palavras'),
    kpiCard(fmtM(T.tokens_brutos_bpe), 'Tokens brutos (BPE 32k)', fmtM(T.tokens_brutos_cl100k) + ' em cl100k_base'),
    kpiCard(fmtM(T.tokens_liquidos_bpe), 'Tokens líquidos BPE (sem EOS)', fmtM(T.tokens_liquidos_bpe_com_eos) + ' com <eos> · ' + fmtM(T.tokens_liquidos_cl100k) + ' cl100k'),
    kpiCard(fmtM(T.infectologia_tokens_bpe), 'Infectologia (BPE 32k)', `${{fmt(T.infectologia_obras)}} obras · ${{fmt(pctInf, 1)}}% dos tokens`),
    kpiCard(fmtBytes(T.tamanho_disco_data_nlm_bytes), 'Espaço em data/nlm/', `Proc. total: ${{fmt(tempoTotal, 0)}} s`),
  ].join('');
  document.getElementById('infecto-highlight').textContent = `Infectologia: ${{fmt(T.infectologia_obras)}} obras · ${{fmtM(T.infectologia_tokens_bpe)}} tokens BPE (${{fmtM(T.infectologia_tokens_cl100k)}} cl100k)`;
}}

function renderBars(elId, entries, color, maxItems=18) {{
  const sorted = entries.slice().sort((a,b) => b.val - a.val);
  let items = sorted.slice(0, maxItems);
  if (sorted.length > maxItems) {{
    const rest = sorted.slice(maxItems).reduce((acc, x) => acc + x.val, 0);
    if (rest > 0) items.push({{label: `Demais (${{sorted.length - maxItems}})`, val: rest, hint: ''}});
  }}
  const vmax = Math.max(1, ...items.map(x => x.val));
  const total = Math.max(1, sorted.reduce((a, b) => a + b.val, 0));
  document.getElementById(elId).innerHTML = items.map(it => {{
    const pctW = (it.val * 100 / vmax).toFixed(1);
    const pctT = (it.val * 100 / total).toFixed(1);
    const vtxt = chartMode === 'tok' ? `${{fmtM(it.val)}} (${{pctT}}%)` : `${{fmt(it.val)}} (${{pctT}}%)`;
    return `<div class="bar-row" title="${{esc(it.label)}}: ${{fmt(it.val)}} ${{it.hint || ''}}">
      <div class="bar-lbl">${{esc(it.label)}}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${{pctW}}%;background:${{color}}"></div></div>
      <div class="bar-val">${{esc(vtxt)}}</div>
    </div>`;
  }}).join('') || '<p style="color:#64748b;font-size:13px">Sem registros nesta categoria.</p>';
}}

function renderAllCharts() {{
  const key = chartMode === 'tok' ? 'tokens_liquidos' : 'obras';
  const toArr = (obj) => Object.entries(obj || {{}}).map(([k, v]) => ({{label: k, val: v[key] || 0, hint: v.declarado !== undefined ? `(decl:${{v.declarado}}, inf:${{v.inferido}})` : ''}}));
  renderBars('ch-esp', toArr(R.por_especialidade), '#0f4c81', 20);
  renderBars('ch-lang', toArr(R.por_idioma), '#0e7490', 12);
  renderBars('ch-lic', toArr(R.por_licenca), '#6d28d9', 12);
  renderBars('ch-tipo', toArr(R.por_tipo), '#047857', 12);
  renderBars('ch-pub', toArr(R.por_editora), '#1d4ed8', 15);

  const decMap = {{}};
  for (const [yr, v] of Object.entries(R.por_ano || {{}})) {{
    const n = parseInt(yr, 10);
    const dec = isNaN(n) ? 'Sem ano' : `${{Math.floor(n / 10) * 10}}s`;
    decMap[dec] = (decMap[dec] || 0) + (v[key] || 0);
  }}
  const decEntries = Object.entries(decMap).map(([k, v]) => ({{label: k, val: v}})).sort((a,b) => b.val - a.val);
  renderBars('ch-dec', decEntries, '#b45309', 12);
}}

function setChartMode(m) {{
  chartMode = m;
  document.getElementById('btn-mode-tok').classList.toggle('active', m === 'tok');
  document.getElementById('btn-mode-obs').classList.toggle('active', m === 'obras');
  renderAllCharts();
}}

function renderQuality() {{
  const lA = R.por_lote.A_infectologia || {{}};
  const lB = R.por_lote.B_restante || {{}};
  const sum = (k) => (lA[k] || 0) + (lB[k] || 0);
  document.getElementById('tbl-funnel').innerHTML = `<table>
    <thead><tr><th>Etapa do funil</th><th>Lote A (Infecto)</th><th>Lote B (Restante)</th><th>Total</th></tr></thead>
    <tbody>
      <tr><td>No catálogo NLM</td><td>${{fmt(lA.total_catalogo)}}</td><td>${{fmt(lB.total_catalogo)}}</td><td><b>${{fmt(T.publicacoes_catalogadas)}}</b></td></tr>
      <tr><td>Selecionadas / elegíveis</td><td>${{fmt(lA.sel_selecionado)}}</td><td>${{fmt((lB.sel_selecionado||0) + (lB.sel_elegivel||0))}}</td><td><b>${{fmt(R.por_selecao.selecionado || 0)}}</b></td></tr>
      <tr><td>Extraídas com XML válido</td><td>${{fmt((lA.ext_concluido||0)+(lA.ext_concluido_com_avisos||0))}}</td><td>${{fmt((lB.ext_concluido||0)+(lB.ext_concluido_com_avisos||0))}}</td><td><b>${{fmt((R.por_extracao.concluido||0)+(R.por_extracao.concluido_com_avisos||0))}}</b></td></tr>
      <tr><td>Obras aproveitadas (líquido &gt; 0)</td><td>${{fmt(lA.obras_aproveitadas)}}</td><td>${{fmt(lB.obras_aproveitadas)}}</td><td><b>${{fmt(T.publicacoes_aproveitadas)}}</b></td></tr>
      <tr><td>Tokens líquidos (BPE 32k)</td><td>${{fmtM(lA.tokens_liquidos)}}</td><td>${{fmtM(lB.tokens_liquidos)}}</td><td><b>${{fmtM(T.tokens_liquidos_bpe)}}</b></td></tr>
    </tbody></table>`;

  const d = R.descartes_e_duplicatas || {{}};
  const discRows = Object.entries(d.motivos_descarte_secoes || {{}}).map(([k, v]) => `<tr><td>Descarte seção: <code>${{esc(k)}}</code></td><td>${{fmt(v)}}</td></tr>`).join('');
  const dupRows = Object.entries(d.duplicatas || {{}}).map(([k, v]) => `<tr><td>Duplicata: <code>${{esc(k)}}</code></td><td>${{fmt(v)}}</td></tr>`).join('');
  const extComp = Object.entries((d.comparacoes_externas || {{}})).filter(([k]) => k !== 'hashes_externos_indexados').map(([k, v]) => `<tr><td>Base externa <code>${{esc(k)}}</code></td><td>${{v.disponivel ? '<span class="pill p-ok">Comparada</span>' : '<span class="pill p-muted">Indisponível localmente</span>'}}</td></tr>`).join('');
  document.getElementById('tbl-dups').innerHTML = `<table>
    <thead><tr><th>Evento / Comparação</th><th>Quantidade / Status</th></tr></thead>
    <tbody>
      <tr><td>Seções aprovadas no corpus</td><td><b>${{fmt(T.secoes_corpus_liquido)}}</b></td></tr>
      <tr><td>Seções isoladas em revisão</td><td><b>${{fmt(T.secoes_revisao)}}</b></td></tr>
      <tr><td>Aproveitamento de tokens (líquido/bruto)</td><td><b>${{fmt(T.taxa_aproveitamento_tokens_pct, 1)}}%</b></td></tr>
      ${{discRows}}${{dupRows}}${{extComp}}
    </tbody></table>`;

  document.getElementById('tbl-failed').innerHTML = D.failed.length ? `<table>
    <thead><tr><th>NBK</th><th>Lote</th><th>Situação</th><th>Título</th><th>Detalhe</th></tr></thead>
    <tbody>${{D.failed.map(x => `<tr><td><a href="https://www.ncbi.nlm.nih.gov/books/${{esc(x.nbk)}}/" target="_blank" rel="noopener">${{esc(x.nbk)}}</a></td><td>${{esc(x.lote)}}</td><td><span class="pill p-bad">${{esc(x.sit)}}</span></td><td>${{esc(x.titulo)}}</td><td>${{esc(x.erro)}}</td></tr>`).join('')}}</tbody></table>` : '<p style="color:#047857;font-size:13px">Nenhuma falha de extração ou XML ausente registrada.</p>';
}}

function renderGovernance() {{
  const g = R.governanca;
  document.getElementById('gov-kpis').innerHTML = [
    kpiCard(fmtM(g.comercial_bpe), 'Licença comercial declarada', 'Domínio público, CC0, CC BY, CC BY-SA'),
    kpiCard(fmtM(g.nao_comercial_bpe), 'Restrição não comercial (NC)', 'CC BY-NC, CC BY-NC-SA'),
    kpiCard(fmtM(g.sem_derivacao_ou_outras_bpe), 'Sem derivação / Outras', 'CC BY-ND / Outras licenças'),
    kpiCard(fmtM(g.desconhecida_ou_conflito_bpe), 'Pendente / Desconhecida', 'Exige revisão antes de redistribuição'),
    kpiCard(fmtM(g.elegivel_traducao_bpe), 'Elegíveis para tradução (BPE)', fmtM(g.elegivel_traducao_cl100k) + ' cl100k'),
  ].join('');

  document.getElementById('tbl-review').innerHTML = D.need_review.length ? `<table>
    <thead><tr><th>NBK</th><th>Título</th><th>Licença</th><th>Conflito capítulos</th><th>Seções revisão</th><th>Tokens BPE</th></tr></thead>
    <tbody>${{D.need_review.map(x => `<tr><td><a href="https://www.ncbi.nlm.nih.gov/books/${{esc(x.nbk)}}/" target="_blank" rel="noopener">${{esc(x.nbk)}}</a></td><td>${{esc(x.titulo)}}</td><td>${{esc(x.licenca)}}</td><td>${{x.conflito ? '<span class="pill p-warn">Sim</span>' : 'Não'}}</td><td>${{fmt(x.secoes_revisao)}}</td><td>${{fmt(x.tokens_bpe)}}</td></tr>`).join('')}}</tbody></table>` : '<p style="color:#047857;font-size:13px">Nenhuma obra aproveitada com conflito de licença ou pendência crítica.</p>';
}}

function renderTranslation() {{
  const pt = R.planejamento_traducao;
  document.getElementById('trad-kpis').innerHTML = [
    kpiCard(fmtM(pt.ingles_total_bpe), 'Inglês total (BPE)', fmtM(pt.ingles_total_cl100k) + ' cl100k'),
    kpiCard(fmtM(pt.ingles_elegivel_licenca_bpe), 'Inglês elegível p/ tradução', fmt(pt.ingles_elegivel_obras) + ' obras com licença compatível'),
    kpiCard(fmtM(pt.ingles_infectologia_bpe), 'Infectologia em inglês', 'Prioridade P1'),
    kpiCard(fmtM(pt.ingles_medicina_geral_bpe), 'Medicina geral em inglês', 'Prioridades P2/P3'),
  ].join('');
  const pb = pt.ingles_por_prioridade_bpe || {{}};
  const po = pt.ingles_por_prioridade_obras || {{}};
  document.getElementById('tbl-trad-prio').innerHTML = `<table>
    <thead><tr><th>Prioridade</th><th>Obras elegíveis</th><th>Tokens BPE</th></tr></thead>
    <tbody>${{Object.keys(pb).sort().map(k => `<tr><td><code>${{esc(k)}}</code></td><td>${{fmt(po[k] || 0)}}</td><td>${{fmt(pb[k])}}</td></tr>`).join('')}}</tbody></table>`;
  document.getElementById('trad-note').textContent = pt.nota_estimativa || '';
}}

function renderTop30() {{
  document.getElementById('tbl-top30').innerHTML = `<table>
    <thead><tr><th>#</th><th>NBK</th><th>Título</th><th>Editora</th><th>Ano</th><th>Esp.</th><th>Licença</th><th>Cap.</th><th>Tokens BPE</th><th>Tokens cl100k</th></tr></thead>
    <tbody>${{D.top30.map((x, i) => `<tr><td>${{i+1}}</td><td><a href="${{esc(x.url)}}" target="_blank" rel="noopener">${{esc(x.nbk)}}</a></td><td>${{esc(x.titulo)}}</td><td>${{esc(x.editora)}}</td><td>${{esc(x.ano)}}</td><td>${{esc(x.especialidade)}}</td><td>${{esc(x.licenca)}}</td><td>${{fmt(x.n_capitulos)}}</td><td><b>${{fmt(x.tokens_bpe)}}</b></td><td>${{fmt(x.tokens_cl100k)}}</td></tr>`).join('')}}</tbody></table>`;
}}

const LIC_COMERCIAL = new Set(['Domínio público', 'CC0', 'CC BY', 'CC BY-SA']);
const ALL_BOOKS = D.docs.filter(r => r[9] === 'aproveitado' && (r[7] === 'livro' || ((r[12] >= 5 || r[10] >= 250000) && r[7] !== 'revisao_sistematica_ats')));
let filteredBooks = ALL_BOOKS.slice();
let bkSortCol = 10;
let bkSortAsc = false;
let bkCurPage = 1;

function renderBooks() {{
  const bs = D.books_stats || {{}};
  document.getElementById('bk-total-hdr').textContent = fmt(ALL_BOOKS.length);
  document.getElementById('livros-kpis').innerHTML = [
    kpiCard(fmt(bs.tipo_livro_obras), 'Classificados como livro', fmtM(bs.tipo_livro_bpe) + ' tokens BPE líquidos'),
    kpiCard(fmt(bs.extensas_obras), 'Livros e tratados (>=5 cap.)', fmtM(bs.extensas_bpe) + ' BPE (excl. ATS)'),
    kpiCard(fmt(bs.infecto_obras), 'Com foco em Infectologia/afins', fmtM(bs.infecto_bpe) + ' tokens BPE líquidos'),
  ].join('');
  const addBkOpts = (selId, idx) => {{
    const vals = [...new Set(ALL_BOOKS.map(r => r[idx]).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'pt-BR'));
    const sel = document.getElementById(selId);
    for (const v of vals) {{
      const o = document.createElement('option');
      o.value = v; o.textContent = v;
      sel.appendChild(o);
    }}
  }};
  addBkOpts('bk-esp', 5);
  addBkOpts('bk-lic', 6);
  addBkOpts('bk-tipo', 7);
  for (const id of ['bk-q', 'bk-foco', 'bk-esp', 'bk-lic', 'bk-tipo', 'bk-psize']) {{
    document.getElementById(id).addEventListener(id === 'bk-q' ? 'input' : 'change', () => {{ bkCurPage = 1; applyBookFilters(); }});
  }}
  applyBookFilters();
}}

function sortBooks(col) {{
  if (bkSortCol === col) bkSortAsc = !bkSortAsc;
  else {{ bkSortCol = col; bkSortAsc = (col !== 10 && col !== 12); }}
  applyBookFilters();
}}

function changeBookPage(delta) {{
  bkCurPage += delta;
  renderBookPage();
}}

function applyBookFilters() {{
  const q = document.getElementById('bk-q').value.trim().toLowerCase();
  const foco = document.getElementById('bk-foco').value;
  const esp = document.getElementById('bk-esp').value;
  const lic = document.getElementById('bk-lic').value;
  const tp = document.getElementById('bk-tipo').value;

  filteredBooks = ALL_BOOKS.filter(r => {{
    if (foco === 'infecto' && r[14] !== 1) return false;
    if (foco === 'comercial_infecto' && !(r[14] === 1 && LIC_COMERCIAL.has(r[6]))) return false;
    if (foco === 'nao_infecto' && r[14] === 1) return false;
    if (esp && r[5] !== esp) return false;
    if (lic === '__comercial__') {{
      if (!LIC_COMERCIAL.has(r[6])) return false;
    }} else if (lic === '__traducao__') {{
      if (r[13] !== 1) return false;
    }} else if (lic && r[6] !== lic) return false;
    if (tp && r[7] !== tp) return false;
    if (q && !(r[0].toLowerCase().includes(q) || r[1].toLowerCase().includes(q) || r[2].toLowerCase().includes(q))) return false;
    return true;
  }});

  filteredBooks.sort((a, b) => {{
    const va = a[bkSortCol], vb = b[bkSortCol];
    const cmp = (typeof va === 'number' && typeof vb === 'number') ? (va - vb) : String(va).localeCompare(String(vb), 'pt-BR');
    return bkSortAsc ? cmp : -cmp;
  }});
  renderBookPage();
}}

function renderBookPage() {{
  const psize = parseInt(document.getElementById('bk-psize').value, 10) || 25;
  const maxPage = Math.max(1, Math.ceil(filteredBooks.length / psize));
  bkCurPage = Math.max(1, Math.min(bkCurPage, maxPage));
  const slice = filteredBooks.slice((bkCurPage - 1) * psize, bkCurPage * psize);
  const totBpe = filteredBooks.reduce((acc, r) => acc + r[10], 0);

  document.getElementById('bk-info').textContent = `${{fmt(filteredBooks.length)}} livros filtrados · ${{fmtM(totBpe)}} BPE`;
  document.getElementById('bk-pg-num').textContent = `${{bkCurPage}} / ${{maxPage}}`;
  document.getElementById('bk-prev').disabled = bkCurPage <= 1;
  document.getElementById('bk-next').disabled = bkCurPage >= maxPage;

  document.getElementById('bk-tbody').innerHTML = slice.map(r => `<tr>
    <td style="white-space:nowrap"><a href="https://www.ncbi.nlm.nih.gov/books/${{esc(r[0])}}/" target="_blank" rel="noopener"><b>${{esc(r[0])}}</b> ↗</a>${{r[14] === 1 ? '<br><span class="pill p-blue">infecto</span>' : ''}}</td>
    <td><code>${{esc(r[7])}}</code></td>
    <td>${{fmt(r[12])}}</td>
    <td>${{esc(r[3])}}</td>
    <td>${{esc(r[5])}}</td>
    <td>${{esc(r[6])}}</td>
    <td><b>${{fmt(r[10])}}</b></td>
    <td>${{esc(r[2])}}</td>
    <td><a href="https://www.ncbi.nlm.nih.gov/books/${{esc(r[0])}}/" target="_blank" rel="noopener" style="color:inherit;text-decoration:none;border-bottom:1px dotted #94a3b8">${{esc(r[1])}}</a></td>
  </tr>`).join('');
}}

function populateFilters() {{
  const addOpts = (selId, idx) => {{
    const vals = [...new Set(D.docs.map(r => r[idx]).filter(Boolean))].sort();
    const sel = document.getElementById(selId);
    for (const v of vals) {{
      const o = document.createElement('option');
      o.value = v; o.textContent = v;
      sel.appendChild(o);
    }}
  }};
  addOpts('f-tipo', 7);
  addOpts('f-esp', 5);
  addOpts('f-lic', 6);
  addOpts('f-lang', 4);
  for (const id of ['f-q','f-lote','f-tipo','f-esp','f-lic','f-lang','f-sit','f-psize']) {{
    document.getElementById(id).addEventListener(id === 'f-q' ? 'input' : 'change', () => {{ curPage = 1; applyFilters(); }});
  }}
}}

function sortBy(col) {{
  if (sortCol === col) sortAsc = !sortAsc;
  else {{ sortCol = col; sortAsc = (col <= 6); }}
  applyFilters();
}}

function applyFilters() {{
  const q = document.getElementById('f-q').value.trim().toLowerCase();
  const lote = document.getElementById('f-lote').value;
  const tipo = document.getElementById('f-tipo').value;
  const esp = document.getElementById('f-esp').value;
  const lic = document.getElementById('f-lic').value;
  const lang = document.getElementById('f-lang').value;
  const sit = document.getElementById('f-sit').value;

  filteredDocs = D.docs.filter(r => {{
    if (lote && r[8] !== lote) return false;
    if (tipo === '__extensas__') {{
      if (!(r[7] === 'livro' || ((r[12] >= 5 || r[10] >= 250000) && r[7] !== 'revisao_sistematica_ats'))) return false;
    }} else if (tipo && r[7] !== tipo) return false;
    if (esp && r[5] !== esp) return false;
    if (lic && r[6] !== lic) return false;
    if (lang && r[4] !== lang) return false;
    if (sit && r[9] !== sit) return false;
    if (q && !(r[0].toLowerCase().includes(q) || r[1].toLowerCase().includes(q) || r[2].toLowerCase().includes(q))) return false;
    return true;
  }});

  filteredDocs.sort((a, b) => {{
    const va = a[sortCol], vb = b[sortCol];
    const cmp = (typeof va === 'number' && typeof vb === 'number') ? (va - vb) : String(va).localeCompare(String(vb), 'pt-BR');
    return sortAsc ? cmp : -cmp;
  }});
  renderExplorerPage();
}}

function changePage(delta) {{
  curPage += delta;
  renderExplorerPage();
}}

function sitBadge(sit) {{
  if (sit === 'aproveitado') return '<span class="pill p-ok">aproveitado</span>';
  if (sit === 'excluido' || sit === 'inconclusivo') return `<span class="pill p-muted">${{esc(sit)}}</span>`;
  if (sit === 'falha' || sit === 'sem_xml') return `<span class="pill p-bad">${{esc(sit)}}</span>`;
  return `<span class="pill p-warn">${{esc(sit)}}</span>`;
}}

function renderExplorerPage() {{
  const psize = parseInt(document.getElementById('f-psize').value, 10) || 25;
  const maxPage = Math.max(1, Math.ceil(filteredDocs.length / psize));
  curPage = Math.max(1, Math.min(curPage, maxPage));
  const slice = filteredDocs.slice((curPage - 1) * psize, curPage * psize);

  document.getElementById('exp-count').textContent = fmt(D.docs.length);
  document.getElementById('exp-info').textContent = `Exibindo ${{fmt(filteredDocs.length)}} registros filtrados`;
  document.getElementById('pg-num').textContent = `${{curPage}} / ${{maxPage}}`;
  document.getElementById('pg-prev').disabled = curPage <= 1;
  document.getElementById('pg-next').disabled = curPage >= maxPage;

  document.getElementById('exp-tbody').innerHTML = slice.map(r => `<tr>
    <td><a href="https://www.ncbi.nlm.nih.gov/books/${{esc(r[0])}}/" target="_blank" rel="noopener">${{esc(r[0])}}</a><br><small style="color:#64748b">${{esc(r[8])}}</small></td>
    <td>${{esc(r[1])}}</td>
    <td>${{esc(r[2])}}</td>
    <td>${{esc(r[3])}}</td>
    <td>${{esc(r[4])}}</td>
    <td>${{esc(r[5])}}</td>
    <td>${{esc(r[6])}}</td>
    <td>${{sitBadge(r[9])}}</td>
    <td><b>${{fmt(r[10])}}</b></td>
  </tr>`).join('');
}}

function renderMetodologia() {{
  const tok = R.tokenizador;
  document.getElementById('box-metodologia').innerHTML = `
    <p><b>Política de tokenização:</b> ${{esc(tok.politica)}} Arquivo: <code>${{esc(tok.arquivo)}}</code> (SHA-256 <code>${{esc(tok.sha256)}}</code>).</p>
    <p><b>Deduplicação:</b> Hashing SHA-256 em disco por seção e parágrafo (preservando dígitos, doses e edições numéricas) com índice interno NLM e cruzamento contra <code>pcdt_processado</code> e <code>ses_processado</code>.</p>
    <p><b>Limitações:</b> Sem OCR em pacotes exclusivamente PDF sem XML aproveitável; acesso aberto no FTP não implica autorização automática de tradução quando a licença for ND, conflitante ou desconhecida; texto de tabelas complexas e referências bibliográficas é separado para preservar qualidade de pré-treino.</p>`;
}}

renderKPIs();
renderAllCharts();
renderQuality();
renderGovernance();
renderTranslation();
renderTop30();
renderBooks();
populateFilters();
applyFilters();
renderMetodologia();
</script>
</body>
</html>
"""
    tmp_out = out_path.with_suffix(".html.part")
    tmp_out.write_text(html_doc, encoding="utf-8")
    tmp_out.replace(out_path)
    return out_path

