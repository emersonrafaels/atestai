// Contratos da API (espelham os modelos Pydantic de atest/domain.py e atest/api.py)

export type Recommendation =
  | "approve"
  | "approve_with_caveats"
  | "return_to_supplier"
  | "return_locked"
  | "detailed_review"
  | "checklist_returned";

export type Stage = "checklist" | "scope" | "related" | "quote" | "photos" | "documents" | "coherence" | "score" | "assessment" | "done";

export interface Expected {
  recommendation: Recommendation;
  score: number | null;
  findings: string[];
  optional: string[];
  missing: string[];
}

export interface LastAssessment {
  assessment_id: number;
  run_id: string | null;
  generated_at: string;
  recommendation: Recommendation;
  score: number | null;
  mode: string;
  feedback: string | null;
  /** chamados da mesma agência que o parecer apontou como possível duplicado */
  duplicate_of?: string[];
}

export interface TicketSummary {
  ticket_id: string;
  origin: "dataset" | "upload";
  dataset: string;
  last: LastAssessment | null;
  workstream: "SETA" | "SISR";
  category: string;
  category_label: string;
  symptom: string;
  symptom_label: string;
  /** descrição detalhada do problema (o escopo pedido) */
  scope: string;
  /** agência como aparece na tela: "Nome (núm. do ponto 0418)", só o nome ou "Agência núm. do ponto 0418" */
  branch: string;
  /** número do ponto (código da agência), de 0 a 9999 com 4 dígitos; vazio = não informado */
  branch_code?: string;
  /** nome; vazio = não informado */
  branch_name?: string;
  environment: string;
  /** o problema está impedindo a abertura da agência? (null = não informado) */
  blocks_opening?: boolean | null;
  /** descrição da solução (opcional; pode vir já na aprovação do orçamento) */
  solution_description?: string;
  supplier: string;
  quoted_value: number | null;
  moment: "quote" | "execution";
  maintenance_type: string;
  n_photos: number;
  /** data de abertura (AAAA-MM-DD) */
  opened_at?: string | null;
  /** situação do chamado, em português */
  status?: string;
  /** ainda aberto, pelas situações encerradas da régua */
  is_open?: boolean | null;
  /** data de encerramento (AAAA-MM-DD), quando conhecida */
  closed_at?: string | null;
  /** lote da importação em massa (vazio = enviado um a um ou do dataset) */
  import_batch?: string;
  /** referência no sistema de origem */
  external_ref?: string;
  /** decisão real informada na importação */
  actual_decision?: Recommendation | null;
  expected: Expected | null;
  /** tipos de cenário de teste que o gabarito descreve (atest/scenarios.py) */
  tags?: string[];
  /** catálogo de cenários (0300…): o que este chamado testa */
  scenario?: { id: string; title: string; description: string } | null;
}

/** Tipo de cenário de teste (GET /api/scenarios). */
export interface ScenarioTag {
  id: string;
  group: string;
  group_label: string;
  label: string;
  description: string;
}

export interface QuoteItem {
  n: number;
  description: string;
  unit: string;
  /** item da tabela de preços (LPU); planilhas sem a coluna vêm como true */
  lpu?: boolean;
  quantity: number;
  unit_value: number;
  total_value: number;
}

export interface Quote {
  file: string;
  number: string;
  supplier: string;
  data: string | null;
  category: string;
  symptom: string;
  scope: string;
  items: QuoteItem[];
  total_value: number;
}

export interface AttachmentInfo {
  index: number;
  name: string;
  content_type: string;
  url: string;
  is_image: boolean;
}

export interface TicketDetail extends TicketSummary {
  dates: Record<string, string | null>;
  quote: Quote | null;
  quote_error: string | null;
  attachments: AttachmentInfo[];
}

export interface Finding {
  kind: string;
  validation: "scope" | "quote" | "photos";
  severity: "critical" | "high" | "medium" | "low";
  discount: number;
  description: string;
  evidence: string;
  reference: string;
  /** frase curta e específica para listas (ex.: "Aberto como Elétrica / Outros → correto: Elétrica / Falha elétrica") */
  headline?: string;
  lock: boolean;
  reduces_confidence: boolean;
  phase: number;
  amount_at_issue: number;
  /** tipo que absorveu este apontamento (régua: `absorbs`): segue como evidência, mas não desconta */
  absorbed_by?: string;
  /** falta do fornecedor: leva a devolver qualquer que seja a nota (régua v9) */
  returns?: boolean;
  /** pede conferência da pessoa analista (ex.: possível chamado duplicado): leva à análise detalhada (régua v10) */
  review?: boolean;
  /** ponto a esclarecer: com a nota de aprovar, vira aprovar com ressalvas (régua v12) */
  caveats?: boolean;
  /** fração do que foi enviado que o tipo atinge (1 = tudo) e a mesma fração em palavras ("3 de 6 fotos") */
  extent?: number;
  extent_label?: string;
}

export interface EvaluatedItem extends QuoteItem {
  classification: "compliant" | "out_of_scope" | "to_justify";
  reason: string;
  lpu_code: string;
  reference_price: number | null;
  /** item Não LPU: o item da LPU que cumpre a mesma função (ex.: parede removível → parede de drywall) */
  similar_lpu?: LpuItem | null;
  expected_quantity_max: number | null;
  /** preço contratado com o fornecedor (tem prioridade sobre a LPU) e a cláusula/página */
  contract_price?: number | null;
  contract_clause?: string;
  amount_at_issue: number;
  findings: Finding[];
}

export interface EvaluatedPhoto {
  file: string;
  environment: string;
  what_it_shows: string;
  moment: string;
  readable: boolean;
  matches_scope: "yes" | "no" | "partial" | "undetermined";
  reason: string;
  covered_items: number[];
  exif_date: string | null;
  reused_from: string | null;
  integrity_signals: string[];
  /** foto de relatório em PDF (formato checklist da SISR) que contradiz a resposta marcada */
  contradicts_report?: string;
  /** foto extraída de PDF: o PDF de origem, a página e o texto ao lado (pergunta e resposta) */
  source?: string;
  page?: number;
  context?: string;
}

export interface ClassifiedAttachment {
  index: number;
  name: string;
  category: string;
  moment: string;
  readable: boolean;
  short_description: string;
}

export interface LlmCall {
  task: string;
  model: string;
  start: string;
  duration_s: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  from_cache: boolean;
  simulated: boolean;
  via_batch: boolean;
  batch_id: string | null;
  response: Record<string, unknown>;
}

export interface EvaluatedDocument {
  file: string;
  kind: string;
  handwritten: boolean;
  legible: "yes" | "partial" | "no" | "undetermined";
  transcription: string;
  issuer: string;
  service_date: string;
  start_time: string;
  end_time: string;
  branch: string;
  problem: string;
  solution: string;
  has_signature: boolean;
  /** o documento prova que o serviço já foi feito? (yes só com afirmação explícita) */
  service_status?: "yes" | "partial" | "no" | "undetermined";
  prices: { description: string; value: number; quote_item: number; same_product?: "yes" | "partial" | "no" | "undetermined" }[];
  /** relatório em formato checklist (SISR): pergunta e resposta marcada */
  answers?: { question: string; answer: string; note: string; has_photo: boolean }[];
  matches_ticket: "yes" | "partial" | "no" | "undetermined";
  divergences: string[];
  reason: string;
}

export interface ServiceCoverage {
  n: number;
  service: string;
  items: number[];
  covered: "yes" | "partial" | "no" | "undetermined";
  note: string;
}

export interface Assessment {
  ticket_id: string;
  workstream: string;
  /** escopo pedido, como veio no chamado */
  requested_scope?: string;
  /** agência: nome e/ou código (código de 0 a 9999, com 4 dígitos) */
  branch?: { code: string; name: string; environment: string };
  category: string;
  symptom: string;
  moment: string;
  supplier: string;
  quoted_value: number | null;
  generated_at: string;
  rubric_version: string;
  prompts_version: string;
  phase: number;
  mode: string;
  batch_mode: string;
  models: Record<string, string>;
  run_id: string | null;
  record_id: number | null;
  maintenance_type: string;
  checklist: {
    complete: boolean;
    uploaded: number;
    total: number;
    requirements: { id: string; description: string; met: boolean; attachments: string[] }[];
    missing: string[];
  };
  attachments: ClassifiedAttachment[];
  recommendation: Recommendation;
  recommendation_reason: string;
  score: number | null;
  grades: { scope: number; quote: number; photos: number } | null;
  confidence: "high" | "medium" | "low" | null;
  confidence_reducers: string[];
  findings: Finding[];
  amount_at_issue: number;
  amount_at_issue_pct: number;
  scope: Record<string, unknown> | null;
  items: EvaluatedItem[];
  quote_notes: string[];
  /** serviços pedidos × itens do orçamento que os executam (pareceres antigos não têm) */
  service_coverage?: ServiceCoverage[];
  photos: EvaluatedPhoto[];
  photo_summary: Record<string, unknown> | null;
  /** documentos lidos por OCR (foto de documento ou PDF) */
  documents?: EvaluatedDocument[];
  /** chamados da mesma agência comparados com este (pareceres antigos não têm) */
  related?: RelatedTicketsCheck | null;
  /** categoria/sintoma × causa vista nas evidências e solução × problema (pareceres antigos não têm) */
  coherence?: CoherenceReview | null;
  /** contrato do fornecedor para a categoria (pareceres antigos não têm) */
  contract?: ContractCheck | null;
  summary: string;
  supplier_message: string;
  llm_calls: LlmCall[];
  duration_s: number;
  stage_durations_s: Record<string, number>;
  cost_usd: number;
  cost_brl: number;
}

/** Chamado da mesma agência comparado com este, com a chance de ser o mesmo problema. */
export interface RelatedTicket {
  ticket_id: string;
  /** "tickets" (base atual) ou "history" (chamados antigos) */
  source: string;
  opening: string;
  status: string;
  is_open: boolean;
  category: string;
  category_label: string;
  symptom_label: string;
  environment: string;
  scope: string;
  supplier: string;
  quoted_value: number | null;
  /** dias entre as aberturas: positivo = aberto antes deste */
  days_apart: number;
  /** aberto dentro da janela; false = entrou por seguir aberto */
  in_window: boolean;
  probability: number;
  relation: "same_problem" | "related" | "different";
  reason: string;
  matching_points: string[];
  differences: string[];
  /** virou o apontamento "possível chamado duplicado" */
  flagged: boolean;
}

export interface RelatedTicketsCheck {
  window_days: number;
  include_still_open: boolean;
  min_probability: number;
  show_probability: number;
  candidates_found: number;
  tickets: RelatedTicket[];
  /** motivo de a checagem não rodar (vazio = rodou) */
  skipped: string;
}

export interface Comparison {
  ticket_id: string;
  expected: Recommendation;
  obtained: Recommendation;
  expected_score: number | null;
  obtained_score: number | null;
  recommendation_ok: boolean;
  direction_ok: boolean;
  checklist_ok: boolean;
  missed: string[];
  extra: string[];
}

export interface TicketState {
  /** data de abertura (AAAA-MM-DD) */
  opened_at?: string | null;
  ticket_id: string;
  recommendation: Recommendation | null;
  score: number | null;
  status: "queue" | "running" | "done" | "error";
  stage: Stage | null;
  completed_stages: Stage[];
  assessment: Assessment | null;
  comparison: Comparison | null;
  error: string | null;
}

export interface Run {
  id: string;
  created_at: string;
  completed_at: string | null;
  /** interrupted: parou antes do fim (a pedido ou por falha); dá para retomar do checkpoint */
  status: "running" | "completed" | "interrupted";
  /** parada pedida: os chamados em andamento estão terminando */
  stopping?: boolean;
  mode: "api" | "simulated";
  batch_mode: "sync" | "batch";
  phase: number;
  models: Record<string, string>;
  tickets: Record<string, TicketState>;
  evaluation: {
    n: number;
    exact_recommendation: number;
    direction: number;
    checklist: number;
    avg_score_error: number | null;
  } | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  cost_brl: number;
  api_batches: string[];
  output_folder: string | null;
  label: string;
  signature: string;
  simulated_noise: number;
  has_validation: boolean;
  backtest?: BacktestOptions | null;
}

/** Item do cadastro (categoria, sintoma ou local), como vem de /api/config e do portal. */
export interface Option {
  value: string;
  label: string;
  enabled?: boolean;
  /** categoria: esteiras em que vale (vazio = SETA e SISR) */
  workstreams?: string[];
  /** sintoma: categorias em que vale (vazio = todas) */
  categories?: string[];
}

export type CatalogKind = "categories" | "symptoms" | "locations";
export type CatalogConfig = Record<CatalogKind, Required<Option>[]>;
export interface CatalogUsage { tickets: number; ground_truth: number; rules: number }

/** Item da LPU (lista de preços unitários) de uma esteira. */
export interface LpuItem {
  code: string;
  description: string;
  unit: string;
  reference_price: number;
}

export interface AppSettings {
  /** LPU de cada esteira: o painel troca o código pelo nome nos textos, com código e preço no hover */
  lpu?: Record<string, LpuItem[]>;
  environment: string;
  version: string;
  api_available: boolean;
  main_model: string;
  fast_model: string;
  phase: number;
  batch_mode: "sync" | "batch";
  rubric_version: string;
  prompts_version: string;
  usd_brl_rate: number;
  categories: Option[];
  symptoms: Option[];
  locations?: Option[];
  providers: string[];
  missing_keys: string[];
  signature: string;
  validation: { dataset: string; accuracy_min: number; kappa_min: number; finding_f1_min: number; score_error_max: number };
  rubric?: RubricInfo;
  models?: ModelOption[];
  keyed_providers?: string[];
  /** seletor de provedor (config/settings.toml: [panel.providers]); o primeiro é o da configuração */
  provider_choices?: ProviderChoice[];
  /** revisão do contrato com o servidor; ausente ou menor = servidor antigo rodando */
  panel_api?: number;
  /** lote: a planilha do lote pode citar caminhos do disco da máquina do servidor */
  import_local_paths?: boolean;
  /** o que o painel mostra ([ui] de config/settings.toml + ajustes do portal); ausente = servidor antigo, tudo visível */
  ui?: UiConfig;
}

export type ViewName = "analysis" | "scenarios" | "validation" | "metrics" | "admin";

/** Seção [ui] da configuração: seções, abas, barra de execução, lista, ações e ajuda que aparecem no painel. */
export interface UiConfig {
  default_view: ViewName;
  notice: string;
  sections: { scenarios: boolean; validation: boolean; backtest: boolean; metrics: boolean; admin: boolean };
  ticket_tabs: { scope: boolean; related: boolean; quote: boolean; photos: boolean; documents: boolean; calls: boolean };
  run_bar: { provider: boolean; models: boolean; send_mode: boolean; new_ticket: boolean; batch_import: boolean };
  ticket_list: { default_dataset: string; hidden_datasets: string[] };
  actions: { export: boolean; delete_uploaded: boolean };
  help: { environment_badge: boolean; api_badge: boolean; help_menu: boolean; onboarding: boolean };
}

/** Provedor oferecido no seletor do painel, com os modelos que ele preenche ao ser escolhido. */
export interface ProviderChoice {
  id: string;
  label: string;
  main: string;
  fast: string;
  available: boolean;
  /** variáveis de ambiente exigidas (só os nomes) */
  credentials: string[];
}

/** Modelo sugerido nos campos de modelo (tabela de preços + configurados). */
export interface ModelOption {
  id: string;
  provider: string;
  name: string;
  input_price: number | null;
  output_price: number | null;
  /** complemento, ex.: backend da IARA (azure_openai, bedrock, vertex) */
  detail?: string;
  /** não lê imagens: falha nas tarefas com fotos e anexos */
  text_only?: boolean;
}

export type ValidationKind = "scope" | "quote" | "photos";

/** Régua do score (config/rubric.toml), usada pelo painel para explicar de onde vem cada ponto. */
export interface RubricInfo {
  weights: Record<ValidationKind, number>;
  discount_by_severity: Record<Finding["severity"], number>;
  bands: { score_min: number; recommendation: Recommendation }[];
  confidence: { medium_with_n_reducers: number; low_with_n_reducers: number };
  /** tipo de apontamento → tipos da mesma validação que ele absorve (deixam de descontar quando ele aparece) */
  absorbs?: Record<string, string[]>;
  /** flags atuais de cada tipo de apontamento (pareceres antigos podem ter sido gravados com outros) */
  finding_flags?: Record<string, { reduces_confidence: boolean; returns: boolean; lock: boolean; review?: boolean; caveats?: boolean }>;
  proportional_floor?: number;
  relevant_amount_at_issue_pct?: number;
  max_amount_at_issue_for_approve_pct?: number;
  max_amount_at_issue_for_caveats_pct?: number;
}

export interface Dataset {
  name: string;
  label: string;
  n: number;
}

/** Guia de demonstração (GET /api/guide, data/demo_guide.toml). */
export interface DemoGuide {
  /** o que é cada conjunto e o que esperar dele */
  datasets: Record<string, { label: string; what: string; expect: string; tips: string[] }>;
  /** temas do roteiro dos Casos Salesforce, na ordem de exibição */
  groups: { id: string; label: string; description: string }[];
  cases: GuideCase[];
}

/** Roteiro de um chamado dos Casos Salesforce: o que foi plantado e o que mostrar. */
export interface GuideCase {
  id: string;
  group: string;
  title: string;
  /** recomendações esperadas; mais de uma = o modelo real pode variar entre elas */
  expect: Recommendation[];
  findings: string[];
  show: string[];
  linked: string[];
  note: string;
}

export interface Interval {
  value: number;
  ci_low: number;
  ci_high: number;
}

export interface BinaryMetric {
  tp: number;
  fp: number;
  fn: number;
  tn: number;
  precision: number | null;
  recall: number | null;
  f1: number | null;
  specificity: number | null;
}

export interface ValidationReport {
  n: number;
  no_ground_truth: number;
  classes: Recommendation[];
  matrix: number[][];
  accuracy: Interval;
  balanced_accuracy: number;
  kappa: number | null;
  problem_catch: BinaryMetric;
  problem_catch_f1_ci: Interval | null;
  checklist_accuracy: number;
  findings: { kind: string; support: number; tp: number; fp: number; fn: number; precision: number | null; recall: number | null; f1: number | null }[];
  findings_micro: BinaryMetric;
  finding_macro_f1: number | null;
  score_pairs: { ticket_id: string; expected: number; obtained: number }[];
  score_mae: number | null;
  score_rmse: number | null;
  score_bias: number | null;
  score_pearson: number | null;
  expected_amount_at_issue: number;
  obtained_amount_at_issue: number;
  amount_at_issue_mae: number | null;
  by_category: { name: string; n: number; hits: number; accuracy: number }[];
  by_service_template: { name: string; n: number; hits: number; accuracy: number }[];
  operations: { latency_p50_s: number | null; latency_p95_s: number | null; avg_cost_brl: number; p95_cost_brl: number; total_cost_brl: number; avg_input_tokens: number; avg_output_tokens: number };
  mismatches: { ticket_id: string; category: string; expected: Recommendation; obtained: Recommendation; expected_score: number | null; obtained_score: number | null; missed: string[]; extra: string[] }[];
  gate: { metric: string; value: number | null; limit: number; direction: string; passed: boolean }[];
  gate_passed: boolean;
}

export interface PhotoFacts {
  file: string;
  url: string;
  taken_at: string | null;
  uploaded_on: string | null;
  size_bytes: number | null;
  width: number | null;
  height: number | null;
  detail: number | null;
}

export interface TicketFacts {
  ticket_id: string;
  source: "tickets" | "history";
  workstream: string;
  category_label: string;
  symptom_label: string;
  scope: string;
  branch_code: string;
  branch_name: string;
  environment: string;
  supplier_name: string;
  supplier_cnpj: string;
  quoted_value: number | null;
  opening: string;
  supplier_submission: string;
  manager_review: string | null;
  status: string;
  n_photos: number;
  last_recommendation: Recommendation | null;
  last_score: number | null;
}

/** Comparação de uma foto reaproveitada com a original (GET /api/tickets/{id}/reuse). */
export interface ReuseComparison {
  current: TicketFacts;
  current_photo: PhotoFacts;
  origin: TicketFacts;
  origin_photo: PhotoFacts;
  distance: number | null;
  limit: number;
  basis: "exif" | "mixed" | "dates";
  origin_moment: string;
  current_moment: string;
  chronology_ok: boolean;
  gap_hours: number;
  same_branch: boolean;
  same_supplier: boolean;
}

export type FeedbackAction = "accept" | "adjust" | "disagree";

/** A pessoa analista diz se um apontamento acertou ou errou. */
export type FindingVerdict = "correct" | "wrong";

export interface FindingFeedbackInput {
  verdict: FindingVerdict;
  comment: string;
  author?: string;
}

export interface FindingFeedback extends FindingFeedbackInput {
  id: number;
  assessment_id: number;
  ticket_id: string;
  /** posição do apontamento na lista `findings` do parecer */
  finding_index: number;
  finding_kind: string;
  validation: string;
  finding_description: string;
  created_at: string;
}

export interface FeedbackInput {
  action: FeedbackAction;
  final_decision?: Recommendation | null;
  unfounded_findings: string[];
  comment: string;
  author?: string;
}

export interface Feedback extends FeedbackInput {
  id: number;
  assessment_id: number;
  ticket_id: string;
  created_at: string;
  atest_recommendation: Recommendation;
}

export interface RunSummary {
  id: string;
  created_at: string;
  completed_at: string | null;
  status: string;
  mode: string;
  batch_mode: string;
  phase: number;
  tickets: string[];
  cost_brl: number;
  input_tokens: number;
  output_tokens: number;
  evaluation: { n: number; exact_recommendation: number } | null;
  errors: Record<string, string> | null;
  label: string | null;
  signature: string | null;
  validation: { n: number; accuracy: Interval; kappa: number | null; finding_f1: number | null; problem_catch_f1: number | null; score_mae: number | null; gate_passed: boolean } | null;
}

export interface OperationsView {
  assessments: number;
  tickets: number;
  cost_usd: number;
  cost_brl: number;
  avg_cost_brl: number | null;
  avg_duration_s: number | null;
  amount_at_issue: number;
  runs: number;
  with_errors: number | null;
  by_recommendation: { recommendation: Recommendation; n: number }[];
  cost_by_workstream: { workstream: string; n: number; cost_brl: number; avg_brl: number }[];
  by_task: { task: string; model: string; calls: number; avg_duration_s: number; input_tokens: number; output_tokens: number; cache_read_tokens: number; cost_usd: number; via_batch: number; from_cache: number }[];
  feedback: { action: FeedbackAction; n: number }[];
  feedback_agreement: { total: number; accepted: number | null; different_decision: number | null };
  unfounded_findings: { kind: string; n: number }[];
  by_day: { day: string; n: number; cost_brl: number }[];
}

export interface RunRequest {
  tickets?: string[];
  dataset?: string;
  sample?: number | null;
  simulated_noise?: number;
  label?: string;
  mode: "api" | "simulated";
  batch_mode: "sync" | "batch";
  phase: number;
  main_model?: string;
  fast_model?: string;
  provider?: string;
  /** executa o agente de novo, sem reaproveitar respostas salvas no cache */
  refresh?: boolean;
  /** roda como backtest (ordem de abertura, base de comparação, situação na data) */
  backtest?: BacktestOptions | null;
}

// ============================================================================ backtest
export interface BacktestOptions {
  /** em ordem de abertura (mais antigo → mais novo), em ondas por dia */
  chronological: boolean;
  /** na ordem cronológica, os abertos no mesmo dia rodam juntos */
  same_day_parallel: boolean;
  /** base da comparação (duplicidade na agência e fotos reaproveitadas) */
  universe: "all" | "selection";
  /** "segue aberto" pela data de encerramento, não pela situação de hoje */
  point_in_time: boolean;
}

export interface BacktestFinding {
  kind: string;
  /** nome do tipo na régua */
  label: string;
  validation: string;
  severity: string;
  discount: number;
  headline: string;
  description: string;
  evidence: string;
  reference: string;
  amount_at_issue: number;
  extent_label: string;
  lock: boolean;
  /** tipo que absorveu este (não desconta) */
  absorbed_by: string;
  item: number | null;
  /** o gabarito esperava este tipo? (null = chamado sem gabarito) */
  expected: "yes" | "optional" | "no" | null;
}

export interface BacktestItem {
  n: number;
  description: string;
  unit: string;
  lpu: boolean;
  quantity: number;
  unit_value: number;
  total_value: number;
  classification: string;
  reason: string;
  lpu_code: string;
  /** contrato, senão LPU */
  reference_price: number | null;
  reference_source: "contract" | "lpu" | "";
  unit_diff: number | null;
  overprice: number;
  /** fração */
  overprice_pct: number | null;
  expected_quantity_max: number | null;
  excess_quantity: number;
  amount_at_issue: number;
  findings: string[];
}

export interface BacktestRow {
  ticket_id: string;
  opened_at: string | null;
  closed_at: string | null;
  branch: string;
  workstream: string;
  category: string;
  category_label: string;
  symptom_label: string;
  moment: string;
  maintenance_type: string;
  supplier: string;
  /** orçado: total da planilha lida (base do % em questão); sem planilha, o valor do chamado */
  quoted_value: number | null;
  /** valor orçado cadastrado no chamado */
  registered_value: number | null;
  import_batch: string;
  external_ref: string;
  status: "done" | "error" | "missing";
  error: string | null;
  assessment_id: number | null;
  recommendation: Recommendation | null;
  recommendation_reason: string;
  score: number | null;
  grades: Record<string, number> | null;
  confidence: string | null;
  confidence_reducers: string[];
  amount_at_issue: number;
  /** 0–100 */
  amount_at_issue_pct: number;
  findings: string[];
  finding_details: BacktestFinding[];
  items: BacktestItem[];
  overprice: number;
  checklist_complete: boolean | null;
  checklist_missing: string[];
  n_photos: number;
  related_compared: number;
  duplicates: string[];
  reused_photo: boolean;
  summary: string;
  supplier_message: string;
  expected: Recommendation | null;
  expected_score: number | null;
  expected_amount_at_issue: number | null;
  missed_findings: string[];
  extra_findings: string[];
  actual: Recommendation | null;
  duration_s: number;
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  cost_brl: number;
}

export interface BacktestAgreement {
  n: number;
  exact: number;
  direction: number;
  /** a referência deixou seguir e o Atest.AI parou */
  extra_stops: number;
  /** a referência parou e o Atest.AI deixou seguir */
  missed_stops: number;
  kappa: number | null;
  stop_precision: number | null;
  stop_recall: number | null;
}

export interface BacktestMatrix {
  classes: Recommendation[];
  /** linhas = referência, colunas = Atest.AI */
  counts: number[][];
}

export interface BacktestScore {
  n: number;
  mean: number | null;
  median: number | null;
  stdev: number | null;
  p10: number | null;
  p25: number | null;
  p75: number | null;
  p90: number | null;
  min: number | null;
  max: number | null;
  /** faixas 0–9 … 90–100 */
  histogram: number[];
  grades: Record<string, number | null>;
  by_recommendation: Partial<Record<Recommendation, number>>;
  confidence: Record<string, number>;
  confidence_reducers: Record<string, number>;
  gt_n: number;
  gt_mae: number | null;
  gt_bias: number | null;
}

export interface BacktestKind {
  kind: string;
  label: string;
  validation: string;
  severity: string;
  n_findings: number;
  n_tickets: number;
  share_tickets: number;
  absorbed: number;
  locks: number;
  avg_discount: number | null;
  amount_at_issue: number;
  actual_n: number;
  actual_stopped: number;
  gt_tp: number;
  gt_fp: number;
  gt_fn: number;
  gt_precision: number | null;
  gt_recall: number | null;
}

export interface BacktestGroup {
  key: string;
  label: string;
  n: number;
  done: number;
  stops: number;
  stop_rate: number | null;
  avg_score: number | null;
  quoted: number;
  amount_at_issue: number;
  findings: number;
  top_findings: string[];
  actual_n: number;
  actual_direction: number | null;
}

export interface BacktestQuote {
  tickets: number;
  items: number;
  by_classification: Record<string, number>;
  lpu_items: number;
  non_lpu_items: number;
  items_with_reference: number;
  items_above_reference: number;
  overprice_total: number;
  overprice_pct_of_quoted: number | null;
  items_above_max_quantity: number;
  quoted_total: number;
  amount_at_issue_total: number;
  amount_at_issue_pct_of_quoted: number | null;
  tickets_with_amount_at_issue: number;
  top_overpriced: { ticket_id: string; item: number; description: string; unit_value: number; reference_price: number | null; quantity: number; overprice: number; overprice_pct: number | null }[];
  gt_n: number;
  gt_expected_total: number;
  gt_obtained_total: number;
  gt_mae: number | null;
  gt_bias: number | null;
}

export interface BacktestOperations {
  calls: number;
  from_cache: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cost_usd: number;
  cost_brl: number;
  avg_cost_brl: number | null;
  duration_avg_s: number | null;
  duration_p50_s: number | null;
  duration_p95_s: number | null;
  stage_avg_s: Record<string, number>;
  models: string[];
  by_task: { task: string; calls: number; from_cache: number; models: string[]; input_tokens: number; output_tokens: number; cost_usd: number; avg_duration_s: number | null; p95_duration_s: number | null }[];
  errors: Record<string, number>;
}

export interface BacktestMeta {
  label: string;
  mode: string;
  batch_mode: string;
  models: Record<string, string>;
  signature: string;
  rubric_version: string;
  prompts_version: string;
  phase: number | null;
  created_at: string | null;
  completed_at: string | null;
  /** fora de "completed", o relatório é parcial (execução em andamento ou interrompida) */
  status: "running" | "completed" | "interrupted";
}

export interface BacktestReport {
  run_id: string;
  meta: BacktestMeta;
  options: BacktestOptions | null;
  n: number;
  done: number;
  errors: number;
  period: [string, string] | null;
  by_recommendation: Partial<Record<Recommendation, number>>;
  stops: number;
  quoted_total: number;
  amount_at_issue_total: number;
  duplicates_flagged: number;
  reused_photos: number;
  cost_brl: number;
  ground_truth: BacktestAgreement;
  actual_decision: BacktestAgreement;
  matrix_ground_truth: BacktestMatrix;
  matrix_actual: BacktestMatrix;
  score: BacktestScore;
  kinds: BacktestKind[];
  quote: BacktestQuote;
  operations: BacktestOperations;
  by_category: BacktestGroup[];
  by_workstream: BacktestGroup[];
  by_supplier: BacktestGroup[];
  months: { month: string; n: number; by_recommendation: Partial<Record<Recommendation, number>>; stops: number; quoted: number; amount_at_issue: number; avg_score: number | null }[];
  rows: BacktestRow[];
}

export interface BacktestSide {
  run_id: string;
  meta: BacktestMeta;
  stops: number;
  avg_score: number | null;
  amount_at_issue: number;
  findings: number;
  cost_brl: number;
  duration_avg_s: number | null;
  actual: BacktestAgreement;
  ground_truth: BacktestAgreement;
}

/** Duas rodadas lado a lado: A = a outra (referência), B = a aberta. */
export interface BacktestComparison {
  a: BacktestSide;
  b: BacktestSide;
  n_common: number;
  only_a: number;
  only_b: number;
  same_recommendation: number;
  same_direction: number;
  score_delta_mean: number | null;
  score_abs_delta_mean: number | null;
  kinds_delta: Record<string, number>;
  changed: {
    ticket_id: string; opened_at: string | null; category_label: string;
    recommendation_a: Recommendation | null; recommendation_b: Recommendation | null;
    score_a: number | null; score_b: number | null; amount_a: number; amount_b: number;
    added: string[]; removed: string[]; reference: Recommendation | null;
  }[];
}

/** Arquivo do relatório do backtest (Excel com todas as abas, ou JSON com os pareceres completos). */
export const backtestExportUrl = (id: string, format: "xlsx" | "json", compare?: string | null) =>
  `/api/runs/${id}/backtest/export?${new URLSearchParams({ format, ...(compare ? { compare } : {}) })}`;

export interface BacktestSummary extends RunSummary {
  options: { backtest?: BacktestOptions } | null;
}

// ============================================================================ chamados em lote
export interface ImportRow {
  line: number;
  ref: string;
  ok: boolean;
  errors: string[];
  warnings: string[];
  ticket_id: string | null;
  workstream: string;
  category_label: string;
  symptom_label: string;
  branch: string;
  supplier: string;
  opened_on: string | null;
  closed_on: string | null;
  quote_file: string;
  quote_total: number | null;
  n_items: number;
  n_photos: number;
  n_documents: number;
  actual_decision: Recommendation | null;
}

export interface ImportReport {
  token: string;
  batch: string;
  committed: boolean;
  rows: ImportRow[];
  unknown_columns: string[];
  uploaded_files: number;
  created: string[];
}

// Tipos de erro de validação do FastAPI/Pydantic → português (a mensagem original vem em inglês).
const VALIDATION_PT: Record<string, string> = {
  missing: "campo obrigatório",
  extra_forbidden: "campo não reconhecido",
  float_parsing: "número inválido",
  int_parsing: "número inteiro inválido",
  bool_parsing: "valor sim/não inválido",
  string_type: "texto esperado",
  string_too_short: "texto curto demais",
  string_too_long: "texto longo demais",
  date_parsing: "data inválida",
  date_from_datetime_parsing: "data inválida",
  enum: "valor não permitido",
  literal_error: "valor não permitido",
  greater_than_equal: "valor abaixo do mínimo",
  less_than_equal: "valor acima do máximo",
  json_invalid: "JSON inválido",
};

/** Lista de erros 422 do FastAPI em uma frase: "campo › subcampo: motivo; ...". */
function validationMessage(detail: unknown): string {
  if (!Array.isArray(detail)) return "Dados inválidos";
  const parts = detail.slice(0, 3).map((d: { loc?: (string | number)[]; type?: string }) => {
    const loc = (d.loc ?? []).filter((x) => x !== "body" && x !== "query" && x !== "path").join(" › ");
    const reason = VALIDATION_PT[d.type ?? ""] ?? "valor inválido";
    return loc ? `${loc}: ${reason}` : reason;
  });
  return `Dados inválidos: ${parts.join("; ")}${detail.length > 3 ? `; e mais ${detail.length - 3}` : ""}`;
}

// Marcação de chamada de ferramenta que o modelo às vezes deixa vazar para um texto (ex.: '</parameter><parameter
// name="supplier_message">'), e tag "nua" com o nome do campo (ex.: '... por ora.</summary>'). Nunca é conteúdo: some
// de tudo que chega da API, inclusive de pareceres antigos.
const TOOL_TAG = /<\/?(?:antml:)?(?:parameter|invoke|function_calls|function_results|tool_use|tool_result)\b[^>]*>|<\/?[a-z][a-z0-9_]*>/gi;

/** Tira a marcação de chamada de ferramenta de todos os textos de uma resposta da API. */
export function stripToolMarkup<T>(value: T): T {
  if (typeof value === "string") {
    return (value.includes("<") ? value.replace(TOOL_TAG, " ").replace(/[ \t]{2,}/g, " ").trim() : value) as T;
  }
  if (Array.isArray(value)) return value.map(stripToolMarkup) as T;
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, stripToolMarkup(v)])) as T;
  }
  return value;
}

async function ask<T>(url: string, init?: RequestInit): Promise<T> {
  const json = !(init?.body instanceof FormData);
  const r = await fetch(url, { ...(json ? { headers: { "Content-Type": "application/json" } } : {}), ...init });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try {
      const body = await r.json();
      if (body.detail) msg = typeof body.detail === "string" ? body.detail : validationMessage(body.detail);
    } catch {
      /* resposta sem JSON */
    }
    throw new Error(msg);
  }
  if (r.status === 204) return undefined as T;
  return stripToolMarkup((await r.json()) as T);
}

export const api = {
  config: () => ask<AppSettings>("/api/config"),
  tickets: () => ask<TicketSummary[]>("/api/tickets"),
  ticket: (id: string) => ask<TicketDetail>(`/api/tickets/${id}`),
  run: (p: RunRequest) => ask<Run>("/api/runs", { method: "POST", body: JSON.stringify(p) }),
  execution: (id: string, light = false) => ask<Run>(`/api/runs/${id}${light ? "?light=true" : ""}`),
  /** Para no próximo checkpoint: os chamados em andamento terminam e ficam gravados. */
  stopRun: (id: string) => ask<Run>(`/api/runs/${id}/stop`, { method: "POST" }),
  /** Retoma do checkpoint (só os chamados sem parecer e os que deram erro); `force` ignora mudança de configuração. */
  resumeRun: (id: string, force = false) => ask<Run>(`/api/runs/${id}/resume${force ? "?force=true" : ""}`, { method: "POST" }),
  datasets: () => ask<Dataset[]>("/api/datasets"),
  scenarios: () => ask<ScenarioTag[]>("/api/scenarios"),
  guide: () => ask<DemoGuide>("/api/guide"),
  validation: (id: string) => ask<ValidationReport>(`/api/runs/${id}/validation`),
  validations: () => ask<RunSummary[]>("/api/validations"),
  runs: () => ask<RunSummary[]>("/api/runs"),
  assessment: (id: number) => ask<Assessment>(`/api/assessments/${id}`),
  feedbacks: (id: number) => ask<Feedback[]>(`/api/assessments/${id}/feedback`),
  sendFeedback: (id: number, f: FeedbackInput) =>
    ask<Feedback>(`/api/assessments/${id}/feedback`, { method: "POST", body: JSON.stringify(f) }),
  findingFeedbacks: (id: number) => ask<FindingFeedback[]>(`/api/assessments/${id}/findings/feedback`),
  sendFindingFeedback: (id: number, index: number, f: FindingFeedbackInput) =>
    ask<FindingFeedback>(`/api/assessments/${id}/findings/${index}/feedback`, { method: "POST", body: JSON.stringify(f) }),
  metrics: () => ask<OperationsView>("/api/metrics"),
  sendTicket: (data: FormData) => ask<TicketSummary>("/api/tickets", { method: "POST", body: data }),
  deleteTicket: (id: string) => ask<void>(`/api/tickets/${id}`, { method: "DELETE" }),
  importStart: (data: FormData) => ask<{ token: string; batch: string; rows: number; unknown_columns: string[] }>("/api/imports", { method: "POST", body: data }),
  importFiles: (token: string, data: FormData) => ask<{ received: number; total: number }>(`/api/imports/${token}/files`, { method: "POST", body: data }),
  importPlan: (token: string) => ask<ImportReport>(`/api/imports/${token}/plan`, { method: "POST" }),
  importCommit: (token: string) => ask<ImportReport>(`/api/imports/${token}/commit?only_valid=true`, { method: "POST" }),
  importCancel: (token: string) => ask<void>(`/api/imports/${token}`, { method: "DELETE" }),
  backtests: () => ask<BacktestSummary[]>("/api/backtests"),
  backtest: (id: string) => ask<BacktestReport>(`/api/runs/${id}/backtest`),
  backtestCompare: (id: string, other: string) => ask<BacktestComparison>(`/api/runs/${id}/backtest/compare/${other}`),
  reuse: (id: string, file: string, origin: string, originFile: string) =>
    ask<ReuseComparison>(`/api/tickets/${id}/reuse?${new URLSearchParams({ file, origin, origin_file: originFile })}`),
};

// ============================================================================ portal de configuração (com login)
export interface FindingTypeConfig {
  validation: ValidationKind;
  severity: Finding["severity"];
  description: string;
  phase: number;
  reduces_confidence: boolean;
  lock: boolean;
  amount_at_issue: "item" | "excess" | "none";
  /** como medir a fração atingida (desconto proporcional) */
  extent?: "value" | "photos" | "items" | "documents" | "services" | "whole";
  /** falta do fornecedor: devolve qualquer que seja a nota */
  returns?: boolean;
  /** pede conferência da pessoa analista: leva à análise detalhada */
  review?: boolean;
  /** ponto a esclarecer: no máximo aprovar com ressalvas */
  caveats?: boolean;
  enabled: boolean;
  /** tipos da mesma validação que deixam de descontar quando este aparece */
  absorbs?: string[];
  /** ajustes por esteira: o que vier null segue o padrão */
  by_workstream?: Partial<Record<"SETA" | "SISR", { enabled?: boolean | null; severity?: Finding["severity"] | null }>>;
}

export interface RubricConfig {
  version: string;
  weights: Record<ValidationKind, number>;
  discount_by_severity: Record<Finding["severity"], number>;
  counts: string;
  bands: { score_min: number; recommendation: Recommendation }[];
  confidence: { medium_with_n_reducers: number; low_with_n_reducers: number };
  price_tolerance_pct: number;
  hash_max_distance: number;
  hash_max_distance_low_detail: number;
  hash_crops: number[];
  hash_min_detail: number;
  hash_method: string;
  spreadsheet_value_tolerance: number;
  photo_date_tolerance_days: number;
  relevant_amount_at_issue_pct: number;
  photo_quantity_tolerance_pct?: number;
  max_amount_at_issue_for_approve_pct?: number;
  max_amount_at_issue_for_caveats_pct?: number;
  proportional_floor?: number;
  market_price_tolerance_pct?: number;
  related_tickets?: RelatedTicketsRule;
  finding_types: Record<string, FindingTypeConfig>;
}

/** Chamados da mesma agência ([rubric.related_tickets]): janela, ainda abertos e chances que contam. */
export interface RelatedTicketsRule {
  enabled: boolean;
  window_days: number;
  include_still_open: boolean;
  closed_statuses: string[];
  min_probability: number;
  show_probability: number;
  max_candidates: number;
}

export interface ChecklistRequirementConfig {
  id: string;
  description: string;
  accepted: string[];
  enabled: boolean;
}

export interface ChecklistRuleConfig {
  /** esteira: "SETA", "SISR" ou "*" (qualquer) */
  workstream?: string;
  category: string;
  maintenance: string;
  moment: string;
  requirements: ChecklistRequirementConfig[];
  enabled: boolean;
}

export interface ChecklistsConfig {
  attachment_categories: Record<string, string>;
  rules: ChecklistRuleConfig[];
}

export interface SectionState<T> {
  data: T;
  base: T;
  overridden: boolean;
  version_id: number | null;
}

export interface AdminOverview {
  sections: { rubric: SectionState<RubricConfig>; checklists: SectionState<ChecklistsConfig>; catalog: SectionState<CatalogConfig>; ui?: SectionState<UiConfig> };  // ui: ausente em servidor antigo
  catalog: {
    categories: (Required<Option> & { tickets: number; usage: CatalogUsage; symptoms_seen: string[] })[];
    symptoms: (Required<Option> & { tickets: number; usage: CatalogUsage })[];
    locations: (Required<Option> & { tickets: number; usage: CatalogUsage })[];
    usage: Record<CatalogKind, Record<string, CatalogUsage>>;
    tickets: number;
  };
  lpu: Record<string, { code: string; description: string; unit: string; reference_price: number }[]>;
  system: {
    rubric_version: string; prompts_version: string; signature: string; base_signature: string;
    main_model: string; fast_model: string; phase: number; environment: string; version: string;
    validation: { dataset: string; accuracy_min: number; kappa_min: number; finding_f1_min: number; score_error_max: number };
  };
}

export interface AdminHistoryItem {
  id: number;
  section: AdminSection;
  author: string;
  comment: string;
  summary: string[];
  created_at: string;
  is_default: boolean;
}

/** Parecer gravado, na lista de limpeza do histórico (portal). */
export interface AdminAssessmentItem {
  id: number;
  run_id: string | null;
  ticket_id: string;
  generated_at: string;
  recommendation: Recommendation;
  score: number | null;
  mode: string;
  cost_brl: number | null;
  run_label: string | null;
  run_status: string | null;
  feedbacks: number;
}

export interface DeleteAssessmentsResult {
  assessments: number;
  feedbacks: number;
  runs_touched: string[];
  runs_removed: string[];
}

export interface AdminUser {
  username: string;
  created_at: string;
  created_by: string | null;
  last_login: string | null;
}

export type AdminSection = "rubric" | "checklists" | "catalog" | "ui";

/** Revisão da API que este front-end espera (atest/api.py: PANEL_API). */
export const PANEL_API = 11;
export const serverOutdated = (c: AppSettings | null) => !!c && (c.panel_api ?? 0) < PANEL_API;

const TOKEN_KEY = "atest.admin.token";
export const ADMIN_LOGOUT_EVENT = "atest:admin-logout";

/** Sessão do portal: o token fica só nesta aba do navegador (sessionStorage) e some ao fechá-la. */
export const adminSession = {
  get: (): string | null => { try { return sessionStorage.getItem(TOKEN_KEY); } catch { return null; } },
  set: (t: string) => { try { sessionStorage.setItem(TOKEN_KEY, t); } catch { /* armazenamento indisponível */ } },
  clear: () => { try { sessionStorage.removeItem(TOKEN_KEY); } catch { /* armazenamento indisponível */ } },
};

async function askAdmin<T>(url: string, init?: RequestInit): Promise<T> {
  const token = adminSession.get();
  try {
    const auth: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
    // upload (FormData): o navegador põe o Content-Type com o boundary
    const headers: Record<string, string> = init?.body instanceof FormData ? auth : { "Content-Type": "application/json", ...auth };
    return await ask<T>(url, { ...init, headers });
  } catch (e) {
    if ((e as Error).message.startsWith("Sessão expirada")) {
      adminSession.clear();
      window.dispatchEvent(new Event(ADMIN_LOGOUT_EVENT));
    }
    throw e;
  }
}

export const adminApi = {
  login: (username: string, password: string) =>
    ask<{ token: string; username: string; expires_at: string }>("/api/admin/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  logout: () => askAdmin<void>("/api/admin/logout", { method: "POST" }),
  me: () => askAdmin<{ username: string }>("/api/admin/me"),
  overview: () => askAdmin<AdminOverview>("/api/admin/overview"),
  save: (section: AdminSection, data: unknown, comment: string) =>
    askAdmin<AdminOverview>(`/api/admin/config/${section}`, { method: "PUT", body: JSON.stringify({ data, comment }) }),
  reset: (section: AdminSection, comment: string) =>
    askAdmin<AdminOverview>(`/api/admin/config/${section}/reset`, { method: "POST", body: JSON.stringify({ comment }) }),
  restore: (id: number, comment: string) =>
    askAdmin<AdminOverview>(`/api/admin/history/${id}/restore`, { method: "POST", body: JSON.stringify({ comment }) }),
  history: () => askAdmin<AdminHistoryItem[]>("/api/admin/history"),
  assessments: () => askAdmin<AdminAssessmentItem[]>("/api/admin/assessments"),
  deleteAssessments: (sel: { ids: number[] } | { all: true }) =>
    askAdmin<DeleteAssessmentsResult>("/api/admin/assessments/delete", { method: "POST", body: JSON.stringify(sel) }),
  users: () => askAdmin<AdminUser[]>("/api/admin/users"),
  addUser: (username: string, password: string) =>
    askAdmin<AdminUser[]>("/api/admin/users", { method: "POST", body: JSON.stringify({ username, password }) }),
  changePassword: (current: string, next: string) =>
    askAdmin<void>("/api/admin/password", { method: "POST", body: JSON.stringify({ current, new: next }) }),
  contracts: () => askAdmin<Contract[]>("/api/admin/contracts"),
  uploadContract: (file: File, mode: "api" | "simulated") => {
    const form = new FormData();
    form.append("file", file);
    form.append("mode", mode);
    return askAdmin<Contract>("/api/admin/contracts", { method: "POST", body: form });
  },
  saveContract: (c: Contract) => askAdmin<Contract>(`/api/admin/contracts/${encodeURIComponent(c.id)}`, { method: "PUT", body: JSON.stringify(c) }),
  publishContract: (id: string) => askAdmin<Contract>(`/api/admin/contracts/${encodeURIComponent(id)}/publish`, { method: "POST" }),
  deleteContract: (id: string) => askAdmin<void>(`/api/admin/contracts/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

/** PDF do contrato, aberto na página (o visualizador do navegador entende #page=N). */
export const contractPdfUrl = (sha: string, page?: number) => `/api/contracts/pdf/${sha}${page ? `#page=${page}` : ""}`;

// ---- contratos dos fornecedores (cadastro no admin; o parecer grava o usado)
export type CoverageKind = "service" | "part" | "labor";
export type CoverageStatus = "included" | "excluded" | "limited";
export interface ContractCoverage {
  what: string;
  kind: CoverageKind;
  covered: CoverageStatus;
  limit: string;
  clause: string;
  page: number;
  excerpt: string;
  /** o trecho não foi achado no texto do PDF: conferir */
  check: boolean;
}
export interface ContractPrice {
  description: string;
  unit: string;
  price: number;
  clause: string;
  page: number;
  excerpt: string;
  check: boolean;
}
export interface Contract {
  /** "<chave>.v<NNN>": a pasta do contrato em data/references/contracts e o arquivo da versão */
  id: string;
  key: string;
  status: "draft" | "published";
  supplier_name: string;
  supplier_cnpj: string;
  categories: string[];
  workstream: string;
  valid_from: string | null;
  valid_to: string | null;
  version: string;
  object: string;
  coverages: ContractCoverage[];
  prices: ContractPrice[];
  pdf_sha: string;
  pdf_name: string;
  author: string;
  created_at: string | null;
  published_at: string | null;
}
export interface ContractCheck {
  found: boolean;
  note: string;
  contract_id: string | null;
  key: string;
  version: string;
  supplier_name: string;
  categories: string[];
  valid_from: string | null;
  valid_to: string | null;
  object: string;
  /** o serviço pedido está no objeto do contrato? */
  object_fits: "" | "yes" | "no" | "undetermined";
  pdf_sha: string;
  pdf_name: string;
}

/** Etapa "Categoria e solução": a causa vista nas evidências, se categoria e sintoma servem e se a solução resolve. */
export type Cause = "vandalism" | "natural_disaster" | "wear_or_failure" | "other" | "undetermined";
export interface CoherenceReview {
  reported_problem: string;
  cause: Cause;
  cause_evidence: string;
  category_fits: boolean;
  symptom_fits: boolean;
  suggested_category: string;
  suggested_symptom: string;
  classification_note: string;
  solution: string;
  solution_coherent: "yes" | "partial" | "no" | "undetermined";
  solution_note: string;
  /** causa especial indicada pela categoria/sintoma do chamado ("" = nenhuma) */
  ticket_cause: string;
}
