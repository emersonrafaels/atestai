# Atest.AI: código, dataset sintético e painel de demonstração

Implementa o fluxo da apresentação v26. Cada chamado passa pelo **checklist mínimo**, por três validações (**escopo**, **orçamento** e **evidências fotográficas**, que incluem a **leitura por OCR dos documentos** anexados: relatório de atendimento manuscrito, termo, laudo, nota ou print de preço, em foto ou PDF) e recebe um **score de 0 a 100** pela régua do deck. O resultado é um **parecer** em modo copiloto: o modelo aponta, a régua decide, a pessoa analista confirma.

Todos os dados são fictícios: agências, fornecedores, CNPJs, valores e fotos.

## Como rodar

```bash
pip install -r requirements.txt
cp config/.secrets.toml.example config/.secrets.toml   # chaves de API (só para o modo API)
python main.py                                         # painel em http://localhost:8000
python main.py --port 8080                             # painel em outra porta (sobrescreve [panel.port])
```

Sem argumentos, o que `main.py` faz vem de `config/settings.toml` (`[default.execution] action`):

| `action` | O que faz |
|---|---|
| `"panel"` | sobe o painel web |
| `"batch"` | roda os chamados e grava pareceres, CSV e métricas em `output/runs/<id>/` |
| `"validate"` | roda o conjunto de validação e aplica o **portão de qualidade**; sai com código 1 se reprovar (use no CI) |

### Estilo Lambda: um chamado por evento

`main.lambda_handler(event, context)` recebe um chamado, roda o pipeline e devolve o parecer em JSON, sem gravar no banco nem em `output/runs/` (código em `atest/handler.py`). Na AWS Lambda, configure o handler como `main.lambda_handler`. Para rodar localmente:

```bash
python main.py --ticket 00534519        # chamado que já está em data/tickets/
python main.py --event evento.json      # evento completo ("-" lê da entrada padrão)
```

Formatos de evento:

```jsonc
{"ticket_id": "00534519"}                                   // chamado da pasta de dados
{"ticket": { /* conteúdo do ticket.json */ },
 "attachments": [{"file_name": "foto.jpg", "content_base64": "..."},
                 {"file_name": "Orcamento.xlsx", "s3_uri": "s3://bucket/chave"}]}
```

Se o `ticket` não trouxer a lista `attachments`, ela é montada a partir dos arquivos enviados. Resposta: `{"ok": true, "status": 200, "run_id": ..., "ticket_id": ..., "assessment": {...}}`, ou `{"ok": false, "status": 400|404|500, "error": "..."}`. Quando o evento vem de API Gateway ou Function URL (tem `requestContext`), o pedido vai no `body` e a resposta sai com `statusCode` e `body`.

- O envio ao modelo é sempre síncrono, ignorando `batch.kind = "batch"`: a Message Batches API pode levar horas.
- Na Lambda, só `/tmp` aceita escrita: cache, logs, saídas e banco vão automaticamente para `/tmp/atest/`.
- O limite de carga de uma invocação síncrona é 6 MB: chamados com muitas fotos devem mandar os anexos por `s3_uri`, e a função precisa de `s3:GetObject` no bucket.
- Modo e modelos vêm da mesma configuração (`ATEST_ENV`, `ATEST_EXECUTION__MODE=api`, chaves no ambiente).

Outros comandos:
- `python -m pytest -q`: testes (regras, planilhas, integridade das fotos, pipeline, SDK com servidor falso, Message Batches, provedores, roteamento e contingência, métricas, API do painel, gerador de fotos).
- `python examples/api_smoke_test.py`: duas chamadas rápidas (texto e foto) para validar a chave e o modelo.
- `python examples/copilot_flow_langgraph.py`: o fluxo de revisão humana em LangGraph (veja abaixo).

## Padrões de código

- **Código em inglês** (módulos, classes, funções, variáveis, campos, chaves de configuração, colunas do banco, rotas da API, valores de enum). **Comentários, docstrings, prompts, mensagens e textos de tela em português do Brasil.**
- Os prompts (`config/prompts.toml`) e as descrições dos campos das saídas estruturadas (`atest/llm_schemas.py`) são instruções ao modelo e ficam em português; quando citam um campo ou valor do esquema, usam o nome em inglês (ex.: `vague_scope`, `"yes"`/`"no"`).
- O contrato com quem preenche o orçamento continua em português: abas `Chamado`/`Itens`, tabelas `tbChamado`/`tbItens` e os rótulos das colunas.
- PEP 8 com `ruff` (`ruff check` e `ruff format`, configuração em `pyproject.toml`); tipagem em todo o código; Pydantic v2 nos modelos de domínio, configuração e saídas do modelo.
- Orientação a objetos onde há estado ou variação de comportamento (veja **Arquitetura**); funções puras para utilitários pequenos (`formatting.py`, hashing de imagens).

## Arquitetura

```
Application (main.py)
 └─ BatchRunner ─── ComponentFactory ─→ LlmClient (ProviderClient | BatchClient | SimulatedClient)
     │                                → PhotoIndex (hashes do histórico, com HashCache)
     │                                → Orchestrator
     ├─ Orchestrator ─ AnalysisContext (estado de um chamado)
     │   └─ AnalysisStage (ABC), em ordem:
     │       ChecklistStage → ScopeStage → RelatedTicketsStage → QuoteStage → PhotoStage → DocumentStage
     │       → ScoringStage → AssessmentStage
     │       (cada etapa recebe Settings, References e ScoreCalculator; o checklist pode encerrar a análise)
     ├─ RunOutputWriter (output/runs/<id>/)
     ├─ GroundTruthEvaluator + ValidationReporter (métricas e portão de qualidade)
     └─ Database (SQLite)
```

Trocar, remover ou acrescentar uma etapa é passar outra lista em `Orchestrator(..., stages=[...])`. Toda etapa herda de `AnalysisStage` e implementa `run(ctx)`.

## Configuração (Dynaconf + TOML)

| Arquivo | Conteúdo |
|---|---|
| `config/settings.toml` | execução, modelos e provedores, lote/batch, caminhos, painel, validação, observabilidade, custos |
| `config/rubric.toml` | pesos 20/40/40, faixas 85/70, descontos por severidade, tipos de apontamento, tolerâncias |
| `config/checklists.toml` | itens obrigatórios por esteira × categoria × tipo de manutenção × momento |
| `config/catalog.toml` | cadastro de categorias (com a esteira), sintomas (com as categorias em que valem) e locais do chamado |
| `config/prompts.toml` | os prompts de sistema de cada tarefa (em português), com versão |
| `config/.secrets.toml` | chaves de API e credenciais da IARA (fora do git) |
| `config/settings.local.toml` | ajustes só desta máquina, ex.: usar a IARA dentro do Itaú (fora do git; modelo em `config/settings.itau.toml.example`) |

Ambientes `[default]`, `[development]` e `[production]`, escolhidos por `ATEST_ENV`. Qualquer chave pode ser sobrescrita por variável de ambiente: `ATEST_MODELS__MAIN="openai:<modelo>"`, `ATEST_PIPELINE__PHASE=1`. Tudo é validado por Pydantic ao carregar (`atest/config.py`): erro de digitação no TOML falha na hora, não no meio de um lote.

### O que o painel mostra (`[ui]`)

A seção `[ui]` do `settings.toml` liga e desliga partes do painel web, por ambiente: seções do topo (Cenários, Validação, Backtest, Operação, Configuração), abas do chamado, controles da barra de execução (provedor, modelos, envio, Novo chamado, lote), conjuntos de chamados escondidos e o aberto ao entrar, exportar e apagar, selos e ajuda, a seção aberta ao entrar e um aviso fixo no topo. Exemplo para produção:

```toml
[production.ui.sections]
scenarios = false

[production.ui.ticket_list]
default_dataset = "all"
hidden_datasets = ["scenarios", "validation"]
```

Ou pontualmente: `ATEST_UI__SECTIONS__SCENARIOS=false`. O portal (Configuração › Painel web) ajusta as mesmas chaves sem reiniciar; ele guarda só o que mudou, e o resto segue o arquivo do ambiente. Configuração só se esconde pelo arquivo (aí a API `/api/admin` também fecha), e Novo chamado, lote e apagar desligados são recusados também pela API. As escolhas do painel não entram na assinatura da configuração: não mudam a análise.

## Trocar de LLM: Anthropic, OpenAI, Gemini ou IARA

O pipeline não conhece nenhum SDK. Ele monta uma `Request` neutra (texto, imagens e PDFs como `TextPart`, `ImagePart`, `DocumentPart`) e pede uma saída Pydantic; cada provedor em `atest/providers/` traduz para a sua API de saída estruturada:

| Provedor | Saída estruturada | Lote assíncrono |
|---|---|---|
| `anthropic` | `messages.parse(output_format=...)`, prompt de sistema com cache | Message Batches API (−50%) |
| `openai` | Responses API, `responses.parse(text_format=...)` | — (cai para síncrono) |
| `google` | `google-genai`, `response_schema=<Pydantic>` | — (cai para síncrono) |
| `iara` | IARA GenAI (Itaú), `chat.completions.create` com `response_format` JSON Schema estrito | — (cai para síncrono) |

Trocar é só configuração, no formato `"provedor:modelo"`:

```toml
[default.models]
main = "anthropic:claude-sonnet-5-5"   # escopo, orçamento, fotos
fast = "anthropic:claude-haiku-5-5"    # anexos, redação do parecer

[default.models.tasks]                 # um modelo diferente por tarefa
photos = "google:<modelo-gemini>"

[default.models.fallback]              # usado só em erro transitório (sobrecarga, limite de taxa)
main = "openai:<modelo-openai>"
```

Um provedor novo é uma subclasse de `Provider` com `generate(request, output)` e uma linha em `providers.register("nome", fabrica)`. Opções próprias dele ficam em `[default.llm.provider_options.<nome>]` e chegam como argumentos da fábrica. O painel mostra quais provedores a configuração usa e avisa se falta credencial.

### Rodando no Itaú (IARA GenAI)

Dentro do banco, todo LLM passa pela IARA. Fora dele, nada muda (Anthropic). O pipeline, o painel, os custos, o cache e a validação são os mesmos; só a configuração troca.

1. Instale o SDK pelo Artifactory interno: `pip install iara_genai_sdk` (mais `pypdf`, se for usar `pdf_mode = "text"`).
2. Credenciais da aplicação em `config/.secrets.toml` (`iara_client_id`, `iara_client_secret` e, opcional, `iara_access_token`) ou nas variáveis `IARA_CLIENT_ID`, `IARA_CLIENT_SECRET` e `IARA_ACCESS_TOKEN`.
3. `cp config/settings.itau.toml.example config/settings.local.toml`. Esse arquivo fica fora do git e é carregado depois do `settings.toml`; ele troca os modelos para `iara:gpt-4.1` e escolhe o ambiente da IARA (`dev`, `homol` ou `prod`). Com `ATEST_ENV=production`, o ambiente vira `prod`.
4. Antes de rodar o lote, teste com `python examples/api_smoke_test.py`.

Modelos: o catálogo da IARA fica em `[default.llm.provider_options.iara.models]`, agrupado por backend (`azure_openai`, `bedrock`, `vertex`), como na página "Modelos" da documentação. Com a IARA escolhida, o painel lista esses modelos com campo de busca. `iara:claude-sonnet-5` vai sozinho para o `bedrock`. Um modelo fora do catálogo usa o backend padrão (`provider = "azure_openai"`), e `iara:bedrock/<modelo>` força o backend. Os modelos em `text_only` não leem imagem: o painel os marca como "só texto", e o adaptador os recusa, com erro claro, nas tarefas com fotos e anexos. Eles servem para tarefas de texto em `[models.tasks]` (`scope`, `quote_review`, `assessment`). Ficaram fora do catálogo os embeddings, o áudio, a geração de imagem e os modelos `-batch`. Se o backend recusar alguma coisa, ajuste em `[default.llm.provider_options.iara]`, sem mexer no código:

| Opção | Padrão | Alternativas |
|---|---|---|
| `json_mode` | `"json_schema"` (schema estrito no `response_format`) | `"json_object"` (JSON livre e schema no prompt) · `"prompt"` (sem `response_format`) |
| `pdf_mode` | `"file"` (PDF enviado como arquivo) | `"text"` (texto extraído localmente com `pypdf`) |
| `enable_polling` | `true` | `false` |
| `max_concurrent` | `2` (chamadas ao mesmo tempo por modelo, somando todos os chamados e execuções do processo) | `1` se a cota for baixa; mais, se houver folga |
| `rate_limit_max_wait_s` | `300` (quanto cada chamada espera a cota voltar) | mais, para lotes sem pressa |

Limite de uso (erro 429, `RateLimitError`): quando a IARA recusa uma chamada, todas as chamadas daquele modelo param até a cota voltar (o tempo que a IARA pedir, ou 5, 10, 20, 40, 60... s) e depois seguem, no máximo `max_concurrent` por vez. Cada recusa gera o evento `iara_rate_limited`. Esse tempo de espera não conta no tempo limite da chamada. Se a cota não voltar em `rate_limit_max_wait_s`, a etapa falha com a mensagem original da IARA no detalhe; rodar de novo aproveita do cache as chamadas que já deram certo.

Alguns modelos pela IARA (ex.: Claude via Bedrock) devolvem campos lista/objeto como string com JSON dentro, às vezes com o objeto inteiro repetido (`{"attachments": "{\"attachments\": [...]}"}`). O adaptador corrige isso antes de validar, só onde o schema pede lista/objeto, e registra o evento `iara_json_repaired` (nível INFO, só no `output/logs/atest.jsonl`, sem aviso no terminal). Texto livre que não é JSON continua sendo erro.

Resposta cortada no limite de saída (`finish_reason = "length"`): o erro e o evento `iara_truncated` dizem quantos tokens o modelo gerou de fato. Se foi bem menos que o pedido, quem corta é a IARA/backend (o evento sobe para AVISO); aí não adianta pedir mais tokens, só dividir o pedido ou trocar o modelo. Para não estourar, a conferência do orçamento (`quote_review`) vai em lotes de 20 itens quando o orçamento é maior que isso (a cobertura dos serviços pedidos sai do primeiro lote, que vê o orçamento inteiro), e um lote cortado é refeito em duas metades, como já acontecia com fotos, documentos e identificação dos anexos.

A Batch API da IARA ainda não está integrada: no modo Lote, as chamadas para `iara:` saem síncronas, com o paralelismo de `[pipeline].parallel`, e sem o desconto de lote. Os preços em `[default.costs.prices."iara:gpt-4.1"]` são os de lista da OpenAI, só como referência.

## LangChain e LangGraph: onde (não) usar

**Não usamos no pipeline de análise, de propósito.** Ele é uma sequência fixa (checklist → escopo → orçamento → fotos → score → parecer), com decisão por regra e saídas estruturadas. A camada própria de provedores mantém o que importa aqui e que um framework esconderia ou dificultaria: Message Batches (−50% no batch horário), cache de prompt, custo por chamada, rastro de cada chamada com versão e hash, e testes com o SDK real contra um servidor falso.

**LangGraph faz sentido no fluxo em volta da análise**, e `examples/copilot_flow_langgraph.py` mostra isso rodando:
- **pausa para a pessoa analista** (modo copiloto) que pode durar dias, com `interrupt()`, sem prender processo;
- **estado durável** entre pausa e retomada (checkpointer; em produção, Postgres, com `thread_id` = id do chamado);
- **ciclo**: pedir complemento ao fornecedor, esperar o reenvio e analisar de novo;
- **roteamento**: checklist incompleto volta direto ao fornecedor; aprovado segue; o resto vai para a fila.

O `Orchestrator` inteiro vira um único nó do grafo. Também passa a valer a pena se a análise virar agente (o modelo decidindo consultar a LPU, o histórico da agência ou pedir outra foto).

## Boas práticas de versionamento e uso de LLM aplicadas

- **Prompts versionados** em `config/prompts.toml` (`version`); cada chamada grava `prompt_version`, `prompt_hash` (do texto efetivo) e `schema_hash` (da saída Pydantic).
- **Modelo efetivo registrado**: além do alias configurado, cada chamada grava o `resolved_model` devolvido pelo provedor. Em produção, fixe snapshots datados.
- **Assinatura da configuração**: `cfg.signature()` resume régua + prompts + modelos + parâmetros. Vai em cada parecer e em cada rodada de validação, para comparar versões lado a lado.
- **Portão de qualidade antes de publicar**: mudou prompt, régua ou modelo? `action = "validate"` roda o conjunto de validação e reprova se acurácia, kappa, F1 dos apontamentos ou erro do score passarem dos limites de `[validation]`.
- **Saída estruturada sempre** (JSON Schema a partir do Pydantic), com as descrições dos campos servindo de instrução.
- **O modelo aponta, a régua decide**: preço × LPU, duplicidade, hash e data das fotos, notas, score e recomendação são regra, auditáveis e reprodutíveis.
- **Cache** de prompt (provedor) e cache em disco das respostas (chave = provedor + modelo + prompt + conteúdo + schema).
- **Apontamentos que se absorvem**: `absorbs` num tipo da régua faz o tipo absorvido seguir como evidência sem descontar (ex.: `missing_after_photo` absorve `photo_mismatch`, o mesmo problema visto por outro ângulo). O painel refaz a conta se o analista marcar o mais amplo como improcedente.
- **"Não deu para confirmar" não é "não tem"**: a foto do depois volta como `done_service` (`yes`/`partial`/`no`/`undetermined`). Resultado visível com local não confirmável vira `after_photo_unconfirmed_location` (média, reduz confiança), e não `missing_after_photo` (alta).
- **Quantidade "não dá para conferir" não é "acima"**: quando o escopo não permite estimar a quantidade (o modelo devolve `expected_quantity_max = -1`), o item vira `unverifiable_quantity` (médio, reduz confiança, item inteiro em questão), e não `quantity_above_expected`.
- **Itens sem foto**: os itens físicos cobrados que nenhuma foto evidencia (`items_without_photo` da análise de fotos, inclusive quando as fotos mostram menos unidades do que as cobradas) viram um apontamento `item_without_photo` (médio, desconta uma vez).
- **Materialidade**: cada tipo desconta uma vez por validação. Por isso, quando o valor potencial divergente chega a `relevant_amount_at_issue_pct` do orçamento (padrão: 50%), entra `relevant_amount_at_issue` (médio, na nota do orçamento). Seis itens com o mesmo problema deixam de pesar como um só.
- **Escopo vago pesa alto**: `vague_scope` é de severidade alta, porque escopo vago impede conferir orçamento e fotos.
- **Chamado duplicado na mesma agência pede conferência**: `possible_duplicate_ticket` tem `review = true` e leva à análise detalhada antes de qualquer devolução (só a trava vem antes). Veja **Chamados da mesma agência**.
- **Contingência** só em erro transitório; erro definitivo não troca de modelo e aparece.
- **Custo por chamado** em USD e BRL, com desconto de batch; **observabilidade** em JSON lines com ids de execução e chamado; persistência em SQLite.
- **Feedback do copiloto** (aceitar, ajustar, discordar) gravado por parecer: vira dado rotulado para a próxima validação.

## Chamados da mesma agência (possível duplicidade)

É comum a agência abrir mais de um chamado para o mesmo problema: pessoas diferentes, reabertura, pedido repetido por
urgência, categoria escolhida diferente. Depois da leitura do escopo, a etapa `RelatedTicketsStage` (`atest/related.py`)
compara o chamado com os outros da **mesma agência**: mesmo código ou, quando um dos dois não tem código, mesmo nome
normalizado (sem acento, "Ag.", "Agência", "Itaú" e pontuação).

Quais chamados entram é parametrizado na régua (`[rubric.related_tickets]` em `config/rubric.toml`, editável no portal,
aba Régua do score):

| Parâmetro | Padrão | O que faz |
|---|---|---|
| `window_days` | 5 | entram os chamados da agência abertos até N dias antes da abertura deste (os abertos depois ficam fora: o duplicado é o mais novo) |
| `include_still_open` | `true` | entram também os que **seguem abertos**, abertos antes da janela, qualquer que seja a data |
| `closed_statuses` | approved, rejected, cancelled, closed, completed, paid | situações de encerrado; qualquer outra conta como aberto |
| `min_probability` | 70 | chance (%) de ser o mesmo problema a partir da qual vira `possible_duplicate_ticket` (análise detalhada) |
| `show_probability` | 40 | a partir desta chance o chamado aparece no parecer como relacionado, sem descontar |
| `max_candidates` | 8 | chamados comparados pelo modelo (mesma categoria e abertura mais próxima primeiro) |
| `enabled` | `true` | liga e desliga a etapa |

A seleção dos candidatos é regra; o modelo (tarefa `related_tickets`, só texto, modelo rápido) lê escopo, solução, local,
categoria e itens de cada um e devolve a relação (`same_problem`, `related`, `different`) e a chance; a régua decide.
O resultado fica em `Assessment.related` e na aba **Agência** do painel (os dois escopos lado a lado, o que coincide, o que
difere e o link para abrir o outro chamado). Os conjuntos sintéticos (`validation`, `itau`, `scenarios`) ficam fora da
comparação (`[pipeline] related_skip_datasets`): eles sorteiam agência e data, então dois chamados deles na mesma agência
são coincidência do gerador e o gabarito não conta com isso.

## O painel

- **Cenários**: acha chamados por tipo de problema (escopo mal preenchido, orçamento com vários erros, foto de outro ambiente, checklist incompleto...). Mostra o catálogo com um chamado por cenário e, para cada tipo, os chamados de todos os conjuntos cujo gabarito traz aquele problema. Um clique abre o chamado na Análise; **Selecionar** marca todos para analisar de uma vez. A mesma lista fica em [`docs/cenarios.md`](docs/cenarios.md). No topo, um filtro por **conjunto de dados** mostra o que esperar de cada conjunto; nos **Casos Itaú - Salesforce** (sem gabarito), um roteiro por chamado diz o resultado esperado, os apontamentos plantados, o que mostrar na tela, os chamados ligados e o último parecer. O roteiro fica em [`data/demo_guide.toml`](data/demo_guide.toml), editável à mão (um teste confere que cobre todos os chamados `casos`).
- **Análise**: lista de chamados (filtro por conjunto e esteira; busca por nº do chamado — vários de uma vez —, agência, fornecedor ou texto; e, em **Filtros**, agência por nome ou código (418 = 0418), etapa, tipo, categoria, local, fornecedor, parecer — inclusive "possível duplicado" e "diferente do gabarito" —, impede abertura, valor orçado, data de abertura e fotos; os filtros ficam salvos no navegador), modo simulado ou API, régua Fase 1/2, síncrono ou batch. Abas: entrada do chamado, parecer (carimbo, notas, apontamentos, mensagem ao fornecedor, feedback), escopo, orçamento, fotos, documentos (transcrição por OCR, campos lidos e divergências com o chamado) e chamadas ao modelo; o botão **Exportar** fica ao lado: relatório em PDF (pela impressão do navegador) ou HTML, com o chamado, o parecer e as fotos, ou o parecer em JSON. **Novo chamado** envia a planilha (só os itens) e as fotos e documentos pela tela. Em **Novo chamado › Cadastrar em lote**, uma planilha-manifesto (modelo para baixar, com as abas Instruções e Listas) traz uma linha por chamado com os dados e os caminhos do Excel de orçamento (`planilha_orcamento`) e da pasta de fotos e documentos (`pasta_anexos`, opcional): a pessoa escolhe a pasta do lote no navegador (os arquivos sobem com o caminho relativo) e/ou informa uma pasta base no disco do servidor (`[panel] import_local_paths` / `import_roots`). Uma prévia valida cada linha (cadastro, arquivos, orçamento) antes de gravar; os ids saem em ordem de abertura. Colunas opcionais para backtest: `data_encerramento` e `decisao_real`.
- **Validação**: roda um conjunto inteiro (ou uma amostra) e mostra a leitura de ciência de dados: portão de qualidade, acurácia com IC 95% por bootstrap, kappa de Cohen, F1 de "pegar problema", matriz de confusão, dispersão do score, precisão/cobertura/F1 por tipo de apontamento, acurácia por categoria, valor em questão, latência e custo p50/p95, e os casos divergentes.
- **Validação › Backtest**: escolhe chamados (por lote importado, conjunto, esteira ou período de abertura) e os reanalisa em ordem de abertura, em ondas por dia: um chamado só começa quando os abertos antes dele terminaram. Opções: ordem cronológica (e mesmo dia em paralelo ou um a um), base de comparação da duplicidade e das fotos reaproveitadas (toda a base ou só os chamados do backtest + histórico) e situação na data ("segue aberto" pela data de encerramento, sem o modelo ver a situação de hoje). O relatório tem abas: **visão geral** (recomendações por mês, score — distribuição, notas por validação, confiança e erro contra o gabarito —, valor em questão, sobrepreço, duplicidades, fotos reaproveitadas, custo); **apontamentos** por tipo (chamados, travas, desconto médio, valor, precisão e cobertura contra o gabarito, quantos a decisão real também parou) com os textos de cada apontamento; **orçamento** (itens contra o preço de contrato/LPU, sobrepreço, quantidade acima do máximo, maiores valores em questão e erros de valor contra o gabarito); **recortes** por categoria, esteira e fornecedor; **concordância** (matrizes de confusão, kappa, precisão e cobertura das paradas); **operação** (chamadas, tokens, custo e tempo por tarefa e etapa, modelos usados); e a **linha do tempo**, em que cada chamado abre com apontamentos, itens, resumo e o que faltou ou sobrou contra o gabarito. **Comparar com** põe outra rodada lado a lado nos chamados em comum (ex.: o mesmo lote com dois modelos): indicadores A × B, tipos que mudaram e chamados com recomendação, apontamentos ou score diferentes. **Excel** baixa tudo em abas (Resumo, Chamados, Apontamentos, Itens do orçamento, Tipos de apontamento, recortes, Matrizes, Operação, Chamadas ao modelo e, com comparação, Comparação); **JSON** leva o relatório e os pareceres completos (`format: atest.backtest/1`). Rotas: `/api/runs/{id}/backtest`, `.../backtest/compare/{outra}` e `.../backtest/export?format=xlsx|json&compare=` (`atest/backtest.py`, `atest/backtest_export.py`).
- **Operação**: histórico de execuções, custos e feedbacks.

Front-end em React + TypeScript + Tailwind (Vite), em `panel/`. Para alterar: `cd panel && npm install && npm run dev` (proxy de `/api` para `:8000`); `npm run build` gera `panel/dist`, servido pelo FastAPI. Rotas da API: `/api/tickets`, `/api/scenarios`, `/api/runs`, `/api/assessments`, `/api/datasets`, `/api/validations`, `/api/backtests`, `/api/imports`, `/api/metrics`, `/api/spreadsheet-template` e, com login, `/api/admin/*`.

### Configuração (portal com login)

A aba **Configuração** do painel é o portal para manter as regras sem editar arquivo: checklist mínimo por esteira × categoria × tipo de manutenção × etapa (ativar/desativar regras e exigências, criar regras, ajustar os tipos de anexo aceitos), regras de apontamento (ativar/desativar, severidade, fase, trava, redução de confiança; ativação e severidade também por esteira SETA/SISR), régua do score (pesos, descontos, faixas, confiança, tolerâncias), cadastro de categorias, sintomas e locais (incluir, renomear, ligar, desativar; apagar só o que não tem uso), além de consulta à LPU.

- **Acesso:** usuário e senha (PBKDF2; sessão em token que expira em `admin.session_hours`; bloqueio temporário após `admin.max_failed_logins` erros). O primeiro usuário vem de `[default.admin].seed_users` em `config/settings.toml`, que guarda só o hash. Troque a senha inicial pelo próprio portal (Usuários e senha).
- **Como as mudanças valem:** cada "Salvar" exige um motivo e grava uma versão completa da seção no banco (`config_versions`). A configuração efetiva é a dos TOML com a última versão por cima; os arquivos em `config/` continuam sendo o padrão de fábrica ("Restaurar padrão"). O histórico mostra autor, motivo e o resumo do que mudou, e permite voltar a qualquer versão.
- **Rastreabilidade:** a assinatura da configuração (gravada em cada parecer e em cada rodada de validação) inclui régua, checklist e cadastro; a versão da régua ganha o sufixo `+portal.N`. `python main.py` (lote e validação) também aplica as versões salvas.

## Contrato de entrada

A **agência** pode vir pelo **nome**, pelo **código** ou pelos dois (pelo menos um). O código é um número de 0 a 9999, gravado com 4 dígitos (`418` → `0418`); código fora disso é recusado no envio. Com código, a comparação entre chamados da mesma agência (fotos reaproveitadas, possível duplicidade) usa o código; sem ele, usa o nome normalizado.

Cada chamado (`data/tickets/<id>/ticket.json`, modelo Pydantic `Ticket`) tem obrigatoriamente **categoria** (`painting`, `waterproofing`, `electrical`, `lighting`, `air_conditioning`, `plumbing`, `metalwork`, `cctv`, `alarm`, `cctv_and_alarm`), **sintoma** macro e **escopo** em linguagem natural.

O **orçamento é sempre Excel**, com duas abas em formato Tabela: `Chamado`/`tbChamado` (Campo, Valor: chamado, esteira, agência, fornecedor, CNPJ, nº, data, categoria, sintoma, escopo, valor total) e `Itens`/`tbItens` (Item, Descrição, Unidade, Quantidade, Valor unitário, Valor total). A leitura é por regra, sem LLM (`repository.read_quote`). Divergência entre planilha e chamado vira o apontamento `spreadsheet_mismatch`. O painel oferece o modelo da planilha para download.

## Dados

- **Cenários de teste** inclui os 13 casos do deck (`00…`) e variações, com gabarito escrito à mão.
- **Validação** (80 chamados, `0100…`): 10 modelos de serviço × 8, com defeitos injetados por sorteio. O gabarito é calculado pela própria régua a partir dos defeitos.
- **Cenários** (`0300…`): **um chamado por tipo de problema**, com os defeitos fixos em vez de sorteados (`generator/build_scenarios_dataset.py`). Se um defeito não puder ser aplicado, a geração falha, em vez de pular o defeito em silêncio. Um teste (`test_every_scenario_type_has_a_ticket_in_the_catalog`) garante que todo tipo de cenário de `atest/scenarios.py` tem pelo menos um chamado no catálogo.
- **Casos Itaú - Salesforce** (`04…`, conjunto `casos`, sem gabarito: rodam no modo API): casos reconstituídos do Salesforce e casos fictícios no mesmo formato, cada um com um `LEIAME.txt` que diz o que o parecer deveria apontar. Os gerados por `python generator/build_salesforce_cases.py` testam os chamados da mesma agência e o reaproveitamento de foto:

  | Chamado | Agência | O que testa |
  |---|---|---|
  | `04161377` | 1520 Campinas Cambuí | split pingando, **segue aberto** (aberto em 22/10): entra na comparação dos chamados de novembro só por estar aberto; deve aparecer como relacionado ao forro manchado |
  | `04174102` | 1520 (nome e código) | forro do autoatendimento manchado → **possível duplicado** de `04174388` |
  | `04174388` | só o código `1520` | goteira no teto da sala dos caixas, outro fornecedor e outro sintoma → **possível duplicado** de `04174102` |
  | `04174415` | só o nome "Ag. Campinas - Cambuí" | tomada queimada: compara pelo nome, nenhum duplicado → aprovar |
  | `04174630` | 2754 Duque de Caxias | **foto reaproveitada** do `04159084` (mesmo fornecedor, outra agência) → trava |
  | `04174851` | 7856 Guapimirim | piso quebrado: **duplicado** do `04164650` (aberto 44 dias antes, segue aberto) **e** fotos reaproveitadas dele → trava |
  | `04175012` | 4417 BH Savassi | sensor de alarme: 3 sensores cobrados para 1, preço acima da LPU; o `04173506` (ainda aberto) é outro problema |
  | `04175207` | 6260 Indaiatuba | hall escuro: **duplicado** do `04168903` (lâmpada do hall, 2 dias antes) e 6 luminárias para 2 |

  O gerador recorta ângulos diferentes das fotos da biblioteca `data/real_photos_itau/` (sem custo de API) e, no fim, confere com o índice de hashes do pipeline que só as fotos reaproveitadas de propósito parecem com fotos de outros chamados.
- **Itaú** (41 chamados, `0200…`): a mesma mecânica da validação (defeitos sorteados, gabarito pela régua), em agências no padrão Itaú e com **fotos fotorrealistas geradas por IA** com a identidade visual do banco. Agências, fornecedores, CNPJs e valores continuam fictícios; a marca aparece só para demonstração interna. São 20 chamados de execução (10 modelos × 2, `02000001`–`02000020`) e 21 de **Aprovação de Orçamento** (`02000021`–`02000041`): os 7 modelos que têm foto do problema (pintura, infiltração, lâmpadas, ar-condicionado, tomadas, câmera e sensor) × 3, só com a planilha e as fotos do antes, como o fornecedor envia antes de executar (`quote_stage()` em `generator/build_validation_dataset.py`).

Regerar, nesta ordem (o `--clean` apaga todos os chamados; os seguintes indexam as fotos dos anteriores para não gerar reaproveitamento por acaso):

```bash
python generator/build_demo_dataset.py --clean
python generator/build_validation_dataset.py
python generator/build_itau_dataset.py         # usa as fotos já geradas em data/real_photos_itau/ (sem custo)
python generator/build_scenarios_dataset.py    # catálogo de cenários e docs/cenarios.md
```

Mudou só a régua (`config/rubric.toml`)? Não precisa regerar chamados nem fotos. Recalcule as notas, o score e a recomendação dos gabaritos, depois a documentação dos cenários:

```bash
python generator/rescore_ground_truth.py --dry-run   # mostra o que mudaria
python generator/rescore_ground_truth.py
python generator/build_scenarios_dataset.py --doc
```

Com a pasta dentro do OneDrive, pause a sincronização durante a geração: arquivos reescritos durante o upload viram cópias de conflito (`*-<computador>.json`).

Conjunto Itaú (precisa de `openai_api_key` em `config/.secrets.toml`):

```bash
python generator/build_itau_dataset.py --needs                        # quantas fotos cada cena precisa (hoje 72, em 25 cenas)
python generator/ai_photos.py --profile itau --from-needs --dry-run   # confere quantidade e custo (só o que falta)
python generator/ai_photos.py --profile itau --from-needs             # gera as fotos em data/real_photos_itau/ (cobrado)
python generator/build_itau_dataset.py                                # gera os chamados 0200xxxx
```

O gerador do Itaú roda em modo *strict*: se faltar foto para alguma cena, ele para e diz qual chave gerar, em vez de cair no desenho. Continuam desenhados só o que tem texto que precisa bater com o chamado: etiqueta da luminária, teclado da central, termo de conclusão, relatório de preventiva e o texto (câmera, data e hora) por cima das imagens de CFTV. A imagem da câmera é foto.

### Fotos

Nos conjuntos de demonstração e de validação, as cenas são desenhadas por código e passam por uma **simulação de câmera de celular** (`generator/camera.py`). Ficam mais próximas de foto, mas continuam sendo ilustrações. Para fotos reais ou fotorrealistas, o gerador aceita uma pasta por cena em `data/real_photos/<chave>/` (chaves e descrições em `generator/real_photos.py`): fotos reais de chamados antigos (sem nomes, placas e rostos) ou fotos geradas por modelo de imagem com `python generator/ai_photos.py` (`--list` mostra o que já existe; cada imagem é cobrada pelo provedor).

O conjunto Itaú usa outro **perfil** de fotos (`--profile itau`): pasta própria (`data/real_photos_itau/`), prompt com a identidade visual do Itaú (laranja, azul-marinho, logo onde a cena permite) e descrições de cena ajustadas. Assim as fotos de um perfil nunca são consumidas pelo outro. Com fotos reais, o gerador não espelha a imagem (o logo ficaria invertido) e não desenha os detalhes de variação por cima.

## Estrutura do código

```
main.py                  Application: painel, lote ou validação (sem argumentos; tudo vem do TOML)
config/                  settings, rubric, checklists, prompts (TOML)
atest/
  config.py              Dynaconf → Settings (Pydantic), assinatura, chaves por provedor
  domain.py              domínio: Ticket, Quote, Rubric, Finding, Assessment, LlmCall...
  llm_schemas.py         saídas estruturadas pedidas ao modelo (descrições em português)
  providers/             Provider (ABC) + anthropic, openai, google, iara
  llm.py                 ProviderClient (cache, contingência), BatchClient (lotes), LlmSession (roteamento, custo, rastro)
  simulated.py           SimulatedClient: responde pelo gabarito, com ruído opcional
  analysis.py            AnalysisContext e AnalysisStage (contrato das etapas)
  checklist.py scope.py quote.py photos.py scoring.py assessment.py   as etapas
  score.py               ScoreCalculator (régua: apontamentos → notas, score, recomendação, absorção)
  scenarios.py           etiquetas de cenário de teste a partir do gabarito (aba Cenários, docs/cenarios.md)
  demo_guide.py          guia de demonstração da aba Cenários (data/demo_guide.toml)
  pipeline.py            Orchestrator de um chamado
  batch.py               ComponentFactory, BatchRunner, RunOutputWriter
  evaluation.py          GroundTruthEvaluator
  validation.py          ValidationReporter, Stats, DatasetCatalog
  database.py            Database (SQLite): execuções, pareceres, chamadas, feedbacks, validações
  costs.py formatting.py observability.py spreadsheet.py repository.py attachments.py api.py
panel/                   React + TS + Tailwind; dist/ compilado
generator/               cenas, câmera, fotos reais, planilhas, casos de demonstração e de validação
examples/                teste rápido de API e fluxo do copiloto em LangGraph
tests/
```

## Limitações

- O modo simulado responde pelo gabarito e **não mede a qualidade do modelo**; serve para demonstrar fluxo e métricas. A medida real é `action = "validate"` em modo API, idealmente com chamados históricos no formato de `data/tickets/<id>/`.
- O limiar de semelhança das fotos (`hash_max_distance`, e o mais estrito para fotos com pouco detalhe) foi calibrado em fotos sintéticas; recalibre com fotos reais.
- Os provedores OpenAI e Gemini estão testados na conversão de conteúdo, não contra a API real (não havia chave neste ambiente).
- O provedor IARA foi escrito a partir da documentação interna e testado com um cliente falso (pipeline completo, síncrono e lote). Ainda não rodou contra a IARA real. Os pontos a confirmar dentro do banco são o suporte a `response_format` com JSON Schema, PDF como arquivo e os nomes dos campos de uso de tokens e das exceções do SDK.
- Bancos SQLite criados pela versão em português (`saida/atest.db`) não são compatíveis com o novo esquema; a versão atual cria `output/atest.db`.
