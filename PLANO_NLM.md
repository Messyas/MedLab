# MedLab — coleta local de livros e documentos médicos da NLM

## Objetivo e escopo

Medir quanto texto médico novo a NLM Bookshelf pode acrescentar ao pré-treino do MedLab. Começar pelos 276 candidatos de infectologia já selecionados, depois avaliar o restante do catálogo com filtros baratos. Entregar o texto no idioma original, um inventário auditável e um relatório HTML que abra localmente.

Esta execução cobre as frentes 1 e 5 do levantamento. Douglas College, Nursing Pharmacology, Health Alterations e SciELO ficam para uma rodada independente. O custo principal desta rodada será rede e CPU. Adiar tradução, OCR, inferência por GPU, treino de tokenizador e publicação externa. Medir o rendimento antes de decidir se vale traduzir.

## 1. Preparar os dados e a execução

- Trabalhar na raiz do projeto com Python 3.12, ambiente existente e código em `nlm/`. Usar `requests`, SQLite, XML da biblioteca padrão e o tokenizador já instalado. Guardar as saídas em `data/nlm/`, ignorada pelo Git.
- Ler [instruções da NLM](https://www.ncbi.nlm.nih.gov/sites/books/about/ftp/) e salvar uma cópia datada do [catálogo de acesso aberto](https://ftp.ncbi.nlm.nih.gov/pub/litarch/file_list.csv), com URL, hora UTC e SHA-256. Usar a mesma cópia nas retomadas. Registrar eventuais problemas de codificação.
- Cruzar `data/fontes_infectologia_nlm.csv` com o catálogo por `Accession ID` (NBK). No levantamento inicial havia 9.778 registros, dos quais 276 candidatos e 9.502 restantes. Recalcular a cada nova versão. Relatar IDs ausentes, repetidos e atualizados. Preservar o CSV original.
- Se o CSV local faltar, gerar uma seleção substituta documentada por termos no título, incluindo HIV, tuberculosis, malaria, hepatitis, dengue, Chagas, leishmaniasis, sepsis, meningitis, antimicrobial resistance e variantes em português. Identificar a seleção como reconstruída.
- Usar estados independentes para transferência, extração, revisão de licença, seleção temática e deduplicação. Registrar versão do programa, parâmetros, tempo, bytes e erros. Identificar cada versão por NBK, data de atualização e hash do pacote.

## 2. Piloto barato e retomável

1. Selecionar até 20 títulos de infectologia com semente fixa, incluindo NBK625862, NBK626005 e NBK626168 quando disponíveis. Variar ano e editora. Reaproveitar o piloto no lote completo.
2. Conferir espaço livre e manter uma reserva configurável, inicialmente 5 GiB. Começar com duas transferências simultâneas no total, ajustar às orientações da NLM e respeitar `Retry-After`. Usar timeout e até três novas tentativas espaçadas para falhas temporárias. Avançar nos outros IDs durante falhas isoladas.
3. Construir a URL a partir da coluna `File` e da base `https://ftp.ncbi.nlm.nih.gov/pub/litarch/`. Baixar em fluxo para arquivo temporário, calcular SHA-256 e validar o pacote antes de concluir a transferência. Ler os membros regulares do TAR.GZ diretamente, sem descompactar a árvore inteira.
4. Processar `.nxml` e `.xml` com suporte a namespaces e livros divididos em capítulos. Priorizar corpo, seções, títulos e parágrafos. Preservar a ordem, acentos, números, unidades e texto dentro de marcações. Evitar repetir o mesmo texto de nós pai e filho. Separar referências, sumários, boilerplate, anexos administrativos e tabelas sem estrutura confiável. Marcar pacotes sem texto XML aproveitável.
5. Gravar um fragmento comprimido por obra de forma atômica. Só remover o pacote temporário criado nesta execução após validar fragmento, metadados e estado persistente. Conservar hash e URL para recuperação. Reutilizar arquivos anteriores válidos.
6. Conferir manualmente três capítulos contra o XML, simular interrupção e repetir o piloto. Verificar que IDs, hashes, contagens e texto não se duplicam. Medir bytes por obra, tempo e espaço máximo temporário. Corrigir problemas e prosseguir automaticamente.

## 3. Ampliar com controle de custo

- **Lote A — infectologia.** Percorrer todos os IDs iniciais disponíveis. A seleção por título é preliminar. Confirmar relevância por título, resumo e seções, registrando termos e motivo da decisão.
- **Lote B — demais publicações.** Subtrair os IDs do lote A antes de selecionar. Classificar primeiro pelos metadados locais. Priorizar livros e revisões de medicina clínica, doenças infecciosas, imunologia, microbiologia, farmacologia, diagnóstico, epidemiologia e saúde tropical. Registrar exclusões administrativas e títulos inconclusivos. Testar uma amostra determinística de 30 inconclusivos para detectar perdas e revisar as regras antes de expandir.
- Processar os candidatos elegíveis em lotes de 100, atualizando o HTML e o estado a cada lote. Se o disco atingir a reserva, fechar o lote com segurança, gerar o relatório parcial e informar o comando de retomada. Separar itens não selecionados de downloads que falharam.

## 4. Medir o ganho para o MedLab

| Verificação | Como executar |
|---|---|
| Proveniência | Guardar NBK, título, editora, ano, idioma, tipo da publicação, URL, capítulo, seção, arquivo interno e versão. Distinguir idioma declarado de inferido. |
| Licença | Ler as permissões da obra e do capítulo, guardar texto ou trecho de evidência e URL. Separar CC0/domínio público, CC BY, CC BY-SA, NC, ND, outras, conflitos e desconhecidas. Acesso aberto por si só não comprova autorização para tradução ou redistribuição. |
| Qualidade | Marcar texto truncado, caracteres inválidos, páginas administrativas e possíveis dados identificáveis. Manter itens duvidosos em revisão. Registrar descartes com motivo. |
| Duplicação | Comparar hashes do texto normalizado por seção e parágrafo dentro da NLM e contra `data/pcdt_processado/corpus.jsonl` e `data/ses_processado/corpus.jsonl`. Usar índice em disco. Preservar diferenças numéricas e edições substantivas. Registrar a origem de cada duplicata. |
| Outras equipes | Usar DOI, PMID, PMCID, ISBN e títulos com edição quando existirem manifestos locais de PMC, Frente BR e EPFL. Marcar semelhanças para revisão. O hash textual não detecta traduções. Informar explicitamente as bases indisponíveis. |
| Tokens | Contar em lotes com `data/ses_processado/bpe_local/tokenizer.json`, registrar hash, idioma e política de EOS. Usar o mesmo critério em todas as etapas. Medir originais, texto limpo e texto único. Não extrapolar tokens traduzidos como medição. |

## 5. Entregas em data/nlm/

- `estado.sqlite` e `catalogos/` para retomada e reprodução.
- `manifesto.csv` com uma linha por versão de publicação, inclusive exclusões, falhas e pendências.
- `corpus_candidato.jsonl.gz` com texto único por seção e proveniência, incluindo situação da licença. Manter material pendente em `revisao.jsonl.gz` separado dos candidatos selecionados. Registrar vínculos em `duplicatas.jsonl.gz`.
- `resumo.json` com métricas, filtros, parâmetros, cobertura das comparações e data da execução.
- **`relatorio_nlm.html`** em português, autônomo, compatível com navegador offline. O gerador deve funcionar a partir das saídas locais sem repetir downloads ou tokenização.

### Perguntas que o HTML deve responder

1. **O que foi baixado?** Mostrar data, versão do catálogo, estado parcial ou concluído e cartões com obras, capítulos, tamanho, tokens e ganho líquido. Explicar a diferença entre publicação, capítulo e seção.
2. **Qual a composição?** Gráficos por tema, idioma, editora, década, tipo e licença. Permitir alternar obras e tokens. Separar infectologia das demais áreas e explicitar denominadores e categorias desconhecidas.
3. **Quanto foi aproveitado?** Exibir o funil por lote e total, desde o catálogo até o texto único. Mostrar perdas por motivo, duplicatas internas e externas e material pendente de revisão. Separar o volume baixado do volume elegível para tradução.
4. **Quais obras mais contribuíram?** Ranking por tokens líquidos e tabela pesquisável por NBK e título, com filtros de tema, licença, idioma e estado, link oficial, ano e contagens. Usar paginação para manter a navegação rápida.
5. **Quanto custou e o que falta?** Informar tempo, bytes transferidos, falhas, cobertura das bases comparadas e limitações. Apresentar estimativas futuras separadas das medições.

Incorporar estilos, gráficos e dados agregados no próprio HTML. Escapar metadados externos e evitar incluir texto integral ou dados pessoais. Testar abertura offline, filtros, tabela, totais e apresentação em tela pequena.

## 6. Critério de conclusão

Implementar uma CLI equivalente aos comandos abaixo e documentar os comandos reais usados.

```powershell
.venv\Scripts\python.exe -m nlm executar --etapa piloto
.venv\Scripts\python.exe -m nlm executar --etapa infectologia --retomar
.venv\Scripts\python.exe -m nlm executar --etapa restante --retomar
.venv\Scripts\python.exe -m nlm relatorio
.venv\Scripts\python.exe -m nlm verificar
```

Concluir quando cada ID tiver uma situação registrada, as tentativas recuperáveis estiverem esgotadas, a retomada tiver sido testada e as contagens do corpus, manifesto, resumo e HTML coincidirem. O piloto integra o lote A. Cada título entra uma vez no total da versão corrente. Identificar qualquer cobertura parcial e entregar caminhos absolutos para os resultados.
