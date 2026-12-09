import type { Assessment, EvaluatedItem, EvaluatedPhoto, Finding, Recommendation, RelatedTicket, RubricInfo, ValidationKind } from "./api";
import { VALIDATIONS, explainFindings } from "./format";

// ============================================================================ onde está o erro
export interface Located {
  /** linhas do orçamento envolvidas (a primeira é a do apontamento) */
  items: EvaluatedItem[];
  /** linha que o item duplica, quando é duplicidade */
  duplicateOf: EvaluatedItem | null;
  /** fotos envolvidas */
  photos: EvaluatedPhoto[];
  /** foto de outro chamado, quando é reaproveitamento */
  reusedFrom: { ticket: string; file: string } | null;
  /** apontamento sobre a ausência de algo: o painel mostra todas as fotos para conferir */
  absence: "before" | "after" | null;
  /** apontamento sobre o texto do escopo */
  scope: boolean;
  /** divergência entre a planilha e o chamado */
  spreadsheet: boolean;
  /** outro chamado da mesma agência, quando é possível duplicidade */
  related: RelatedTicket | null;
}

const sameFinding = (a: Finding, b: Finding) => a.kind === b.kind && a.evidence === b.evidence;

/** Liga o apontamento às linhas do orçamento e às fotos que ele cita (pela referência gravada pelo backend). */
export function locate(f: Finding, p: Assessment): Located {
  const out: Located = { items: [], duplicateOf: null, photos: [], reusedFrom: null, absence: null, scope: false, spreadsheet: false, related: null };
  if (f.kind === "possible_duplicate_ticket") {
    // referência "chamado 04174102"
    const id = /(\d{8})/.exec(f.reference)?.[1] ?? /(\d{8})/.exec(f.evidence)?.[1];
    out.related = p.related?.tickets.find((r) => r.ticket_id === id) ?? null;
    if (!out.related) out.scope = true;
    return out;
  }
  if (f.validation === "scope") {
    out.scope = true;
    return out;
  }
  if (f.validation === "quote") {
    if (f.kind === "spreadsheet_mismatch") {
      out.spreadsheet = true;
      return out;
    }
    // 1º: o item que carrega este mesmo apontamento; 2º: "item N: ..." na referência
    let item = p.items.find((i) => i.findings.some((x) => sameFinding(x, f)));
    const n = /^item (\d+)/i.exec(f.reference)?.[1];
    if (!item && n) item = p.items.find((i) => i.n === Number(n));
    if (item) out.items.push(item);
    if (f.kind === "duplicate_item") {
      const dup = /linha (\d+)/i.exec(f.evidence)?.[1];
      out.duplicateOf = dup ? p.items.find((i) => i.n === Number(dup)) ?? null : null;
    }
    return out;
  }
  // fotos
  if (f.kind === "missing_before_photo") out.absence = "before";
  if (f.kind === "missing_after_photo") out.absence = "after";
  if (f.reference) {
    const ph = p.photos.find((x) => x.file === f.reference);
    if (ph) out.photos.push(ph);
  }
  if (f.kind === "reused_photo") {
    // reused_from vem como "chamado/arquivo"; a evidência em texto é o plano B
    const origin = out.photos[0]?.reused_from;
    const slash = origin ? origin.indexOf("/") : -1;
    const m = /chamado (\S+) \((.+)\)\s*$/i.exec(f.evidence);
    if (origin && slash > 0) out.reusedFrom = { ticket: origin.slice(0, slash), file: origin.slice(slash + 1) };
    else if (m) out.reusedFrom = { ticket: m[1], file: m[2] };
  }
  return out;
}

// ============================================================================ a régua de hoje sobre um parecer gravado
export interface CurrentRule {
  /** o parecer com os flags dos apontamentos (reduz confiança, devolve, trava) e a confiança da régua atual */
  p: Assessment;
  /** a confiança ou os redutores mudam pela régua atual (parecer gravado com régua antiga) */
  outdated: boolean;
  /** redutores gravados que a régua atual não conta mais */
  dropped: string[];
  /** redutores que a régua atual conta e o parecer gravado não contava */
  added: string[];
}

/**
 * Reaplica os flags atuais de cada tipo (rubric.finding_flags) aos apontamentos gravados e refaz a confiança.
 * Os redutores que não são apontamento (falha de leitura) continuam valendo. Sem os flags da API, nada muda.
 */
export function underCurrentRule(p: Assessment, rubric: RubricInfo): CurrentRule {
  const flags = rubric.finding_flags;
  if (!flags || !p.confidence) return { p, outdated: false, dropped: [], added: [] };
  const findings = p.findings.map((f) => {
    const fl = flags[f.kind];
    return fl ? { ...f, reduces_confidence: fl.reduces_confidence, returns: fl.returns, lock: fl.lock, review: fl.review ?? f.review, caveats: fl.caveats ?? f.caveats } : f;
  });
  const kinds = new Set(p.findings.map((f) => f.kind));
  const reading = p.confidence_reducers.filter((r) => !kinds.has(r));
  const reducers = [...new Set([...findings.filter((f) => f.reduces_confidence).map((f) => f.kind), ...reading])].sort();
  const n = reducers.length;
  const confidence = n >= rubric.confidence.low_with_n_reducers ? "low" : n >= rubric.confidence.medium_with_n_reducers ? "medium" : "high";
  const dropped = p.confidence_reducers.filter((r) => !reducers.includes(r));
  const added = reducers.filter((r) => !p.confidence_reducers.includes(r));
  return {
    p: { ...p, findings, confidence, confidence_reducers: reducers },
    outdated: dropped.length > 0 || added.length > 0 || confidence !== p.confidence,
    dropped,
    added,
  };
}

// ============================================================================ e se este apontamento não procedesse?
export interface Simulation {
  grades: Record<ValidationKind, number>;
  score: number;
  confidence: "high" | "medium" | "low";
  recommendation: Recommendation;
  /** apontamentos que sobraram */
  kept: number;
}

/**
 * Reaplica a régua (atest/score.py) sem os tipos de apontamento marcados como improcedentes.
 * Serve para a pessoa analista ver, antes de registrar, o que a régua decidiria com a revisão dela.
 */
export function simulate(stored: Assessment, rubric: RubricInfo, removed: Set<string>): Simulation | null {
  if (stored.score === null || !stored.grades) return null;
  const p = underCurrentRule(stored, rubric).p;
  // o teto do valor em questão é refeito abaixo, com o valor que sobra
  const kept = p.findings.filter((f) => !removed.has(f.kind) && f.kind !== "relevant_amount_at_issue");
  const impacts = explainFindings(kept, rubric);
  const lost: Record<ValidationKind, number> = { scope: 0, quote: 0, photos: 0 };
  kept.forEach((f, k) => (lost[f.validation] += impacts[k].gradePts));
  const grades = { scope: 100 - lost.scope, quote: 100 - lost.quote, photos: 100 - lost.photos };
  // valor em questão que sobra: proporção do valor dos apontamentos mantidos
  const allAmount = p.findings.reduce((s, f) => s + f.amount_at_issue, 0);
  const keptAmount = kept.reduce((s, f) => s + f.amount_at_issue, 0);
  const pct = allAmount > 0 ? (p.amount_at_issue_pct * keptAmount) / allAmount : p.amount_at_issue_pct;
  if (pct > 0 && pct >= (rubric.relevant_amount_at_issue_pct ?? 10)) grades.quote = Math.min(grades.quote, Math.max(0, Math.round(100 - pct)));
  const totalW = VALIDATIONS.reduce((s, v) => s + rubric.weights[v], 0) || 100;
  const score = Math.round(VALIDATIONS.reduce((s, v) => s + grades[v] * rubric.weights[v], 0) / totalW);

  // redutores que não vêm de apontamentos (ex.: anexos ilegíveis) continuam valendo
  const kinds = new Set(p.findings.map((f) => f.kind));
  const reducers = new Set([...kept.filter((f) => f.reduces_confidence).map((f) => f.kind), ...p.confidence_reducers.filter((r) => !kinds.has(r))]);
  const confidence = reducers.size >= rubric.confidence.low_with_n_reducers ? "low" : reducers.size >= rubric.confidence.medium_with_n_reducers ? "medium" : "high";

  let recommendation: Recommendation;
  const gap = kept.some((f, k) => f.returns && !impacts[k].absorbedBy);
  const back = rubric.max_amount_at_issue_for_caveats_pct ?? 30;
  const approveCap = rubric.max_amount_at_issue_for_approve_pct ?? 10;
  const review = kept.some((f, k) => f.review && !impacts[k].absorbedBy);
  if (kept.some((f) => f.lock)) recommendation = "return_locked";
  else if (review) recommendation = "detailed_review";  // conferência da pessoa analista (ex.: chamado duplicado)
  else if (gap) recommendation = "return_to_supplier";  // falta do fornecedor vence a nota
  else if (confidence === "low") recommendation = "detailed_review";
  else if (back && pct >= back) recommendation = "return_to_supplier";
  else {
    recommendation = [...rubric.bands].sort((a, b) => b.score_min - a.score_min).find((b) => score >= b.score_min)?.recommendation ?? "return_to_supplier";
    if (recommendation === "approve" && approveCap && pct > approveCap) recommendation = "approve_with_caveats";
    // ponto a esclarecer (ex.: preço sem referência para comparar): aprova com ressalvas
    if (recommendation === "approve" && kept.some((f, k) => f.caveats && !impacts[k].absorbedBy)) recommendation = "approve_with_caveats";
  }
  return { grades, score, confidence, recommendation, kept: kept.length };
}

// ============================================================================ por que esta recomendação?
export type DecisionStepId = "checklist" | "lock" | "review" | "gap" | "confidence" | "amount" | "band";

export interface DecisionStep {
  id: DecisionStepId;
  /** "fired": esta regra definiu a recomendação; "passed": avaliada e não se aplicou; "unreached": uma regra anterior já decidiu */
  state: "fired" | "passed" | "unreached";
  /** índices dos apontamentos que pesam nesta regra */
  findings: number[];
}

export interface DecisionPath {
  steps: DecisionStep[];
  /** recomendação a que a régua atual chega com este parecer */
  recommendation: Recommendation;
  /** a régua atual chega à mesma recomendação gravada no parecer (pareceres antigos podem ter usado outra régua) */
  consistent: boolean;
  /** faixa do score (quando chegou nela) e se o teto do valor em questão rebaixou "aprovar" para "com ressalvas" */
  band: { score_min: number; end: number; recommendation: Recommendation; capped: boolean; caveats: number[] } | null;
}

/**
 * A ordem em que a régua decide (atest/score.py, _recommendation), passo a passo, com a regra que decidiu este parecer:
 * checklist → trava → conferência da pessoa analista → falta do fornecedor → confiança baixa → valor em questão → faixa do score.
 */
export function decisionPath(stored: Assessment, rubric: RubricInfo): DecisionPath {
  const p = underCurrentRule(stored, rubric).p;
  const all = p.findings.map((_, i) => i);
  const impacts = explainFindings(p.findings, rubric);
  const checks: { id: DecisionStepId; hit: boolean; findings: number[]; rec: Recommendation }[] = [];
  const noScore = p.score === null || p.recommendation === "checklist_returned";
  checks.push({ id: "checklist", hit: noScore, findings: [], rec: "checklist_returned" });
  const locks = all.filter((i) => p.findings[i].lock);
  checks.push({ id: "lock", hit: locks.length > 0, findings: locks, rec: "return_locked" });
  const reviews = all.filter((i) => p.findings[i].review && !impacts[i].absorbedBy);
  checks.push({ id: "review", hit: reviews.length > 0, findings: reviews, rec: "detailed_review" });
  const gaps = all.filter((i) => p.findings[i].returns && !impacts[i].absorbedBy);
  checks.push({ id: "gap", hit: gaps.length > 0, findings: gaps, rec: "return_to_supplier" });
  checks.push({ id: "confidence", hit: p.confidence === "low", findings: all.filter((i) => p.findings[i].reduces_confidence), rec: "detailed_review" });
  const cap = rubric.max_amount_at_issue_for_caveats_pct ?? 30;
  checks.push({ id: "amount", hit: !!cap && p.amount_at_issue_pct >= cap, findings: all.filter((i) => p.findings[i].amount_at_issue > 0), rec: "return_to_supplier" });

  let band: DecisionPath["band"] = null;
  let bandRec: Recommendation = "return_to_supplier";
  if (p.score !== null && rubric.bands.length) {
    const sorted = [...rubric.bands].sort((a, b) => a.score_min - b.score_min);
    let k = 0;
    sorted.forEach((b, i) => { if (p.score! >= b.score_min) k = i; });
    const b = sorted[k];
    const approveCap = rubric.max_amount_at_issue_for_approve_pct ?? 10;
    const capped = b.recommendation === "approve" && !!approveCap && p.amount_at_issue_pct > approveCap;
    // apontamentos de ressalva (régua: caveats) também rebaixam "aprovar" para "com ressalvas"
    const caveats = b.recommendation === "approve" ? all.filter((i) => p.findings[i].caveats && !impacts[i].absorbedBy) : [];
    bandRec = capped || caveats.length ? "approve_with_caveats" : b.recommendation;
    band = { score_min: b.score_min, end: sorted[k + 1]?.score_min ?? 101, recommendation: b.recommendation, capped, caveats };
  }
  checks.push({ id: "band", hit: true, findings: band?.caveats ?? [], rec: bandRec });

  const first = checks.findIndex((c) => c.hit);
  const steps = checks.map((c, k): DecisionStep => ({ id: c.id, state: k < first ? "passed" : k === first ? "fired" : "unreached", findings: c.findings }));
  const recommendation = checks[first].rec;
  return { steps, recommendation, consistent: recommendation === p.recommendation, band };
}

// ============================================================================ motivos rápidos para o comentário
export const REASONS_BY_KIND: Record<string, string> = {
  missing_before_photo: "Foto do antes não é exigida para este serviço",
  price_not_comparable: "O preço é compatível com o de mercado (conferi)",
  similar_lpu_item: "O item da LPU não serve para este caso",
  missing_after_photo: "O serviço concluído está comprovado em outro anexo",
  photo_mismatch: "A foto mostra o ambiente certo, só de outro ângulo",
  report_answer_contradicted: "A foto confirma a resposta do relatório",
  unreadable_photo: "A foto está legível o suficiente",
  reused_photo: "Não é reaproveitamento: mesmo local, serviço diferente",
  possible_duplicate_ticket: "Não é o mesmo problema: conferi o outro chamado",
  photo_dated_before: "A data da câmera está errada",
  out_of_scope_item: "O item é necessário para executar o escopo",
  unjustified_replacement: "A troca tem justificativa técnica",
  duplicate_item: "Não é duplicidade: são itens diferentes",
  quantity_above_expected: "A quantidade confere com a medição no local",
  price_above_reference: "Preço acima da referência é aceitável neste caso",
  item_covered_by_contract: "O contrato não cobre este item (cláusula lida errado)",
  limited_contract_coverage: "O item passa do limite coberto pelo contrato",
  price_above_contract: "O preço contratado não se aplica a este item",
  service_outside_contract: "O serviço faz parte do contrato do fornecedor",
  spreadsheet_mismatch: "Divergência irrelevante na planilha",
  vague_scope: "O escopo é suficiente para avaliar",
  inconsistent_scope: "O escopo é coerente com a categoria",
  cause_miscategorized: "A categoria e o sintoma estão certos para a causa do problema",
  miscategorized_ticket: "A categoria e o sintoma servem para o problema",
  solution_incoherent: "A solução resolve o problema relatado",
  solution_partially_coherent: "A solução resolve todo o problema relatado",
};

export const REASONS_BY_DECISION: Partial<Record<Recommendation, string[]>> = {
  approve: ["Serviço conferido pelas evidências"],
  approve_with_caveats: ["Aprovar e orientar o fornecedor para os próximos chamados"],
  return_to_supplier: ["Fornecedor precisa corrigir o orçamento", "Fornecedor precisa reenviar as fotos"],
  return_locked: ["Indício de fraude: encaminhar para auditoria"],
  detailed_review: ["Precisa de vistoria no local", "Precisa consultar o gestor da agência"],
};
