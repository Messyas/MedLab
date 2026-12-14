"""CLI principal do pacote nlm (python -m nlm ...)."""

import argparse
import json
import random
import sys
import time

from nlm import __version__
from nlm.catalogo import sync_catalog
from nlm.config import AMOSTRA_INCONC_JSON, DEFAULT_RESERVE_GIB, DEFAULT_WORKERS, PILOT_SEED
from nlm.dedup_e_tokens import (
    TokenCounter,
    consolidate_and_deduplicate,
    count_fragment_tokens_and_update_db,
    export_partial_snapshot,
)
from nlm.estado import finish_run, get_conn, init_db, start_run
from nlm.extrator_xml import run_batch_extraction
from nlm.planilha import generate_xlsx
from nlm.relatorio import generate_html_report
from nlm.verificar import verify_all


def _cmd_executar(args: argparse.Namespace) -> int:
    init_db()
    with get_conn() as conn:
        run_id = start_run(
            conn,
            __version__,
            args.etapa,
            {
                "retomar": args.retomar,
                "workers": args.workers,
                "lote_tamanho": args.lote_tamanho,
                "reserva_gib": args.reserva_gib,
                "manter_tar_piloto": args.manter_tar,
            },
        )
    t0 = time.perf_counter()
    total_bytes = 0
    status = "concluido"
    nota = ""

    try:
        with get_conn() as conn:
            cat_info = sync_catalog(conn, retomar=args.retomar)
        print(f"[catalogo] {cat_info}", flush=True)

        if args.etapa == "piloto":
            with get_conn() as conn:
                pubs = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM publicacoes WHERE versao_corrente = 1 AND is_piloto = 1 ORDER BY nbk"
                    ).fetchall()
                ]
            res = run_batch_extraction(
                pubs,
                workers=args.workers,
                keep_tar=args.manter_tar,
                reserve_gib=args.reserva_gib,
                label="piloto",
            )
            total_bytes += res["bytes_transferidos"]
            print(f"[piloto] {res}", flush=True)
            nota = json.dumps(res, ensure_ascii=False)

        elif args.etapa == "infectologia":
            with get_conn() as conn:
                pubs = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM publicacoes WHERE versao_corrente = 1 AND lote = 'A_infectologia' ORDER BY is_piloto DESC, nbk"
                    ).fetchall()
                ]
            res = run_batch_extraction(
                pubs,
                workers=args.workers,
                keep_tar=False,
                reserve_gib=args.reserva_gib,
                label="lote_a",
            )
            total_bytes += res["bytes_transferidos"]
            print(f"[infectologia] {res}", flush=True)
            consolidate_and_deduplicate()
            generate_html_report()
            nota = json.dumps(res, ensure_ascii=False)

        elif args.etapa == "amostra_inconclusivos":
            with get_conn() as conn:
                inconc = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM publicacoes WHERE versao_corrente = 1 AND lote = 'B_restante' AND estado_selecao = 'inconclusivo' ORDER BY nbk"
                    ).fetchall()
                ]
            rng = random.Random(PILOT_SEED)
            sample = inconc if len(inconc) <= 30 else rng.sample(inconc, 30)
            res = run_batch_extraction(
                sample,
                workers=args.workers,
                keep_tar=False,
                reserve_gib=args.reserva_gib,
                label="amostra_30",
            )
            total_bytes += res["bytes_transferidos"]
            nbks = [p["nbk"] for p in sample]
            with get_conn() as conn:
                ph = ",".join("?" for _ in nbks)
                updated = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT nbk, titulo, editora, ano, estado_extracao, estado_selecao, especialidade, motivo_selecao, n_secoes, n_palavras FROM publicacoes WHERE versao_corrente = 1 AND nbk IN ({ph}) ORDER BY nbk",
                        nbks,
                    ).fetchall()
                ]
            AMOSTRA_INCONC_JSON.write_text(json.dumps(updated, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"[amostra_30] salva em {AMOSTRA_INCONC_JSON}: {res}", flush=True)
            nota = json.dumps(res, ensure_ascii=False)

        elif args.etapa == "restante":
            lote_tam = max(1, args.lote_tamanho)
            with get_conn() as conn:
                pubs = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT * FROM publicacoes
                        WHERE versao_corrente = 1 AND lote = 'B_restante'
                          AND estado_selecao IN ('elegivel', 'selecionado')
                        ORDER BY nbk
                        """
                    ).fetchall()
                ]
            print(f"[restante] Total elegíveis Lote B: {len(pubs)} (lotes de {lote_tam})", flush=True)
            agg = {"reutilizados": 0, "ok": 0, "sem_xml": 0, "falhas": 0}
            tc = TokenCounter()
            for i in range(0, len(pubs), lote_tam):
                chunk = pubs[i : i + lote_tam]
                lbl = f"lote_b_{i // lote_tam + 1}"
                res = run_batch_extraction(
                    chunk,
                    workers=args.workers,
                    keep_tar=False,
                    reserve_gib=args.reserva_gib,
                    label=lbl,
                )
                total_bytes += res["bytes_transferidos"]
                for k in agg:
                    agg[k] += res[k]
                count_fragment_tokens_and_update_db(chunk, tc)
                print(f"[{lbl}] {i + len(chunk)}/{len(pubs)} -> {res}", flush=True)
                if res["disco_limite"]:
                    consolidate_and_deduplicate()
                    generate_html_report()
                    status = "interrompido_reserva_disco"
                    nota = "Disco atingiu reserva; use --retomar para continuar."
                    print(f"[AVISO] {nota}", flush=True)
                    break
                export_partial_snapshot()
                generate_html_report()
            else:
                nota = json.dumps(agg, ensure_ascii=False)
                consolidate_and_deduplicate()
                generate_html_report()
        return 0
    except Exception as exc:
        status = "erro"
        nota = str(exc)
        raise
    finally:
        with get_conn() as conn:
            finish_run(conn, run_id, status=status, duracao_s=round(time.perf_counter() - t0, 2), bytes_transferidos=total_bytes, nota=nota)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nlm", description="Coleta e processamento NLM Bookshelf — MedLab")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exec = sub.add_parser("executar", help="Executa etapa de coleta/extração")
    p_exec.add_argument("--etapa", required=True, choices=["piloto", "infectologia", "amostra_inconclusivos", "restante"])
    p_exec.add_argument("--retomar", action="store_true", help="Reutiliza última cópia local do catálogo e fragmentos válidos")
    p_exec.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_exec.add_argument("--lote-tamanho", type=int, default=100)
    p_exec.add_argument("--reserva-gib", type=float, default=DEFAULT_RESERVE_GIB)
    p_exec.add_argument("--manter-tar", action="store_true", help="Mantém .tar.gz temporário após extração (útil para auditoria do piloto)")

    sub.add_parser("consolidar", help="Roda apenas deduplicação, contagem de tokens e arquivos finais")
    sub.add_parser("relatorio", help="Gera data/nlm/relatorio_nlm.html a partir das saídas locais")
    sub.add_parser("planilha", help="Exporta data/nlm/resumo_nlm_medlab.xlsx compartilhável")
    sub.add_parser("verificar", help="Verifica consistência entre SQLite, manifesto, corpus, resumo e HTML")

    args = parser.parse_args(argv)
    if args.cmd == "executar":
        return _cmd_executar(args)
    if args.cmd == "consolidar":
        resumo = consolidate_and_deduplicate()
        print(json.dumps(resumo["totais_gerais"], indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "relatorio":
        out = generate_html_report()
        print(f"Relatório gerado: {out}")
        return 0
    if args.cmd == "planilha":
        out = generate_xlsx()
        print(f"Planilha gerada: {out} ({out.stat().st_size:,} bytes)")
        return 0
    if args.cmd == "verificar":
        ok, msgs = verify_all()
        for m in msgs:
            print(m)
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
