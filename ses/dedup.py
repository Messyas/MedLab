"""Cruzamento com bases federais/Messyas e deduplicação multinível."""

import csv
import hashlib
import heapq
import json
import re
from collections import defaultdict
from pathlib import Path

import pymupdf
import tiktoken
import xxhash

from ses.config import (
    DATA_ROOT,
    FEDERAL_CORPUS_PATH,
    FEDERAL_INV_PATH,
    FEDERAL_RAW_DIR,
    LOCAL_RUN_UNITS_DIR,
    MESSYAS_HF_DATASET,
)
from ses.extract import EXTRACTED_DIR
from ses.state import StateStore

FED_INDEX_CACHE = DATA_ROOT / "federal_index.json"


def _norm(text: str) -> str:
    return " ".join((text or "").casefold().split())


def _five_grams(text: str) -> set[int]:
    words = _norm(text).split()
    if len(words) < 5:
        return set()
    return {hash(tuple(words[i : i + 5])) & 0xFFFFFFFFFFFFFFFF for i in range(len(words) - 4)}


def _stable_five_grams(text: str) -> set[int]:
    """Shingles determinísticos de 64 bits via xxhash."""
    words = _norm(text).split()
    if len(words) < 5:
        return set()
    xxh = xxhash.xxh64_intdigest
    return {xxh(" ".join(words[i : i + 5])) for i in range(len(words) - 4)}


def _sample_shingles(grams: set[int], max_keys: int = 120) -> list[int]:
    """Retorna os menores k hashes (esboço MinHash bottom-k determinístico)."""
    if not grams:
        return []
    if len(grams) <= max_keys:
        return list(grams)
    return heapq.nsmallest(max_keys, grams)


def _title_tokens(title: str) -> set[str]:
    stop = {"de", "da", "do", "das", "dos", "e", "em", "para", "no", "na", "os", "as", "o", "a", "com", "sobre", "por", "estado", "secretaria", "saude"}
    words = re.findall(r"[a-zà-ÿ0-9]+", (title or "").lower())
    return {w for w in words if len(w) > 2 and w not in stop}


def build_or_load_federal_index() -> dict:
    """Constrói índice de referência federal (PCDT geral, corpus Messyas, Conitec local)."""
    if FED_INDEX_CACHE.is_file():
        try:
            cached = json.loads(FED_INDEX_CACHE.read_text(encoding="utf-8"))
            if cached.get("version") == 3:
                return cached
        except Exception:
            pass
    print("Construindo índice de referência federal (pcdt_geral + Messyas + local)...", flush=True)

    fed_docs = []
    fed_sha256: dict[str, str] = {}
    fed_urls: dict[str, str] = {}

    # 1) data/pcdt_geral/inventario.csv + todos os PDFs (inclui ZZ - Livros)
    inv_map: dict[str, dict] = {}
    if FEDERAL_INV_PATH.is_file():
        with FEDERAL_INV_PATH.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("sha256"):
                    fed_sha256[row["sha256"]] = f"pcdt_geral:{row['titulo']}"
                if row.get("url"):
                    fed_urls[row["url"]] = f"pcdt_geral:{row['titulo']}"
                if row.get("url_final"):
                    fed_urls[row["url_final"]] = f"pcdt_geral:{row['titulo']}"
                if row.get("arquivo"):
                    inv_map[Path(row["arquivo"]).as_posix()] = row

    if FEDERAL_RAW_DIR.is_dir():
        for pdf_path in sorted(FEDERAL_RAW_DIR.glob("*/*.pdf")):
            raw_bytes = pdf_path.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            rel = pdf_path.relative_to(FEDERAL_RAW_DIR).as_posix()
            meta = inv_map.get(pdf_path.as_posix(), {})
            title = meta.get("titulo") or pdf_path.stem
            fed_sha256[sha] = f"pcdt_geral:{rel}"
            try:
                with pymupdf.open(pdf_path) as doc:
                    txt = "\n".join(p.get_text("text", sort=True) for p in doc)
            except Exception:
                txt = ""
            grams = _stable_five_grams(txt)
            fed_docs.append(
                {
                    "ref": f"pcdt_geral:{rel}",
                    "titulo": title,
                    "base": "pcdt_geral_federal",
                    "sha256": sha,
                    "num_grams": len(grams),
                    "sample_grams": _sample_shingles(grams, max_keys=600),
                }
            )

    # 2) Unidades locais do MedLab (pcdt + conitec_bulas)
    local_units_info = []
    for sub in ("pcdt/documents.*.jsonl", "conitec_bulas/conitec.*.jsonl"):
        for jsonl_p in sorted(LOCAL_RUN_UNITS_DIR.glob(sub)):
            by_src: dict[str, dict] = {}
            with jsonl_p.open(encoding="utf-8") as fh:
                for line in fh:
                    row = json.loads(line)
                    src = row.get("source") or "desconhecido"
                    d = by_src.setdefault(src, {"texts": [], "url": row.get("source_url", ""), "sha": row.get("document_sha256", "")})
                    d["texts"].append(row.get("text", ""))
            for src, info in by_src.items():
                if info["sha"]:
                    fed_sha256.setdefault(info["sha"], f"medlab_local:{src}")
                if info["url"]:
                    fed_urls.setdefault(info["url"], f"medlab_local:{src}")
                grams = _stable_five_grams("\n".join(info["texts"]))
                if grams:
                    fed_docs.append(
                        {
                            "ref": f"medlab_local:{src}",
                            "titulo": src,
                            "base": "conitec_local" if "conitec" in jsonl_p.as_posix() else "pcdt_local",
                            "sha256": info["sha"],
                            "num_grams": len(grams),
                            "sample_grams": _sample_shingles(grams, max_keys=600),
                        }
                    )
            local_units_info.append({"arquivo": jsonl_p.as_posix(), "documentos": len(by_src)})

    # 3) Hash do corpus processado (idêntico ao corpus público do Messyas no HF)
    messyas_sha = "desconhecido"
    if FEDERAL_CORPUS_PATH.is_file():
        messyas_sha = hashlib.sha256(FEDERAL_CORPUS_PATH.read_bytes()).hexdigest()

    index = {
        "version": 3,
        "bases_comparadas": {
            "pcdt_geral_pdfs": len(list(FEDERAL_RAW_DIR.glob("*/*.pdf"))) if FEDERAL_RAW_DIR.is_dir() else 0,
            "pcdt_processado_sha256": messyas_sha,
            "messyas_hf_dataset": MESSYAS_HF_DATASET,
            "messyas_pcdt_geral_sha256_identico": messyas_sha == "f771af6f406cddec799c521d572035eeb295e4173f2f36db2ad96d0c4ed2696c",
            "local_run_units": local_units_info,
            "eduardo_frente_br": "verificado_nao_acessivel_publicamente",
        },
        "fed_sha256": fed_sha256,
        "fed_urls": fed_urls,
        "fed_docs": fed_docs,
    }
    FED_INDEX_CACHE.parent.mkdir(parents=True, exist_ok=True)
    FED_INDEX_CACHE.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    return index


def _load_federal_page_hashes() -> set[str]:
    hashes = set()
    if FEDERAL_CORPUS_PATH.is_file():
        with FEDERAL_CORPUS_PATH.open(encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                t = _norm(r.get("text", ""))
                if len(t) >= 120:
                    hashes.add(hashlib.sha256(t.encode("utf-8")).hexdigest())
    return hashes


def run_deduplication(store: StateStore) -> dict:
    """Executa cruzamento federal e deduplicação local, gerando corpus_candidato.jsonl."""
    fed_index = build_or_load_federal_index()
    fed_page_hashes = _load_federal_page_hashes()

    # Índice invertido dos shingles federais para busca rápida
    fed_inv_idx: dict[int, list[int]] = defaultdict(list)
    fed_docs = fed_index["fed_docs"]
    fed_titles = [_title_tokens(fd["titulo"]) for fd in fed_docs]
    for idx, fd in enumerate(fed_docs):
        for g in fd["sample_grams"]:
            fed_inv_idx[g].append(idx)

    docs = store.get_documents()
    loaded_texts: dict[str, dict] = {}
    doc_grams: dict[str, set[int]] = {}
    doc_norm_sha: dict[str, str] = {}
    print(f"Carregando textos e shingles de {len(docs)} documentos...", flush=True)

    for doc in docs:
        did = doc["doc_id"]
        if doc["estado_download"] not in ("baixado", "existente"):
            if doc["estado_download"] == "excluido_escopo":
                store.update_document(did, status_dedup="excluido_escopo", adiciona_texto_novo="nao")
            else:
                store.update_document(did, status_dedup="pendente", adiciona_texto_novo="desconhecido")
            continue

        if doc["tipo"] == "formulario_administrativo":
            store.update_document(
                did,
                status_dedup="material_administrativo",
                dedup_motivo="formulario_em_branco_inventario",
                adiciona_texto_novo="nao",
            )
            continue

        ext_path = EXTRACTED_DIR / f"{did}.json"
        if not ext_path.is_file():
            store.update_document(did, status_dedup="pendente", adiciona_texto_novo="desconhecido")
            continue

        payload = json.loads(ext_path.read_text(encoding="utf-8"))
        sections = payload.get("sections", [])
        full_text = "\n".join(s["text"] for s in sections)
        norm_full = _norm(full_text)
        if len(norm_full) < 120:
            store.update_document(
                did,
                status_dedup="sem_texto_util",
                dedup_motivo="texto_extraido_insuficiente",
                adiciona_texto_novo="nao",
            )
            continue

        loaded_texts[did] = payload
        doc_grams[did] = _stable_five_grams(full_text)
        doc_norm_sha[did] = hashlib.sha256(norm_full.encode("utf-8")).hexdigest()

    # Ordenação: obras completas/livros e documentos maiores primeiro (para detectar capítulos dentro de livros)
    rel_priority = {"obra_completa": 0, "volume": 1, "documento_isolado": 2, "edicao_anterior": 3, "suplemento": 4, "capitulo": 5, "errata": 6}

    def sort_key(d: dict) -> tuple:
        did = d["doc_id"]
        return (
            rel_priority.get(d.get("relacao_obra", "documento_isolado"), 3),
            -len(doc_grams.get(did, set())),
            d["uf"],
            did,
        )

    ordered_docs = sorted([d for d in docs if d["doc_id"] in loaded_texts], key=sort_key)

    kept_by_sha: dict[str, str] = {}
    kept_by_norm_sha: dict[str, str] = {}
    kept_docs: dict[str, dict] = {}
    kept_inv_idx: dict[int, list[str]] = defaultdict(list)
    fed_grams_cache: dict[str, set[int]] = {}

    duplicatas_log = []
    review_log = []
    corpus_candidates = []

    for doc_idx, doc in enumerate(ordered_docs, 1):
        if doc_idx % 500 == 0 or doc_idx == len(ordered_docs):
            print(f"Deduplicação: {doc_idx}/{len(ordered_docs)} (mantidos={len(corpus_candidates)})", flush=True)
        did = doc["doc_id"]
        grams = doc_grams[did]
        sha = doc["sha256"]
        nsha = doc_norm_sha[did]

        # 1. Cruzamento federal por SHA256, URL ou sobreposição de shingles
        fed_ref = fed_index["fed_sha256"].get(sha) or fed_index["fed_urls"].get(doc["url_original"]) or fed_index["fed_urls"].get(doc["url_final"])
        fed_base = "pcdt_geral_federal+messyas" if fed_ref else "nenhuma"
        fed_containment = 0.0

        if not fed_ref and grams:
            # Estima candidatos federais pelos shingles bottom-k e afinidade de título
            cand_hits: dict[int, int] = defaultdict(int)
            for g in _sample_shingles(grams, max_keys=600):
                for f_idx in fed_inv_idx.get(g, []):
                    cand_hits[f_idx] += 1
            t_doc = _title_tokens(doc["titulo"])
            top_cands = sorted(cand_hits.items(), key=lambda x: x[1], reverse=True)[:3]
            if not top_cands or top_cands[0][1] < 4:
                for f_idx, t_fed in enumerate(fed_titles):
                    if t_doc and t_fed and len(t_doc & t_fed) / max(len(t_doc | t_fed), 1) >= 0.45:
                        top_cands.append((f_idx, 4))
            for f_idx, hit_cnt in top_cands[:3]:
                if hit_cnt < 4:
                    continue
                top_fd = fed_docs[f_idx]
                fed_ref_cand = top_fd["ref"]
                if fed_ref_cand not in fed_grams_cache:
                    fed_txt = ""
                    if fed_ref_cand.startswith("pcdt_geral:"):
                        rel = fed_ref_cand.split(":", 1)[1]
                        fp = FEDERAL_RAW_DIR / rel
                        if fp.is_file():
                            with pymupdf.open(fp) as fdoc:
                                fed_txt = "\n".join(p.get_text("text", sort=True) for p in fdoc)
                    fed_grams_cache[fed_ref_cand] = _stable_five_grams(fed_txt) if fed_txt else set()
                f_grams = fed_grams_cache[fed_ref_cand]
                cont = (len(grams & f_grams) / max(len(grams), 1)) if f_grams else (hit_cnt / min(600, max(len(grams), 1)))
                if cont > fed_containment:
                    fed_containment = cont
                    if fed_containment >= 0.40:
                        fed_ref = fed_ref_cand
                        fed_base = f"{top_fd['base']}+messyas"

        if fed_ref and (sha in fed_index["fed_sha256"] or fed_containment >= 0.85 or doc["url_original"] in fed_index["fed_urls"]):
            store.update_document(
                did,
                origem="federal",
                status_dedup="republicacao_federal",
                dedup_motivo=f"equivalente_a_base_federal(cont={fed_containment:.2f})" if fed_containment else "sha256_ou_url_federal",
                dedup_referencia=fed_ref,
                sobreposicao_base=fed_base,
                adiciona_texto_novo="nao",
            )
            duplicatas_log.append(
                {
                    "doc_id": did,
                    "uf": doc["uf"],
                    "titulo": doc["titulo"],
                    "status_dedup": "republicacao_federal",
                    "referencia": fed_ref,
                    "motivo": "PCDT/documento federal já presente no inventário federal e corpus Messyas",
                    "url_final": doc["url_final"],
                }
            )
            continue

        # 2. Deduplicação local: SHA256 binário e SHA256 de texto normalizado
        if sha in kept_by_sha:
            ref_id = kept_by_sha[sha]
            store.update_document(
                did,
                status_dedup="duplicata_local",
                dedup_motivo="sha256_binario_identico",
                dedup_referencia=ref_id,
                sobreposicao_base=fed_base,
                adiciona_texto_novo="nao",
            )
            duplicatas_log.append(
                {
                    "doc_id": did,
                    "uf": doc["uf"],
                    "titulo": doc["titulo"],
                    "status_dedup": "duplicata_local",
                    "referencia": ref_id,
                    "motivo": "sha256_binario_identico",
                    "url_final": doc["url_final"],
                }
            )
            continue

        if nsha in kept_by_norm_sha:
            ref_id = kept_by_norm_sha[nsha]
            store.update_document(
                did,
                status_dedup="duplicata_local",
                dedup_motivo="texto_normalizado_identico",
                dedup_referencia=ref_id,
                sobreposicao_base=fed_base,
                adiciona_texto_novo="nao",
            )
            duplicatas_log.append(
                {
                    "doc_id": did,
                    "uf": doc["uf"],
                    "titulo": doc["titulo"],
                    "status_dedup": "duplicata_local",
                    "referencia": ref_id,
                    "motivo": "texto_normalizado_identico",
                    "url_final": doc["url_final"],
                }
            )
            continue

        # 3. Similaridade de 5-grams: capítulo vs livro, edições próximas e duplicatas quase exatas
        cand_counts: dict[str, int] = defaultdict(int)
        for g in _sample_shingles(grams, max_keys=80):
            for kid in kept_inv_idx.get(g, []):
                cand_counts[kid] += 1

        matched_status = "unico"
        matched_motivo = ""
        matched_ref = ""
        preserve_in_corpus = True

        if cand_counts:
            top_kids = sorted(cand_counts, key=cand_counts.get, reverse=True)[:5]
            for kid in top_kids:
                k_grams = doc_grams[kid]
                inter = len(grams & k_grams)
                if not inter:
                    continue
                jaccard = inter / max(len(grams | k_grams), 1)
                containment = inter / max(len(grams), 1)
                k_doc = kept_docs[kid]

                # Capítulo equivalente contido em livro/coletânea/volume completo (mesma UF/obra)
                t1 = _title_tokens(doc["titulo"])
                t2 = _title_tokens(k_doc["titulo"])
                t_sim = len(t1 & t2) / max(len(t1 | t2), 1)
                same_work = (
                    doc["uf"] == k_doc["uf"]
                    and (
                        doc["relacao_obra"] in ("capitulo", "volume", "suplemento")
                        or k_doc["relacao_obra"] in ("obra_completa", "volume")
                        or t_sim >= 0.30
                    )
                )
                if containment >= 0.85 and len(grams) < len(k_grams) * 0.80:
                    if same_work:
                        matched_status = "duplicata_capitulo_livro"
                        matched_motivo = f"capitulo_ou_trecho_contido_em_obra(containment={containment:.3f})"
                        matched_ref = kid
                        preserve_in_corpus = False
                        store.update_document(
                            did,
                            obra_pai=k_doc["titulo"] if doc["obra_pai"] == "desconhecido" else doc["obra_pai"],
                            relacao_obra="capitulo" if doc["relacao_obra"] == "documento_isolado" else doc["relacao_obra"],
                        )
                    else:
                        matched_status = "duplicata_local"
                        matched_motivo = f"conteudo_contido_em_outro_documento(containment={containment:.3f})"
                        matched_ref = kid
                        preserve_in_corpus = False
                    break

                # Duplicata quase exata
                if jaccard >= 0.90:
                    ed_diff = (
                        (doc["edicao"] != "desconhecido" and k_doc["edicao"] != "desconhecido" and doc["edicao"] != k_doc["edicao"])
                        or (doc["data_publicacao"] != "desconhecido" and k_doc["data_publicacao"] != "desconhecido" and doc["data_publicacao"][:4] != k_doc["data_publicacao"][:4])
                    )
                    if ed_diff:
                        matched_status = "duvida_edicao_preservada"
                        matched_motivo = f"edicoes_proximas_preservadas_para_revisao(jaccard={jaccard:.3f})"
                        matched_ref = kid
                        preserve_in_corpus = True
                        review_log.append(
                            {
                                "doc_id": did,
                                "uf": doc["uf"],
                                "titulo": doc["titulo"],
                                "referencia": kid,
                                "jaccard": round(jaccard, 4),
                                "motivo": "duvida_entre_duas_edicoes_preservada",
                            }
                        )
                    else:
                        matched_status = "duplicata_local"
                        matched_motivo = f"similaridade_textual_alta(jaccard={jaccard:.3f})"
                        matched_ref = kid
                        preserve_in_corpus = False
                    break

                # Edições diferentes ou capítulo com conteúdo adicional relevante
                if 0.35 <= jaccard < 0.90:
                    t1 = _title_tokens(doc["titulo"])
                    t2 = _title_tokens(k_doc["titulo"])
                    t_sim = len(t1 & t2) / max(len(t1 | t2), 1)
                    if t_sim >= 0.50:
                        matched_status = "unico"
                        matched_motivo = f"edicao_ou_capitulo_com_conteudo_substantivo(jaccard={jaccard:.3f})"
                        matched_ref = kid
                        preserve_in_corpus = True
                        review_log.append(
                            {
                                "doc_id": did,
                                "uf": doc["uf"],
                                "titulo": doc["titulo"],
                                "referencia": kid,
                                "jaccard": round(jaccard, 4),
                                "motivo": "edicao_ou_capitulo_preservado_mudanca_substantiva",
                            }
                        )
                        break

        adds_new = "parcial" if fed_ref else "sim"
        if not preserve_in_corpus:
            adds_new = "nao"
            duplicatas_log.append(
                {
                    "doc_id": did,
                    "uf": doc["uf"],
                    "titulo": doc["titulo"],
                    "status_dedup": matched_status,
                    "referencia": matched_ref,
                    "motivo": matched_motivo,
                    "url_final": doc["url_final"],
                }
            )

        store.update_document(
            did,
            status_dedup=matched_status,
            dedup_motivo=matched_motivo,
            dedup_referencia=matched_ref,
            sobreposicao_base=fed_base,
            adiciona_texto_novo=adds_new,
        )

        if preserve_in_corpus:
            kept_by_sha[sha] = did
            kept_by_norm_sha[nsha] = did
            kept_docs[did] = doc
            for g in _sample_shingles(grams, max_keys=120):
                kept_inv_idx[g].append(did)
            corpus_candidates.append(doc)

    # 4. Deduplicação em nível de página/seção ao gerar corpus_candidato.jsonl
    enc = tiktoken.get_encoding("cl100k_base")
    seen_pages: dict[str, tuple[str, int]] = {}
    page_inv_idx: dict[int, list[str]] = defaultdict(list)
    page_sets: dict[str, tuple[set[int], tuple[str, ...]]] = {}

    corpus_path = DATA_ROOT / "corpus_candidato.jsonl"
    dup_pages_path = DATA_ROOT / "duplicatas_paginas.jsonl"
    kept_pages = 0
    dropped_pages_fed = 0
    dropped_pages_local = 0
    total_tokens = 0

    with (
        corpus_path.open("w", encoding="utf-8") as out_f,
        dup_pages_path.open("w", encoding="utf-8") as dup_f,
    ):
        for doc in corpus_candidates:
            did = doc["doc_id"]
            # Re-lê registro atualizado do banco para refletir origem/tipo/metadados finais
            fresh = store.get_documents([doc["uf"]])
            doc_row = next((r for r in fresh if r["doc_id"] == did), doc)
            payload = loaded_texts[did]
            for sec in payload.get("sections", []):
                txt = sec.get("text", "").strip()
                norm_p = _norm(txt)
                if len(norm_p) < 80:
                    continue
                pkey = hashlib.sha256(norm_p.encode("utf-8")).hexdigest()

                if pkey in fed_page_hashes:
                    dropped_pages_fed += 1
                    print(
                        json.dumps(
                            {
                                "doc_id": did,
                                "uf": doc_row["uf"],
                                "pagina": sec["pagina"],
                                "kept": "federal_pcdt_processado",
                                "reason": "exata_federal",
                            },
                            ensure_ascii=False,
                        ),
                        file=dup_f,
                    )
                    continue

                ref = seen_pages.get(pkey)
                reason = "exata_local"
                words = norm_p.split()
                grams_p = _five_grams(norm_p)
                nums = tuple(re.findall(r"\d+(?:[.,]\d+)?", norm_p))
                prefix = sorted(grams_p)[: int(len(grams_p) * 0.1) + 1] if grams_p else []

                if not ref and grams_p:
                    cands = {k for g in prefix for k in page_inv_idx.get(g, [])}
                    for cand_key in cands:
                        other_g, other_nums = page_sets[cand_key]
                        if other_nums == nums and len(grams_p & other_g) >= 0.90 * max(len(grams_p | other_g), 1):
                            ref = seen_pages[cand_key]
                            reason = "similar_local"
                            break

                if ref:
                    dropped_pages_local += 1
                    print(
                        json.dumps(
                            {
                                "doc_id": did,
                                "uf": doc_row["uf"],
                                "pagina": sec["pagina"],
                                "kept": ref,
                                "reason": reason,
                            },
                            ensure_ascii=False,
                        ),
                        file=dup_f,
                    )
                    continue

                seen_pages[pkey] = (did, sec["pagina"])
                if grams_p:
                    page_sets[pkey] = (grams_p, nums)
                    for g in prefix:
                        page_inv_idx[g].append(pkey)

                tok_count = len(enc.encode(txt, disallowed_special=()))
                total_tokens += tok_count
                kept_pages += 1
                row = {
                    "doc_id": did,
                    "uf": doc_row["uf"],
                    "orgao_emissor": doc_row["orgao_emissor"],
                    "titulo": doc_row["titulo"],
                    "tipo": doc_row["tipo"],
                    "origem": doc_row["origem"],
                    "edicao": doc_row["edicao"],
                    "data_publicacao": doc_row["data_publicacao"],
                    "obra_pai": doc_row["obra_pai"],
                    "relacao_obra": doc_row["relacao_obra"],
                    "url_original": doc_row["url_original"],
                    "url_final": doc_row["url_final"],
                    "pagina_descoberta": doc_row["pagina_descoberta"],
                    "caminho_local": doc_row["caminho_local"],
                    "sha256": doc_row["sha256"],
                    "evidencia_uso": doc_row["evidencia_uso"],
                    "pagina": sec["pagina"],
                    "secao": sec.get("secao", f"Página {sec['pagina']}"),
                    "origem_texto": sec.get("origem_texto", "nativo"),
                    "text": txt,
                    "reference_tokens": tok_count,
                }
                print(json.dumps(row, ensure_ascii=False), file=out_f)

    # Salva logs de duplicatas e revisão
    with (DATA_ROOT / "duplicatas.jsonl").open("w", encoding="utf-8") as fh:
        for item in duplicatas_log:
            print(json.dumps(item, ensure_ascii=False), file=fh)

    for doc in docs:
        if doc["estado_extracao"] in ("sem_texto", "falha_extracao", "extraido_ocr", "extraido_misto"):
            review_log.append(
                {
                    "doc_id": doc["doc_id"],
                    "uf": doc["uf"],
                    "titulo": doc["titulo"],
                    "estado_extracao": doc["estado_extracao"],
                    "motivo": doc.get("observacoes") or doc["estado_extracao"],
                }
            )
    with (DATA_ROOT / "revisao_extracao.jsonl").open("w", encoding="utf-8") as fh:
        for item in review_log:
            print(json.dumps(item, ensure_ascii=False), file=fh)

    summary = {
        "bases_comparadas": fed_index["bases_comparadas"],
        "documentos_mantidos_corpus": len(corpus_candidates),
        "paginas_mantidas": kept_pages,
        "paginas_descartadas_federal": dropped_pages_fed,
        "paginas_descartadas_local": dropped_pages_local,
        "tokens_referencia_cl100k_base": total_tokens,
    }
    (DATA_ROOT / "cruzamento_bases.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary

