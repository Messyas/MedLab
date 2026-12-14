# MedLab — grupo 3

Auditoria de fontes médicas e contagem de tokens, com checkpoints e relatórios. O notebook funciona localmente ou no Google Colab.

## Coleta V3 local completa

`MedLab_Group3_V3_Local.ipynb` é a versão recebida pelo Drive. Execute `python executar_coleta_v3.py` no ambiente do projeto para rodar apenas coleta e relatórios (células 3 a 26), sem as etapas posteriores de pós-processamento e exportação para treino. Use o mesmo `RUN_ID` e contrato para retomar. Os dados ficam em `data/` no disco do projeto; acompanhe a execução em `data/logs/coleta_v3.out.log` e `data/logs/coleta_v3.err.log` quando iniciada com redirecionamento.

Em `MODE = "full"`, FineTranslations não tem o limite de 20 mil linhas nem o limite de um único arquivo, mas conserva filtros de idioma, tamanho e termos médicos. A revisão fixada tem 241 arquivos, cerca de 460 GiB de downloads; os arquivos são baixados por partes e removidos após o processamento, mas os resultados, checkpoints e relatórios também ocupam espaço. A contagem usa `cl100k_base` como referência enquanto o tokenizador do grupo não estiver definido. Consulte o ledger para falhas ou unidades parciais antes de interpretar o total.

## Análise do corpus

Abra `MedLab_Group3_Analise.ipynb` com `uv run jupyter lab` na raiz do projeto. Execute as células para ver volume por fonte e idioma, tamanho dos registros, cobertura da coleta e faixas de termos do FineTranslations. Cada execução usa os checkpoints gravados até aquele momento e salva os gráficos e a amostra de revisão em `data/runs_v3/<RUN_ID>/analise/<data>/`.

O notebook usa a amostra rotulada revisada da primeira análise quando o CSV está disponível. Para avaliar outra amostra, preencha a coluna `rotulo` com `relevante`, `fora do tema` ou `duvidoso` e informe o caminho em `CSV_ROTULADO`. A avaliação calcula precisão e cobertura com domínios de origem separados entre treino e teste.

## Executar localmente

Instale o [uv](https://docs.astral.sh/uv/) e execute nesta pasta:

```powershell
uv sync --locked
uv run jupyter lab
```

Abra `MedLab_Group3.ipynb` e execute as células na ordem. Os arquivos locais ficam em `data/inputs/`; resultados e checkpoints ficam em `data/runs_v3/<RUN_ID>/`.

## Configuração

Na primeira célula de configuração:

- `MODE = "pilot"` limita a coleta e examina até 20 mil linhas de um Parquet. Para ampliar, use `full` e um novo `RUN_ID`.
- `SNAPSHOTS_ONLY = True` mede somente os JSONLs existentes em `data/inputs/` ou `data/cache/`. No Colab, os snapshots podem ser baixados após autenticação.
- `SHARED_TOKENIZER` e `TOKENIZER_REVISION` identificam o tokenizador comum quando estiver disponível. Até então, `cl100k_base` é apenas uma referência.
- Mantenha o mesmo `RUN_ID` e configuração para retomar; `RETRY_UNITS` repete unidades selecionadas.

Arquivos manuais vão em `data/inputs/bulas/`, `tables/`, `decs/` ou `synthetic/`. A DCB configurada é de 2024; verifique a versão atual. O modo completo pode levar horas e consumir bastante espaço. `FINE_PREFETCH` sobrepõe o download ao processamento e pode exigir espaço para dois Parquets.

## Resultados

`summary.csv` contém os totais após deduplicação exata; `progress.csv` mostra o progresso por unidade antes da deduplicação. Consulte o ledger para falhas e pendências. O [relatório M1](RELATORIO_M1.md) registra o piloto anterior e o [plano de sintéticos](PLANO_SINTETICOS.md) descreve a próxima etapa.

As contagens não autorizam uso para treinamento. Revise licenças por fonte, qualidade médica, privacidade e duplicatas entre equipes antes da entrega. O filtro de infectologia é heurístico e a amostra Wikidata não é o DeCS oficial.
