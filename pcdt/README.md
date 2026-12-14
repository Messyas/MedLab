# PCDTs gerais

Execute na raiz do projeto com Python 3.12. A instalação auxiliar já está disponível nesta máquina. Para recriá-la em ambiente novo, use os três primeiros comandos. O último refaz as saídas locais.

```powershell
uv sync
uv pip install --target data/pcdt_tools spacy==3.8.7 https://github.com/explosion/spacy-models/releases/download/pt_core_news_sm-3.8.0/pt_core_news_sm-3.8.0-py3-none-any.whl
uv pip install --target data/pcdt_tools --no-deps Faker==40.69.0
uv run python pcdt/executar.py
```

Os PDFs ficam em `data/pcdt_geral/<letra ou ZZ - Livros>/`. As saídas ficam em `data/pcdt_processado`.

- **extracao** lê o texto por página com PyMuPDF, sem OCR. A ordem de leitura de colunas e tabelas pode variar.
- **anonimizacao** usa spaCy em linhas candidatas. **limpeza** combina candidatos, listas de nomes e contexto, remove links e filtra referências, cabeçalhos e páginas de baixa qualidade. O processo é heurístico. Pode omitir nomes, mascarar termos clínicos ou remover texto útil. O executor apaga os arquivos temporários de texto bruto, candidatos e texto intermediário ao sair. Os scripts individuais deixam os temporários locais.
- **deduplicacao** compara páginas em ordem de arquivo, com os livros ao final. Compara texto sem distinguir caixa ou espaços e conjuntos de sequências de cinco palavras com Jaccard ≥ 0,90 e sequência numérica igual. Não detecta todas as repetições entre edições com paginação diferente. Consulte duplicatas.jsonl e revisao.jsonl para auditar exclusões e problemas de extração.
- **tokenizacao** reserva para validação um PDF com tamanho próximo de 1% dos caracteres. Treina BPE ByteLevel de 32 mil entradas no restante. Use apenas o tokenizer.json desta execução com os arquivos train.bin e val.bin em bpe_local. Cada página termina em <eos>. Os binários usam uint16 little-endian. indice.jsonl informa deslocamento e comprimento em tokens, incluindo EOS. verificar.py decodifica cada página e compara com corpus.jsonl. resumo.json registra os IDs e contagens.

O corpus.jsonl contém source, page e text. A página começa em 1. Para combinar com outra base, use o texto e tokenize com o vocabulário comum. A deduplicação abrange somente esta coleção.
