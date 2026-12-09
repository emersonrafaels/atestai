import { AlertTriangle, CheckCircle2, ExternalLink, FileUp, Loader2, Plus, Save, Send, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { adminApi, contractPdfUrl, type Contract, type ContractCoverage, type ContractPrice, type Option } from "../../api";
import { brl } from "../../format";
import { InfoBox } from "../ui/InfoBox";
import { Tooltip } from "../ui/Tooltip";

const KIND = { service: "Serviço", part: "Peça", labor: "Mão de obra" } as const;
const COVERED = { included: "Incluído", excluded: "Excluído", limited: "Com limite" } as const;
const COVERED_TONE = { included: "text-ok", excluded: "text-muted", limited: "text-warn" } as const;
const input = "w-full rounded-md border border-line bg-sheet px-2 py-1 text-sm outline-none focus:border-blueprint";
const fmtDate = (d: string | null) => (d ? d.split("-").reverse().join("/") : "—");

/**
 * Contratos dos fornecedores: o PDF é lido uma vez pelo modelo, a pessoa revisa coberturas e preços e publica.
 * Só a versão publicada vale na análise; editar uma publicada cria um rascunho novo (a anterior fica para os pareceres).
 */
export function ContractsEditor({ categories }: { categories: Required<Option>[] }) {
  const [list, setList] = useState<Contract[] | null>(null);
  const [sel, setSel] = useState<Contract | null>(null);
  const [draft, setDraft] = useState<Contract | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"api" | "simulated">("api");
  const file = useRef<HTMLInputElement>(null);

  const load = useCallback(async (focus?: string) => {
    const all = await adminApi.contracts();
    setList(all);
    const pick = all.find((c) => c.id === focus) ?? null;
    if (focus !== undefined) { setSel(pick); setDraft(pick && structuredClone(pick)); }
  }, []);
  useEffect(() => { load().catch((e) => setError((e as Error).message)); }, [load]);

  // a versão mais nova de cada contrato, com as anteriores contadas
  const groups = useMemo(() => {
    const m = new Map<string, Contract[]>();
    for (const c of list ?? []) m.set(c.key, [...(m.get(c.key) ?? []), c]);
    return [...m.values()];
  }, [list]);
  const catLabel = useMemo(() => Object.fromEntries(categories.map((c) => [c.value, c.label])), [categories]);
  const dirty = !!sel && !!draft && JSON.stringify(sel) !== JSON.stringify(draft);

  const run = async (label: string, f: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try { await f(); } catch (e) { setError((e as Error).message); } finally { setBusy(null); }
  };
  const upload = (f: File) => run("upload", async () => { const c = await adminApi.uploadContract(f, mode); await load(c.id); });
  const save = () => run("save", async () => { const c = await adminApi.saveContract(draft!); await load(c.id); });
  const publish = () => run("publish", async () => {
    let c = draft!;
    if (dirty) c = await adminApi.saveContract(c);
    await adminApi.publishContract(c.id);
    await load(c.id);
  });
  const remove = () => {
    if (!window.confirm("Apagar este rascunho?")) return;
    run("delete", async () => { await adminApi.deleteContract(draft!.id); setSel(null); setDraft(null); await load(); });
  };
  const choose = (c: Contract) => {
    if (dirty && !window.confirm("Há alterações não salvas neste contrato. Descartar?")) return;
    setSel(c);
    setDraft(structuredClone(c));
  };

  if (!list) return error ? <p className="text-bad">{error}</p> : <Loader2 className="animate-spin text-muted" />;
  return (
    <div className="space-y-4">
      <InfoBox id="admin-contracts">
        Envie o <b>PDF do contrato</b>: o modelo extrai o objeto, a vigência, o que está <b>incluído</b>, <b>excluído</b> ou <b>com limite</b> e os preços contratados,
        sempre com a cláusula e a página. Revise e <b>publique</b>: a análise usa o contrato publicado do fornecedor (CNPJ ou nome) para a categoria do chamado,
        vigente na abertura.
      </InfoBox>
      {error && <p className="flex items-center gap-1.5 rounded-lg bg-[#fbefed] px-3 py-2 text-sm text-bad"><AlertTriangle size={15} /> {error}</p>}
      <div className="grid gap-4 xl:grid-cols-[300px_1fr]">
        {/* lista */}
        <aside className="space-y-3">
          <div className="rounded-xl border border-line bg-sheet p-3">
            <input ref={file} type="file" accept="application/pdf" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) upload(f); }} />
            <button onClick={() => file.current?.click()} disabled={!!busy}
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-blueprint px-3 py-2 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-60">
              {busy === "upload" ? <><Loader2 size={16} className="animate-spin" /> Lendo o contrato…</> : <><FileUp size={16} /> Novo contrato (PDF)</>}
            </button>
            <label className="mt-2 flex items-center justify-between gap-2 text-[12px] text-muted">
              Leitura do PDF
              <select value={mode} onChange={(e) => setMode(e.target.value as "api" | "simulated")} className="rounded border border-line bg-sheet px-1.5 py-0.5">
                <option value="api">pelo modelo (API)</option>
                <option value="simulated">simulada (rascunho vazio)</option>
              </select>
            </label>
          </div>
          {!groups.length && <p className="rounded-xl border border-dashed border-line bg-sheet p-6 text-center text-sm text-muted">Nenhum contrato cadastrado.</p>}
          <ul className="space-y-2">
            {groups.map((g) => {
              const head = g[0];
              const live = g.find((c) => c.status === "published");
              return (
                <li key={head.key}>
                  <div className="rounded-xl border border-line bg-sheet">
                    {g.map((c, i) => (
                      <button key={c.id} onClick={() => choose(c)}
                        className={`block w-full px-3 py-2 text-left text-sm transition-colors ${i ? "border-t border-line/60 text-[12px]" : ""} ${draft?.id === c.id ? "bg-blueprint-soft" : "hover:bg-paper/60"}`}>
                        {i === 0 && <div className="truncate font-semibold">{c.supplier_name || "(fornecedor a preencher)"}</div>}
                        <div className="flex items-center justify-between gap-2 text-[12px] text-muted">
                          <span className="truncate">{c.version || c.id.split(".").pop()}{i === 0 && c.categories.length > 0 && ` · ${c.categories.map((x) => catLabel[x] ?? x).join(", ")}`}</span>
                          <span className={`shrink-0 rounded px-1.5 font-semibold ${c.status === "published" ? (c.id === live?.id ? "bg-[#e3f2ea] text-ok" : "bg-paper text-muted") : "bg-[#f8eedb] text-warn"}`}>
                            {c.status === "draft" ? "rascunho" : c.id === live?.id ? "em uso" : "anterior"}
                          </span>
                        </div>
                      </button>
                    ))}
                  </div>
                </li>
              );
            })}
          </ul>
        </aside>

        {/* revisão */}
        {draft ? (
          <section className="min-w-0 space-y-4 rounded-xl border border-line bg-sheet p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm text-muted">
                {draft.status === "published" ? <>Publicado{draft.published_at && ` em ${new Date(draft.published_at).toLocaleString("pt-BR")}`}. Salvar cria um rascunho novo.</> : "Rascunho: ainda não vale na análise."}
                {draft.pdf_sha && <> · <a href={contractPdfUrl(draft.pdf_sha)} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-blueprint hover:underline">{draft.pdf_name || "PDF"} <ExternalLink size={12} /></a></>}
              </div>
              <div className="flex gap-2">
                {draft.status === "draft" && <button onClick={remove} disabled={!!busy} className="flex items-center gap-1 rounded-md border border-line px-2.5 py-1.5 text-sm text-muted hover:border-bad hover:text-bad"><Trash2 size={14} /> Apagar</button>}
                <button onClick={save} disabled={!dirty || !!busy} className="flex items-center gap-1 rounded-md border border-line px-2.5 py-1.5 text-sm font-medium disabled:opacity-50">{busy === "save" ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />} Salvar</button>
                {(draft.status === "draft" || dirty) && (
                  <button onClick={publish} disabled={!!busy} className="flex items-center gap-1 rounded-md bg-blueprint px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-60">{busy === "publish" ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />} Publicar</button>
                )}
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="Fornecedor"><input className={input} value={draft.supplier_name} onChange={(e) => setDraft({ ...draft, supplier_name: e.target.value })} /></Field>
              <Field label="CNPJ"><input className={input} value={draft.supplier_cnpj} onChange={(e) => setDraft({ ...draft, supplier_cnpj: e.target.value })} placeholder="só o nome, se vazio" /></Field>
              <Field label="Início da vigência"><input type="date" className={input} value={draft.valid_from ?? ""} onChange={(e) => setDraft({ ...draft, valid_from: e.target.value || null })} /></Field>
              <Field label="Fim da vigência"><input type="date" className={input} value={draft.valid_to ?? ""} onChange={(e) => setDraft({ ...draft, valid_to: e.target.value || null })} /></Field>
              <Field label="Contrato / aditivo" wide><input className={input} value={draft.version} onChange={(e) => setDraft({ ...draft, version: e.target.value })} /></Field>
              <Field label="Categorias (produto)" wide>
                <Categories value={draft.categories} options={categories} onChange={(v) => setDraft({ ...draft, categories: v })} />
              </Field>
              <Field label="Objeto do contrato" full><textarea rows={2} className={input} value={draft.object} onChange={(e) => setDraft({ ...draft, object: e.target.value })} /></Field>
            </div>

            <Coverages rows={draft.coverages} sha={draft.pdf_sha} onChange={(v) => setDraft({ ...draft, coverages: v })} />
            <Prices rows={draft.prices} sha={draft.pdf_sha} onChange={(v) => setDraft({ ...draft, prices: v })} />
            <p className="text-[12px] text-muted">Vigência atual: {fmtDate(draft.valid_from)} a {fmtDate(draft.valid_to)}{draft.author && ` · ${draft.status === "published" ? "publicado" : "editado"} por ${draft.author}`}</p>
          </section>
        ) : (
          <p className="flex items-center justify-center rounded-xl border border-dashed border-line bg-sheet p-10 text-sm text-muted">Escolha um contrato na lista ou envie um PDF.</p>
        )}
      </div>
    </div>
  );
}

function Field({ label, children, wide, full }: { label: string; children: React.ReactNode; wide?: boolean; full?: boolean }) {
  return (
    <label className={`block text-[12px] font-medium text-muted ${full ? "sm:col-span-2 lg:col-span-4" : wide ? "sm:col-span-2" : ""}`}>
      <span className="mb-1 block">{label}</span>
      {children}
    </label>
  );
}

function Categories({ value, options, onChange }: { value: string[]; options: Required<Option>[]; onChange: (v: string[]) => void }) {
  const label = (v: string) => options.find((o) => o.value === v)?.label ?? v;
  const free = options.filter((o) => o.enabled && !value.includes(o.value));
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-line bg-sheet px-2 py-1">
      {value.map((v) => (
        <span key={v} className="flex items-center gap-1 rounded bg-blueprint-soft px-1.5 py-0.5 text-[12px] text-blueprint">
          {label(v)}
          <button type="button" onClick={() => onChange(value.filter((x) => x !== v))} aria-label={`Tirar ${label(v)}`}><X size={12} /></button>
        </span>
      ))}
      <select value="" onChange={(e) => e.target.value && onChange([...value, e.target.value])} className="min-w-0 flex-1 bg-transparent text-[12px] text-ink outline-none">
        <option value="">+ categoria</option>
        {free.map((o) => <option key={o.value} value={o.value}>{o.label} ({o.workstreams.join(", ") || "todas"})</option>)}
      </select>
    </div>
  );
}

/** Fonte de uma linha: cláusula, página (link para o PDF) e o aviso de "conferir" quando o trecho não foi achado. */
function Source({ clause, page, excerpt, check, sha }: { clause: string; page: number; excerpt: string; check: boolean; sha: string }) {
  return (
    <span className="flex items-center gap-1.5 text-[12px] text-muted">
      {check ? (
        <Tooltip content="O trecho não foi achado no texto do PDF: confira na página antes de publicar."><AlertTriangle size={13} className="text-warn" /></Tooltip>
      ) : excerpt ? (
        <Tooltip content={<>“{excerpt}”</>}><CheckCircle2 size={13} className="text-ok" /></Tooltip>
      ) : null}
      {sha && page > 0 ? <a href={contractPdfUrl(sha, page)} target="_blank" rel="noreferrer" className="text-blueprint hover:underline">p. {page}</a> : page > 0 ? `p. ${page}` : ""}
      {clause && <span>cl. {clause}</span>}
    </span>
  );
}

function Coverages({ rows, sha, onChange }: { rows: ContractCoverage[]; sha: string; onChange: (v: ContractCoverage[]) => void }) {
  const set = (i: number, patch: Partial<ContractCoverage>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const add = () => onChange([...rows, { what: "", kind: "service", covered: "included", limit: "", clause: "", page: 0, excerpt: "", check: false }]);
  return (
    <div>
      <h4 className="mb-1.5 flex items-center justify-between text-sm font-semibold">
        Coberturas ({rows.length})
        <button onClick={add} className="flex items-center gap-1 text-[13px] font-medium text-blueprint hover:underline"><Plus size={14} /> cobertura</button>
      </h4>
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full min-w-[760px] text-sm">
          <thead className="bg-paper/60 text-left text-[12px] text-muted"><tr><th className="px-2 py-1.5 font-medium">O quê</th><th className="px-2 font-medium">Tipo</th><th className="px-2 font-medium">No contrato</th><th className="px-2 font-medium">Limite</th><th className="px-2 font-medium">Cláusula</th><th className="px-2 font-medium">Pág.</th><th className="px-2 font-medium">Fonte</th><th /></tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className={`border-t border-line/70 align-top ${r.check ? "bg-[#fdf8ee]" : ""}`}>
                <td className="px-2 py-1"><input className={input} value={r.what} onChange={(e) => set(i, { what: e.target.value })} /></td>
                <td className="px-2 py-1"><select className={input} value={r.kind} onChange={(e) => set(i, { kind: e.target.value as ContractCoverage["kind"] })}>{Object.entries(KIND).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></td>
                <td className="px-2 py-1"><select className={`${input} font-medium ${COVERED_TONE[r.covered]}`} value={r.covered} onChange={(e) => set(i, { covered: e.target.value as ContractCoverage["covered"] })}>{Object.entries(COVERED).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></td>
                <td className="px-2 py-1"><input className={input} value={r.limit} disabled={r.covered !== "limited"} onChange={(e) => set(i, { limit: e.target.value })} /></td>
                <td className="w-20 px-2 py-1"><input className={input} value={r.clause} onChange={(e) => set(i, { clause: e.target.value })} /></td>
                <td className="w-16 px-2 py-1"><input type="number" min={0} className={input} value={r.page || ""} onChange={(e) => set(i, { page: Number(e.target.value) || 0, check: false })} /></td>
                <td className="px-2 py-1.5"><Source {...r} sha={sha} /></td>
                <td className="px-1 py-1"><button onClick={() => onChange(rows.filter((_, j) => j !== i))} aria-label="Tirar cobertura" className="rounded p-1 text-muted hover:text-bad"><Trash2 size={14} /></button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="p-4 text-center text-[13px] text-muted">Nenhuma cobertura. Sem coberturas, a análise só confere o objeto e os preços.</p>}
      </div>
    </div>
  );
}

function Prices({ rows, sha, onChange }: { rows: ContractPrice[]; sha: string; onChange: (v: ContractPrice[]) => void }) {
  const set = (i: number, patch: Partial<ContractPrice>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const add = () => onChange([...rows, { description: "", unit: "un", price: 0, clause: "", page: 0, excerpt: "", check: false }]);
  return (
    <div>
      <h4 className="mb-1.5 flex items-center justify-between text-sm font-semibold">
        Preços contratados ({rows.length})
        <button onClick={add} className="flex items-center gap-1 text-[13px] font-medium text-blueprint hover:underline"><Plus size={14} /> preço</button>
      </h4>
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full min-w-[640px] text-sm">
          <thead className="bg-paper/60 text-left text-[12px] text-muted"><tr><th className="px-2 py-1.5 font-medium">Serviço ou peça</th><th className="px-2 font-medium">Unidade</th><th className="px-2 font-medium">Preço (R$)</th><th className="px-2 font-medium">Cláusula</th><th className="px-2 font-medium">Pág.</th><th className="px-2 font-medium">Fonte</th><th /></tr></thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className={`border-t border-line/70 ${r.check ? "bg-[#fdf8ee]" : ""}`}>
                <td className="px-2 py-1"><input className={input} value={r.description} onChange={(e) => set(i, { description: e.target.value })} /></td>
                <td className="w-24 px-2 py-1"><input className={input} value={r.unit} onChange={(e) => set(i, { unit: e.target.value })} /></td>
                <td className="w-32 px-2 py-1">
                  <Tooltip content={brl(r.price)}><input type="number" min={0} step="0.01" className={`${input} text-right tabular-nums`} value={r.price} onChange={(e) => set(i, { price: Number(e.target.value) || 0 })} /></Tooltip>
                </td>
                <td className="w-20 px-2 py-1"><input className={input} value={r.clause} onChange={(e) => set(i, { clause: e.target.value })} /></td>
                <td className="w-16 px-2 py-1"><input type="number" min={0} className={input} value={r.page || ""} onChange={(e) => set(i, { page: Number(e.target.value) || 0, check: false })} /></td>
                <td className="px-2 py-1.5"><Source {...r} sha={sha} /></td>
                <td className="px-1 py-1"><button onClick={() => onChange(rows.filter((_, j) => j !== i))} aria-label="Tirar preço" className="rounded p-1 text-muted hover:text-bad"><Trash2 size={14} /></button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="p-4 text-center text-[13px] text-muted">Nenhum preço contratado: a LPU segue como referência.</p>}
      </div>
    </div>
  );
}
