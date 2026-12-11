# Exportação com retomada do Grupo 3

Use esta versão quando a classificação já terminar. Ela lê os 241 arquivos extraídos
em `data/runs_v3/medlab_g3_full_local_v3/units/finetranslations` e as notas em
`pontuacoes_gpu`, dentro da pasta de trabalho que o notebook anterior chama de
`ROOT` (normalmente `medlab_retomada`).

1. Coloque `finalizar_corpus_retomavel.py` dentro de `ROOT`, ao lado do exportador anterior.
2. No notebook original, rode esta instalação em uma célula:

   ```python
   %pip install datasketch==2.0.0 tiktoken==0.14.0 xxhash==3.6.0
   ```

3. Com `ROOT` e `run_script` já definidos no notebook, execute esta célula no lugar da exportação anterior:

   ```python
   run_script('finalizar_corpus_retomavel.py', '--somente-texto',
              '--corte', '0.60', '--workers', '3', '--hash-minhash', 'xxh32')
   ```

   Se reiniciar o computador, pode executar direto pelo PowerShell, usando o Python
   do ambiente do notebook. Abra o PowerShell na pasta onde criou `.venv-medlab`,
   ajuste o caminho para a sua pasta de trabalho e execute:

   ```powershell
   .\.venv-medlab\Scripts\python.exe -m pip install datasketch==2.0.0 tiktoken==0.14.0 xxhash==3.6.0
   .\.venv-medlab\Scripts\python.exe 'D:\medlab_retomada\finalizar_corpus_retomavel.py' --somente-texto --corte 0.60 --workers 3 --hash-minhash xxh32
   ```

## Como pausar e retomar

Interrompa a célula do Jupyter ou pressione Ctrl+C no PowerShell. Para continuar,
repita o comando com o mesmo corte e hash. O script recarrega o índice global e
refaz somente o arquivo em andamento e os seguintes. Você pode reduzir
`--workers` para `2` ou `1` ao retomar, se quiser limitar o uso da CPU.

A pasta parcial criada pelo exportador antigo não contém o índice e os pontos de
retomada desta versão. A primeira execução da nova versão começa a exportação
do início, aproveitando a coleta e as classificações já salvas.

## Resultado

Os JSONL e o `resumo.json` ficam em
`data/runs_v3/medlab_g3_full_local_v3/resultado_local/texto_curado_corte_0.6`.
Se essa pasta já existe porque a versão anterior concluiu, confira o resultado
entregue antes de rodar uma nova exportação. O programa protege o resultado
existente contra sobrescrita.

O xxHash muda a assinatura usada para detectar quase duplicatas. Em uma amostra
local o conjunto de documentos mantidos coincidiu com o do SHA-1. Para manter
o hash do exportador anterior com datasketch 2.0.0, use `--hash-minhash sha1`
desde o começo da exportação.
