# Grupo 3 — resultado da auditoria M1

Executado em 4 de dezembro de 2026 (America/Manaus), `RUN_ID=auditoria_m1_piloto_real_20261204`, com os três JSONLs da pasta do grupo, fontes públicas acessíveis e FineTranslations. A execução é um piloto; as contagens são do tokenizador de referência `cl100k_base`, sem EOS/BOS, após deduplicação exata global. Não são tokens definitivos do modelo, nem volumes aprovados para treinamento.

| Fonte | Tokens de referência | Condição |
|---|---:|---|
| PCDT | 1.479.637 | Parcial: snapshots e descoberta limitada; PDFs com páginas pendentes. Filtro lexical exige revisão. |
| Conitec e bulas | 143.825 | Diretrizes coletadas; bulas não fornecidas. |
| Terminologias | 1.481.482 | SIGTAP competência 202611 e DCB maio de 2024; CID independente falhou. |
| Wikidata/MeSH | 175.525 | Subconjunto bilíngue, não o DeCS oficial; 189 duplicatas de registros removidas. |
| FineTranslations | 3.311.509 | Um Parquet, 20.000 de 287.000 linhas examinadas; 1.054 registros passaram no filtro lexical. Traduções automáticas e filtro não validados clinicamente. |
| Sintéticos | não medidos | Nenhum registro aprovado foi fornecido. |

A auditoria usou uma versão histórica da [lista DCB de maio de 2024](https://www.gov.br/anvisa/pt-br/assuntos/farmacopeia/dcb/2-2024-lista-consolidada-dcb-mai.xlsx); a [Anvisa aponta uma lista mais recente](https://www.gov.br/anvisa/pt-br/assuntos/noticias-anvisa/2026/anvisa-publica-lista-atualizada-das-denominacoes-comuns-brasileiras-2). O link do CID retornou falha de conexão. A tabela SIGTAP inclui códigos CID, mas não substitui a coleta completa independente de CID. A verificação de e-mails e CPF é parcial; não substitui auditoria de privacidade.

## Direitos e condições de uso

O fichamento original afirma que todas as fontes são comercializáveis, mas não apresenta evidência suficiente por documento. Não adotar essa coluna como autorização. O [manual do Ministério da Saúde](https://bvsms.saude.gov.br/bvs/publicacoes/procedimentos_normalizacao_publicacoes_ministerio_saude_3ed.pdf) descreve, para suas publicações, reprodução com atribuição e sem fins lucrativos; é necessário verificar cada obra e a finalidade concreta. O [Wikidata](https://www.wikidata.org/wiki/Wikidata%3AFor_developers) informa CC0 para seus dados, sem estender essa condição ao DeCS oficial. O cartão do [FineTranslations](https://huggingface.co/datasets/HuggingFaceFW/finetranslations) informa ODC-BY e condições do Common Crawl; direitos das páginas subjacentes continuam a revisar. As sinalizações de licença são operacionais e não representam parecer jurídico nem aprovação clínica.

## Trabalho restante

- Obter a versão atual e autorizada de CID, DCB, DeCS e bulas, com fonte, licença, versão e hash.
- Revisar os títulos e as páginas coletadas, cobertura, PDFs sem texto, qualidade das tabelas e traduções, dados pessoais, documentos duplicados e proximidade com avaliações. Filtro lexical não é classificador médico validado.
- Revisar licença e eventual autorização de cada documento e registrar evidências. Não há PCDT, Conitec, SIGTAP, DCB ou FineTranslations aprovados para uso neste relatório.
- Treinar ou obter o tokenizador único combinado e sua revisão; fechar o formato dos fragmentos, EOS e mistura com as demais equipes. A [reunião 2](https://drive.google.com/file/d/1_8wObVhfrevMUTaQfSJtzETNcLtiBSde/view) exige tokenizador único, mas não informa um arquivo ou revisão final.
- Executar a coleta integral ou um escopo acordado, checar falhas e produzir dados de treino com a política acordada. Os alvos do planejamento não são números medidos.
- Para sintéticos, seguir `PLANO_SINTETICOS.md`; selecionar geradores e dados autorizados e obter auditoria médica real antes de aprovar registros.

Relatórios detalhados, inventário de licenças, corpus de auditoria e ledger: `data/runs_v3/auditoria_m1_piloto_real_20261204/reports/20261205T002448_942532Z/`. Os JSONLs do corpus de auditoria não constituem liberação para treino.
