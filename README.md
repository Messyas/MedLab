# MedLab — grupo 3

Auditoria de fontes médicas e contagem de tokens, com checkpoints e relatórios. O notebook funciona localmente ou no Google Colab.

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
