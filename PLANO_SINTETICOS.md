# Plano de sintéticos médicos — proposta para revisão

Objetivo: preparar reescritas de fontes científicas e normativas selecionadas, mantendo rastreabilidade. A meta de 1,1 bilhão de tokens é apenas estimativa do planejamento; não foi produzida nem medida. A execução e o uso dependem dos direitos de cada fonte e dos termos dos modelos.

1. Selecionar documentos com licença e permissão de uso registradas, versão, URL e hash; separar conjuntos reservados de avaliação antes de gerar.
2. Definir com a equipe 3 a 4 modelos geradores, versões, infraestrutura e condições de uso. Registrar prompt, parâmetros, modelo e revisão em cada registro.
3. Gerar um piloto pequeno, mantendo `parent_id`, trecho e documento de origem, e instruir o modelo a não inventar números, doses, contraindicações ou recomendações.
4. Filtrar dados pessoais e segredos, duplicatas e proximidade com benchmarks; registrar as razões de exclusão sem substituir a revisão humana.
5. Avaliar amostras estratificadas por um profissional médico, especialmente doses, condutas, contraindicações, atualidade e fidelidade à fonte. Registrar parecer, responsável e data; corrigir o processo conforme os erros.
6. Somente após aprovação explícita, registrar `medical_review=approved` no JSONL e medir com o tokenizador comum congelado. Separar licença da fonte, permissão do gerador e aprovação clínica.

Campos mínimos atuais para entrada no notebook: `text`, `source_url`, `license`, `model`, `parent_id`, `medical_review`. Recomenda-se também `model_revision`, `prompt_version`, `source_sha256`, `generation_parameters`, `reviewer`, `review_date` e decisões de privacidade e deduplicação. Não foram gerados registros para preencher a meta.
