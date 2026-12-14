"""Compara precisão e cobertura com domínios separados na validação."""
import argparse
from pathlib import Path
import re

import numpy as np
import pandas as pd
from scipy.stats import beta
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.model_selection import StratifiedGroupKFold, cross_val_predict
from sklearn.pipeline import FeatureUnion, make_pipeline
from sklearn.preprocessing import FunctionTransformer


TEMAS = re.compile(
    r"\b(?:covid(?:-19)?|coronav[ií]rus|sars-cov-2|hiv|aids|hepatite|tuberculose|"
    r"s[ií]filis|dengue|mal[aá]ria|mpox|rub[eé]ola|leishmaniose|hansen[ií]ase|"
    r"candid[ií]ase|hpv|gripe|influenza|meningite|sepse|pneumonia)\b", re.I
)
CONTEXTO = re.compile(
    r"\b(?:vacin\w*|antivira\w*|antimicrobian\w*|antibi[oó]tic\w*|"
    r"transmiss[aã]o|cont[aá]gio|surtos?|epidemiolog\w*|infectolog\w*|infec\w*)\b", re.I
)


def sinais_do_tema(textos):
    sinais = []
    for texto in textos:
        ocorrencias = list(TEMAS.finditer(texto))
        contexto = list(CONTEXTO.finditer(texto))
        sinais.append([
            len({m.group().lower() for m in ocorrencias}) > 0,
            min(len(ocorrencias), 3) / 3,
            bool(ocorrencias and ocorrencias[0].start() < 250),
            min(len(contexto), 3) / 3,
            bool(contexto and contexto[0].start() < 250),
        ])
    return np.asarray(sinais, dtype=float)


def modelos():
    palavras = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
    caracteres = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
    return {
        "Palavras, balanceado (original)": make_pipeline(
            palavras, LogisticRegression(class_weight="balanced")
        ),
        "Palavras, sem balanceamento": make_pipeline(palavras, LogisticRegression()),
        "Palavras e caracteres, balanceado": make_pipeline(
            FeatureUnion([("palavras", palavras), ("caracteres", caracteres)]),
            LogisticRegression(class_weight="balanced"),
        ),
        "Palavras e caracteres, sem balanceamento": make_pipeline(
            FeatureUnion([("palavras", palavras), ("caracteres", caracteres)]),
            LogisticRegression(),
        ),
        "Palavras, caracteres e sinais de tema": make_pipeline(
            FeatureUnion([
                ("palavras", palavras),
                ("caracteres", caracteres),
                ("tema", FunctionTransformer(sinais_do_tema)),
            ]),
            LogisticRegression(class_weight="balanced"),
        ),
    }


def corte_por_precisao(y, scores, meta, minimo=8):
    for corte in np.unique(scores):
        selecionados = scores >= corte
        if selecionados.sum() >= minimo and y[selecionados].mean() >= meta:
            return corte
    return np.inf


def ler_amostra(caminho):
    dados = pd.read_csv(caminho, sep=";", dtype=str).fillna("").drop_duplicates("id")
    rotulos = dados.rotulo.str.strip().str.casefold().map({"relevante": 1, "fora do tema": 0})
    usar = dados.fonte.eq("FineTranslations") & rotulos.notna() & dados.trecho.str.strip().ne("")
    x = dados.loc[usar, "trecho"].to_numpy()
    y = rotulos[usar].to_numpy(dtype=int)
    origens = dados.loc[usar, "grupo_origem"].str.lower().str.removeprefix("www.").to_numpy()
    return x, y, origens, set(dados.id)


def comparar(caminho, meta=0.98):
    x, y, origens, _ = ler_amostra(caminho)
    if min(np.bincount(y, minlength=2)) < 15 or len(set(origens)) < 3:
        raise ValueError("A comparação requer pelo menos 15 exemplos de cada classe e três origens.")
    externa = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=42)
    divisoes = []
    for fold, (treino, teste) in enumerate(externa.split(x, y, origens)):
        interna = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=43 + fold)
        calibracao = list(interna.split(x[treino], y[treino], origens[treino]))
        if any(len(np.unique(y[treino][ajuste])) < 2 for ajuste, _ in calibracao):
            raise ValueError("Distribua exemplos das duas classes por mais origens.")
        divisoes.append((treino, teste, calibracao))

    resultados = []
    for nome, modelo in modelos().items():
        scores = np.zeros(len(y))
        selecionados = np.zeros(len(y), dtype=bool)
        for treino, teste, calibracao in divisoes:
            scores_internos = cross_val_predict(
                modelo, x[treino], y[treino], cv=calibracao, method="predict_proba"
            )[:, 1]
            corte = corte_por_precisao(y[treino], scores_internos, meta)
            modelo.fit(x[treino], y[treino])
            scores[teste] = modelo.predict_proba(x[teste])[:, 1]
            selecionados[teste] = scores[teste] >= corte

        total = int(selecionados.sum())
        acertos = int(y[selecionados].sum())
        resultados.append({
            "modelo": nome,
            "precisao_media_ap": average_precision_score(y, scores),
            "precisao_com_corte": acertos / total if total else np.nan,
            "cobertura_dos_relevantes": acertos / y.sum(),
            "selecionados": total,
            "relevantes_selecionados": acertos,
            "falsos_positivos": total - acertos,
            "exemplos_avaliados": len(y),
            "relevantes_avaliados": int(y.sum()),
        })
    return pd.DataFrame(resultados)


def avaliar_amostra_reservada(treino, avaliacao, meta=0.98):
    x, y, origens, ids = ler_amostra(treino)
    x_teste, y_teste, origens_teste, ids_teste = ler_amostra(avaliacao)
    if ids & ids_teste or set(origens) & set(origens_teste) or set(x) & set(x_teste):
        raise ValueError("Há registros, domínios ou trechos em comum entre as amostras.")
    if len(np.unique(y_teste)) != 2:
        raise ValueError("A amostra reservada deve conter os dois rótulos.")
    cv = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=42)
    divisoes = list(cv.split(x, y, origens))
    resultados = []
    for nome, modelo in modelos().items():
        scores_treino = cross_val_predict(
            modelo, x, y, cv=divisoes, method="predict_proba"
        )[:, 1]
        corte = corte_por_precisao(y, scores_treino, meta)
        modelo.fit(x, y)
        scores = modelo.predict_proba(x_teste)[:, 1]
        selecionados = scores >= corte
        total = int(selecionados.sum())
        acertos = int(y_teste[selecionados].sum())
        resultados.append({
            "modelo": nome, "corte": corte,
            "precisao_media_ap": average_precision_score(y_teste, scores),
            "precisao_com_corte": acertos / total if total else np.nan,
            "cobertura_dos_relevantes": acertos / y_teste.sum(),
            "selecionados": total, "relevantes_selecionados": acertos,
            "falsos_positivos": total - acertos,
            "exemplos_avaliados": len(y_teste), "relevantes_avaliados": int(y_teste.sum()),
        })
    return pd.DataFrame(resultados)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("amostra", type=Path)
    parser.add_argument("--saida", type=Path)
    parser.add_argument("--amostra-reservada", type=Path)
    args = parser.parse_args()
    tabela = (avaliar_amostra_reservada(args.amostra, args.amostra_reservada)
              if args.amostra_reservada else comparar(args.amostra))
    if args.saida:
        tabela.to_csv(args.saida, sep=";", index=False, encoding="utf-8-sig")
    print(tabela.to_string(index=False, float_format=lambda n: f"{n:.3f}"))
    minimo = next(n for n in range(1, 1000) if beta.ppf(0.05, n, 1) >= 0.98)
    print(f"Referência para teste independente: {minimo} seleções sem erro "
          "para limite inferior unilateral de 95% de pelo menos 98%.")
