import {
  CalendarClock, ChevronDown, ChevronRight, CircleCheck, CircleX, ExternalLink, FileJson, FileSpreadsheet, GitCompare, History, Loader2, Pause, Play,
  RotateCcw, Search,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  api, backtestExportUrl, type AppSettings, type BacktestAgreement, type BacktestComparison, type BacktestMatrix, type BacktestOptions,
  type BacktestReport, type BacktestRow, type BacktestSummary, type Recommendation, type Run, type TicketSummary,
} from "../api";
import { brl, brl4, FINDING_LABELS, pct, REC, STAGES } from "../format";
import { InfoBox } from "./ui/InfoBox";
import { Card, Kpi, Meter } from "./ui/Panel";
import { ProviderPicker, findChoice, initialProvider } from "./ui/ProviderPicker";
import { Switch } from "./ui/Switch";
import { InfoTip, Tooltip } from "./ui/Tooltip";

interface Props {
  config: AppSettings;
  openCase: (runId: string, ticket: string) => void;
}

const DEFAULTS: BacktestOptions = { chronological: true, same_day_parallel: true, universe: "all", point_in_time: true };
const RECS: Recommendation[] = ["approve", "approve_with_caveats", "detailed_review", "return_to_supplier", "return_locked", "checklist_returned"];
const input = "w-full rounded-md border border-line bg-sheet px-2 py-1.5";
const dmy = (d: string | null | undefined) => (d ? d.split("-").reverse().join("/") : "—");
const monthLabel = (m: string) => new Date(`${m}-01T12:00:00`).toLocaleDateString("pt-BR", { month: "short", year: "2-digit" });

/** Backtest: reanalisa chamados já encerrados em ordem de abertura, como se o tempo andasse, e resume o que o Atest.AI teria decidido. */
export function BacktestView({ config, openCase }: Props) {
  const [tickets, setTickets] = useState<TicketSummary[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [filters, setFilters] = useState({ dataset: "", batch: "", workstream: "", from: "", to: "", q: "" });
  const [options, setOptions] = useState<BacktestOptions>(DEFAULTS);
  const [mode, setMode] = useState<"api" | "simulated">(config.api_available ? "api" : "simulated");
  const [batchMode, setBatchMode] = useState<"sync" | "batch">("sync");
  const [provider, setProvider] = useState(() => initialProvider(config));
  const [refresh, setRefresh] = useState(false);
  const [label, setLabel] = useState("");
  const [execution, setRun] = useState<Run | null>(null);
  const [report, setReport] = useState<BacktestReport | null>(null);
  const [history, setHistory] = useState<BacktestSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  const loadHistory = useCallback(() => api.backtests().then(setHistory).catch(() => undefined), []);
  useEffect(() => {
    api.tickets().then(setTickets).catch((e) => setError((e as Error).message));
    loadHistory();
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [loadHistory]);

  /** Acompanha a execução: progresso a cada segundo e o relatório parcial (checkpoint) a cada chamado que termina. */
  const track = useCallback((id: string) => {
    if (timer.current) window.clearInterval(timer.current);
    let seen = -1;
    let lastReport = 0;
    timer.current = window.setInterval(async () => {
      try {
        const e = await api.execution(id, true);
        setRun(e);
        const finished = Object.values(e.tickets).filter((s) => s.status === "done" || s.status === "error").length;
        if (e.status !== "running") {
          window.clearInterval(timer.current!);
          timer.current = null;
          setReport(await api.backtest(id));
          loadHistory();
        } else if (finished !== seen && Date.now() - lastReport > 3000) {
          // resultado parcial: o relatório é montado dos pareceres já gravados
          seen = finished;
          lastReport = Date.now();
          setReport(await api.backtest(id));
        }
      } catch (er) {
        setError((er as Error).message);
      }
    }, 1000);
  }, [loadHistory]);

  const open = useCallback(async (id: string) => {
    setError(null);
    try {
      const ex = await api.execution(id, true);
      setRun(ex);
      setReport(await api.backtest(id));
      if (ex.status === "running") track(id);
      document.getElementById("bt-report")?.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) {
      setError((e as Error).message);
    }
  }, [track]);

  const stop = async () => {
    if (!execution) return;
    setError(null);
    try { setRun(await api.stopRun(execution.id)); } catch (e) { setError((e as Error).message); }
  };

  const resume = async (id: string) => {
    setError(null);
    try {
      let ex: Run;
      try {
        ex = await api.resumeRun(id);
      } catch (e) {
        const msg = (e as Error).message;
        if (!msg.includes("configuração mudou") || !window.confirm(`${msg}\n\nRetomar assim mesmo?`)) throw e;
        ex = await api.resumeRun(id, true);
      }
      setRun(ex);
      track(id);
      loadHistory();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const datasets = useMemo(() => [...new Set(tickets.map((t) => t.dataset))].sort(), [tickets]);
  const batches = useMemo(() => [...new Set(tickets.map((t) => t.import_batch).filter(Boolean) as string[])].sort(), [tickets]);
  const visible = useMemo(() => {
    const q = filters.q.trim().toLowerCase();
    return tickets
      .filter((t) => (!filters.dataset || t.dataset === filters.dataset) && (!filters.batch || t.import_batch === filters.batch)
        && (!filters.workstream || t.workstream === filters.workstream)
        && (!filters.from || (t.opened_at ?? "") >= filters.from) && (!filters.to || (t.opened_at ?? "9999") <= filters.to)
        && (!q || `${t.ticket_id} ${t.external_ref ?? ""} ${t.branch} ${t.category_label} ${t.supplier}`.toLowerCase().includes(q)))
      .sort((a, b) => (a.opened_at ?? "9999").localeCompare(b.opened_at ?? "9999") || a.ticket_id.localeCompare(b.ticket_id));
  }, [tickets, filters]);
  const allVisible = visible.length > 0 && visible.every((t) => selected.has(t.ticket_id));
  const chosen = tickets.filter((t) => selected.has(t.ticket_id));
  const days = new Set(chosen.map((t) => t.opened_at ?? "")).size;
  const noGroundTruth = chosen.filter((t) => !t.expected).length;
  const noDate = chosen.filter((t) => !t.opened_at).length;

  const toggleAll = () => setSelected((s) => {
    const n = new Set(s);
    visible.forEach((t) => (allVisible ? n.delete(t.ticket_id) : n.add(t.ticket_id)));
    return n;
  });

  const run = async () => {
    setError(null);
    setReport(null);
    try {
      const choice = mode === "api" ? findChoice(config, provider) : null;
      const name = label.trim() || `Backtest ${filters.batch || filters.dataset || ""} (${chosen.length})`.replace("  ", " ");
      const ex = await api.run({
        tickets: [...selected], mode, batch_mode: mode === "api" ? batchMode : "sync", phase: 2, simulated_noise: 0, refresh,
        label: choice ? `${name}, ${choice.label}` : name, backtest: options,
        ...(choice ? { provider: choice.id, main_model: choice.main, fast_model: choice.fast } : {}),
      });
      setRun(ex);
      track(ex.id);
      loadHistory();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const running = execution?.status === "running";
  const interrupted = execution?.status === "interrupted";
  const states = execution ? Object.values(execution.tickets) : [];
  const done = states.filter((s) => s.status === "done" || s.status === "error").length;
  const failed = states.filter((s) => s.status === "error").length;
  // a "data" da simulação: a abertura mais antiga ainda não terminada
  const clock = states.filter((s) => s.status === "queue" || s.status === "running").map((s) => s.opened_at ?? "").sort()[0];
  const set = <K extends keyof BacktestOptions>(k: K, v: BacktestOptions[K]) => setOptions((o) => ({ ...o, [k]: v }));

  return (
    <div className="space-y-6">
      <InfoBox id="backtest" title="O que é o backtest">
        Escolha chamados já encerrados e rode o Atest.AI sobre eles <b>em ordem de abertura</b>, como se o tempo andasse: cada chamado só é analisado depois dos
        abertos antes dele, e a checagem de <b>duplicidade na agência</b> e de <b>fotos reaproveitadas</b> enxerga só o que já existia naquela data.
        No fim, veja o que o Atest.AI teria decidido, mês a mês, e compare com o gabarito ou com a <b>decisão real</b> (coluna do lote importado).
      </InfoBox>

      <section className="grid gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <Card title={`1. Chamados (${selected.size} selecionados)`} sub="Filtre pelo lote importado, conjunto ou período de abertura e marque os chamados. A lista já está em ordem de abertura.">
          <div className="mb-3 grid gap-2 text-sm sm:grid-cols-3">
            <select value={filters.batch} onChange={(e) => setFilters({ ...filters, batch: e.target.value })} className={input} aria-label="Lote importado">
              <option value="">Todos os lotes</option>
              {batches.map((b) => <option key={b}>{b}</option>)}
            </select>
            <select value={filters.dataset} onChange={(e) => setFilters({ ...filters, dataset: e.target.value })} className={input} aria-label="Conjunto">
              <option value="">Todos os conjuntos</option>
              {datasets.map((d) => <option key={d}>{d}</option>)}
            </select>
            <select value={filters.workstream} onChange={(e) => setFilters({ ...filters, workstream: e.target.value })} className={input} aria-label="Esteira">
              <option value="">SETA e SISR</option><option>SETA</option><option>SISR</option>
            </select>
            <label className="flex items-center gap-1.5 text-muted">de <input type="date" value={filters.from} onChange={(e) => setFilters({ ...filters, from: e.target.value })} className={input} /></label>
            <label className="flex items-center gap-1.5 text-muted">até <input type="date" value={filters.to} onChange={(e) => setFilters({ ...filters, to: e.target.value })} className={input} /></label>
            <label className="flex items-center gap-1.5 rounded-md border border-line px-2 focus-within:border-blueprint">
              <Search size={14} className="text-muted" />
              <input value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} placeholder="Chamado, agência…" className="w-full bg-transparent py-1.5 outline-none" />
            </label>
          </div>
          <div className="max-h-[340px] overflow-auto rounded-lg border border-line">
            <table className="w-full text-[13px]">
              <thead className="sticky top-0 bg-paper text-left text-muted">
                <tr>
                  <th className="w-8 px-2 py-1.5"><input type="checkbox" checked={allVisible} onChange={toggleAll} aria-label="Marcar todos os filtrados" className="accent-[var(--color-blueprint)]" /></th>
                  <th className="px-2 py-1.5 font-medium">Abertura</th><th className="px-2 py-1.5 font-medium">Chamado</th>
                  <th className="px-2 py-1.5 font-medium">Agência</th><th className="px-2 py-1.5 font-medium">Categoria</th>
                  <th className="px-2 py-1.5 text-right font-medium">Orçado</th><th className="px-2 py-1.5 font-medium">Referência</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((t) => (
                  <tr key={t.ticket_id} onClick={() => setSelected((s) => { const n = new Set(s); n.has(t.ticket_id) ? n.delete(t.ticket_id) : n.add(t.ticket_id); return n; })}
                    className={`cursor-pointer border-t border-line/60 hover:bg-paper/60 ${selected.has(t.ticket_id) ? "bg-blueprint-soft/60" : ""}`}>
                    <td className="px-2 py-1"><input type="checkbox" readOnly checked={selected.has(t.ticket_id)} aria-label={`Marcar ${t.ticket_id}`} className="accent-[var(--color-blueprint)]" /></td>
                    <td className="px-2 py-1 tabular-nums">{dmy(t.opened_at)}{t.closed_at && <span className="text-muted"> → {dmy(t.closed_at)}</span>}</td>
                    <td className="px-2 py-1 tabular-nums">{t.ticket_id}</td>
                    <td className="max-w-[160px] truncate px-2 py-1" title={t.branch}>{t.branch}</td>
                    <td className="px-2 py-1">{t.category_label}</td>
                    <td className="px-2 py-1 text-right tabular-nums">{t.quoted_value !== null ? brl(t.quoted_value) : "—"}</td>
                    <td className="px-2 py-1 text-muted">{t.external_ref || (t.expected ? "gabarito" : "")}</td>
                  </tr>
                ))}
                {!visible.length && <tr><td colSpan={7} className="px-3 py-6 text-center text-muted">Nenhum chamado com estes filtros.</td></tr>}
              </tbody>
            </table>
          </div>
          {selected.size > 0 && (
            <p className="mt-2 flex flex-wrap items-center gap-x-3 text-[12px] text-muted">
              <span>{selected.size} chamado(s) em {days} dia(s) de abertura</span>
              {noDate > 0 && <span className="text-warn">{noDate} sem data de abertura</span>}
              <button onClick={() => setSelected(new Set())} className="text-blueprint hover:underline">limpar seleção</button>
            </p>
          )}
        </Card>

        <Card title="2. Configurações do backtest" sub="Como o tempo anda e o que cada análise pode enxergar.">
          <div className="space-y-4 text-sm">
            <Option label="Ordem de abertura (mais antigo → mais novo)" on={options.chronological} onChange={(v) => set("chronological", v)} disabled={running}
              help="Os chamados rodam em ondas por dia de abertura: um chamado só começa quando todos os abertos antes dele terminaram. Desligado, tudo roda em paralelo (mais rápido; a comparação continua ignorando o que foi aberto depois de cada chamado)." />
            <Option label="Chamados do mesmo dia em paralelo" on={options.same_day_parallel} onChange={(v) => set("same_day_parallel", v)} disabled={running || !options.chronological}
              help="Abertos no mesmo dia não dependem um do outro na ordem: rodam juntos. Desligue para rodar estritamente um de cada vez (mais lento)." />
            <Option label="Situação na data (encerramento)" on={options.point_in_time} onChange={(v) => set("point_in_time", v)} disabled={running}
              help="Para saber se um chamado anterior da agência ‘segue aberto’, usa a data de encerramento (coluna data_encerramento do lote), e não a situação de hoje. O modelo também lê a situação daquela data. Chamados sem data de encerramento ficam com a situação atual." />
            <fieldset>
              <legend className="mb-1 flex items-center gap-1 font-medium">Base de comparação
                <InfoTip text="Contra quais chamados a duplicidade na agência e as fotos reaproveitadas são procuradas. Toda a base: tudo que está cadastrado (e o histórico). Só o backtest: apenas os chamados selecionados (e o histórico), como um ambiente isolado." size={13} />
              </legend>
              <Segmented value={options.universe} onChange={(v) => set("universe", v)} disabled={running}
                items={[["all", "Toda a base"], ["selection", "Só os do backtest"]]} />
            </fieldset>
            <div className="grid gap-4 sm:grid-cols-2">
              <fieldset>
                <legend className="mb-1 font-medium">Modo</legend>
                <Segmented value={mode} onChange={setMode} disabled={running} items={[["api", "Modelo (API)"], ["simulated", "Simulado"]]} />
                {mode === "simulated" && <p className="mt-1 text-[12px] text-muted">Responde pelo gabarito: só serve para chamados com gabarito{noGroundTruth ? <span className="text-warn"> ({noGroundTruth} sem)</span> : ""}.</p>}
              </fieldset>
              {mode === "api" && (
                <fieldset>
                  <legend className="mb-1 flex items-center gap-1 font-medium">Envio <InfoTip term="batch" /></legend>
                  <Segmented value={batchMode} onChange={setBatchMode} disabled={running} items={[["sync", "Síncrono"], ["batch", "Lote −50%"]]} />
                </fieldset>
              )}
            </div>
            {mode === "api" && (
              <fieldset>
                <legend className="mb-1 font-medium">Provedor</legend>
                <ProviderPicker config={config} value={provider} onChange={setProvider} disabled={running} />
              </fieldset>
            )}
            <Option label="Reexecutar sem cache" on={refresh} onChange={setRefresh} disabled={running}
              help="Chama o modelo de novo mesmo para pedidos idênticos já respondidos (custa de novo). Desligado, respostas guardadas em cache são reaproveitadas." />
            <label className="block">
              <span className="mb-1 block font-medium">Nome da rodada <span className="text-[12px] font-normal text-muted">opcional</span></span>
              <input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={80} placeholder="Ex.: SETA set–out/2026, régua v12" className={input} disabled={running} />
            </label>
            <button onClick={run} disabled={running || !selected.size || (mode === "api" && !config.api_available)}
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-blueprint px-5 py-2.5 font-semibold text-white transition-colors hover:bg-[#1d44a0] disabled:opacity-50">
              {running ? <Loader2 size={16} className="animate-spin" /> : <Play size={16} />} {running ? "Rodando o backtest…" : `Rodar backtest com ${selected.size} chamado(s)`}
            </button>
            {error && <p className="text-sm text-bad">{error}</p>}
          </div>
        </Card>
      </section>

      {execution && (running || interrupted) && (
        <section className={`rounded-xl border bg-sheet p-5 ${interrupted ? "border-warn/50" : "border-line"}`}>
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="flex items-center gap-2 font-medium"><CalendarClock size={16} className="text-blueprint" /> {execution.label || execution.id}
              {running && !execution.stopping && clock && execution.backtest?.chronological && <span className="font-normal text-muted">· analisando os abertos em {dmy(clock)}</span>}
              {running && execution.stopping && <span className="font-normal text-warn">· parando: terminando os chamados em andamento…</span>}
              {interrupted && <span className="font-normal text-warn">· interrompida: o que terminou está salvo</span>}
            </span>
            <span className="flex items-center gap-3">
              <span className="tabular-nums text-muted">{done} de {states.length}{failed ? <span className="text-bad"> · {failed} com erro</span> : null}</span>
              {running && (
                <Tooltip content="Os chamados em andamento terminam e ficam gravados; os demais ficam pendentes. Depois é só retomar de onde parou.">
                  <button onClick={stop} disabled={execution.stopping}
                    className="flex items-center gap-1.5 rounded-md border border-line px-3 py-1 font-medium hover:bg-paper disabled:opacity-50">
                    {execution.stopping ? <Loader2 size={14} className="animate-spin" /> : <Pause size={14} />} Parar
                  </button>
                </Tooltip>
              )}
              {interrupted && (
                <Tooltip content="Roda só os chamados que ficaram sem parecer (e os que deram erro), na mesma ordem de abertura e com a mesma configuração.">
                  <button onClick={() => resume(execution.id)}
                    className="flex items-center gap-1.5 rounded-md bg-blueprint px-3 py-1 font-semibold text-white hover:bg-[#1d44a0]">
                    <RotateCcw size={14} /> Retomar ({states.length - done + failed})
                  </button>
                </Tooltip>
              )}
            </span>
          </div>
          <Meter value={done} max={states.length || 1} color={interrupted ? "var(--color-warn)" : "var(--color-blueprint)"} />
        </section>
      )}

      {report && <Report key={report.run_id} r={report} history={history} openCase={openCase} />}
      {history.length > 0 && <HistoryList history={history} current={execution?.id ?? null} open={open} resume={resume} />}
    </div>
  );
}

function Option({ label, help, on, onChange, disabled }: { label: string; help: string; on: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <div className={`flex items-start justify-between gap-3 ${disabled ? "opacity-60" : ""}`}>
      <span className="flex items-center gap-1 font-medium">{label} <InfoTip text={help} size={13} /></span>
      <Switch on={on} onChange={onChange} label={label} disabled={disabled} />
    </div>
  );
}

function Segmented<T extends string>({ value, onChange, items, disabled }: { value: T; onChange: (v: T) => void; items: [T, string][]; disabled?: boolean }) {
  return (
    <div className="flex rounded-lg bg-paper p-0.5">
      {items.map(([v, l]) => (
        <button key={v} type="button" disabled={disabled} onClick={() => onChange(v)} aria-pressed={value === v}
          className={`flex-1 whitespace-nowrap rounded-md px-3 py-1 ${value === v ? "bg-sheet font-semibold shadow-sm" : "text-muted hover:text-ink"}`}>{l}</button>
      ))}
    </div>
  );
}

// ============================================================================ relatório
type Tab = "overview" | "findings" | "quote" | "groups" | "agreement" | "operations" | "tickets" | "compare";
type RowFilter = "all" | "stops" | "duplicates" | "reused" | "divergent" | "gt_errors" | "amount" | "errors";

const PROCEEDS = new Set<Recommendation>(["approve", "approve_with_caveats"]);
const GRADE: Record<string, string> = { scope: "Escopo", quote: "Orçamento", photos: "Fotos" };
const CONF: Record<string, string> = { high: "alta", medium: "média", low: "baixa" };
const SEV: Record<string, string> = { critical: "crítica", high: "alta", medium: "média", low: "baixa" };
const CLASS: Record<string, string> = { compliant: "conforme", out_of_scope: "fora do escopo", to_justify: "a justificar" };
const n1 = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v.toLocaleString("pt-BR", { maximumFractionDigits: 1 }));
const int = (v: number) => v.toLocaleString("pt-BR");
const secs = (v: number | null | undefined) => (v === null || v === undefined ? "—" : v < 90 ? `${n1(v)} s` : `${n1(v / 60)} min`);
const signed = (v: number | null | undefined, unit = "") => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${n1(v)}${unit}`);
const btn = "flex items-center gap-1.5 rounded-lg border border-line bg-sheet px-3 py-1.5 font-medium hover:border-blueprint hover:text-blueprint";
const th = "px-2 py-2 font-medium";

function Report({ r, history, openCase }: { r: BacktestReport; history: BacktestSummary[]; openCase: Props["openCase"] }) {
  const [tab, setTab] = useState<Tab>("overview");
  const [other, setOther] = useState("");
  const [cmp, setCmp] = useState<BacktestComparison | null>(null);
  const [cmpError, setCmpError] = useState<string | null>(null);
  useEffect(() => {
    setCmp(null);
    setCmpError(null);
    if (!other) return;
    let live = true;
    api.backtestCompare(r.run_id, other)
      .then((c) => { if (live) { setCmp(c); setTab("compare"); } })
      .catch((e) => live && setCmpError((e as Error).message));
    return () => { live = false; };
  }, [r.run_id, other]);

  const labels = useMemo(() => Object.fromEntries(r.kinds.map((k) => [k.kind, k.label])) as Record<string, string>, [r.kinds]);
  const kindLabel = (k: string) => labels[k] ?? FINDING_LABELS[k] ?? k.replace(/_/g, " ");
  const others = history.filter((h) => h.id !== r.run_id && h.status === "completed");
  const o = r.options;
  const m = r.meta;
  const tabs: [Tab, string][] = [
    ["overview", "Visão geral"], ["findings", `Apontamentos (${r.kinds.length})`], ["quote", "Orçamento"], ["groups", "Recortes"],
    ["agreement", "Concordância"], ["operations", "Operação"], ["tickets", `Chamados (${r.n})`], ...(cmp ? [["compare", "Comparação"] as [Tab, string]] : []),
  ];

  const partial = m.status !== "completed";
  return (
    <div id="bt-report" className="scroll-mt-16 space-y-4">
      {partial && (
        <div className="flex items-center gap-2 rounded-lg border border-warn/40 bg-[#fdf1dc] px-4 py-2 text-sm text-warn">
          {m.status === "running" ? <Loader2 size={14} className="animate-spin" /> : <Pause size={14} />}
          <span>
            <b>Resultado parcial</b>: {r.done} de {r.n} chamado(s) analisados{r.errors ? `, ${r.errors} com erro` : ""}
            {m.status === "running" ? " (atualiza enquanto a execução anda)." : ". A execução foi interrompida; retome para completar."}
          </span>
        </div>
      )}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="largo text-xl font-bold">{m.label || r.run_id}</h3>
          <p className="text-[13px] text-muted">
            {r.period ? `aberturas de ${dmy(r.period[0])} a ${dmy(r.period[1])}` : "sem datas"} · {m.mode === "api" ? `API${m.batch_mode === "batch" ? " em lote" : ""}` : "simulado"}
            {o && ` · ${o.chronological ? `ordem de abertura${o.same_day_parallel ? " (mesmo dia em paralelo)" : " (um a um)"}` : "sem ordem"} · ${o.universe === "selection" ? "base: só o backtest" : "base: toda"}${o.point_in_time ? " · situação na data" : ""}`}
          </p>
          <p className="text-[12px] text-muted">
            {r.operations.models.length ? `modelos: ${r.operations.models.join(", ")}` : Object.values(m.models).filter(Boolean).length ? `modelos: ${Object.values(m.models).filter(Boolean).join(", ")}` : ""}
            {m.rubric_version && ` · régua ${m.rubric_version}`}{m.prompts_version && ` · prompts ${m.prompts_version}`}{m.phase ? ` · fase ${m.phase}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <label className="flex items-center gap-1.5">
            <GitCompare size={15} className="text-muted" />
            <select value={other} onChange={(e) => setOther(e.target.value)} className="rounded-lg border border-line bg-sheet px-2 py-1.5" aria-label="Comparar com outro backtest">
              <option value="">Comparar com…</option>
              {others.map((h) => <option key={h.id} value={h.id}>{h.label || h.id} · {new Date(h.created_at).toLocaleDateString("pt-BR")}</option>)}
            </select>
          </label>
          <a href={backtestExportUrl(r.run_id, "xlsx", other)} download className={btn} title={other ? "Inclui a aba Comparação" : "Resumo, chamados, apontamentos, itens, recortes, matrizes e operação"}>
            <FileSpreadsheet size={15} /> Excel
          </a>
          <a href={backtestExportUrl(r.run_id, "json", other)} download className={btn} title="Relatório completo e os pareceres de cada chamado">
            <FileJson size={15} /> JSON
          </a>
        </div>
      </div>
      {cmpError && <p className="text-sm text-bad">Comparação: {cmpError}</p>}

      <div className="flex flex-wrap gap-1 border-b border-line text-sm" role="tablist">
        {tabs.map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`-mb-px rounded-t-md border-b-2 px-3 py-1.5 ${tab === k ? "border-blueprint font-semibold text-blueprint" : "border-transparent text-muted hover:text-ink"}`}>{l}</button>
        ))}
      </div>

      {tab === "overview" && <Overview r={r} />}
      {tab === "findings" && <Findings r={r} openCase={openCase} />}
      {tab === "quote" && <Quote r={r} openCase={openCase} />}
      {tab === "groups" && <Groups r={r} kindLabel={kindLabel} />}
      {tab === "agreement" && <AgreementTab r={r} />}
      {tab === "operations" && <OperationsTab r={r} />}
      {tab === "tickets" && <Tickets r={r} openCase={openCase} kindLabel={kindLabel} />}
      {tab === "compare" && cmp && <CompareTab c={cmp} kindLabel={kindLabel} />}
    </div>
  );
}

function Dot({ r }: { r: Recommendation }) {
  return <i className="inline-block size-2.5 shrink-0 rounded-full" style={{ background: REC[r].mark }} />;
}

function RecTag({ r }: { r: Recommendation | null }) {
  return r ? <span className="flex items-center gap-1.5 whitespace-nowrap"><Dot r={r} />{REC[r].short}</span> : <span className="text-muted">—</span>;
}

function Stat({ label, value, sub, tone }: { label: ReactNode; value: ReactNode; sub?: ReactNode; tone?: "bad" | "warn" | "ok" }) {
  return (
    <div className="rounded-lg bg-paper px-3 py-2">
      <div className="text-[12px] text-muted">{label}</div>
      <div className={`largo text-lg font-bold tabular-nums ${tone === "bad" ? "text-bad" : tone === "warn" ? "text-warn" : tone === "ok" ? "text-ok" : ""}`}>{value}</div>
      {sub && <div className="text-[11px] leading-snug text-muted">{sub}</div>}
    </div>
  );
}

// ---------------------------------------------------------------------------- visão geral
function Overview({ r }: { r: BacktestReport }) {
  const s = r.score;
  return (
    <div className="space-y-5">
      <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi label="Chamados analisados" value={`${r.done} de ${r.n}`} tone={r.errors ? "warn" : undefined} sub={r.errors ? `${r.errors} com erro` : "sem erros"} />
        <Kpi label="O Atest.AI pararia" value={pct(r.done ? r.stops / r.done : null)} sub={`${r.stops} chamado(s) não seguiriam direto`} />
        <Kpi label="Score médio" value={n1(s.mean)} sub={s.n ? `mediana ${n1(s.median)} · p10–p90 ${n1(s.p10)}–${n1(s.p90)}` : "sem score"} />
        <Kpi label="Valor em questão" value={brl(r.amount_at_issue_total)} sub={`${pct(r.quote.amount_at_issue_pct_of_quoted, 1)} de ${brl(r.quoted_total)} orçados`} />
        <Kpi label="Sobrepreço contra a referência" value={brl(r.quote.overprice_total)} sub={`${r.quote.items_above_reference} item(ns) acima do contrato/LPU · ${pct(r.quote.overprice_pct_of_quoted, 1)} do orçado`} />
        <Kpi label="Possíveis duplicidades" value={r.duplicates_flagged} sub="chamados com outro da agência apontado" />
        <Kpi label="Fotos reaproveitadas" value={r.reused_photos} sub="chamados com foto de chamado anterior" />
        <Kpi label="Custo da rodada" value={r.meta.mode === "api" ? brl4(r.cost_brl) : "—"} sub={r.meta.mode === "api" && r.done ? `${brl4(r.cost_brl / r.done)} por chamado` : "rodada simulada"} />
      </section>

      <section className="grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <Card title="Recomendações por mês de abertura" sub="Quantos chamados de cada mês o Atest.AI deixaria seguir ou pararia.">
          <Months r={r} />
        </Card>
        <div className="space-y-5">
          <AgreementCard title="Atest.AI × decisão real" a={r.actual_decision}
            empty="Nenhum chamado com decisão real. Preencha a coluna decisao_real no lote importado para comparar." />
          <AgreementCard title="Atest.AI × gabarito" a={r.ground_truth} empty="Nenhum chamado com gabarito nesta rodada." />
        </div>
      </section>

      <Card title="Score" sub="Distribuição do score dos pareceres, notas por validação e confiança.">
        {s.n ? (
          <div className="grid gap-6 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
            <div>
              <Histogram values={s.histogram} />
              <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
                <Stat label="Média" value={n1(s.mean)} sub={s.stdev !== null ? `desvio ${n1(s.stdev)}` : undefined} />
                <Stat label="Mediana" value={n1(s.median)} sub={`p25–p75 ${n1(s.p25)}–${n1(s.p75)}`} />
                <Stat label="Mínimo · máximo" value={`${s.min ?? "—"} · ${s.max ?? "—"}`} />
                <Stat label="× gabarito" value={s.gt_n ? `±${n1(s.gt_mae)}` : "—"}
                  sub={s.gt_n ? `erro médio em ${s.gt_n} chamado(s) · viés ${signed(s.gt_bias)}${s.gt_bias !== null && s.gt_bias < 0 ? " (mais rigoroso)" : s.gt_bias ? " (mais brando)" : ""}` : "sem gabarito"} />
              </div>
            </div>
            <div className="space-y-4 text-sm">
              <div>
                <h4 className="mb-1.5 font-medium">Nota média por validação</h4>
                {Object.entries(s.grades).map(([k, v]) => (
                  <div key={k} className="mb-1.5">
                    <div className="flex justify-between text-[13px]"><span>{GRADE[k] ?? k}</span><b className="tabular-nums">{n1(v)}</b></div>
                    <Meter value={v} max={100} height={6} />
                  </div>
                ))}
              </div>
              <div>
                <h4 className="mb-1.5 font-medium">Score médio por recomendação</h4>
                <ul className="space-y-1 text-[13px]">
                  {RECS.filter((k) => s.by_recommendation[k] !== undefined).map((k) => (
                    <li key={k} className="flex justify-between"><RecTag r={k} /><span className="tabular-nums">{n1(s.by_recommendation[k])} <span className="text-muted">({r.by_recommendation[k] ?? 0})</span></span></li>
                  ))}
                </ul>
              </div>
              <div>
                <h4 className="mb-1.5 font-medium">Confiança</h4>
                <p className="flex flex-wrap gap-2 text-[13px]">
                  {["high", "medium", "low"].filter((k) => s.confidence[k]).map((k) => <span key={k} className="rounded bg-paper px-2 py-0.5">{CONF[k]}: <b>{s.confidence[k]}</b></span>)}
                </p>
                {Object.keys(s.confidence_reducers).length > 0 && (
                  <ul className="mt-2 space-y-0.5 text-[12px] text-muted">
                    {Object.entries(s.confidence_reducers).slice(0, 6).map(([k, v]) => <li key={k} className="flex justify-between gap-2"><span className="truncate" title={k}>{k}</span><span className="tabular-nums">{v}</span></li>)}
                  </ul>
                )}
              </div>
            </div>
          </div>
        ) : <p className="text-sm text-muted">Nenhum parecer com score.</p>}
      </Card>
    </div>
  );
}

function Histogram({ values }: { values: number[] }) {
  const max = Math.max(...values, 1);
  return (
    <div>
      <div className="flex h-36 items-end gap-1 border-b border-line" role="img" aria-label="Histograma do score">
        {values.map((v, i) => (
          <Tooltip key={i} className="flex h-full min-w-0 flex-1" content={`${i * 10}–${i === 9 ? 100 : i * 10 + 9}: ${v} chamado(s)`}>
            <div className="flex h-full w-full cursor-help flex-col justify-end">
              {v > 0 && <span className="mb-0.5 text-center text-[11px] tabular-nums text-muted">{v}</span>}
              <div className="rounded-t" style={{ height: `${(100 * v) / max}%`, background: i >= 7 ? "#1baf7a" : i >= 5 ? "#e0a32e" : "#d4574b" }} />
            </div>
          </Tooltip>
        ))}
      </div>
      <div className="mt-1 flex gap-1">{values.map((_, i) => <span key={i} className="flex-1 text-center text-[11px] text-muted">{i * 10}</span>)}</div>
    </div>
  );
}

function AgreementCard({ title, a, empty }: { title: string; a: BacktestAgreement; empty: string }) {
  return (
    <Card title={title}>
      {a.n ? (
        <dl className="space-y-2.5 text-sm">
          <div>
            <div className="flex justify-between"><dt>Mesma direção (segue × para)</dt><dd className="font-semibold tabular-nums">{pct(a.direction / a.n, 1)}</dd></div>
            <Meter value={a.direction / a.n} color="#1baf7a" height={6} />
          </div>
          <div>
            <div className="flex justify-between"><dt>Mesma recomendação</dt><dd className="font-semibold tabular-nums">{pct(a.exact / a.n, 1)}</dd></div>
            <Meter value={a.exact / a.n} color="#2a78d6" height={6} />
          </div>
          <div className="grid grid-cols-2 gap-2 pt-1 text-[12px]">
            <Tooltip content="A referência parou o chamado e o Atest.AI o deixaria seguir: o erro mais caro.">
              <div className={`cursor-help rounded-lg p-2 ${a.missed_stops ? "bg-[#fbefed]" : "bg-paper"}`}><b className={`largo block text-lg ${a.missed_stops ? "text-bad" : ""}`}>{a.missed_stops}</b>deixaria passar</div>
            </Tooltip>
            <Tooltip content="A referência deixou seguir e o Atest.AI pararia: retrabalho para a equipe.">
              <div className={`cursor-help rounded-lg p-2 ${a.extra_stops ? "bg-[#fdf6e4]" : "bg-paper"}`}><b className={`largo block text-lg ${a.extra_stops ? "text-warn" : ""}`}>{a.extra_stops}</b>pararia à toa</div>
            </Tooltip>
          </div>
          <p className="text-[12px] text-muted">{a.n} chamado(s) com referência{a.kappa !== null ? ` · kappa ${a.kappa.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}` : ""}</p>
        </dl>
      ) : <p className="text-sm text-muted">{empty}</p>}
    </Card>
  );
}

function Months({ r }: { r: BacktestReport }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!r.months.length) return <p className="text-sm text-muted">Sem datas de abertura.</p>;
  const max = Math.max(...r.months.map((m) => m.n), 1);
  const H = 180;
  const used = RECS.filter((k) => r.months.some((m) => m.by_recommendation[k]));
  const h = hover !== null ? r.months[hover] : null;
  return (
    <div>
      <div className="relative flex items-end gap-2 border-b border-line" style={{ height: H }} role="img" aria-label="Recomendações por mês de abertura">
        {r.months.map((m, i) => (
          <div key={m.month} className="flex h-full min-w-0 flex-1 flex-col justify-end" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            <span className="mb-0.5 text-center text-[11px] tabular-nums text-muted">{m.n}</span>
            <div className={`flex flex-col-reverse overflow-hidden rounded-t ${hover === i ? "ring-2 ring-ink/20" : ""}`} style={{ height: `${(100 * m.n) / max}%` }}>
              {RECS.map((k) => m.by_recommendation[k] ? (
                <div key={k} style={{ height: `${(100 * (m.by_recommendation[k] ?? 0)) / m.n}%`, background: REC[k].mark }} className="border-t border-white/70" />
              ) : null)}
              {/* sem parecer (erro): o resto da barra */}
              {(() => { const got = RECS.reduce((a, k) => a + (m.by_recommendation[k] ?? 0), 0); return got < m.n ? <div style={{ height: `${(100 * (m.n - got)) / m.n}%` }} className="bg-line" /> : null; })()}
            </div>
          </div>
        ))}
        {h && (
          <div className="pointer-events-none absolute left-1/2 top-0 z-10 -translate-x-1/2 rounded-md bg-ink px-2.5 py-1.5 text-[12px] text-white shadow">
            <b>{monthLabel(h.month)}</b>: {h.n} chamado(s), {h.stops} parado(s) · score médio {n1(h.avg_score)} · orçado {brl(h.quoted)} · em questão {brl(h.amount_at_issue)}
            {RECS.filter((k) => h.by_recommendation[k]).map((k) => <div key={k}>{REC[k].short}: {h.by_recommendation[k]}</div>)}
          </div>
        )}
      </div>
      <div className="mt-1 flex gap-2">
        {r.months.map((m) => <span key={m.month} className="min-w-0 flex-1 truncate text-center text-[11px] text-muted">{monthLabel(m.month)}</span>)}
      </div>
      <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-muted">
        {used.map((k) => <span key={k} className="flex items-center gap-1.5"><Dot r={k} />{REC[k].short}</span>)}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------- apontamentos
function Findings({ r, openCase }: { r: BacktestReport; openCase: Props["openCase"] }) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const hasGt = r.kinds.some((k) => k.gt_tp + k.gt_fp + k.gt_fn > 0);
  const hasActual = r.kinds.some((k) => k.actual_n > 0);
  const occurrences = open ? r.rows.flatMap((x) => x.finding_details.filter((f) => f.kind === open).map((f) => ({ row: x, f }))) : [];
  return (
    <Card title="Apontamentos por tipo" sub="Clique num tipo para ler os textos de cada apontamento. Precisão e cobertura contam só os chamados com gabarito.">
      {!r.kinds.length ? <p className="text-sm text-muted">Nenhum apontamento nesta rodada.</p> : (
        <div className="-mx-5 overflow-x-auto">
          <table className="w-full min-w-[980px] text-[13px]">
            <thead className="text-left text-muted">
              <tr>
                <th className="px-5 py-2 font-medium">Tipo</th><th className={`${th} text-right`}>Chamados</th><th className={`${th} text-right`}>Ocorrências</th>
                <th className={`${th} text-right`}><Tooltip content="Ocorrências absorvidas por outro tipo (não descontam)"><span className="cursor-help">Absorvidos</span></Tooltip></th>
                <th className={`${th} text-right`}>Travas</th><th className={`${th} text-right`}>Desconto médio</th><th className={`${th} text-right`}>Em questão</th>
                {hasGt && <th className={`${th} text-right`}><Tooltip content="Precisão: dos chamados com o tipo, quantos o gabarito esperava. Cobertura: dos esperados pelo gabarito, quantos vieram."><span className="cursor-help">Gabarito: precisão · cobertura</span></Tooltip></th>}
                {hasActual && <th className="px-5 py-2 text-right font-medium"><Tooltip content="Dos chamados com este tipo e decisão real, quantos a decisão real também parou."><span className="cursor-help">Decisão real parou</span></Tooltip></th>}
              </tr>
            </thead>
            <tbody>
              {r.kinds.map((k) => (
                <Fragment key={k.kind}>
                  <tr onClick={() => { setOpen(open === k.kind ? null : k.kind); setAll(false); }} className={`cursor-pointer border-t border-line/60 hover:bg-paper/60 ${open === k.kind ? "bg-blueprint-soft/50" : ""}`}>
                    <td className="px-5 py-1.5">
                      <span className="flex items-center gap-1.5 font-medium">{open === k.kind ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{k.label}</span>
                      <span className="ml-5 text-[11px] text-muted">{k.kind} · {GRADE[k.validation] ?? k.validation} · {SEV[k.severity] ?? k.severity}</span>
                    </td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.n_tickets} <span className="text-muted">({pct(k.share_tickets)})</span></td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.n_findings}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.absorbed || "—"}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.locks || "—"}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.avg_discount !== null ? `−${n1(k.avg_discount)}` : "—"}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{k.amount_at_issue ? brl(k.amount_at_issue) : "—"}</td>
                    {hasGt && (
                      <td className="px-2 py-1.5 text-right tabular-nums">
                        <Tooltip content={`${k.gt_tp} certo(s) · ${k.gt_fp} a mais · ${k.gt_fn} faltando`}>
                          <span className="cursor-help">{pct(k.gt_precision)} · <span className={k.gt_fn ? "text-bad" : ""}>{pct(k.gt_recall)}</span></span>
                        </Tooltip>
                      </td>
                    )}
                    {hasActual && <td className="px-5 py-1.5 text-right tabular-nums">{k.actual_n ? `${k.actual_stopped} de ${k.actual_n}` : "—"}</td>}
                  </tr>
                  {open === k.kind && (
                    <tr className="bg-paper/40">
                      <td colSpan={9} className="px-5 py-3">
                        {!occurrences.length && <p className="text-muted">Só aparece como esperado pelo gabarito: nenhum parecer apontou este tipo.</p>}
                        <ul className="space-y-2">
                          {(all ? occurrences : occurrences.slice(0, 30)).map(({ row, f }, i) => (
                            <li key={i} className="rounded-lg border border-line bg-sheet p-2.5">
                              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]">
                                <button onClick={() => openCase(r.run_id, row.ticket_id)} className="font-semibold tabular-nums text-blueprint hover:underline">{row.ticket_id}</button>
                                <span className="text-muted">{dmy(row.opened_at)} · {row.category_label} · {row.supplier}</span>
                                {f.reference && <span className="rounded bg-paper px-1.5">{f.reference}</span>}
                                {f.amount_at_issue > 0 && <span className="rounded bg-[#fdf1dc] px-1.5 text-warn">{brl(f.amount_at_issue)}</span>}
                                {f.lock && <span className="rounded bg-[#f8e4e2] px-1.5 text-bad">trava</span>}
                                {f.absorbed_by && <span className="rounded bg-paper px-1.5 text-muted">absorvido por {f.absorbed_by}</span>}
                                <ExpectedBadge e={f.expected} />
                                {row.recommendation && <span className="ml-auto"><RecTag r={row.recommendation} /></span>}
                              </div>
                              {f.headline && <p className="mt-1 font-medium">{f.headline}</p>}
                              {f.description && <p className="mt-0.5 whitespace-pre-line text-ink/85">{f.description}</p>}
                              {f.evidence && <p className="mt-0.5 text-[12px] text-muted"><b>Evidência:</b> {f.evidence}</p>}
                            </li>
                          ))}
                        </ul>
                        {occurrences.length > 30 && !all && <button onClick={() => setAll(true)} className="mt-2 text-blueprint hover:underline">mostrar todas as {occurrences.length}</button>}
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function ExpectedBadge({ e }: { e: "yes" | "optional" | "no" | null }) {
  if (e === null) return null;
  const [cls, text] = e === "yes" ? ["bg-[#e3f2ea] text-ok", "gabarito: esperado"] : e === "optional" ? ["bg-paper text-muted", "gabarito: opcional"] : ["bg-[#f8e4e2] text-bad", "gabarito: a mais"];
  return <span className={`rounded px-1.5 ${cls}`}>{text}</span>;
}

// ---------------------------------------------------------------------------- orçamento
function Quote({ r, openCase }: { r: BacktestReport; openCase: Props["openCase"] }) {
  const q = r.quote;
  const byAmount = r.rows.filter((x) => x.amount_at_issue > 0).sort((a, b) => b.amount_at_issue - a.amount_at_issue).slice(0, 15);
  const gtRows = r.rows.filter((x) => x.expected_amount_at_issue !== null && x.recommendation && Math.abs(x.amount_at_issue - (x.expected_amount_at_issue ?? 0)) >= 0.01)
    .sort((a, b) => Math.abs(b.amount_at_issue - (b.expected_amount_at_issue ?? 0)) - Math.abs(a.amount_at_issue - (a.expected_amount_at_issue ?? 0))).slice(0, 15);
  return (
    <div className="space-y-5">
      <section className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Itens conferidos" value={int(q.items)} sub={`${q.lpu_items} LPU · ${q.non_lpu_items} fora da LPU`} />
        <Stat label="Com preço de referência" value={int(q.items_with_reference)} sub={pct(q.items ? q.items_with_reference / q.items : null) + " dos itens"} />
        <Stat label="Acima da referência" value={int(q.items_above_reference)} tone={q.items_above_reference ? "warn" : undefined} sub={`sobrepreço ${brl(q.overprice_total)}`} />
        <Stat label="Quantidade acima do máximo" value={int(q.items_above_max_quantity)} tone={q.items_above_max_quantity ? "warn" : undefined} />
        <Stat label="Valor em questão" value={brl(q.amount_at_issue_total)} sub={`${pct(q.amount_at_issue_pct_of_quoted, 1)} do orçado · ${q.tickets_with_amount_at_issue} chamado(s)`} />
        <Stat label="Em questão × gabarito" value={q.gt_n ? `±${brl(q.gt_mae)}` : "—"}
          sub={q.gt_n ? `erro médio em ${q.gt_n} chamado(s) · Atest.AI ${brl(q.gt_obtained_total)} × gabarito ${brl(q.gt_expected_total)}` : "sem gabarito"}
          tone={q.gt_n && q.gt_mae ? "warn" : undefined} />
      </section>

      <section className="grid gap-5 lg:grid-cols-2">
        <Card title="Itens por classificação" sub="Relação de cada item com o escopo pedido.">
          {q.items ? Object.entries(q.by_classification).sort((a, b) => b[1] - a[1]).map(([k, v]) => (
            <div key={k} className="mb-2 text-sm">
              <div className="flex justify-between"><span>{CLASS[k] ?? k}</span><span className="tabular-nums">{v} <span className="text-muted">({pct(v / q.items)})</span></span></div>
              <Meter value={v} max={q.items} height={6} color={k === "compliant" ? "#1baf7a" : k === "out_of_scope" ? "#d4574b" : "#e0a32e"} />
            </div>
          )) : <p className="text-sm text-muted">Nenhum item conferido.</p>}
        </Card>
        <Card title="Maiores valores em questão" sub="Chamados com mais valor apontado pelo Atest.AI.">
          <SimpleTable head={["Chamado", "Categoria", "Orçado", "Em questão", "%"]} empty="Nenhum chamado com valor em questão."
            rows={byAmount.map((x) => [
              <button onClick={() => openCase(r.run_id, x.ticket_id)} className="font-medium tabular-nums text-blueprint hover:underline">{x.ticket_id}</button>,
              x.category_label, <>{brl(x.quoted_value)}<RegisteredValue row={x} /></>, brl(x.amount_at_issue), `${n1(x.amount_at_issue_pct)}%`,
            ])} />
        </Card>
      </section>

      <Card title="Itens com maior sobrepreço" sub="Valor unitário acima do preço de referência (contrato, senão LPU) × quantidade.">
        <SimpleTable head={["Chamado", "Item", "Descrição", "Qtd.", "Unitário", "Referência", "Acima", "Sobrepreço"]} empty="Nenhum item acima da referência." left={3}
          rows={q.top_overpriced.map((i) => [
            <button onClick={() => openCase(r.run_id, i.ticket_id)} className="font-medium tabular-nums text-blueprint hover:underline">{i.ticket_id}</button>,
            i.item, <span className="line-clamp-2 max-w-[340px]" title={i.description}>{i.description}</span>, n1(i.quantity), brl(i.unit_value), brl(i.reference_price),
            <span className="text-warn">{pct(i.overprice_pct, 1)}</span>, <b>{brl(i.overprice)}</b>,
          ])} />
      </Card>

      {gtRows.length > 0 && (
        <Card title="Erros de valor em questão contra o gabarito" sub="Chamados em que o valor apontado difere do esperado pelo gabarito (maiores diferenças primeiro).">
          <SimpleTable head={["Chamado", "Categoria", "Orçado", "Atest.AI", "Gabarito", "Diferença"]} empty=""
            rows={gtRows.map((x) => {
              const d = x.amount_at_issue - (x.expected_amount_at_issue ?? 0);
              return [
                <button onClick={() => openCase(r.run_id, x.ticket_id)} className="font-medium tabular-nums text-blueprint hover:underline">{x.ticket_id}</button>,
                x.category_label, <>{brl(x.quoted_value)}<RegisteredValue row={x} /></>, brl(x.amount_at_issue), brl(x.expected_amount_at_issue),
                <span className={d > 0 ? "text-warn" : "text-bad"}>{d > 0 ? "+" : "−"}{brl(Math.abs(d))}</span>,
              ];
            })} />
        </Card>
      )}
    </div>
  );
}

/** Valor cadastrado no chamado, em alerta, quando difere do orçado (total da planilha, base do valor em questão). */
function RegisteredValue({ row }: { row: BacktestRow }) {
  const v = row.registered_value;
  if (v === null || row.quoted_value === null || Math.abs(v - row.quoted_value) < 0.01) return null;
  return (
    <div className="text-[11px] text-warn" title="O orçado é o total da planilha (base do valor em questão); o valor cadastrado no chamado é diferente">
      chamado {brl(v)}
    </div>
  );
}

function SimpleTable({ head, rows, empty, left = 2 }: { head: string[]; rows: ReactNode[][]; empty: string; left?: number }) {
  if (!rows.length) return <p className="text-sm text-muted">{empty}</p>;
  return (
    <div className="-mx-5 overflow-x-auto">
      <table className="w-full text-[13px]">
        <thead className="text-left text-muted"><tr>{head.map((h, i) => <th key={h} className={`${i === 0 ? "px-5" : "px-2"} py-2 font-medium ${i >= left ? "text-right" : ""}`}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, j) => (
            <tr key={j} className="border-t border-line/60 align-top">
              {row.map((c, i) => <td key={i} className={`${i === 0 ? "px-5" : "px-2"} py-1.5 ${i >= left ? "text-right tabular-nums" : ""}`}>{c}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------- recortes
function Groups({ r, kindLabel }: { r: BacktestReport; kindLabel: (k: string) => string }) {
  const [by, setBy] = useState<"category" | "workstream" | "supplier">("category");
  const groups = by === "category" ? r.by_category : by === "workstream" ? r.by_workstream : r.by_supplier;
  const hasActual = groups.some((g) => g.actual_n);
  return (
    <Card title="Recortes" sub="Onde o Atest.AI mais para, com que score e com quais apontamentos."
      aside={<div className="w-[340px] max-w-full"><Segmented value={by} onChange={setBy} items={[["category", "Categoria"], ["workstream", "Esteira"], ["supplier", "Fornecedor"]]} /></div>}>
      <div className="-mx-5 overflow-x-auto">
        <table className="w-full min-w-[900px] text-[13px]">
          <thead className="text-left text-muted">
            <tr>
              <th className="px-5 py-2 font-medium">{by === "category" ? "Categoria" : by === "workstream" ? "Esteira" : "Fornecedor"}</th>
              <th className={`${th} text-right`}>Chamados</th><th className={`${th} text-right`}>Pararia</th><th className={`${th} text-right`}>Score médio</th>
              <th className={`${th} text-right`}>Orçado</th><th className={`${th} text-right`}>Em questão</th><th className={`${th} text-right`}>Apontamentos</th>
              <th className={th}>Mais frequentes</th>{hasActual && <th className="px-5 py-2 text-right font-medium">Direção × real</th>}
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {groups.map((g) => (
              <tr key={g.key} className="border-t border-line/60 align-top">
                <td className="max-w-[260px] px-5 py-1.5"><div className="truncate" title={g.label}>{g.label}</div></td>
                <td className="px-2 py-1.5 text-right">{g.done}{g.done < g.n && <span className="text-muted"> de {g.n}</span>}</td>
                <td className="px-2 py-1.5 text-right">{g.stops} <span className="text-muted">({pct(g.stop_rate)})</span></td>
                <td className="px-2 py-1.5 text-right">{n1(g.avg_score)}</td>
                <td className="px-2 py-1.5 text-right">{brl(g.quoted)}</td>
                <td className="px-2 py-1.5 text-right">{g.amount_at_issue ? brl(g.amount_at_issue) : "—"}</td>
                <td className="px-2 py-1.5 text-right">{g.findings}</td>
                <td className="px-2 py-1.5 text-[12px] text-muted">{g.top_findings.map(kindLabel).join(" · ") || "—"}</td>
                {hasActual && <td className="px-5 py-1.5 text-right">{g.actual_n ? `${pct(g.actual_direction)} (${g.actual_n})` : "—"}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------------------- concordância
function AgreementTab({ r }: { r: BacktestReport }) {
  const parts = ([["Decisão real", r.actual_decision, r.matrix_actual], ["Gabarito", r.ground_truth, r.matrix_ground_truth]] as const).filter(([, a]) => a.n);
  if (!parts.length) return <Card title="Concordância"><p className="text-sm text-muted">Nenhum chamado com decisão real ou gabarito nesta rodada.</p></Card>;
  return (
    <div className="grid gap-5 xl:grid-cols-2">
      {parts.map(([name, a, m]) => (
        <Card key={name} title={`Atest.AI × ${name.toLowerCase()}`} sub="Linhas: a referência. Colunas: o que o Atest.AI recomendou. Em vermelho, direção trocada (segue × para).">
          <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat label="Mesma recomendação" value={pct(a.exact / a.n, 1)} sub={`${a.exact} de ${a.n}`} />
            <Stat label="Mesma direção" value={pct(a.direction / a.n, 1)} sub={`${a.direction} de ${a.n}`} />
            <Stat label={<Tooltip content="Concordância além do acaso: 1 = perfeita, 0 = como sortear."><span className="cursor-help">Kappa</span></Tooltip>} value={a.kappa !== null ? a.kappa.toLocaleString("pt-BR", { maximumFractionDigits: 2 }) : "—"} />
            <Stat label={<Tooltip content="Precisão: das paradas do Atest.AI, quantas a referência também parou. Cobertura: das paradas da referência, quantas o Atest.AI pegou."><span className="cursor-help">Paradas: precisão · cobertura</span></Tooltip>}
              value={`${pct(a.stop_precision)} · ${pct(a.stop_recall)}`} sub={`${a.missed_stops} deixaria passar · ${a.extra_stops} pararia à toa`} tone={a.missed_stops ? "bad" : undefined} />
          </div>
          <MatrixTable m={m} />
        </Card>
      ))}
    </div>
  );
}

function MatrixTable({ m }: { m: BacktestMatrix }) {
  const used = m.classes.map((_, i) => i).filter((i) => m.counts[i].some(Boolean) || m.counts.some((row) => row[i]));
  return (
    <div className="overflow-x-auto">
      <table className="text-[12px]">
        <thead>
          <tr><th className="px-2 py-1 text-left font-medium text-muted">referência ↓ · Atest.AI →</th>{used.map((j) => <th key={j} className="px-2 py-1 font-medium"><RecTag r={m.classes[j]} /></th>)}</tr>
        </thead>
        <tbody className="tabular-nums">
          {used.map((i) => (
            <tr key={i} className="border-t border-line/60">
              <th className="px-2 py-1 text-left font-medium"><RecTag r={m.classes[i]} /></th>
              {used.map((j) => {
                const v = m.counts[i][j];
                const flip = PROCEEDS.has(m.classes[i]) !== PROCEEDS.has(m.classes[j]);
                return <td key={j} className={`px-2 py-1 text-center ${!v ? "text-line" : i === j ? "bg-[#e3f2ea] font-semibold text-ok" : flip ? "bg-[#f8e4e2] font-semibold text-bad" : "bg-[#fdf6e4]"}`}>{v}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------- operação
function OperationsTab({ r }: { r: BacktestReport }) {
  const op = r.operations;
  const stages = Object.entries(op.stage_avg_s).sort((a, b) => b[1] - a[1]);
  const maxStage = Math.max(...stages.map(([, v]) => v), 1);
  return (
    <div className="space-y-5">
      <section className="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Chamadas ao modelo" value={int(op.calls)} sub={`${op.from_cache} do cache (${pct(op.calls ? op.from_cache / op.calls : null)})`} />
        <Stat label="Tokens de entrada" value={int(op.input_tokens)} sub={op.cache_read_tokens ? `${int(op.cache_read_tokens)} lidos do cache` : undefined} />
        <Stat label="Tokens de saída" value={int(op.output_tokens)} />
        <Stat label="Custo" value={brl4(op.cost_brl)} sub={`US$ ${op.cost_usd.toLocaleString("pt-BR", { maximumFractionDigits: 4 })} · ${brl4(op.avg_cost_brl)} por chamado`} />
        <Stat label="Tempo por chamado" value={secs(op.duration_avg_s)} sub={`mediana ${secs(op.duration_p50_s)} · p95 ${secs(op.duration_p95_s)}`} />
        <Stat label="Modelos" value={op.models.length || "—"} sub={op.models.join(", ") || "rodada simulada"} />
      </section>
      <section className="grid gap-5 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <Card title="Chamadas por tarefa" sub="Cada etapa que consulta o modelo: volume, tokens, custo e tempo (sem as respostas do cache).">
          <SimpleTable head={["Tarefa", "Modelo", "Chamadas", "Cache", "Entrada", "Saída", "US$", "Tempo médio", "p95"]} empty="Nenhuma chamada ao modelo."
            rows={op.by_task.map((t) => [t.task, <span className="text-[12px] text-muted">{t.models.join(", ")}</span>, t.calls, t.from_cache, int(t.input_tokens), int(t.output_tokens),
              t.cost_usd.toLocaleString("pt-BR", { maximumFractionDigits: 4 }), secs(t.avg_duration_s), secs(t.p95_duration_s)])} />
        </Card>
        <div className="space-y-5">
          <Card title="Tempo médio por etapa">
            {stages.length ? stages.map(([k, v]) => (
              <div key={k} className="mb-1.5 text-[13px]">
                <div className="flex justify-between"><span>{STAGES.find((s) => s.id === k)?.label ?? k}</span><span className="tabular-nums">{secs(v)}</span></div>
                <Meter value={v} max={maxStage} height={5} />
              </div>
            )) : <p className="text-sm text-muted">Sem tempos registrados.</p>}
          </Card>
          {Object.keys(op.errors).length > 0 && (
            <Card title="Erros">
              <ul className="space-y-1 text-[13px]">{Object.entries(op.errors).map(([k, v]) => <li key={k} className="flex justify-between gap-3"><span className="text-bad">{k || "(sem mensagem)"}</span><b className="tabular-nums">{v}</b></li>)}</ul>
            </Card>
          )}
        </div>
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------- chamados
function Tickets({ r, openCase, kindLabel }: { r: BacktestReport; openCase: Props["openCase"]; kindLabel: (k: string) => string }) {
  const [filter, setFilter] = useState<RowFilter>("all");
  const [open, setOpen] = useState<string | null>(null);
  const ref = r.actual_decision.n ? "actual" : r.ground_truth.n ? "expected" : null;
  const test: Record<RowFilter, (x: BacktestRow) => boolean> = {
    all: () => true,
    stops: (x) => x.recommendation !== null && !PROCEEDS.has(x.recommendation),
    duplicates: (x) => x.duplicates.length > 0,
    reused: (x) => x.reused_photo,
    divergent: (x) => ref !== null && x[ref] !== null && x.recommendation !== null && x[ref] !== x.recommendation,
    gt_errors: (x) => x.missed_findings.length + x.extra_findings.length > 0,
    amount: (x) => x.amount_at_issue > 0,
    errors: (x) => x.status !== "done",
  };
  const rows = r.rows.filter(test[filter]);
  const labelsF: [RowFilter, string][] = [["all", "Todos"], ["stops", "Paradas"], ["amount", "Com valor em questão"], ["duplicates", "Duplicidade"], ["reused", "Foto reaproveitada"],
    ["divergent", ref === "actual" ? "Diverge da decisão real" : "Diverge do gabarito"], ["gt_errors", "Apontamentos ≠ gabarito"], ["errors", "Erros"]];
  return (
    <Card title="Linha do tempo" sub="Em ordem de abertura. Clique num chamado para ver os apontamentos, os itens e o resumo do parecer."
      aside={
        <div className="flex flex-wrap gap-1 text-[12px]">
          {labelsF.map(([k, l]) => [k, l, r.rows.filter(test[k]).length] as const).filter(([k, , n]) => k === "all" || n > 0).map(([k, l, n]) => (
            <button key={k} onClick={() => setFilter(k)} className={`rounded-full px-2.5 py-0.5 ${filter === k ? "bg-blueprint-soft font-semibold text-blueprint" : "bg-paper text-muted hover:text-ink"}`}>{l} ({n})</button>
          ))}
        </div>
      }>
      <div className="-mx-5 overflow-x-auto">
        <table className="w-full min-w-[1040px] text-[13px]">
          <thead className="text-left text-muted">
            <tr>
              <th className="px-5 py-2 font-medium">Abertura</th><th className={th}>Chamado</th><th className={th}>Agência · categoria</th>
              <th className={`${th} text-right`}>Orçado</th><th className={th}>Atest.AI</th><th className={`${th} text-right`}>Score</th>
              <th className={`${th} text-right`}>Em questão</th><th className={th}>Apontamentos</th><th className="px-5 py-2 font-medium">Referência</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((x) => {
              const refRec = ref ? x[ref] : null;
              const isOpen = open === x.ticket_id;
              return (
                <Fragment key={x.ticket_id}>
                  <tr onClick={() => setOpen(isOpen ? null : x.ticket_id)} className={`cursor-pointer border-t border-line/60 align-top hover:bg-paper/60 ${isOpen ? "bg-blueprint-soft/50" : ""}`}>
                    <td className="px-5 py-1.5 tabular-nums">
                      <span className="flex items-center gap-1">{isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}{dmy(x.opened_at)}</span>
                      {x.closed_at && <div className="ml-4 text-[11px] text-muted">encerrado {dmy(x.closed_at)}</div>}
                    </td>
                    <td className="px-2 py-1.5"><span className="font-medium tabular-nums text-blueprint">{x.ticket_id}</span>{x.external_ref && <div className="text-[11px] text-muted">{x.external_ref}</div>}</td>
                    <td className="max-w-[240px] px-2 py-1.5"><div className="truncate" title={x.branch}>{x.branch}</div><div className="text-[12px] text-muted">{x.category_label}</div></td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{brl(x.quoted_value)}<RegisteredValue row={x} /></td>
                    <td className="px-2 py-1.5">{x.recommendation ? <RecTag r={x.recommendation} /> : <span className="text-bad" title={x.error ?? undefined}>{x.status === "error" ? "erro" : r.meta.status !== "completed" ? "pendente" : "sem parecer"}</span>}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{x.score ?? "—"}{x.expected_score !== null && x.score !== null && x.expected_score !== x.score && <div className="text-[11px] text-muted">gab. {x.expected_score}</div>}</td>
                    <td className="px-2 py-1.5 text-right tabular-nums">{x.amount_at_issue ? brl(x.amount_at_issue) : "—"}</td>
                    <td className="max-w-[300px] px-2 py-1.5">
                      <div className="flex flex-wrap gap-1 text-[11px]">
                        {x.findings.map((k) => <span key={k} className={`rounded px-1.5 ${x.extra_findings.includes(k) ? "bg-[#f8e4e2] text-bad" : "bg-paper"}`}>{kindLabel(k)}</span>)}
                        {x.missed_findings.map((k) => <span key={k} className="rounded border border-dashed border-bad/60 px-1.5 text-bad" title="O gabarito esperava e o parecer não apontou">faltou: {kindLabel(k)}</span>)}
                        {x.duplicates.length > 0 && <span className="rounded bg-[#fdf1dc] px-1.5 text-warn">duplicidade: {x.duplicates.join(", ")}</span>}
                      </div>
                    </td>
                    <td className="px-5 py-1.5">
                      {refRec ? (
                        <span className={`flex items-center gap-1.5 ${x.recommendation && refRec !== x.recommendation ? "text-bad" : ""}`}>
                          {x.recommendation && (refRec === x.recommendation ? <CircleCheck size={13} className="text-ok" /> : <CircleX size={13} />)}
                          {REC[refRec].short}
                        </span>
                      ) : <span className="text-muted">—</span>}
                    </td>
                  </tr>
                  {isOpen && <tr className="bg-paper/40"><td colSpan={9} className="px-5 py-3"><TicketDetail x={x} runId={r.run_id} openCase={openCase} kindLabel={kindLabel} /></td></tr>}
                </Fragment>
              );
            })}
            {!rows.length && <tr><td colSpan={9} className="px-5 py-6 text-center text-muted">Nenhum chamado com este filtro.</td></tr>}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function TicketDetail({ x, runId, openCase, kindLabel }: { x: BacktestRow; runId: string; openCase: Props["openCase"]; kindLabel: (k: string) => string }) {
  if (x.status !== "done") return <p className="text-bad">{x.error || "Sem parecer gravado para este chamado."}</p>;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted">
        {x.grades && Object.entries(x.grades).map(([k, v]) => <span key={k}>{GRADE[k] ?? k}: <b className="text-ink">{v}</b></span>)}
        {x.confidence && <span>confiança: <b className="text-ink">{CONF[x.confidence] ?? x.confidence}</b>{x.confidence_reducers.length ? ` (${x.confidence_reducers.join("; ")})` : ""}</span>}
        <span>{x.n_photos} foto(s) · {x.related_compared} chamado(s) da agência comparado(s)</span>
        {x.checklist_complete === false && <span className="text-warn">checklist incompleto: {x.checklist_missing.join(", ")}</span>}
        <span>{secs(x.duration_s)} · {x.llm_calls} chamada(s){x.cost_brl ? ` · ${brl4(x.cost_brl)}` : ""}</span>
        <button onClick={() => openCase(runId, x.ticket_id)} className="ml-auto flex items-center gap-1 font-medium text-blueprint hover:underline"><ExternalLink size={13} /> abrir parecer</button>
      </div>
      {(x.summary || x.recommendation_reason) && (
        <div className="rounded-lg border border-line bg-sheet p-2.5">
          {x.recommendation_reason && <p><b>Recomendação:</b> {x.recommendation_reason}</p>}
          {x.summary && <p className="mt-1 whitespace-pre-line text-ink/85">{x.summary}</p>}
        </div>
      )}
      {(x.missed_findings.length > 0 || x.extra_findings.length > 0) && (
        <p className="text-[12px]">
          {x.missed_findings.length > 0 && <span className="mr-4 text-bad">Gabarito esperava e não veio: <b>{x.missed_findings.map(kindLabel).join(", ")}</b></span>}
          {x.extra_findings.length > 0 && <span className="text-warn">A mais que o gabarito: <b>{x.extra_findings.map(kindLabel).join(", ")}</b></span>}
        </p>
      )}
      {x.finding_details.length > 0 && (
        <ul className="space-y-1.5">
          {x.finding_details.map((f, i) => (
            <li key={i} className={`rounded-lg border border-line bg-sheet p-2.5 ${f.absorbed_by ? "opacity-60" : ""}`}>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]">
                <b>{f.label}</b>
                <span className="text-muted">{GRADE[f.validation] ?? f.validation} · {SEV[f.severity] ?? f.severity}{f.discount ? ` · −${f.discount}` : ""}{f.extent_label ? ` · ${f.extent_label}` : ""}</span>
                {f.reference && <span className="rounded bg-paper px-1.5">{f.reference}</span>}
                {f.amount_at_issue > 0 && <span className="rounded bg-[#fdf1dc] px-1.5 text-warn">{brl(f.amount_at_issue)}</span>}
                {f.lock && <span className="rounded bg-[#f8e4e2] px-1.5 text-bad">trava</span>}
                {f.absorbed_by && <span className="rounded bg-paper px-1.5 text-muted">absorvido por {kindLabel(f.absorbed_by)}</span>}
                <ExpectedBadge e={f.expected} />
              </div>
              {f.headline && <p className="mt-1 font-medium">{f.headline}</p>}
              {f.description && <p className="mt-0.5 whitespace-pre-line text-ink/85">{f.description}</p>}
              {f.evidence && <p className="mt-0.5 text-[12px] text-muted"><b>Evidência:</b> {f.evidence}</p>}
            </li>
          ))}
        </ul>
      )}
      {x.items.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-line bg-sheet">
          <table className="w-full min-w-[820px] text-[12px]">
            <thead className="text-left text-muted">
              <tr>
                <th className="px-2 py-1.5 font-medium">#</th><th className="px-2 py-1.5 font-medium">Item</th><th className="px-2 py-1.5 text-right font-medium">Qtd.</th>
                <th className="px-2 py-1.5 text-right font-medium">Unitário</th><th className="px-2 py-1.5 text-right font-medium">Referência</th><th className="px-2 py-1.5 text-right font-medium">Diferença</th>
                <th className="px-2 py-1.5 text-right font-medium">Total</th><th className="px-2 py-1.5 text-right font-medium">Em questão</th><th className="px-2 py-1.5 font-medium">Classificação</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {x.items.map((i) => (
                <tr key={i.n} className="border-t border-line/60 align-top">
                  <td className="px-2 py-1">{i.n}</td>
                  <td className="max-w-[300px] px-2 py-1"><div className="line-clamp-2" title={i.description}>{i.description}</div><div className="text-[11px] text-muted">{i.lpu ? `LPU ${i.lpu_code}` : "fora da LPU"}{i.findings.length ? ` · ${i.findings.map(kindLabel).join(", ")}` : ""}</div></td>
                  <td className="px-2 py-1 text-right">{n1(i.quantity)} {i.unit}{i.excess_quantity > 0 && <div className="text-[11px] text-warn">máx. {n1(i.expected_quantity_max)}</div>}</td>
                  <td className="px-2 py-1 text-right">{brl(i.unit_value)}</td>
                  <td className="px-2 py-1 text-right">{i.reference_price !== null ? <>{brl(i.reference_price)}<div className="text-[11px] text-muted">{i.reference_source === "contract" ? "contrato" : "LPU"}</div></> : "—"}</td>
                  <td className={`px-2 py-1 text-right ${i.overprice > 0 ? "text-warn" : ""}`}>{i.overprice_pct !== null ? signed(100 * i.overprice_pct, "%") : "—"}{i.overprice > 0 && <div className="text-[11px]">{brl(i.overprice)}</div>}</td>
                  <td className="px-2 py-1 text-right">{brl(i.total_value)}</td>
                  <td className="px-2 py-1 text-right">{i.amount_at_issue ? brl(i.amount_at_issue) : "—"}</td>
                  <td className="px-2 py-1">{CLASS[i.classification] ?? i.classification}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {x.supplier_message && (
        <details className="text-[12px]"><summary className="cursor-pointer text-muted">Mensagem ao fornecedor</summary><p className="mt-1 whitespace-pre-line">{x.supplier_message}</p></details>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- comparação
function CompareTab({ c, kindLabel }: { c: BacktestComparison; kindLabel: (k: string) => string }) {
  const name = (s: BacktestComparison["a"]) => s.meta.label || s.run_id;
  const metrics: [string, (s: BacktestComparison["a"]) => number | null, (v: number | null) => string, "up" | "down" | null][] = [
    ["Paradas", (s) => s.stops, (v) => (v === null ? "—" : String(v)), null],
    ["Score médio", (s) => s.avg_score, n1, null],
    ["Valor em questão", (s) => s.amount_at_issue, brl, null],
    ["Apontamentos", (s) => s.findings, (v) => (v === null ? "—" : String(v)), null],
    ["Direção × decisão real", (s) => (s.actual.n ? s.actual.direction / s.actual.n : null), (v) => pct(v, 1), "up"],
    ["Deixaria passar (real)", (s) => (s.actual.n ? s.actual.missed_stops : null), (v) => (v === null ? "—" : String(v)), "down"],
    ["Direção × gabarito", (s) => (s.ground_truth.n ? s.ground_truth.direction / s.ground_truth.n : null), (v) => pct(v, 1), "up"],
    ["Recomendação exata × gabarito", (s) => (s.ground_truth.n ? s.ground_truth.exact / s.ground_truth.n : null), (v) => pct(v, 1), "up"],
    ["Custo", (s) => s.cost_brl, brl4, "down"],
    ["Tempo médio por chamado", (s) => s.duration_avg_s, secs, "down"],
  ];
  return (
    <div className="space-y-5">
      <section className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        <Stat label="Chamados em comum" value={c.n_common} sub={c.only_a || c.only_b ? `${c.only_a} só em A · ${c.only_b} só em B` : "mesmos chamados"} />
        <Stat label="Mesma recomendação" value={pct(c.n_common ? c.same_recommendation / c.n_common : null, 1)} sub={`${c.same_recommendation} de ${c.n_common}`} />
        <Stat label="Mesma direção" value={pct(c.n_common ? c.same_direction / c.n_common : null, 1)} sub={`${c.n_common - c.same_direction} trocaram segue × para`} tone={c.n_common - c.same_direction ? "warn" : undefined} />
        <Stat label="Score: B − A" value={signed(c.score_delta_mean)} sub={`variação absoluta média ${n1(c.score_abs_delta_mean)}`} />
        <Stat label="Chamados que mudaram" value={c.changed.length} sub="recomendação, apontamentos ou score (±5)" />
      </section>
      <section className="grid gap-5 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <Card title="Lado a lado" sub="Só os chamados que as duas rodadas analisaram.">
          <div className="-mx-5 overflow-x-auto">
            <table className="w-full text-[13px]">
              <thead className="text-left text-muted">
                <tr><th className="px-5 py-2 font-medium">Indicador</th><th className={`${th} text-right`}>A · {name(c.a)}</th><th className={`${th} text-right`}>B · {name(c.b)}</th><th className="px-5 py-2 text-right font-medium">B − A</th></tr>
              </thead>
              <tbody className="tabular-nums">
                {metrics.map(([label, get, fmt, better]) => {
                  const a = get(c.a), b = get(c.b);
                  const d = a !== null && b !== null ? b - a : null;
                  const good = d === null || Math.abs(d) < 1e-9 || better === null ? null : (d > 0) === (better === "up");
                  return (
                    <tr key={label} className="border-t border-line/60">
                      <td className="px-5 py-1.5">{label}</td><td className="px-2 py-1.5 text-right">{fmt(a)}</td><td className="px-2 py-1.5 text-right font-semibold">{fmt(b)}</td>
                      <td className={`px-5 py-1.5 text-right ${good === null ? "text-muted" : good ? "text-ok" : "text-bad"}`}>{d === null ? "—" : `${d > 0 ? "+" : d < 0 ? "−" : ""}${fmt(Math.abs(d))}`}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-[12px] text-muted">A: {name(c.a)} ({c.a.meta.models && Object.values(c.a.meta.models).filter(Boolean).join(", ")}) · B: {name(c.b)} ({c.b.meta.models && Object.values(c.b.meta.models).filter(Boolean).join(", ")})</p>
        </Card>
        <Card title="Tipos de apontamento: B − A" sub="Chamados com o tipo na rodada B menos na A.">
          {Object.keys(c.kinds_delta).length ? (
            <ul className="space-y-1 text-[13px]">
              {Object.entries(c.kinds_delta).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1])).map(([k, v]) => (
                <li key={k} className="flex justify-between gap-3"><span>{kindLabel(k)}</span><b className={`tabular-nums ${v > 0 ? "text-warn" : "text-blueprint"}`}>{v > 0 ? `+${v}` : v}</b></li>
              ))}
            </ul>
          ) : <p className="text-sm text-muted">Os mesmos tipos nas duas rodadas.</p>}
        </Card>
      </section>
      <Card title="Chamados que mudaram" sub="Recomendação diferente, apontamentos a mais ou a menos, ou score com variação de 5 pontos ou mais.">
        <SimpleTable head={["Chamado", "Categoria", "A", "B", "Score A → B", "Em questão A → B", "Referência"]} empty="Nenhum chamado mudou." left={4}
          rows={c.changed.map((x) => [
            <span><b className="tabular-nums">{x.ticket_id}</b><div className="text-[11px] text-muted">{dmy(x.opened_at)}</div>
              <div className="mt-0.5 flex flex-wrap gap-1 text-[11px]">
                {x.added.map((k) => <span key={k} className="rounded bg-[#fdf1dc] px-1.5 text-warn">+ {kindLabel(k)}</span>)}
                {x.removed.map((k) => <span key={k} className="rounded bg-blueprint-soft px-1.5 text-blueprint">− {kindLabel(k)}</span>)}
              </div></span>,
            x.category_label, <RecTag r={x.recommendation_a} />,
            <span className={x.recommendation_a !== x.recommendation_b ? "font-semibold" : ""}><RecTag r={x.recommendation_b} /></span>,
            `${x.score_a ?? "—"} → ${x.score_b ?? "—"}`, `${brl(x.amount_a)} → ${brl(x.amount_b)}`, <RecTag r={x.reference} />,
          ])} />
      </Card>
    </div>
  );
}

function HistoryList({ history, current, open, resume }: { history: BacktestSummary[]; current: string | null; open: (id: string) => void; resume: (id: string) => void }) {
  return (
    <Card title={<span className="flex items-center gap-2"><History size={16} /> Backtests anteriores</span>} sub="Clique numa rodada para abrir o relatório.">
      <div className="-mx-5 overflow-x-auto">
        <table className="w-full min-w-[760px] text-sm">
          <thead className="text-left text-[13px] text-muted">
            <tr><th className="px-5 py-2 font-medium">Rodada</th><th className="px-3 py-2 font-medium">Configuração</th><th className="px-3 py-2 text-right font-medium">Chamados</th><th className="px-3 py-2 text-right font-medium">Custo</th><th className="px-5 py-2 font-medium">Situação</th></tr>
          </thead>
          <tbody className="tabular-nums">
            {history.map((h) => {
              const o = h.options?.backtest;
              return (
                <tr key={h.id} onClick={() => open(h.id)} className={`cursor-pointer border-t border-line/70 hover:bg-paper/60 ${current === h.id ? "bg-blueprint-soft" : ""}`}>
                  <td className="px-5 py-2"><div className="font-medium">{h.label || h.id}</div><div className="text-[12px] text-muted">{new Date(h.created_at).toLocaleString("pt-BR")}</div></td>
                  <td className="px-3 py-2 text-[12px] text-muted">
                    {h.mode === "api" ? `API${h.batch_mode === "batch" ? " em lote" : ""}` : "simulado"}
                    {o && ` · ${o.chronological ? "ordem de abertura" : "sem ordem"} · ${o.universe === "selection" ? "só o backtest" : "toda a base"}${o.point_in_time ? " · situação na data" : ""}`}
                  </td>
                  <td className="px-3 py-2 text-right">{h.tickets.length}{h.errors && Object.keys(h.errors).length ? <span className="text-bad"> ({Object.keys(h.errors).length} erro)</span> : null}</td>
                  <td className="px-3 py-2 text-right">{h.mode === "api" ? brl4(h.cost_brl) : "—"}</td>
                  <td className="px-5 py-2 text-[12px]">
                    {h.status === "completed" ? "concluída" : h.status === "interrupted" ? (
                      <span className="flex items-center gap-2 text-warn">interrompida
                        <button onClick={(e) => { e.stopPropagation(); resume(h.id); }} className="flex items-center gap-1 font-medium text-blueprint hover:underline">
                          <RotateCcw size={12} /> retomar
                        </button>
                      </span>
                    ) : <span className="flex items-center gap-1 text-blueprint"><Loader2 size={12} className="animate-spin" /> rodando</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

