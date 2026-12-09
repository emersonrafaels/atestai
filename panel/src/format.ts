import type { Stage, Recommendation, Finding, RubricInfo, ValidationKind, EvaluatedItem, LpuItem } from "./api";

export const brl = (v: number | null | undefined) =>
  (v ?? 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });

export const brl4 = (v: number | null | undefined) =>
  (v ?? 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL", minimumFractionDigits: 2, maximumFractionDigits: 4 });

export const num = (v: number) => v.toLocaleString("pt-BR", { maximumFractionDigits: 3 });

// cor = tinta para texto e carimbo (contraste ≥ 4.5:1); marca = preenchimento em gráficos
// (paleta categórica validada para daltonismo na ordem aprovar, ressalvas, análise, devolver, trava, checklist)
export const REC: Record<Recommendation, { label: string; short: string; color: string; mark: string }> = {
  approve: { label: "Aprovar", short: "Aprovar", color: "var(--color-ok)", mark: "#008300" },
  approve_with_caveats: { label: "Aprovar com ressalvas", short: "Ressalvas", color: "var(--color-warn)", mark: "#eda100" },
  return_to_supplier: { label: "Devolver ao fornecedor", short: "Devolver", color: "var(--color-bad)", mark: "#e34948" },
  return_locked: { label: "Devolver por trava de integridade", short: "Trava", color: "var(--color-lock)", mark: "#6250d6" },
  detailed_review: { label: "Análise detalhada", short: "Análise", color: "var(--color-detail)", mark: "#2a78d6" },
  checklist_returned: { label: "Devolvido por checklist incompleto", short: "Checklist", color: "var(--color-return)", mark: "#e87ba4" },
};

/** Agência como aparece na tela (atest/domain.py: Branch.label): nome e número do ponto, ou só o que foi informado. */
export const branchLabel = (b?: { code?: string; name?: string } | null) =>
  !b ? "—" : b.name && b.code ? `${b.name} (núm. do ponto ${b.code})` : b.name || (b.code ? `Agência núm. do ponto ${b.code}` : "—");

export const pct = (v: number | null | undefined, decimals = 0) => (v === null || v === undefined ? "—" : `${(100 * v).toFixed(decimals)}%`);

export const STAGES: { id: Stage; label: string }[] = [
  { id: "checklist", label: "Checklist" },
  { id: "scope", label: "Escopo" },
  { id: "related", label: "Agência" },
  { id: "quote", label: "Orçamento" },
  { id: "photos", label: "Fotos" },
  { id: "documents", label: "Documentos" },
  { id: "coherence", label: "Categoria e solução" },
  { id: "score", label: "Score" },
  { id: "assessment", label: "Parecer" },
];

export const FINDING_LABELS: Record<string, string> = {
  vague_scope: "Escopo vago",
  possible_duplicate_ticket: "Possível chamado duplicado",
  out_of_scope_item: "Item fora do escopo",
  unjustified_replacement: "Troca sem justificativa",
  duplicate_item: "Item duplicado",
  quantity_above_expected: "Quantidade acima",
  price_above_reference: "Preço acima da referência",
  price_above_market: "Preço acima do mercado",
  price_not_comparable: "Preço sem referência para comparar",
  similar_lpu_item: "Não LPU com similar na LPU",
  quantity_above_photos: "Quantidade acima das fotos",
  scope_not_quoted: "Serviço pedido sem orçamento",
  service_before_approval: "Executado antes da aprovação",
  unreadable_document: "Documento ilegível",
  document_mismatch: "Documento não confere",
  document_date_inconsistent: "Data do documento fora do período",
  photo_mismatch: "Foto não corresponde",
  report_answer_contradicted: "Resposta do relatório contradita pela foto",
  missing_after_photo: "Sem foto do concluído",
  after_photo_unconfirmed_location: "Local do depois não confirmado",
  missing_before_photo: "Sem foto do antes",
  unreadable_photo: "Foto ilegível",
  reused_photo: "Foto reaproveitada",
  photo_dated_before: "Data da foto anterior",
  spreadsheet_mismatch: "Planilha divergente",
  inconsistent_scope: "Escopo incoerente",
  cause_miscategorized: "Vandalismo/desastre com categoria errada",
  miscategorized_ticket: "Categoria ou sintoma errados",
  solution_incoherent: "Solução não resolve o problema",
  solution_partially_coherent: "Solução resolve só parte do problema",
  unverifiable_quantity: "Quantidade não verificável",
  item_without_photo: "Item sem foto",
  relevant_amount_at_issue: "Teto da nota de Orçamento",
  item_covered_by_contract: "Item já coberto pelo contrato",
  limited_contract_coverage: "Coberto pelo contrato até um limite",
  price_above_contract: "Preço acima do contratado",
  service_outside_contract: "Serviço fora do contrato",
  contract_not_checked: "Contrato não conferido",
  // redutor de confiança que não é apontamento da régua (vem da leitura da planilha)
  unreadable_quote: "Orçamento não lido",
  photos_not_analyzed: "Fotos não analisadas pelo modelo",
  documents_not_analyzed: "Documentos não lidos pelo modelo",
  related_not_checked: "Chamados da agência não comparados",
  coherence_not_checked: "Categoria e solução não conferidas",
};

/** Rótulo de um tipo de apontamento ou redutor; valor desconhecido aparece legível, sem "_". */
export const findingLabel = (k: string) => FINDING_LABELS[k] ?? k.replace(/_/g, " ");

/** O que o apontamento diz em uma linha: a frase específica (pareceres novos) ou o tipo + onde (ex.: "· item 3"). */
export const findingHeadline = (f: Pick<Finding, "headline" | "description" | "reference">) =>
  f.headline?.trim() || (f.reference ? `${f.description} · ${f.reference}` : f.description);

/**
 * Teto da nota de Orçamento (valor relevante em questão): desconta na régua, mas não é um problema à parte — resume os
 * apontamentos do orçamento. Aparece como nota do grupo Orçamento, não como mais um apontamento.
 */
export const MATERIALITY = "relevant_amount_at_issue";
export const isMateriality = (f: { kind: string }) => f.kind === MATERIALITY;
/** "41% do orçamento em questão (R$ X de R$ Y): a nota de Orçamento fica limitada a 59" (a evidência gravada). */
export const materialityText = (f: Finding) => f.evidence || `${f.extent_label || "valor relevante em questão"}: a nota de Orçamento fica limitada`;

/** Autor de decisões antigas gravadas com o padrão em inglês. */
export const authorLabel = (a: string | null | undefined) => (!a || a === "analyst" ? "analista" : a);

export const TASK_LABELS: Record<string, string> = {
  identify_attachments: "Identificação dos anexos",
  scope: "Leitura do escopo",
  quote_review: "Orçamento",
  photos: "Análise das fotos",
  documents: "Leitura dos documentos (OCR)",
  related_tickets: "Chamados da agência",
  coherence: "Categoria e solução",
  assessment: "Redação do parecer",
};

export const SEVERITY: Record<string, { label: string; color: string }> = {
  critical: { label: "Crítico", color: "var(--color-lock)" },
  high: { label: "Alto", color: "var(--color-bad)" },
  medium: { label: "Médio", color: "var(--color-warn)" },
  low: { label: "Baixo", color: "var(--color-muted)" },
};

/** Rótulos de exibição dos valores de enum que chegam da API (os valores são em inglês; a tela é em português). */
export const CONFIDENCE_LABEL: Record<string, string> = { high: "alta", medium: "média", low: "baixa" };
/** Classe de cor do texto de cada nível de confiança. */
export const CONFIDENCE_TEXT: Record<string, string> = { high: "text-ok", medium: "text-warn", low: "text-bad" };

/**
 * O que cada redutor de confiança quer dizer e como resolver. Os tipos da régua marcados com "Reduz confiança"
 * e os redutores extras das etapas (falha de leitura, que não viram apontamento).
 */
export const REDUCER_HELP: Record<string, { what: string; todo: string }> = {
  vague_scope: {
    what: "O escopo não diz com clareza o que fazer, onde ou quanto. Sem isso, não dá para conferir se o orçamento e as fotos batem com o pedido.",
    todo: "Confirme o serviço e o ambiente com o gestor da agência ou peça o escopo detalhado.",
  },
  inconsistent_scope: {
    what: "O escopo não combina com a categoria ou com o sintoma do chamado. Não fica claro qual serviço deveria ter sido feito.",
    todo: "Confirme com quem abriu o chamado qual é o serviço e se a categoria está certa.",
  },
  unverifiable_quantity: {
    what: "O escopo e as evidências não permitem conferir a quantidade orçada (m², metros, unidades).",
    todo: "Peça a medição ou fotos que mostrem a extensão do serviço, ou confira na vistoria.",
  },
  after_photo_unconfirmed_location: {
    what: "A foto do depois não permite confirmar que é o mesmo ambiente do chamado ou da foto do antes.",
    todo: "Compare com a foto do antes e, se preciso, peça uma foto com referência do ambiente (placa, porta, mobiliário).",
  },
  unreadable_photo: {
    what: "Há foto escura, borrada ou cortada: o modelo não consegue ver o serviço nela.",
    todo: "Peça ao fornecedor uma nova foto legível do mesmo ponto.",
  },
  unreadable_document: {
    what: "Há documento do checklist (termo, nota, laudo) que não dá para ler.",
    todo: "Peça o documento de novo, em melhor qualidade.",
  },
  unreadable_quote: {
    what: "A planilha do orçamento não pôde ser lida: os itens e os valores não foram conferidos.",
    todo: "Confira se o arquivo segue a planilha padrão (não protegido, não corrompido) e peça o reenvio se preciso.",
  },
  photos_not_analyzed: {
    what: "O modelo não devolveu uma leitura válida das fotos, nem em lotes menores. A validação das fotos ficou sem a leitura do modelo.",
    todo: "Rode a análise de novo ou confira as fotos manualmente.",
  },
  documents_not_analyzed: {
    what: "O modelo não devolveu uma leitura válida dos documentos. Eles não foram conferidos.",
    todo: "Rode a análise de novo ou confira os documentos manualmente.",
  },
  contract_not_checked: {
    what: "O modelo não devolveu a conferência dos itens com o contrato do fornecedor: coberturas e preços contratados não foram conferidos.",
    todo: "Rode a análise de novo ou confira os itens com o contrato manualmente.",
  },
  coherence_not_checked: {
    what: "O modelo não devolveu a conferência de categoria e solução: a causa do problema (vandalismo, desastre natural) e a coerência da solução não foram conferidas.",
    todo: "Rode a análise de novo ou confira a categoria, o sintoma e a solução manualmente.",
  },
};
/** Redutores que vêm de falha de leitura (não são apontamentos e não podem ser marcados como "não procede"). */
export const READING_REDUCERS = new Set(["unreadable_quote", "photos_not_analyzed", "documents_not_analyzed", "coherence_not_checked", "contract_not_checked"]);
export const MOMENT_LABEL: Record<string, string> = { before: "antes", after: "depois", during: "durante", undetermined: "indeterminado" };

// ============================================================================ score: de onde vem cada ponto

export const VALIDATION_LABEL: Record<ValidationKind, string> = { scope: "Escopo", quote: "Orçamento", photos: "Evidências fotográficas" };
export const VALIDATION_SHORT: Record<ValidationKind, string> = { scope: "Escopo", quote: "Orçamento", photos: "Fotos" };
export const VALIDATIONS: ValidationKind[] = ["scope", "quote", "photos"];

/** Régua padrão (config/rubric.toml), usada se a API ainda não expuser a régua. */
export const DEFAULT_RUBRIC: RubricInfo = {
  weights: { scope: 20, quote: 40, photos: 40 },
  discount_by_severity: { critical: 60, high: 35, medium: 15, low: 5 },
  bands: [
    { score_min: 85, recommendation: "approve" },
    { score_min: 70, recommendation: "approve_with_caveats" },
    { score_min: 0, recommendation: "return_to_supplier" },
  ],
  confidence: { medium_with_n_reducers: 1, low_with_n_reducers: 2 },
  proportional_floor: 0.5,
  relevant_amount_at_issue_pct: 10,
  max_amount_at_issue_for_approve_pct: 10,
  max_amount_at_issue_for_caveats_pct: 30,
};

/** Como o desconto do apontamento foi calculado: severidade (máximo) × quanto do que foi enviado ele atinge. */
export function discountText(f: Finding, rubric: RubricInfo): string {
  if (f.kind === "relevant_amount_at_issue") return `${f.extent_label || "valor em questão"}: a nota de Orçamento não passa de 100 − esse percentual`;
  const full = rubric.discount_by_severity[f.severity];
  if (!f.extent_label || f.discount >= full) return `${SEVERITY[f.severity].label} (−${full})${f.extent_label ? `, atinge ${f.extent_label}` : ""}`;
  return `${SEVERITY[f.severity].label} (até −${full}), atinge ${f.extent_label}: −${f.discount}`;
}

export interface FindingImpact {
  /** pontos tirados da nota da validação (0–100) */
  gradePts: number;
  /** pontos que isso representa no score final (nota × peso) */
  scorePts: number;
  /** o mesmo tipo já descontou nesta validação: este não desconta de novo */
  repeated: boolean;
  /** a nota já tinha chegado a zero: o desconto foi limitado */
  capped: boolean;
  /** outro tipo presente na mesma validação absorve este (régua: `absorbs`): não desconta */
  absorbedBy: string | null;
}

/** (validação:tipo absorvido) → tipo que absorve, para os tipos presentes; espelha ScoreCalculator.absorbers. */
export function absorbers(findings: Finding[], rubric: RubricInfo): Map<string, string> {
  const present = new Set(findings.map((f) => `${f.validation}:${f.kind}`));
  const out = new Map<string, string>();
  for (const key of [...present].sort()) {
    const [validation, kind] = key.split(":");
    for (const absorbed of rubric.absorbs?.[kind] ?? []) {
      const target = `${validation}:${absorbed}`;
      if (absorbed !== kind && present.has(target) && !out.has(target)) out.set(target, kind);
    }
  }
  return out;
}

/** Reproduz a régua (atest/score.py): cada tipo desconta uma vez por validação, nota mínima 0, score = média ponderada. */
export function explainFindings(findings: Finding[], rubric: RubricInfo): FindingImpact[] {
  const totalWeight = VALIDATIONS.reduce((s, v) => s + rubric.weights[v], 0) || 100;
  const seen: Record<ValidationKind, Set<string>> = { scope: new Set(), quote: new Set(), photos: new Set() };
  const used: Record<ValidationKind, number> = { scope: 0, quote: 0, photos: 0 };
  const absorbed = absorbers(findings, rubric);
  return findings.map((f) => {
    const by = absorbed.get(`${f.validation}:${f.kind}`) ?? null;
    if (by) return { gradePts: 0, scorePts: 0, repeated: false, capped: false, absorbedBy: by };
    if (seen[f.validation].has(f.kind)) return { gradePts: 0, scorePts: 0, repeated: true, capped: false, absorbedBy: null };
    seen[f.validation].add(f.kind);
    const pts = Math.max(0, Math.min(f.discount, 100 - used[f.validation]));
    used[f.validation] += pts;
    return { gradePts: pts, scorePts: (pts * rubric.weights[f.validation]) / totalWeight, repeated: false, capped: pts < f.discount, absorbedBy: null };
  });
}

/** Número de pontos com no máximo uma casa decimal (14 · 6 · 2,5). */
export const pts = (v: number) => v.toLocaleString("pt-BR", { maximumFractionDigits: 1 });

// ============================================================================ glossário (tooltips, tour e modal de ajuda)
export const GLOSSARY: Record<string, { term: string; text: string }> = {
  score: { term: "Score de conformidade", text: "Nota de 0 a 100 do chamado. É a média ponderada das notas de Escopo, Orçamento e Fotos. Quem dá a nota é a régua, não o modelo: o modelo só aponta divergências." },
  grade: { term: "Nota da validação", text: "Cada validação começa com 100 e perde pontos a cada apontamento, conforme a severidade e quanto do que foi enviado ele atinge. Nunca fica abaixo de 0." },
  proportional: { term: "Desconto proporcional", text: "O desconto acompanha quanto do que o fornecedor enviou o problema atinge: 1 foto fora do escopo em 6 pesa menos que 6 em 6; R$ 20 em questão num orçamento de R$ 10 mil pesa menos que o orçamento inteiro. Atingir tudo desconta a severidade inteira; atingir pouco desconta pelo menos metade dela. Mandar mais fotos e informações não aumenta a punição." },
  supplier_gap: { term: "Falta do fornecedor", text: "Serviço pedido no chamado sem item no orçamento, item fora do escopo ou cobrado em dobro, ou 30% ou mais do orçamento em questão: o que precisa ser ajustado está claro, então o chamado volta ao fornecedor qualquer que seja o score." },
  weight: { term: "Peso", text: "Quanto cada validação vale no score final. Ex.: um desconto de 35 na nota de Orçamento (peso 40%) tira 14 pontos do score." },
  severity: { term: "Severidade", text: "Gravidade do apontamento. Define o máximo que ele tira da nota da validação: Crítico −60, Alto −35, Médio −15, Baixo −5. Quando atinge só parte do que foi enviado (1 de 6 fotos, 10% do orçamento), desconta menos, nunca menos da metade." },
  absorbed: { term: "Apontamento absorvido", text: "Quando dois apontamentos descrevem o mesmo problema (ex.: a foto do depois é de outro ambiente e, por isso, falta a prova do serviço), a régua desconta só o mais amplo. O outro segue listado como evidência. Se o mais amplo for marcado como não procede, o absorvido volta a descontar." },
  once: { term: "Desconto único por tipo", text: "Se o mesmo tipo de apontamento aparece várias vezes na mesma validação, ele desconta uma vez só. As demais ocorrências ficam listadas como evidência. O desconto do tipo já considera todas as ocorrências juntas (ex.: 4 itens com quantidade acima das fotos = a soma do valor deles). Com boa parte do orçamento em questão, entra também o apontamento “Valor divergente relevante”." },
  lock: { term: "Trava de integridade", text: "Apontamento grave (ex.: foto reaproveitada de outro chamado). Devolve o chamado qualquer que seja o score." },
  confidence: { term: "Confiança", text: "O quanto o modelo conseguiu ler e entender o que foi enviado. Reduzem a confiança: escopo vago ou incoerente, quantidade ou local que não dá para conferir, foto ou documento ilegível e orçamento, fotos ou documentos que não puderam ser lidos. Problemas que o modelo conseguiu ver (preço acima, item fora do escopo, serviço sem item no orçamento) viram apontamentos e não reduzem a confiança. Confiança baixa manda o chamado para análise detalhada." },
  detailed_review: { term: "Análise detalhada", text: "Recomendação dada quando a confiança fica baixa: a entrada (escopo, orçamento, fotos, documentos) não basta para concluir. O Atest.AI não aprova nem devolve: uma pessoa revisa, com vistoria no local ou consulta ao gestor. Trava de integridade e falta do fornecedor vêm antes e devolvem o chamado mesmo com confiança baixa." },
  amount: { term: "Valor potencial divergente", text: "Quanto do orçamento pode estar divergente do escopo ou da referência. Item fora do escopo, sem justificativa, duplicado ou com quantidade não verificável conta inteiro; preço ou quantidade acima contam só o excedente. A nota de Orçamento não passa de 100 − % em questão (ex.: 50% em questão → nota no máximo 50). Com 30% ou mais em questão, o chamado volta ao fornecedor." },
  bands: { term: "Faixas de recomendação", text: "85 ou mais: aprovar. De 70 a 84: aprovar com ressalvas. Abaixo de 70: devolver ao fornecedor. Travas, faltas do fornecedor e confiança baixa vencem a faixa." },
  checklist: { term: "Checklist mínimo", text: "Documentos obrigatórios para a categoria (ex.: foto do depois, termo de conclusão). Se faltar algo, o chamado volta antes de qualquer análise e não recebe score." },
  phase: { term: "Fase da régua", text: "Fase 1 é o MVP: não cobra foto do antes nem checa ilegibilidade e reaproveitamento. Fase 2 inclui essas checagens." },
  mode: { term: "Modo", text: "Simulado demonstra o fluxo com respostas simuladas, sem chamar o modelo e sem custo. API chama o modelo de verdade e gera custo." },
  batch: { term: "Envio em lote", text: "Os pedidos vão juntos para a API de lotes do provedor (Message Batches). Custa metade, mas o resultado demora mais." },
  stage: { term: "Etapa da esteira", text: "Aprovação de Orçamento: o fornecedor envia escopo, orçamento e fotos do antes. Atestação do Serviço: além disso, envia as fotos do depois e os demais documentos do checklist da categoria." },
  maintenance: { term: "Tipo de manutenção", text: "Corretiva: conserta um problema que apareceu. Preventiva: manutenção programada para evitar problemas (ex.: limpeza mensal do ar-condicionado)." },
  ground_truth: { term: "Gabarito", text: "A decisão esperada para o chamado, definida por especialistas. Serve para medir se o Atest.AI acertou." },
  accuracy: { term: "Acurácia", text: "Percentual de chamados em que a recomendação do Atest.AI foi igual à do gabarito. O IC 95% mostra a faixa provável do valor real." },
  kappa: { term: "Kappa de Cohen", text: "Concordância com o gabarito descontando o acerto por acaso. 0 = acaso; acima de 0,6 = boa; acima de 0,8 = muito boa." },
  balanced: { term: "Acurácia balanceada", text: "Média da acurácia de cada classe. Evita que uma classe muito frequente esconda erros nas raras." },
  catch: { term: "Pegar problema", text: "Trata a decisão como sim/não: o chamado deveria parar (devolver, travar, checklist ou análise detalhada)? O número grande é o F1, que equilibra cobertura (recall: quantos problemas reais foram pegos) e precisão (quantas paradas estavam certas)." },
  precision: { term: "Precisão (precision)", text: "Dos casos que o Atest.AI sinalizou, quantos estavam certos: VP ÷ (VP + FP). Baixa precisão = alarmes falsos e retrabalho." },
  recall: { term: "Cobertura (recall)", text: "Dos problemas reais, quantos o Atest.AI encontrou: VP ÷ (VP + FN). Também chamada de sensibilidade. Baixa cobertura = problemas que passam despercebidos." },
  f1: { term: "F1", text: "Equilíbrio entre precisão e cobertura (média harmônica): 2 × P × C ÷ (P + C). Não é o recall: só chega a 100% se precisão e cobertura forem as duas 100%." },
  specificity: { term: "Especificidade", text: "Dos chamados bons, quantos o Atest.AI deixou seguir: VN ÷ (VN + FP). Baixa especificidade = chamados bons parados sem necessidade." },
  mae: { term: "Erro médio do score", text: "Em média, quantos pontos o score do Atest.AI ficou longe do score do gabarito." },
  bias: { term: "Viés", text: "Positivo: o Atest.AI dá notas mais altas que o gabarito. Negativo: é mais rigoroso." },
  pearson: { term: "Correlação (r)", text: "Se os scores sobem e descem juntos com o gabarito. 1 = acompanham perfeitamente." },
  gate: { term: "Portão de qualidade", text: "Limites mínimos que uma configuração precisa atingir para ir para produção (acurácia, kappa, F1, erro do score)." },
  noise: { term: "Erro simulado", text: "No modo simulado, a fração de vezes em que o simulador erra de propósito, para imitar um modelo real." },
  p95: { term: "p95", text: "95% dos chamados ficaram abaixo deste valor. Mostra o pior caso típico, sem os extremos." },
};

// ============================================================================ classificação do chamado (valores da API → português)
export const MAINTENANCE_LABEL: Record<string, string> = { corrective: "Corretiva", preventive: "Preventiva" };
export const STAGE_LABEL: Record<string, string> = { quote: "Aprovação de Orçamento", execution: "Atestação do Serviço" };
/** rótulo curto da etapa, para selos nos cards */
export const STAGE_SHORT: Record<string, string> = { quote: "Aprov. orçamento", execution: "Atest. serviço" };
/** O que o fornecedor envia em cada etapa da esteira. */
export const STAGE_DOCS: Record<string, string[]> = {
  quote: ["Escopo", "Orçamento (planilha padrão)", "Fotos do antes"],
  execution: ["Escopo", "Orçamento (planilha padrão)", "Fotos do antes", "Fotos do depois", "Demais documentos do checklist da categoria"],
};

/** Locais da agência (cadastro): código como chega no chamado → nome. Preenchido por registerLocations ao carregar a configuração. */
export const ENV_LABEL: Record<string, string> = {};
export function registerLocations(items: { value: string; label: string }[] | undefined) {
  for (const k of Object.keys(ENV_LABEL)) delete ENV_LABEL[k];
  for (const i of items ?? []) ENV_LABEL[i.value] = i.label;
}
/** Rótulo do campo branch.environment do chamado. */
export const LOCAL_LABEL = "Local";
/** Nome do local no cadastro; código fora do cadastro aparece como veio. */
export const envLabel = (v: string | null | undefined) => (v ? ENV_LABEL[v] ?? v.replace(/_/g, " ") : "");

export const PROVIDER_LABEL: Record<string, string> = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", iara: "IARA" };
export const providerLabel = (v: string) => PROVIDER_LABEL[v] ?? v;

export const ENV_NAME: Record<string, string> = { development: "desenvolvimento", staging: "homologação", production: "produção" };

// ============================================================================ LPU: código → nome
/** LPU de todas as esteiras, pelo código (os prefixos não se repetem entre esteiras). Preenchida por registerLpu. */
export const LPU = new Map<string, LpuItem & { workstream: string }>();
export function registerLpu(table: Record<string, LpuItem[]> | undefined) {
  LPU.clear();
  for (const [ws, items] of Object.entries(table ?? {})) for (const i of items) LPU.set(i.code, { ...i, workstream: ws });
}

/** Nome curto do item: a descrição até o primeiro detalhe ("Parede de drywall (placa…), instalada" → "Parede de drywall"). */
export function lpuName(i: Pick<LpuItem, "description">): string {
  const cut = i.description.search(/\s\(|,\s/);
  return cut >= 8 ? i.description.slice(0, cut) : i.description;
}

/** Código da LPU no texto, com a descrição entre parênteses logo depois (quando o texto já a traz). */
const LPU_IN_TEXT = /\b([A-Z]{2,5}-\d{3})\b(\s\((?:[^()]|\([^()]*\))*\))?/g;

/**
 * Texto para documento (sem hover): o código da LPU vira "Nome (CÓDIGO)". Se o texto já trazia a descrição entre
 * parênteses depois do código, ela sai (senão o nome apareceria duas vezes). Código fora da LPU fica como está.
 */
export function lpuPlain(text: string): string {
  if (!LPU.size || !text) return text;
  return text.replace(LPU_IN_TEXT, (m, code: string, paren: string | undefined, at: number) => {
    const it = LPU.get(code);
    // fora da LPU, ou "(DRY-001)" sozinho entre parênteses (anotação ao lado do nome que o texto já trouxe): fica como está
    if (!it || (text[at - 1] === "(" && text[at + code.length] === ")")) return m;
    const keep = paren && paren.trim() !== `(${it.description})` ? paren : "";
    return `${lpuName(it)} (${code})${keep}`;
  });
}

/** Cópia do parecer com os códigos da LPU trocados pelo nome em todos os textos (para o PDF e o HTML exportados). */
export function lpuReadable<T>(value: T): T {
  if (!LPU.size) return value;
  const walk = (x: unknown, key?: string): unknown => {
    if (key === "similar_lpu" || key === "lpu_code") return x; // dados, não texto: lpuNote monta a frase
    if (typeof x === "string") return lpuPlain(x);
    if (Array.isArray(x)) return x.map((y) => walk(y));
    if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).map(([k, y]) => [k, walk(y, k)]));
    return x;
  };
  return walk(value) as T;
}

/** Situação do item frente à LPU, em texto (documentos exportados): " · Pintura interna (PIN-001)", " · Não LPU · similar…". */
export function lpuNote(i: Pick<EvaluatedItem, "lpu" | "lpu_code" | "similar_lpu">): string {
  if (i.lpu === false) {
    const s = i.similar_lpu;
    return s ? ` · Não LPU · similar na LPU: ${lpuName(s)} (${s.code}, ${brl(s.reference_price)}/${s.unit})` : " · Não LPU";
  }
  const c = i.lpu_code;
  if (!c || c === "NO_REFERENCE" || c === "SEM_REFERENCIA") return " · sem referência na LPU";
  const it = LPU.get(c);
  return it ? ` · ${lpuName(it)} (${c})` : ` · ${c}`;
}
