"""Interface de linha de comando para coleta, retomada e auditoria das 27 SES."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

from ses.config import DATA_ROOT, PILOT_UFS, UF_PORTALS
from ses.dedup import run_deduplication
from ses.discover import DiscoveryRunner
from ses.download import DownloadRunner
from ses.extract import EXTRACTED_DIR, extract_document_worker
from ses.http_client import PoliteHttpClient
from ses.report import generate_reports
from ses.state import StateStore


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m ses",
        description="Coleta, extração, OCR, deduplicação e auditoria de documentos das 27 SES.",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--piloto", action="store_true", help="Executa piloto em SP, RS, MG, PR e DF.")
    group.add_argument("--todas", action="store_true", help="Executa nas 27 UFs.")
    group.add_argument("--ufs", nargs="+", help="Lista de UFs (ex.: --ufs SP RS MG).")

    parser.add_argument("--redescobrir", action="store_true", help="Refaz rotas de descoberta já concluídas.")
    parser.add_argument("--tentar-falhas", action="store_true", help="Tenta novamente downloads com falha transitória.")
    parser.add_argument("--rotas-alternativas", action="store_true", help="Força busca interna e busca pública por domínio.")
    parser.add_argument("--somente-descoberta", action="store_true", help="Executa apenas descoberta e download, sem extração/dedup.")
    parser.add_argument("--somente-processar", action="store_true", help="Executa apenas extração, OCR, deduplicação e relatórios.")
    parser.add_argument("--verificar-amostra", action="store_true", help="Exibe amostras verificadas (livro, URL sem extensão, republicação federal).")
    parser.add_argument("--sem-js", action="store_true", help="Desativa renderização JS por navegador local.")
    parser.add_argument("--sem-ocr", action="store_true", help="Desativa OCR em páginas digitalizadas.")
    parser.add_argument("--max-paginas", type=int, default=110, help="Limite de páginas HTML por UF na navegação de menu.")
    parser.add_argument("--profundidade", type=int, default=4, help="Profundidade máxima de navegação de menu.")
    parser.add_argument("--workers", type=int, default=5, help="UFs processadas em paralelo (1 requisição por domínio).")
    return parser.parse_args(argv)


def resolve_ufs(args: argparse.Namespace) -> list[str]:
    if args.piloto:
        return list(PILOT_UFS)
    if args.ufs:
        out = []
        for u in args.ufs:
            up = u.strip().upper()
            if up not in UF_PORTALS:
                raise SystemExit(f"UF inválida: {u}")
            out.append(up)
        return out
    return sorted(UF_PORTALS.keys())


def _run_uf(
    uf: str,
    store: StateStore,
    client: PoliteHttpClient,
    use_js: bool,
    max_pages: int,
    max_depth: int,
    rediscover: bool,
    force_alt: bool,
    retry_failures: bool,
) -> dict:
    discoverer = DiscoveryRunner(
        store=store,
        client=client,
        use_js=use_js,
        max_pages_per_uf=max_pages,
        max_depth=max_depth,
    )
    disc_res = discoverer.discover_uf(uf, rediscover=rediscover, force_alt_routes=force_alt)

    downloader = DownloadRunner(store=store, client=client, max_attempts=3)
    docs = store.get_documents([uf])
    dl_counts = {"baixado": 0, "existente": 0, "falha_transitoria": 0, "bloqueio_acesso": 0, "invalido_ou_erro": 0, "excluido_escopo": 0}
    print(f"[{uf}] iniciando downloads de {len(docs)} candidatos...", flush=True)
    with ThreadPoolExecutor(max_workers=4) as dl_pool:
        futs = [dl_pool.submit(downloader.download_document, doc, retry_failures) for doc in docs]
        done = 0
        for fut in as_completed(futs):
            st = fut.result()
            dl_counts[st] = dl_counts.get(st, 0) + 1
            done += 1
            if done % 100 == 0 or done == len(docs):
                print(
                    f"[{uf}] downloads {done}/{len(docs)}: baixado={dl_counts['baixado']} existente={dl_counts['existente']} "
                    f"falha={dl_counts['falha_transitoria']} bloqueio={dl_counts['bloqueio_acesso']} invalido={dl_counts['invalido_ou_erro']}",
                    flush=True,
                )

    print(
        f"[{uf}] descoberta={len(docs)} (novos={disc_res['new_candidates']}) | "
        f"baixado={dl_counts['baixado']} existente={dl_counts['existente']} "
        f"falha={dl_counts['falha_transitoria']} bloqueio={dl_counts['bloqueio_acesso']} "
        f"invalido={dl_counts['invalido_ou_erro']}",
        flush=True,
    )
    return {"uf": uf, "discovery": disc_res, "downloads": dl_counts}


def verify_samples(store: StateStore, ufs: list[str]) -> None:
    """Imprime amostras do manifesto para conferência humana e técnica."""
    docs = store.get_documents(ufs)
    validated = [d for d in docs if d["estado_download"] in ("baixado", "existente")]
    books = [d for d in validated if d["tipo"] in ("livro", "coletanea", "volume", "capitulo") or d["relacao_obra"] in ("obra_completa", "volume", "capitulo")]
    no_ext = [
        d
        for d in validated
        if d["formato"] == "pdf" and not d["url_original"].lower().split("?")[0].endswith(".pdf")
    ]
    fed_rep = [d for d in validated if d["status_dedup"] == "republicacao_federal"]

    print("\n=== VERIFICAÇÃO DE AMOSTRAS ===", flush=True)
    for label, group in [
        ("Livro / Volume / Capítulo", books),
        ("PDF com URL sem extensão .pdf", no_ext),
        ("Republicação federal", fed_rep),
    ]:
        print(f"\n-- {label} (total={len(group)}) --", flush=True)
        for item in group[:3]:
            print(
                json.dumps(
                    {
                        "doc_id": item["doc_id"],
                        "uf": item["uf"],
                        "titulo": item["titulo"],
                        "tipo": item["tipo"],
                        "origem": item["origem"],
                        "url_original": item["url_original"],
                        "url_final": item["url_final"],
                        "caminho_local": item["caminho_local"],
                        "tamanho": item["tamanho"],
                        "sha256": item["sha256"],
                        "estado_download": item["estado_download"],
                        "estado_extracao": item["estado_extracao"],
                        "status_dedup": item["status_dedup"],
                        "dedup_referencia": item["dedup_referencia"],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                flush=True,
            )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ufs = resolve_ufs(args)
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    store = StateStore()

    try:
        if args.verificar_amostra and not args.somente_processar and not args.piloto and not args.todas and not args.ufs:
            verify_samples(store, ufs)
            return 0

        if not args.somente_processar:
            client = PoliteHttpClient()
            workers = min(max(1, args.workers), len(ufs))
            if workers == 1:
                for uf in ufs:
                    _run_uf(
                        uf,
                        store,
                        client,
                        not args.sem_js,
                        args.max_paginas,
                        args.profundidade,
                        args.redescobrir,
                        args.rotas_alternativas,
                        args.tentar_falhas,
                    )
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = [
                        pool.submit(
                            _run_uf,
                            uf,
                            store,
                            client,
                            not args.sem_js,
                            args.max_paginas,
                            args.profundidade,
                            args.redescobrir,
                            args.rotas_alternativas,
                            args.tentar_falhas,
                        )
                        for uf in ufs
                    ]
                    for fut in as_completed(futs):
                        fut.result()

        if not args.somente_descoberta:
            print("\n=== Extraindo textos e aplicando OCR quando necessário ===", flush=True)
            valid_docs = store.get_documents(ufs=None, download_states=["baixado", "existente"])
            ext_counts = {}
            pending_docs = []
            for doc in valid_docs:
                cp = EXTRACTED_DIR / f"{doc['doc_id']}.json"
                if cp.is_file() and doc["estado_extracao"] in ("extraido", "extraido_ocr", "extraido_misto", "sem_texto"):
                    ext_counts[doc["estado_extracao"]] = ext_counts.get(doc["estado_extracao"], 0) + 1
                else:
                    pending_docs.append(doc)
            print(f"Cache de extração reaproveitado: {len(valid_docs) - len(pending_docs)}/{len(valid_docs)}; pendentes={len(pending_docs)}", flush=True)
            if pending_docs:
                with ProcessPoolExecutor(max_workers=6) as ext_pool:
                    futs = [ext_pool.submit(extract_document_worker, doc, not args.sem_ocr) for doc in pending_docs]
                    for idx, fut in enumerate(as_completed(futs), 1):
                        did, res, updates = fut.result()
                        if updates:
                            store.update_document(did, **updates)
                        st = (res or {}).get("estado_extracao") or updates.get("estado_extracao", "ignorado")
                        ext_counts[st] = ext_counts.get(st, 0) + 1
                        if idx % 200 == 0 or idx == len(pending_docs):
                            print(f"Extração: {idx}/{len(pending_docs)} -> {ext_counts}", flush=True)

            print("\n=== Cruzamento federal/Messyas e deduplicação ===", flush=True)
            dedup_summary = run_deduplication(store)
            print(json.dumps(dedup_summary, ensure_ascii=False, indent=2), flush=True)

            print("\n=== Gerando manifestos e resumos ===", flush=True)
            rep = generate_reports(store)
            print("Totais:", json.dumps(rep["totais"], ensure_ascii=False), flush=True)

        if args.verificar_amostra:
            verify_samples(store, ufs)
    finally:
        store.close()
    return 0
