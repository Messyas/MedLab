"""Avalia um modelo multilíngue em amostras rotuladas sem alterar o corpus."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("HF_HOME", str(ROOT / "data/cache/huggingface"))

import numpy as np
import pandas as pd
import torch
from scipy.stats import beta
from sklearn.metrics import average_precision_score
from transformers import pipeline
from huggingface_hub import HfApi

from comparar_classificadores import corte_por_precisao

PASTA = ROOT / "data/runs_v3/medlab_g3_full_local_v3/analise/20261208T223751_940584Z"
MODELO = "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7"
REVISAO = "main"


def ler(nome):
    dados = pd.read_csv(PASTA / nome, sep=";", dtype=str).fillna("")
    rotulos = dados.rotulo.str.strip().str.casefold().map({"relevante": 1, "fora do tema": 0})
    return dados.loc[dados.fonte.eq("FineTranslations") & rotulos.notna()].copy()


def pontuar(dados, classificador):
    textos = dados.trecho.tolist()
    resultados = classificador(
        textos, candidate_labels=["doenças infecciosas", "outros assuntos"],
        hypothesis_template="Este texto trata de {}.", multi_label=False,
        truncation=True, batch_size=4,
    )
    return np.array([dict(zip(item["labels"], item["scores"]))["doenças infecciosas"]
                     for item in resultados])


def main():
    treino = ler("amostra_revisao_rotulada_revisada.csv")
    teste = ler("amostra_validacao_adicional.csv")
    if set(treino.id) & set(teste.id):
        raise ValueError("As amostras compartilham registros.")
    print("Carregando classificador", MODELO, flush=True)
    commit = HfApi().model_info(MODELO, revision=REVISAO).sha
    dispositivo = 0 if torch.cuda.is_available() else -1
    print(f"Dispositivo: {torch.cuda.get_device_name(0) if dispositivo == 0 else 'CPU'}", flush=True)
    classificador = pipeline("zero-shot-classification", model=MODELO, revision=commit, device=dispositivo)
    print("Calculando pontuações da amostra de calibração", flush=True)
    s_treino = pontuar(treino, classificador)
    y_treino = treino.rotulo.eq("relevante").to_numpy(dtype=int)
    corte = corte_por_precisao(y_treino, s_treino, .98)
    print("Calculando pontuações da amostra reservada", flush=True)
    scores = pontuar(teste, classificador)
    y = teste.rotulo.eq("relevante").to_numpy(dtype=int)
    selecionados = scores >= corte
    total = int(selecionados.sum())
    acertos = int(y[selecionados].sum())
    resultado = {
        "modelo": MODELO, "revision_resolvida": commit, "corte": float(corte),
        "calibracao_exemplos": len(treino), "teste_exemplos": len(teste),
        "precisao_media_ap": float(average_precision_score(y, scores)),
        "selecionados": total, "acertos": acertos, "falsos_positivos": total - acertos,
        "precisao": acertos / total if total else None,
        "cobertura": acertos / int(y.sum()),
        "limite_inferior_95_unilateral": float(beta.ppf(.05, acertos, total-acertos+1))
        if acertos else 0.0,
    }
    teste = teste.assign(pontuacao=scores, selecionado=selecionados)
    teste.to_csv(PASTA / "zero_shot_predicoes.csv", sep=";", index=False, encoding="utf-8-sig")
    (PASTA / "zero_shot_resultado.json").write_text(
        json.dumps(resultado, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(resultado, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
