import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

sys.path.insert(0, "data/pcdt_tools")
from faker.providers.person.pt_BR import Provider

root = Path("data/pcdt_processado")
stats = Counter()
first = {w.lower() for w in Provider.first_names} | {
    "fernanda",
    "ana",
    "joão",
    "nelson",
    "antônio",
    "josé",
    "carlos",
    "rubens",
    "eliete",
    "nísia",
    "fábio",
    "fabio",
    "wesley",
    "helvécio",
    "márcia",
    "marcia",
    "hélio",
    "marcos",
    "francisco",
    "ricardo",
    "adriane",
    "adebal",
}
first -= {"rosa", "vitória", "luz", "iris", "clara"}
first.update(["mozart", "paulo"])
last = {w.lower() for w in Provider.last_names}
word = r"[A-ZÀ-Þ][a-zA-ZÀ-ÿ-]{2,}"
person = re.compile(
    r"\b(?:"
    + "|".join(w.title() + "|" + w.upper() for w in first)
    + r")(?: (?:d[aoe]s? |D[AOE]S? |e |E )?"
    + word
    + r"){1,6}\b"
)
ref = re.compile(
    r"^(?:[\d.]+\s*[-–:]?\s*)?(?:referências?(?: bibliográficas?| bibliogr[aá]ficas? consultadas)?|bibliografia|references|literatura consultada)\s*[:.]?$",
    re.IGNORECASE,
)
restart = re.compile(
    r"^(?:[\d.]+\s*)?(?:anexo|apêndice|termo de esclarecimento|portaria|protocolo clínico|introdução|classificação estatística|metodologia|recomendações|fluxograma|diagnóstico|tratamento|critérios de inclusão)\b",
    re.IGNORECASE,
)
citation = re.compile(
    r"\bet al\.?|(?:19|20)\d\d\s*[;:]\s*\d+|\b(?:pubmed|PMID|doi|crossref|clinicaltrials\.gov)\b|\b[A-Z][a-z]+ [A-Z]{1,3}, [A-Z]",
    0,
)
url = re.compile(
    r"(?:https?\s*:\s*/\s*/|www\.|doi\s*:\s*10\.|10\.\d{4,9}/|(?:[\w-]+\.)+(?:gov\.br|org\.br|org|com|edu|net|br)\b)[^\s<>]*",
    re.IGNORECASE,
)


def mask_rules(names):
    keep = set()
    for name in names:
        name = name.strip(" *.,;:")
        if re.search(
            r"(?i)termo|esclarecimento|nome do|paciente|evidência|journal|clinical|declarar|health|cochrane|reviews|disease|doença|terapia|síndrome|infecção|diagnóstico|tratamento|clínic|protocolo|escala|ministério|anexo|técnica|consentimento|responsabilidade",
            name,
        ):
            continue
        parts = name.split()
        if not 2 <= len(parts) <= 8 or not all(
            re.fullmatch(word, w) or w.lower() in ("de", "da", "do", "das", "dos", "e")
            for w in parts
        ):
            continue
        if (
            parts[0].lower() in first
            or parts[-1].lower() in last
            or (
                len(parts) >= 3
                and not re.search(
                    r"(?i)clínic|saúde|doença|terap|secretaria|protocolo|minister|ministér|avaliação|assistência|ciência|tratamento|tecnologia|diretriz|nacional|sistema|diagnóstico|medicamento|atenção|serviço|departamento|síndrome|estudo|hospital|revisão|controle|grupo|comissão|infecção|pesquisa|instituto|sociedade|brasileir|dados|evidência|paciente|análise|risco|quadro|tabela|grau|escala|anexo|teste|portaria|câncer|diabetes|dores|estratégic|transplante|classificação",
                    name,
                )
            )
        ):
            keep.add(name)
    return (
        re.compile(
            r"\b(?:"
            + "|".join(map(re.escape, sorted(keep, key=len, reverse=True)))
            + r")\b"
        )
        if keep
        else None
    )


def clean(t, ner):
    t = re.sub(
        r"\S*(?:@@display-file|http//|/midias/|\.pdf\b|/article/)\S*",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(
        r"\b[A-ZÀ-Þ][\w-]+(?: [A-Z]\.?)? et al\.?(?:,? ?\(?\d{4,7}\)?)?", "[PESSOA]", t
    )
    t = re.sub(
        r"\b(?:"
        + "|".join(w.title() for w in first)
        + r") (?:[A-Z]\. ){1,3}"
        + word
        + r"\b",
        "[PESSOA]",
        t,
    )
    t = re.sub(r"[\w.+-]+@\s*[\w.-]+\.\w+", "[EMAIL]", t)
    t = url.sub("", t)
    t = re.sub(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)", "[CPF]", t)
    t = re.sub(r"\(\d{2}\)\s*\d{4,5}[- ]\d{4}\b", "[TELEFONE]", t)
    t = re.sub(r"\b(?:CRM|CNS)[- /:]*(?:[A-Z]{2}[- /:]*)?\d{4,15}\b", "[REGISTRO]", t)
    t = re.sub(
        r"\b(?:Dr[a]?\.|Prof[a]?\.|Nome do paciente:)\s*"
        + word
        + r"(?: (?:d[aoe]s? )?"
        + word
        + r")*",
        "[PESSOA]",
        t,
    )
    t = person.sub("[PESSOA]", t)
    if ner:
        t = ner.sub("[PESSOA]", t)
    t = re.sub(r"\[\d+(?:\s*[,–-]\s*\d+)*\]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def pages(doc, names):
    ner = mask_rules(names)
    raw = [
        [
            " ".join(l.split())
            for l in unicodedata.normalize("NFC", t).replace("\xad", "").splitlines()
            if l.strip()
        ]
        for t in doc["pages"]
    ]
    edges = Counter(
        l for page in raw for l in set(page[:2] + page[-2:]) if len(l) < 120
    )
    refs = False
    for i, lines in enumerate(raw, 1):
        stats["paginas"] += 1
        if sum(map(len, lines)) < 80:
            stats["pouco_texto"] += 1
        out = []
        bib = sum(bool(citation.search(l)) for l in lines)
        if refs and bib == 0 and len(lines) > 8:
            refs = False
        for j, l in enumerate(lines):
            if ref.fullmatch(l):
                refs = True
                continue
            if refs and restart.match(l) and len(l) < 140:
                refs = False
            if (
                refs
                or (bib >= 5 and bib >= len(lines) * 0.16)
                or (j < 2 or j >= len(lines) - 2)
                and edges[l] >= 4
            ):
                continue
            if (
                re.fullmatch(r"[\d\s._–-]+", l)
                or citation.search(l)
                and re.match(r"^\d+[.) ]", l)
            ):
                continue
            if re.search(
                r"(?i)(?:consultor(?:es|as)?|equipe técnica|autores?|colaboradores|organização|revisão técnica|coordenação editorial|diagramação|elaboração):",
                l,
            ):
                l = "[PESSOA]"
            out.append(l)
        if i <= 4:
            out = [
                (
                    "[PESSOA]"
                    if re.fullmatch(
                        r"[A-ZÀ-Þ]{3,}(?: (?:D[AEO]S? |E )?[A-ZÀ-Þ]{2,}){1,7}", l
                    )
                    and re.search(
                        r"publicação|vigor|publique-se",
                        " ".join(out[max(0, k - 4) : k]),
                        re.IGNORECASE,
                    )
                    and not re.search(
                        "ANEXO|SECRET|MINIST|PROTOCOLO|SAÚDE|DIRETRIZES", l
                    )
                    else l
                )
                for k, l in enumerate(out)
            ]
        joined = " ".join(out)
        if (
            len(
                re.findall(
                    r"(?i)\[tiab\]|\[pdat\]|\[journal|mesh terms|>mesh@| OR ", joined
                )
            )
            >= 6
            or len(re.findall(r"\bet al\.|doi:|PMID:", joined)) >= 5
        ):
            stats["descartadas"] += 1
            continue
        if len(re.findall(r"[Ω⌠⌡�]", joined)) >= 3:
            stats["descartadas"] += 1
            continue
        text = clean(joined, ner)
        if len(text) < 160 or sum(c.isalpha() for c in text) < len(text) * 0.42:
            stats["descartadas"] += 1
            continue
        stats["mantidas"] += 1
        yield {"source": doc["source"], "page": i, "text": text}


if __name__ == "__main__":
    with (
        (root / "bruto.local.jsonl").open(encoding="utf8") as f,
        (root / "candidatos.local.jsonl").open(encoding="utf8") as entities,
        (root / "limpo.local.jsonl").open("w", encoding="utf8") as dest,
        (root / "revisao.jsonl").open("w", encoding="utf8") as audit,
    ):
        for doc, (source, names) in zip(
            map(json.loads, f), map(json.loads, entities), strict=True
        ):
            assert doc["source"] == source
            kept = set()
            for row in pages(doc, names):
                kept.add(row["page"])
                print(json.dumps(row, ensure_ascii=False), file=dest)
            for i, t in enumerate(doc["pages"], 1):
                short = len("".join(t.split())) < 80
                if short or i not in kept or re.search(r"[Ω⌠⌡�]", t):
                    print(
                        json.dumps(
                            {
                                "source": source,
                                "page": i,
                                "pouco_texto": short,
                                "mantida_limpeza": i in kept,
                                "possivel_erro_fonte": bool(re.search(r"[Ω⌠⌡�]", t)),
                            },
                            ensure_ascii=False,
                        ),
                        file=audit,
                    )
    print(stats)
    (root / "extracao.json").write_text(json.dumps(stats), encoding="utf8")
