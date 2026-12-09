import { ArrowDown, ArrowRight, Check, ChevronDown, ChevronRight, Copy, FileText, History, Link2, Lock, MapPin, MessageSquareText, ShieldAlert, ThumbsDown, ThumbsUp, Undo2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, contractPdfUrl, type Assessment, type FindingFeedback, type RelatedTicket, type RubricInfo, type TicketDetail } from "../api";
import { DuplicateModal } from "./DuplicateModal";
import { ModeSwitch, QuickView, PARECER_MODE_EVENT, loadParecerMode, saveParecerMode, type ParecerMode } from "./QuickView";
import { statusLabel, whenLabel } from "./RelatedBits";
import { FindingFeedbackDialog } from "./FindingFeedbackDialog";
import { brl, brl4, REC, SEVERITY, discountText, findingLabel, CONFIDENCE_LABEL, CONFIDENCE_TEXT, VALIDATIONS, VALIDATION_LABEL, VALIDATION_SHORT, explainFindings, GLOSSARY, pts, STAGE_LABEL, MAINTENANCE_LABEL, isMateriality, materialityText } from "../format";
import { locate, underCurrentRule } from "../evidence";
import { ScoreGauge, tint } from "./ScoreBadge";
import { ExplainDialog, type ExplainKind } from "./ExplainDialog";
import { DecisionPanel } from "./DecisionPanel";
import { EngineerInsights, hasInsights } from "./EngineerInsights";
import { ScoreBreakdown } from "./ScoreBreakdown";
import { ValidatorsTable } from "./Validators";
import { FindingEvidence, whereLabel, type GoTo } from "./FindingEvidence";
import type { LightboxItem } from "./ui/Lightbox";
import { InfoBox } from "./ui/InfoBox";
import { InfoTip, Tooltip } from "./ui/Tooltip";
import { StepTitle } from "./ui/StepTitle";
import { Fold, FoldBody, FoldsProvider, useFolds } from "./ui/Fold";
import { actions, highlight, itemMap, QuoteItemsContext, SentenceList, splitLead, type TicketLinks } from "./ui/RichText";

/** Blocos que começam recolhidos (os demais abrem). */
/** Apontamentos do contrato do fornecedor: ganham o link para o PDF na página da cláusula. */
const CONTRACT_KINDS = new Set(["item_covered_by_contract", "limited_contract_coverage", "price_above_contract", "service_outside_contract"]);
const FOLD_DEFAULTS: Record<string, boolean> = { score: false, insights: false };

interface Props {
  p: Assessment;
  rubric: RubricInfo;
  ticket: TicketDetail | null;
  openPhoto: (items: LightboxItem[], index: number) => void;
  goTo: GoTo;
  openTicket?: (id: string) => void;
}

/**
 * Parecer na ordem do próprio fluxo: checklist mínimo → recomendação → conta do score → apontamentos →
 * mensagem ao fornecedor → decisão da pessoa analista (por último, depois de ler tudo).
 */
export function AssessmentTab({ p, rubric, ticket, openPhoto, goTo, openTicket }: Props) {
  const [copied, setCopied] = useState(false);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [unfounded, setUnfounded] = useState<Set<string>>(new Set());
  const [registered, setRegistered] = useState(true);
  // feedback de cada apontamento (acertou/errou): o último registro de cada posição; fbOpen = apontamento com o modal aberto
  const [findingFb, setFindingFb] = useState<Record<number, FindingFeedback>>({});
  const [fbOpen, setFbOpen] = useState<number | null>(null);
  useEffect(() => {
    setFindingFb({});
    if (!p.record_id) return;
    api.findingFeedbacks(p.record_id)
      .then((list) => setFindingFb(Object.fromEntries(list.map((x) => [x.finding_index, x]))))  // em ordem: o último de cada posição fica
      .catch(() => setFindingFb({}));
  }, [p.record_id]);
  // Resumo (decisão rápida) ou Completo; a escolha fica no navegador
  const [mode, setModeRaw] = useState<ParecerMode>(loadParecerMode);
  const setMode = useCallback((m: ParecerMode) => { setModeRaw(m); saveParecerMode(m); }, []);
  useEffect(() => {
    const h = (e: Event) => { const m = (e as CustomEvent<ParecerMode>).detail; if (m === "quick" || m === "full") setMode(m); };
    window.addEventListener(PARECER_MODE_EVENT, h);
    return () => window.removeEventListener(PARECER_MODE_EVENT, h);
  }, [setMode]);
  // blocos do parecer recolhíveis; "O que o engenheiro conferiu" (com o placar à vista) e "Como o score foi calculado" começam recolhidos
  const folds = useFolds(FOLD_DEFAULTS);
  const [decisionVisible, setDecisionVisible] = useState(false);
  const decisionRef = useRef<HTMLDivElement>(null);
  // modal que explica a confiança ou a recomendação
  const [explain, setExplain] = useState<ExplainKind | null>(null);
  const goToDecision = useCallback(() => decisionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), []);
  // chamado da mesma agência aberto no modal de comparação
  const [compare, setCompare] = useState<RelatedTicket | null>(null);
  const related = p.related?.tickets ?? [];
  const flagged = related.filter((r) => r.flagged);
  const shown = related.filter((r) => !r.flagged && r.probability >= (p.related?.show_probability ?? 40));
  // números de chamado da agência citados no parecer viram link para a comparação
  const links = useMemo<TicketLinks | undefined>(() => {
    const list = p.related?.tickets ?? [];
    if (!list.length) return undefined;
    return {
      ids: new Set(list.map((r) => r.ticket_id)),
      flagged: new Set(list.filter((r) => r.flagged).map((r) => r.ticket_id)),
      open: (id) => setCompare(list.find((r) => r.ticket_id === id) ?? null),
    };
  }, [p.related]);

  // nome de cada item citado no texto (hover em "item 3"): itens avaliados no parecer; sem eles, os do orçamento
  const quoteItems = useMemo(() => itemMap(p.items, ticket?.quote?.items), [p.items, ticket?.quote?.items]);

  const copy = async () => {
    await navigator.clipboard.writeText(p.supplier_message);
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  };
  const toggleOpen = (i: number) => setOpen((s) => { const n = new Set(s); if (n.has(i)) n.delete(i); else n.add(i); return n; });
  const toggleUnfounded = useCallback((k: string) => setUnfounded((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n; }), []);
  const focusFinding = useCallback((i: number) => {
    folds.reveal("findings");
    setOpen((s) => new Set(s).add(i));
    requestAnimationFrame(() => {
      const el = document.getElementById(`finding-${i}`);
      el?.scrollIntoView({ block: "center", behavior: "smooth" });
      el?.classList.remove("piscar");
      void el?.offsetWidth;
      el?.classList.add("piscar");
    });
  }, [folds]);

  // barra flutuante "decisão pendente" some quando a seção da decisão está na tela
  useEffect(() => {
    const el = decisionRef.current;
    if (!el) return;
    const io = new IntersectionObserver(([e]) => setDecisionVisible(e.isIntersecting), { threshold: 0.15 });
    io.observe(el);
    return () => io.disconnect();
  }, [mode]);

  // do Resumo para o Completo, já no apontamento (com a evidência aberta)
  const openDetail = useCallback((i: number) => {
    setMode("full");
    window.setTimeout(() => focusFinding(i), 80);
  }, [setMode, focusFinding]);

  const impacts = explainFindings(p.findings, rubric);
  // a régua de hoje sobre este parecer: pareceres antigos podem contar como redutor o que hoje é só apontamento
  const cur = underCurrentRule(p, rubric);
  const withImpact = p.findings.map((f, idx) => ({ f, imp: impacts[idx], idx }));
  // o teto da nota (valor relevante em questão) não é mais um apontamento: vira nota no topo do grupo dele (Orçamento)
  const cap = withImpact.find((x) => isMateriality(x.f));
  const byValidation = VALIDATIONS.map((v) => ({ v, items: withImpact.filter((x) => x.f.validation === v && !isMateriality(x.f)) }))
    .filter((g) => g.items.length || cap?.f.validation === g.v);
  const shownFindings = p.findings.length - (cap ? 1 : 0);
  const totalScorePts = impacts.reduce((s, i) => s + i.scorePts, 0);
  const countByKind = p.findings.reduce<Record<string, number>>((a, f) => ({ ...a, [f.kind]: (a[f.kind] ?? 0) + 1 }), {});
  const missing = p.checklist.requirements.filter((r) => !r.met);
  let n = 0;

  return (
    <QuoteItemsContext.Provider value={quoteItems}>
    <FoldsProvider value={folds}>
    <div className="space-y-5">
      <ModeSwitch mode={mode} setMode={setMode} />
      {mode === "quick" ? (
        <QuickView p={p} rubric={rubric} flagged={flagged} shown={shown} links={links} onCompare={setCompare} onExplain={setExplain} goTo={goTo}
          unfounded={unfounded} toggleUnfounded={toggleUnfounded} openDetail={openDetail} copy={copy} copied={copied}
          duplicateBanners={flagged.map((r) => <DuplicateBanner key={r.ticket_id} r={r} onCompare={() => setCompare(r)} openTicket={openTicket} />)} />
      ) : (<>
      {/* 1. checklist mínimo: é a primeira etapa do fluxo, então vem primeiro */}
      <Fold id="checklist" data-tour="checklist" className="rounded-xl border border-line bg-sheet p-5">
        <StepTitle n={++n}
          sub={<>Documentos obrigatórios para {ticket?.category_label ? <b className="text-ink/80">{ticket.category_label.toLowerCase()}</b> : "esta categoria"} na etapa <b className="text-ink/80">{STAGE_LABEL[p.moment] ?? p.moment}</b> ({(MAINTENANCE_LABEL[p.maintenance_type] ?? p.maintenance_type).toLowerCase()}). Sem eles, o chamado volta antes de qualquer análise.</>}
          aside={
            <span className={`flex items-center gap-1.5 rounded-full px-3 py-1 text-sm font-semibold ${p.checklist.complete ? "bg-[#e3f2ea] text-ok" : "bg-[#f8e4e2] text-bad"}`}>
              {p.checklist.complete ? <Check size={15} /> : <X size={15} />}
              {p.checklist.complete ? "Completo" : `Falta${missing.length === 1 ? "" : "m"} ${missing.length}`} · {p.checklist.uploaded}/{p.checklist.total}
            </span>
          }
          help={<InfoTip term="checklist" />}>
          Checklist mínimo
        </StepTitle>
        <FoldBody>
        <div className="mt-3 h-1.5 rounded-full bg-paper">
          <div className={`h-1.5 rounded-full ${p.checklist.complete ? "bg-ok" : "bg-bad"}`} style={{ width: `${p.checklist.total ? (100 * p.checklist.uploaded) / p.checklist.total : 0}%` }} />
        </div>
        <ul className="mt-3 grid gap-1.5 text-sm md:grid-cols-2">
          {p.checklist.requirements.map((r) => (
            <li key={r.id} className={`flex items-start gap-2 rounded-md px-2 py-1 ${r.met ? "" : "bg-[#fbefed] text-bad"}`}>
              {r.met ? <Check size={16} className="mt-0.5 shrink-0 text-ok" /> : <X size={16} className="mt-0.5 shrink-0" />}
              <span>
                {r.description}
                {r.met && (
                  <Tooltip content={r.attachments.length ? `Atendido por: ${r.attachments.join(", ")}` : "Atendido"}>
                    <span className="cursor-help text-muted"> · {r.attachments.length} anexo{r.attachments.length === 1 ? "" : "s"}</span>
                  </Tooltip>
                )}
                {!r.met && <span className="font-medium"> · não enviado</span>}
              </span>
            </li>
          ))}
        </ul>
        </FoldBody>
      </Fold>

      {/* 2. recomendação */}
      <Fold id="verdict" data-tour="verdict" className="rounded-xl border border-line bg-sheet p-5">
        <StepTitle n={++n}>Parecer do Atest.AI</StepTitle>
        <FoldBody>
        {flagged.length > 0 && (
          <div className="mt-3 space-y-2">
            {flagged.map((r) => <DuplicateBanner key={r.ticket_id} r={r} onCompare={() => setCompare(r)} openTicket={openTicket} />)}
          </div>
        )}
        <div className="mt-3 flex flex-col gap-6 md:flex-row md:items-start">
          <Tooltip className="inline-flex self-center md:self-start" content={p.score !== null
            ? `Score ${p.score} de 100 → ${REC[p.recommendation].label}. Veja abaixo como cada ponto foi calculado.`
            : `${REC[p.recommendation].label}: sem score, porque o chamado parou antes das validações.`}>
            <ScoreGauge score={p.score} recommendation={p.recommendation} rubric={rubric} size={196} locked={p.findings.some((f) => f.lock)} />
          </Tooltip>
          <div className="min-w-0 flex-1 space-y-4">
            {/* 1º o veredito e o motivo; 2º os números que pesam na decisão; 3º o resumo, frase a frase */}
            <div className="space-y-2">
              <h2 className="largo text-2xl font-bold" style={{ color: REC[p.recommendation].color }}>
                <button type="button" onClick={() => setExplain("recommendation")} aria-haspopup="dialog"
                  className="group inline-flex flex-wrap items-center gap-x-2.5 gap-y-1 text-left">
                  <span className="decoration-2 decoration-dotted underline-offset-4 group-hover:underline">{REC[p.recommendation].label}</span>
                  <span className="inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 font-[inherit] text-[12px] font-semibold ring-1 ring-current/20 transition-colors group-hover:ring-current/50"
                    style={{ background: tint(p.recommendation, 12) }}>
                    Por quê? <ChevronRight size={13} />
                  </span>
                </button>
              </h2>
              <Reason text={p.recommendation_reason} links={links}
                onReasons={p.recommendation === "detailed_review" && p.confidence && !flagged.length ? () => setExplain("confidence") : undefined} />
            </div>
            <dl className="flex flex-wrap gap-x-8 gap-y-3 border-y border-line py-3 text-sm">
              {p.confidence && (
                <Fact label="Confiança" help={<InfoTip term="confidence" text={p.confidence_reducers.length ? `Redutores neste chamado: ${p.confidence_reducers.map((r) => findingLabel(r)).join(", ")}.` : "Nenhum redutor neste chamado."} />}>
                  <button type="button" onClick={() => setExplain("confidence")} aria-haspopup="dialog"
                    aria-label={`Confiança ${CONFIDENCE_LABEL[p.confidence] ?? p.confidence}: ver ${p.confidence_reducers.length ? "o que reduziu a confiança" : "como a confiança é calculada"}`}
                    className={`group inline-flex items-center gap-0.5 font-bold ${CONFIDENCE_TEXT[p.confidence] ?? ""}`}>
                    <span className="underline decoration-dotted underline-offset-2 group-hover:decoration-solid">{CONFIDENCE_LABEL[p.confidence] ?? p.confidence}</span>
                    {p.confidence_reducers.length > 0 && <span className="font-medium text-muted"> · {p.confidence_reducers.length} redutor{p.confidence_reducers.length === 1 ? "" : "es"}</span>}
                    <ChevronRight size={14} className="text-muted transition-transform group-hover:translate-x-0.5" />
                  </button>
                  {cur.outdated && cur.p.confidence && (
                    <Tooltip content={<>Parecer gerado com a régua {p.rubric_version}.{cur.dropped.length > 0 && <> Pela régua atual, {cur.dropped.map((r) => findingLabel(r).toLowerCase()).join(", ")} não reduz{cur.dropped.length === 1 ? "" : "em"} mais a confiança.</>}<br />Pela régua atual: confiança <b>{CONFIDENCE_LABEL[cur.p.confidence]}</b>.</>}>
                      <span className="ml-1.5 cursor-help rounded bg-[#fdf6e4] px-1.5 py-0.5 text-[11px] font-semibold text-warn">régua antiga</span>
                    </Tooltip>
                  )}
                </Fact>
              )}
              {p.amount_at_issue > 0 && (
                <Fact label="Valor potencial divergente" help={<InfoTip term="amount" />}><b className="tabular-nums text-bad">{brl(p.amount_at_issue)}</b><span className="text-muted"> ({p.amount_at_issue_pct.toFixed(0)}% do orçado)</span></Fact>
              )}
              <Fact label="Custo da análise"><b>{p.mode === "api" ? brl4(p.cost_brl) : "simulado"}</b></Fact>
            </dl>
            <Summary text={p.summary} color={REC[p.recommendation].color} label={REC[p.recommendation].label} onItems={(items) => goTo("quote", { items })} links={links} />
            {shown.length > 0 && (
              <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[13px] text-muted">
                <Link2 size={14} className="text-warn" />
                {shown.length === 1 ? "Chamado relacionado na mesma agência:" : `${shown.length} chamados relacionados na mesma agência:`}
                {shown.map((r) => (
                  <button key={r.ticket_id} type="button" onClick={() => setCompare(r)}
                    className="rounded-full border border-warn/40 bg-[#fdf6e4] px-2 py-0.5 font-medium text-ink hover:border-warn">
                    {r.ticket_id} · {r.probability}%
                  </button>
                ))}
                <span>(não é duplicado, mas vale olhar)</span>
              </p>
            )}
          </div>
        </div>
        </FoldBody>
      </Fold>

      {/* 3. validadores: cada conferência com OK / NOK, por área; o NOK leva ao apontamento */}
      <ValidatorsTable p={p} n={++n} unfounded={unfounded} focusFinding={focusFinding} />

      {/* 4. o racional do engenheiro: cobertura do pedido, quantidade × fotos, preço e leitura do problema */}
      {p.score !== null && hasInsights(p) && <EngineerInsights p={p} n={++n} goTo={goTo} openPhoto={openPhoto} />}

      {/* 4. a conta do score */}
      <Fold id="score" data-tour="score-breakdown" className="rounded-xl border border-line bg-sheet p-5">
        <StepTitle n={++n} sub={p.score !== null
          ? "Cada validação começa com 100 pontos e perde pontos a cada apontamento. O score é a média ponderada das três notas."
          : undefined}
          help={<InfoTip term="bands" />}>
          Como o score foi calculado
        </StepTitle>
        <FoldBody>
        <div className="mt-4">
          {p.score !== null ? <ScoreBreakdown p={p} rubric={rubric} onExplain={setExplain} /> : (
            <InfoBox tone="tip">Sem score: o chamado voltou no checklist mínimo, antes das validações de escopo, orçamento e fotos.</InfoBox>
          )}
        </div>
        </FoldBody>
      </Fold>

      {/* 4. apontamentos: clicáveis, mostram onde está o erro; "não procede" alimenta a decisão */}
      {p.findings.length > 0 && (
        <Fold id="findings" data-tour="findings" className="rounded-xl border border-line bg-sheet">
          <div className="border-b border-line px-5 py-4 group-data-[fold=closed]/fold:border-0">
            <StepTitle n={++n}
              sub={<>Somados, tiram <b className="text-ink tabular-nums">{pts(totalScorePts)}</b> pontos do score. <b className="text-ink">Clique num apontamento</b> para ver a linha do orçamento ou a foto com o problema.</>}
              aside={
                <div className="flex flex-col items-end gap-1.5">
                  <SeverityLegend rubric={rubric} />
                  <button onClick={() => setOpen(open.size === p.findings.length ? new Set() : new Set(p.findings.map((_, i) => i)))} className="text-[13px] font-medium text-blueprint hover:underline">
                    {open.size === p.findings.length ? "Recolher todos" : "Abrir todos"}
                  </button>
                </div>
              }>
              Apontamentos ({shownFindings})
            </StepTitle>
          </div>
          <FoldBody>
          {byValidation.map((g) => (
            <div key={g.v} className="border-b border-line/70 px-5 py-4 last:border-0">
              <h4 className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
                <span className="text-[15px] font-semibold">{VALIDATION_LABEL[g.v]}</span>
                <span className="text-sm text-muted">
                  {g.items.length} apontamento{g.items.length === 1 ? "" : "s"}
                  {p.grades && <>, nota <b className="font-semibold text-ink tabular-nums">{p.grades[g.v]}</b> de 100, peso {rubric.weights[g.v]}%</>}
                </span>
              </h4>
              {cap && cap.f.validation === g.v && (() => {
                const off = unfounded.has(cap.f.kind);
                return (
                  <div id={`finding-${cap.idx}`}
                    className={`mb-3 flex scroll-mt-24 flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border border-dashed px-3 py-2 text-sm ${off ? "border-line opacity-60" : "border-bad/40 bg-[#fdf6f5]"}`}>
                    <Tooltip content="Quando boa parte do valor do orçamento está em questão, a nota de Orçamento fica limitada a 100 − esse percentual. Não é um problema à parte: soma o valor dos apontamentos abaixo.">
                      <span className="cursor-help font-semibold">Teto da nota</span>
                    </Tooltip>
                    <span className={`min-w-0 flex-1 ${off ? "line-through decoration-ink/40" : ""}`}>{highlight(materialityText(cap.f))}</span>
                    {!off && cap.imp.scorePts > 0 && <span className="text-[12px] text-muted tabular-nums">−{pts(cap.imp.scorePts)} pts no score</span>}
                    <button type="button" onClick={() => toggleUnfounded(cap.f.kind)} aria-pressed={off}
                      className={`flex items-center gap-1 rounded-md border px-2 py-0.5 text-[12px] font-medium transition-colors ${off ? "border-line bg-paper text-ink hover:bg-sheet" : "border-line text-muted hover:border-bad hover:bg-[#fbefed] hover:text-bad"}`}>
                      {off ? <><Undo2 size={13} /> Desfazer</> : <><ThumbsDown size={13} /> Não procede</>}
                    </button>
                  </div>
                );
              })()}
              <ul className="space-y-2.5">
                {g.items.map(({ f, imp, idx }) => {
                  const isOpen = open.has(idx);
                  const off = unfounded.has(f.kind);
                  const where = whereLabel(locate(f, p), p);
                  const many = countByKind[f.kind] > 1;
                  return (
                    <li key={idx} id={`finding-${idx}`}
                      className={`scroll-mt-24 rounded-lg border border-l-4 bg-sheet transition-colors ${isOpen ? "border-line shadow-sm" : "border-line/80 hover:border-ink/25"} ${off ? "opacity-60" : ""}`}
                      style={{ borderLeftColor: off ? "var(--color-line)" : SEVERITY[f.severity].color }}>
                      <div className="grid gap-3 py-2.5 pl-3 pr-3 sm:grid-cols-[1fr_180px]">
                        <button type="button" onClick={() => toggleOpen(idx)} aria-expanded={isOpen} aria-controls={`finding-ev-${idx}`} className="min-w-0 text-left text-sm">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="rounded px-1.5 py-0.5 text-[12px] font-semibold text-white" style={{ background: off ? "var(--color-muted)" : SEVERITY[f.severity].color }}>
                              {SEVERITY[f.severity].label}
                            </span>
                            <span className={`font-medium ${off ? "line-through decoration-ink/40" : ""}`}>{f.description}</span>
                            {f.lock && <span className="flex items-center gap-1 rounded bg-[#ece6f6] px-1.5 py-0.5 text-[11px] font-semibold text-lock"><Lock size={11} /> Trava</span>}
                            {cur.p.findings[idx].reduces_confidence && <span className="flex items-center gap-1 rounded bg-paper px-1.5 py-0.5 text-[11px] font-semibold text-muted"><ShieldAlert size={11} /> Reduz confiança</span>}
                            {f.reduces_confidence && !cur.p.findings[idx].reduces_confidence && (
                              <Tooltip content={`Este parecer (régua ${p.rubric_version}) contava este apontamento como redutor de confiança. Pela régua atual, ele é um problema que o modelo conseguiu ver, não uma dificuldade de leitura, e não reduz mais a confiança.`}>
                                <span className="flex cursor-help items-center gap-1 rounded bg-paper px-1.5 py-0.5 text-[11px] font-semibold text-muted line-through decoration-muted/60"><ShieldAlert size={11} /> Reduzia confiança</span>
                              </Tooltip>
                            )}
                            {f.returns && !f.absorbed_by && (
                              <Tooltip content={GLOSSARY.supplier_gap.text}>
                                <span className="flex cursor-help items-center gap-1 rounded bg-[#fbefed] px-1.5 py-0.5 text-[11px] font-semibold text-bad"><Undo2 size={11} /> Devolve</span>
                              </Tooltip>
                            )}
                            {off && <span className="rounded bg-[#fbefed] px-1.5 py-0.5 text-[11px] font-semibold text-bad">Não procede</span>}
                          </div>
                          <div className="mt-1 max-w-[80ch] leading-relaxed text-muted">{highlight(f.evidence)}</div>
                          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px]">
                            {where && <span className="flex items-center gap-1 font-medium text-blueprint"><MapPin size={12} /> {where}</span>}
                            {CONTRACT_KINDS.has(f.kind) && p.contract?.pdf_sha && (() => {
                              const page = Number(/\bp\. (\d+)/.exec(f.evidence)?.[1]) || undefined;
                              return (
                                <a href={contractPdfUrl(p.contract.pdf_sha, page)} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}
                                  className="flex items-center gap-1 font-medium text-blueprint hover:underline">
                                  <FileText size={12} /> Ver no contrato{page ? ` (p. ${page})` : ""}
                                </a>
                              );
                            })()}
                            {f.amount_at_issue > 0 && <span className="text-muted">Potencial divergente: <b className="text-bad">{brl(f.amount_at_issue)}</b></span>}
                            {f.extent_label && f.kind !== "relevant_amount_at_issue" && !imp.repeated && !imp.absorbedBy && (
                              <Tooltip content={GLOSSARY.proportional.text}>
                                <span className="cursor-help text-muted">Atinge <b className="text-ink">{f.extent_label}</b></span>
                              </Tooltip>
                            )}
                            <span className="ml-auto flex items-center gap-0.5 font-medium text-blueprint">
                              {isOpen ? "Ocultar" : "Ver onde está o erro"} <ChevronDown size={14} className={`transition ${isOpen ? "rotate-180" : ""}`} />
                            </span>
                          </div>
                        </button>
                        <div className="flex flex-col gap-1.5">
                          <Impact f={f} imp={imp} weight={rubric.weights[f.validation]} off={off} rubric={rubric} />
                          <Tooltip content={off
                            ? "Desfazer: o apontamento volta a contar"
                            : `Marque se este apontamento está errado. A régua é recalculada na seção da decisão.${many ? ` Vale para os ${countByKind[f.kind]} apontamentos deste tipo.` : ""}`}>
                            <button type="button" onClick={() => toggleUnfounded(f.kind)} aria-pressed={off}
                              className={`flex w-full items-center justify-center gap-1.5 rounded-md border px-2 py-1 text-[12px] font-medium transition-colors ${off ? "border-line bg-paper text-ink hover:bg-sheet" : "border-line text-muted hover:border-bad hover:bg-[#fbefed] hover:text-bad"}`}>
                              {off ? <><Undo2 size={13} /> Desfazer</> : <><ThumbsDown size={13} /> Não procede{many ? ` (${countByKind[f.kind]})` : ""}</>}
                            </button>
                          </Tooltip>
                          <FeedbackButton fb={findingFb[idx]} disabled={!p.record_id} onClick={() => setFbOpen(idx)} />
                        </div>
                      </div>
                      {isOpen && (
                        <div id={`finding-ev-${idx}`} className="px-3 pb-3">
                          <FindingEvidence f={f} p={p} ticket={ticket} openPhoto={openPhoto} goTo={goTo} openTicket={openTicket} />
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
          </FoldBody>
        </Fold>
      )}

      {/* 5. mensagem ao fornecedor */}
      {p.supplier_message && (
        <Fold id="message" className="rounded-xl border border-line bg-sheet p-5">
          <StepTitle n={++n} sub="Texto pronto para devolver ao fornecedor. Revise antes de enviar."
            aside={
              <button onClick={copy} className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-sm transition-colors ${copied ? "border-ok bg-[#e3f2ea] text-ok" : "border-line hover:bg-paper"}`}>
                {copied ? <Check size={14} /> : <Copy size={14} />}{copied ? "Copiada" : "Copiar"}
              </button>
            }>
            Mensagem sugerida ao fornecedor
          </StepTitle>
          <FoldBody>
          {unfounded.size > 0 && (
            <p className="mt-2 rounded-md bg-[#fdf6e4] px-3 py-1.5 text-[13px]">Você marcou apontamentos como não procedentes: retire-os da mensagem antes de enviar.</p>
          )}
          <ol className="mt-3 space-y-2 rounded-lg bg-paper/60 p-4 text-[15px]">
            {actions(p.supplier_message).map((a, i) => (
              <li key={i} className="flex gap-3 leading-relaxed">
                <span className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full bg-sheet text-[12px] font-semibold text-ink shadow-sm tabular-nums">{i + 1}</span>
                <span className="min-w-0">{highlight(a, (items) => goTo("quote", { items }))}</span>
              </li>
            ))}
          </ol>
          </FoldBody>
        </Fold>
      )}

      </>)}

      {/* 6. decisão da pessoa analista: por último, depois de ler o parecer (no Resumo, logo após os pontos de atenção) */}
      <div ref={decisionRef}>
        <DecisionPanel p={p} n={mode === "quick" ? undefined : ++n} rubric={rubric} unfounded={unfounded} toggleUnfounded={toggleUnfounded} focusFinding={focusFinding} onRegistered={setRegistered} onExplain={setExplain} />
      </div>

      {explain && (
        <ExplainDialog kind={explain} p={p} rubric={rubric} unfounded={unfounded} toggleUnfounded={toggleUnfounded} focusFinding={focusFinding}
          goToDecision={goToDecision} onSwitch={setExplain} onClose={() => setExplain(null)} />
      )}
      {compare && (
        <DuplicateModal p={p} current={ticket} r={compare} onClose={() => setCompare(null)} openPhoto={openPhoto}
          openTicket={openTicket} showAll={() => goTo("related")} />
      )}

      {fbOpen !== null && p.record_id && p.findings[fbOpen] && (
        <FindingFeedbackDialog assessmentId={p.record_id} index={fbOpen} finding={p.findings[fbOpen]} previous={findingFb[fbOpen]}
          unfounded={unfounded.has(p.findings[fbOpen].kind)} onClose={() => setFbOpen(null)}
          onSaved={(fb) => { setFindingFb((m) => ({ ...m, [fb.finding_index]: fb })); setFbOpen(null); }} />
      )}

      {p.record_id && !registered && !decisionVisible && (
        <div className="pointer-events-none sticky bottom-4 z-20 flex justify-center">
          <button onClick={goToDecision}
            className="surgir pointer-events-auto flex items-center gap-2 rounded-full bg-ink px-4 py-2 text-sm font-medium text-white shadow-lg hover:bg-[#1c3359]">
            <span className="size-2 rounded-full bg-warn pulso" /> Decisão pendente
            {unfounded.size > 0 && <span className="text-white/70">· {unfounded.size} não procede{unfounded.size === 1 ? "" : "m"}</span>}
            <span className="flex items-center gap-1 text-white/90">· Ir para a decisão <ArrowDown size={14} /></span>
          </button>
        </div>
      )}
    </div>
    </FoldsProvider>
    </QuoteItemsContext.Provider>
  );
}

/** Botão de feedback do apontamento: sem registro, convida a avaliar; com registro, mostra se acertou ou errou. */
function FeedbackButton({ fb, disabled, onClick }: { fb?: FindingFeedback; disabled: boolean; onClick: () => void }) {
  const hint = disabled
    ? "Disponível para pareceres gravados no banco"
    : fb
      ? <>Você marcou que o apontamento <b>{fb.verdict === "correct" ? "acertou" : "errou"}</b>{fb.comment ? <>: “{fb.comment}”</> : "."}<br />Clique para rever.</>
      : "Diga se este apontamento acertou ou errou e, se quiser, comente. Fica gravado no banco.";
  const cls = !fb
    ? "border-line text-muted hover:border-blueprint hover:bg-blueprint-soft hover:text-blueprint"
    : fb.verdict === "correct"
      ? "border-ok/40 bg-[#e3f2ea] text-ok hover:border-ok"
      : "border-bad/40 bg-[#fbefed] text-bad hover:border-bad";
  return (
    <Tooltip className="flex" content={hint}>
      <button type="button" onClick={onClick} disabled={disabled}
        className={`flex w-full items-center justify-center gap-1.5 rounded-md border px-2 py-1 text-[12px] font-medium transition-colors disabled:pointer-events-none disabled:opacity-40 ${cls}`}>
        {!fb ? <><MessageSquareText size={13} /> Feedback</>
          : fb.verdict === "correct" ? <><ThumbsUp size={13} /> Acertou</> : <><ThumbsDown size={13} /> Errou</>}
      </button>
    </Tooltip>
  );
}

/** "Confiança baixa (motivo 1; motivo 2): conclusão" → conclusão em destaque e cada motivo como etiqueta. */
function Reason({ text, onReasons, links }: { text: string; onReasons?: () => void; links?: TicketLinks }) {
  const m = /^(.*?)\s*\(([^()]+)\)\s*:\s*(.*)$/s.exec(text);
  if (!m) return <p className="text-sm font-medium text-muted">Por quê: <span className="text-ink">{highlight(text, undefined, links)}</span></p>;
  const [, head, list, tail] = m;
  const reasons = list.split(/\s*;\s*/).filter(Boolean);
  return (
    <div className="text-sm">
      <p className="font-medium text-muted">Por quê: <span className="text-ink">{head}{tail ? `: ${tail}` : ""}</span></p>
      <ul className="mt-1.5 flex flex-wrap gap-1.5">
        {reasons.map((r) => {
          const label = r.charAt(0).toUpperCase() + r.slice(1);
          return (
            <li key={r}>
              {onReasons
                ? <button type="button" onClick={onReasons} aria-haspopup="dialog" title="Ver o que reduziu a confiança"
                    className="rounded-full border border-line bg-paper px-2.5 py-0.5 text-[13px] text-ink transition-colors hover:border-blueprint hover:text-blueprint">{label}</button>
                : <span className="block rounded-full border border-line bg-paper px-2.5 py-0.5 text-[13px] text-ink">{label}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Resumo do parecer: a manchete ("Recomendo …") em destaque e cada frase numa linha, com o assunto e os números à vista. */
function Summary({ text, color, label, onItems, links }: { text: string; color: string; label: string; onItems: (items: number[]) => void; links?: TicketLinks }) {
  if (!text.trim()) return null;
  const { lead, body } = splitLead(text);
  // "Recomendo devolver ao fornecedor" só repete o título logo acima: some quando não acrescenta nada
  const norm = (s: string) => s.toLowerCase().replace(/^recomendo\s+/, "").replace(/[.:!]+$/, "").trim();
  const showLead = lead && norm(lead) !== norm(label);
  return (
    <div className="rounded-lg border border-line border-l-4 bg-paper/40 px-4 py-3" style={{ borderLeftColor: color }}>
      {showLead && <p className="mb-2 text-[15px] font-semibold" style={{ color }}>{lead}</p>}
      <SentenceList text={body} onItems={onItems} tickets={links} className="max-w-[78ch] text-[15px] leading-relaxed" />
    </div>
  );
}

/** Aviso declarado de possível chamado duplicado: abre a comparação dos dois chamados ou leva ao mais antigo. */
function DuplicateBanner({ r, onCompare, openTicket }: { r: RelatedTicket; onCompare: () => void; openTicket?: (id: string) => void }) {
  const older = r.days_apart > 0;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border border-bad/40 bg-[#fbefed] px-4 py-3">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-full bg-bad text-white"><Copy size={19} /></span>
      <div className="min-w-0 flex-1 text-sm">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-[12px] font-bold uppercase tracking-wide text-bad">Possível chamado duplicado</span>
          <span className="rounded-full bg-bad/10 px-2 py-px text-[12px] font-semibold tabular-nums text-bad">{r.probability}% de chance</span>
        </div>
        <p className="mt-0.5">
          Pode ser o mesmo problema do chamado{" "}
          <button type="button" onClick={onCompare} className="font-bold tabular-nums text-bad underline decoration-dotted underline-offset-2 hover:decoration-solid">{r.ticket_id}</button>
          {" "}<span className="text-ink/70">({whenLabel(r)} · {statusLabel(r.status)}{!r.in_window ? ", segue aberto" : ""})</span>.
          {" "}Confira antes de aprovar ou devolver.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={onCompare} aria-haspopup="dialog"
          className="flex items-center gap-1.5 rounded-lg bg-bad px-3 py-1.5 text-sm font-semibold text-white hover:brightness-110">
          Comparar os chamados <ArrowRight size={15} />
        </button>
        {openTicket && r.source === "tickets" && (
          <button type="button" onClick={() => openTicket(r.ticket_id)}
            className="flex items-center gap-1.5 rounded-lg border border-bad/40 bg-sheet px-3 py-1.5 text-sm font-medium text-ink hover:bg-paper">
            {older && <History size={15} />}{older ? `Abrir o mais antigo (${r.ticket_id})` : `Abrir ${r.ticket_id}`}
          </button>
        )}
      </div>
    </div>
  );
}

function Fact({ label, help, children }: { label: string; help?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div>
      <dt className="flex items-center gap-1 text-[12px] text-muted">{label}{help}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** Quanto o apontamento pesou: pontos no score (destaque) e na nota da validação. */
function Impact({ f, imp, weight, off, rubric }: { f: Assessment["findings"][number]; imp: ReturnType<typeof explainFindings>[number]; weight: number; off: boolean; rubric: RubricInfo }) {
  if (imp.absorbedBy) {
    return (
      <Tooltip className="flex" content={<>{GLOSSARY.absorbed.text}<br />Aqui: absorvido por <b>{findingLabel(imp.absorbedBy)}</b>.</>}>
        <div className="flex w-full cursor-help flex-col justify-center rounded-md bg-paper px-3 py-2 text-[12px] text-muted sm:text-right">
          <span className="font-semibold text-ink">0 pontos</span>
          <span>absorvido por {findingLabel(imp.absorbedBy)}</span>
        </div>
      </Tooltip>
    );
  }
  if (imp.repeated) {
    return (
      <Tooltip className="flex" content="Este tipo de apontamento já descontou nesta validação. Ele continua listado como evidência, mas não desconta de novo.">
        <div className="flex w-full cursor-help flex-col justify-center rounded-md bg-paper px-3 py-2 text-[12px] text-muted sm:text-right">
          <span className="font-semibold text-ink">0 pontos</span>
          <span>mesmo tipo já descontado</span>
        </div>
      </Tooltip>
    );
  }
  return (
    <Tooltip className="flex" content={off
      ? "Marcado como não procede: na revisão, estes pontos voltam para o score."
      : <>{discountText(f, rubric)}.<br />Tira <b>{imp.gradePts}</b> da nota de {VALIDATION_SHORT[f.validation]} (de 100).<br />Como {VALIDATION_SHORT[f.validation]} vale {weight}% do score: {imp.gradePts} × {weight}% = <b>{pts(imp.scorePts)}</b> pontos a menos no score.{imp.capped ? " A nota já estava perto de 0, então o desconto foi limitado." : ""}</>}>
      <div className={`flex w-full cursor-help items-center gap-3 rounded-md px-3 py-2 sm:flex-col sm:items-end sm:justify-center sm:gap-0 sm:text-right ${off ? "bg-paper" : "bg-[#fbefed]"}`}>
        <span className={`largo text-xl font-bold leading-none tabular-nums ${off ? "text-muted line-through" : "text-bad"}`}>−{pts(imp.scorePts)}</span>
        <span className="text-[12px] text-ink/80">ponto{imp.scorePts === 1 ? "" : "s"} no score</span>
        <span className="text-[11px] text-muted">−{imp.gradePts} na nota de {VALIDATION_SHORT[f.validation]}</span>
      </div>
    </Tooltip>
  );
}

function SeverityLegend({ rubric }: { rubric: RubricInfo }) {
  return (
    <Tooltip content="Quanto cada severidade tira da nota da validação (0–100). O efeito no score depende do peso da validação.">
      <div className="flex cursor-help flex-wrap items-center gap-2 text-[12px] text-muted">
        {(["critical", "high", "medium", "low"] as const).map((s) => (
          <span key={s} className="flex items-center gap-1"><i className="size-2.5 rounded-sm" style={{ background: SEVERITY[s].color }} />{SEVERITY[s].label} −{rubric.discount_by_severity[s]}</span>
        ))}
      </div>
    </Tooltip>
  );
}
