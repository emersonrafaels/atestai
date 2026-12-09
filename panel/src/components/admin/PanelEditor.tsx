import { BarChart3, Building2, ClipboardCheck, Cpu, FileSearch, FileText, FlaskConical, Images, Inbox, ListChecks, Lock, Megaphone, Receipt, ScanSearch, Settings, type LucideIcon } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, type Dataset, type UiConfig, type ViewName } from "../../api";
import { viewVisible } from "../../uiConfig";
import { InfoBox } from "../ui/InfoBox";
import { Switch } from "../ui/Switch";
import { Tooltip } from "../ui/Tooltip";

type Group = Exclude<keyof UiConfig, "default_view" | "notice" | "ticket_list">;
type Flag = { group: Group; key: string; label: string; hint: string; icon?: LucideIcon; locked?: string; needs?: [Group, string] };

const VIEWS: { id: ViewName; label: string; icon: LucideIcon }[] = [
  { id: "analysis", label: "Análise", icon: ScanSearch },
  { id: "scenarios", label: "Cenários", icon: ListChecks },
  { id: "validation", label: "Validação", icon: FlaskConical },
  { id: "metrics", label: "Operação", icon: BarChart3 },
  { id: "admin", label: "Configuração", icon: Settings },
];

const SECTIONS: Flag[] = [
  { group: "sections", key: "scenarios", label: "Cenários", icon: ListChecks, hint: "Roteiro dos casos de demonstração e chamados por tipo de problema. Costuma sair em produção." },
  { group: "sections", key: "validation", label: "Validação", icon: FlaskConical, hint: "Rodadas com gabarito e o portão de qualidade." },
  { group: "sections", key: "backtest", label: "Backtest", icon: FlaskConical, hint: "Sub-aba dentro de Validação: reanalisa chamados encerrados e compara com a decisão real.", needs: ["sections", "validation"] },
  { group: "sections", key: "metrics", label: "Operação", icon: BarChart3, hint: "Volume, custo, latência e decisões das pessoas analistas." },
  { group: "sections", key: "admin", label: "Configuração", icon: Settings, hint: "Este portal.", locked: "Só o arquivo config/settings.toml ([ui.sections] admin) esconde a Configuração: pelo portal, ninguém conseguiria voltar atrás." },
];
const TABS: Flag[] = [
  { group: "ticket_tabs", key: "scope", label: "Escopo", icon: FileSearch, hint: "Texto do escopo, o que a IA extraiu e as verificações de clareza e coerência." },
  { group: "ticket_tabs", key: "related", label: "Agência", icon: Building2, hint: "Outros chamados da mesma agência e a chance de ser o mesmo problema." },
  { group: "ticket_tabs", key: "quote", label: "Orçamento", icon: Receipt, hint: "Cada item classificado contra o escopo e a LPU." },
  { group: "ticket_tabs", key: "photos", label: "Fotos", icon: Images, hint: "O que cada foto mostra e sinais de reaproveitamento." },
  { group: "ticket_tabs", key: "documents", label: "Documentos", icon: FileText, hint: "Leitura (OCR) dos documentos anexados." },
  { group: "ticket_tabs", key: "calls", label: "Chamadas ao modelo", icon: Cpu, hint: "Tarefa, modelo, tokens, custo e JSON de cada chamada à IA. Técnica: costuma sair em produção." },
];
const RUN_BAR: Flag[] = [
  { group: "run_bar", key: "provider", label: "Seletor de provedor", hint: "Escondido, vale o provedor de [models] da configuração." },
  { group: "run_bar", key: "models", label: "Escolha dos modelos", hint: "Campos Principal e Rápido. Escondidos, valem os modelos do provedor." },
  { group: "run_bar", key: "send_mode", label: "Síncrono × Lote", hint: "Escondido, vale [batch] kind da configuração." },
  { group: "run_bar", key: "new_ticket", label: "Novo chamado", hint: "Envio de chamados pela tela. Desligado, o servidor também recusa o envio." },
  { group: "run_bar", key: "batch_import", label: "Cadastrar em lote", hint: "Importação por planilha, dentro do Novo chamado. Desligado, o servidor também recusa.", needs: ["run_bar", "new_ticket"] },
];
const ACTIONS: Flag[] = [
  { group: "actions", key: "export", label: "Exportar parecer", hint: "Menu de exportação (PDF, HTML, JSON) no topo do chamado." },
  { group: "actions", key: "delete_uploaded", label: "Apagar chamado enviado", hint: "Lixeira dos chamados enviados pelo painel. Desligado, o servidor também recusa." },
];
const HELP: Flag[] = [
  { group: "help", key: "environment_badge", label: "Selo do ambiente", hint: "Desenvolvimento, Homologação ou Produção, no topo." },
  { group: "help", key: "api_badge", label: "Selo da API", hint: "“API conectada” ou “API sem credencial”, no topo." },
  { group: "help", key: "help_menu", label: "Menu Ajuda", hint: "Boas-vindas, tour guiado, glossário e reexibir dicas." },
  { group: "help", key: "onboarding", label: "Boas-vindas na primeira visita", hint: "Abre sozinho para quem nunca viu. Desligado, continua no menu Ajuda." },
];

const get = (u: UiConfig, g: Group, k: string) => (u[g] as Record<string, boolean>)[k];

/**
 * Configuração › Painel: o que aparece no painel web (seções, abas, barra de execução, lista, ações e ajuda).
 * O padrão vem de [ui] em config/settings.toml, por ambiente; o portal grava só o que difere dele.
 */
export function PanelEditor({ data, base, onChange }: { data: UiConfig; base: UiConfig; onChange: (u: UiConfig) => void }) {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  useEffect(() => { api.datasets().then((d) => setDatasets(d.filter((x) => x.name !== "all"))).catch(() => undefined); }, []);

  const set = (g: Group, k: string, v: boolean) => {
    const next: UiConfig = { ...data, [g]: { ...data[g], [k]: v } };
    // a seção aberta ao entrar não pode sumir: volta para a Análise
    if (g === "sections" && !v && next.default_view === k) next.default_view = "analysis";
    onChange(next);
  };
  const hidden = new Set(data.ticket_list.hidden_datasets);
  const toggleDataset = (name: string, show: boolean) => {
    const h = new Set(hidden);
    if (show) h.delete(name); else h.add(name);
    const default_dataset = !show && data.ticket_list.default_dataset === name ? "all" : data.ticket_list.default_dataset;
    onChange({ ...data, ticket_list: { hidden_datasets: [...h].sort(), default_dataset } });
  };
  // conjunto citado na configuração mas sem chamados nesta máquina: aparece também, para dar para desfazer
  const known = new Set(datasets.map((d) => d.name));
  const extra = [...new Set([...data.ticket_list.hidden_datasets, data.ticket_list.default_dataset])].filter((n) => n && n !== "all" && !known.has(n));
  const allDatasets = [...datasets, ...extra.map((n) => ({ name: n, label: n, n: 0 }))];

  const row = (f: Flag) => {
    const on = get(data, f.group, f.key);
    const fromFile = get(base, f.group, f.key);
    const blocked = f.needs && !get(data, f.needs[0], f.needs[1]);
    return (
      <Row key={`${f.group}.${f.key}`} icon={f.icon} label={f.label} hint={f.hint} changed={on !== fromFile} fileValue={fromFile ? "visível" : "escondido"}
        note={f.locked ? <span className="flex items-center gap-1 text-[12px] text-muted"><Lock size={12} />{f.locked}</span>
          : blocked ? <span className="text-[12px] text-muted">Sem efeito enquanto “{[...SECTIONS, ...RUN_BAR].find((x) => x.group === f.needs![0] && x.key === f.needs![1])?.label}” estiver escondido.</span> : null}>
        <Switch on={on} onChange={(v) => set(f.group, f.key, v)} label={f.label} disabled={!!f.locked} />
      </Row>
    );
  };

  const select = "rounded-md border border-line bg-sheet px-2 py-1.5 text-sm";
  return (
    <div className="space-y-5">
      <InfoBox id="admin-panel" title="De onde vêm estes valores">
        O padrão de cada ambiente fica em <span className="font-mono">config/settings.toml</span>, seção <span className="font-mono">[ui]</span> (ex.: <span className="font-mono">[production.ui.sections] scenarios = false</span>),
        ou numa variável de ambiente como <span className="font-mono">ATEST_UI__SECTIONS__SCENARIOS=false</span>. Aqui você ajusta por cima: o portal guarda <b>só o que mudou</b>, e o resto continua seguindo o arquivo.
        Esconder não apaga nada. Quem estiver com o painel aberto vê a mudança ao recarregar a página.
      </InfoBox>

      <Preview ui={data} />

      <Card title="Ao entrar" sub="O que a pessoa vê primeiro ao abrir o painel.">
        <Row label="Seção aberta ao entrar" hint="Se ela estiver escondida, abre a Análise." changed={data.default_view !== base.default_view} fileValue={VIEWS.find((v) => v.id === base.default_view)?.label ?? base.default_view}>
          <select value={data.default_view} onChange={(e) => onChange({ ...data, default_view: e.target.value as ViewName })} className={select} aria-label="Seção aberta ao entrar">
            {VIEWS.filter((v) => viewVisible(data, v.id)).map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
          </select>
        </Row>
        <Row label="Conjunto aberto na lista" hint="Conjunto de chamados selecionado na Análise ao entrar. Escondido ou sem chamados, abre Todos."
          changed={data.ticket_list.default_dataset !== base.ticket_list.default_dataset} fileValue={base.ticket_list.default_dataset === "all" ? "Todos" : base.ticket_list.default_dataset}>
          <select value={data.ticket_list.default_dataset} onChange={(e) => onChange({ ...data, ticket_list: { ...data.ticket_list, default_dataset: e.target.value } })} className={select} aria-label="Conjunto aberto na lista">
            <option value="all">Todos</option>
            {allDatasets.filter((d) => !hidden.has(d.name)).map((d) => <option key={d.name} value={d.name}>{d.label.split(" (")[0]}</option>)}
          </select>
        </Row>
        <Row icon={Megaphone} label="Aviso no topo" hint="Faixa fixa abaixo do cabeçalho, para todos. Vazio, não aparece." changed={data.notice !== base.notice} fileValue={base.notice ? `“${base.notice}”` : "vazio"}>
          <input value={data.notice} maxLength={300} onChange={(e) => onChange({ ...data, notice: e.target.value })} placeholder="Ex.: Homologação: use só chamados de teste"
            className="w-72 rounded-md border border-line px-2.5 py-1.5 text-sm outline-none focus:border-blueprint" aria-label="Aviso no topo" />
        </Row>
      </Card>

      <Card title="Seções do topo" sub="A Análise sempre aparece.">{SECTIONS.map(row)}</Card>

      <Card title="Abas do chamado" sub="Entrada do chamado e Parecer sempre aparecem. Um apontamento que levaria a uma aba escondida deixa de ser clicável.">
        <Row icon={Inbox} label="Entrada do chamado" hint="O que chegou do Salesforce: escopo, orçamento e anexos." note={<span className="flex items-center gap-1 text-[12px] text-muted"><Lock size={12} />Sempre visível.</span>}><Switch on onChange={() => undefined} label="Entrada do chamado" disabled /></Row>
        <Row icon={ClipboardCheck} label="Parecer" hint="Checklist, recomendação, score, apontamentos e a decisão." note={<span className="flex items-center gap-1 text-[12px] text-muted"><Lock size={12} />Sempre visível.</span>}><Switch on onChange={() => undefined} label="Parecer" disabled /></Row>
        {TABS.map(row)}
      </Card>

      <Card title="Conjuntos de chamados" sub="Conjuntos escondidos somem da lista da Análise, dos Cenários e do seletor de conjunto. Os chamados continuam nas pastas e no banco.">
        {!allDatasets.length && <p className="px-5 py-3 text-sm text-muted">Carregando os conjuntos…</p>}
        {allDatasets.map((d) => {
          const show = !hidden.has(d.name);
          const fromFile = !base.ticket_list.hidden_datasets.includes(d.name);
          return (
            <Row key={d.name} label={d.label.split(" (")[0]} hint={`${d.n} chamado${d.n === 1 ? "" : "s"} · código ${d.name}`} changed={show !== fromFile} fileValue={fromFile ? "visível" : "escondido"}>
              <Switch on={show} onChange={(v) => toggleDataset(d.name, v)} label={`Mostrar o conjunto ${d.label}`} />
            </Row>
          );
        })}
      </Card>

      <Card title="Barra de execução" sub="Na Análise e na Operação, acima da lista de chamados.">{RUN_BAR.map(row)}</Card>
      <Card title="Ações no chamado">{ACTIONS.map(row)}</Card>
      <Card title="Cabeçalho e ajuda">{HELP.map(row)}</Card>
    </div>
  );
}

function Card({ title, sub, children }: { title: string; sub?: string; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-sheet">
      <header className="border-b border-line px-5 py-3">
        <h3 className="font-semibold">{title}</h3>
        {sub && <p className="text-[13px] text-muted">{sub}</p>}
      </header>
      <div className="divide-y divide-line/70">{children}</div>
    </section>
  );
}

function Row({ icon: Icon, label, hint, changed, fileValue, note, children }: {
  icon?: LucideIcon; label: string; hint: string; changed?: boolean; fileValue?: string; note?: ReactNode; children: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 px-5 py-3">
      <div className="min-w-56 flex-1">
        <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
          {Icon && <Icon size={15} className="shrink-0 text-muted" aria-hidden />}{label}
          {changed && (
            <Tooltip content={`No arquivo de configuração: ${fileValue}. Salve para gravar; “Restaurar padrão” volta ao arquivo.`}>
              <span className="cursor-help rounded bg-blueprint-soft px-1.5 text-[11px] font-semibold text-blueprint">alterado no portal</span>
            </Tooltip>
          )}
        </div>
        <p className="text-[13px] text-muted">{hint}</p>
        {note}
      </div>
      {children}
    </div>
  );
}

/** Miniatura do topo do painel e das abas do chamado, como vão ficar. */
function Preview({ ui }: { ui: UiConfig }) {
  const tabs: [string, boolean][] = [
    ["Entrada", true], ["Parecer", true], ["Escopo", ui.ticket_tabs.scope], ["Agência", ui.ticket_tabs.related], ["Orçamento", ui.ticket_tabs.quote],
    ["Fotos", ui.ticket_tabs.photos], ["Documentos", ui.ticket_tabs.documents], ["Chamadas", ui.ticket_tabs.calls],
  ];
  return (
    <section aria-label="Prévia" className="rounded-xl border border-line bg-paper/60 p-4">
      <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted">Prévia</p>
      <div className="overflow-hidden rounded-lg border border-line bg-sheet shadow-sm">
        <div className="flex flex-wrap items-center gap-3 px-3 py-2">
          <span className="largo text-[15px] font-extrabold text-blueprint">Atest.AI</span>
          <div className="flex flex-wrap rounded-lg bg-paper p-0.5 text-[12px]">
            {VIEWS.filter((v) => viewVisible(ui, v.id)).map((v) => (
              <span key={v.id} className={`flex items-center gap-1 rounded-md px-2 py-0.5 ${v.id === ui.default_view ? "bg-sheet font-semibold text-blueprint shadow-sm" : "text-muted"}`}>
                <v.icon size={12} aria-hidden />{v.label}
              </span>
            ))}
          </div>
          <span className="ml-auto flex items-center gap-1.5 text-[11px]">
            {ui.help.environment_badge && <span className="rounded-full bg-[#fdf1dc] px-2 py-0.5 font-semibold text-warn">Ambiente</span>}
            {ui.help.api_badge && <span className="rounded-full bg-[#e3f2ea] px-2 py-0.5 font-semibold text-ok">API</span>}
            {ui.help.help_menu && <span className="rounded-md border border-line px-2 py-0.5 text-muted">Ajuda</span>}
          </span>
        </div>
        {ui.notice.trim() && <div className="flex items-center justify-center gap-1.5 border-t border-blueprint/20 bg-blueprint-soft px-3 py-1 text-[11px] font-medium text-blueprint"><Megaphone size={11} />{ui.notice}</div>}
        <div className="flex flex-wrap items-center gap-2 border-t border-line/70 bg-paper/50 px-3 py-1.5 text-[11px] text-muted">
          {ui.run_bar.provider && <span className="rounded border border-line bg-sheet px-1.5">Provedor</span>}
          {ui.run_bar.send_mode && <span className="rounded border border-line bg-sheet px-1.5">Síncrono · Lote</span>}
          {ui.run_bar.models && <span className="rounded border border-line bg-sheet px-1.5">Modelos</span>}
          <span className="ml-auto flex gap-1.5">
            {ui.run_bar.new_ticket && <span className="rounded border border-line bg-sheet px-1.5">+ Novo chamado</span>}
            <span className="rounded bg-blueprint px-1.5 font-semibold text-white">Analisar</span>
          </span>
        </div>
        <div className="flex flex-wrap gap-x-3 gap-y-1 border-t border-line/70 px-3 pt-2 text-[11px]">
          {tabs.filter(([, on]) => on).map(([t], i) => <span key={t} className={`border-b-2 pb-1 ${i === 1 ? "border-blueprint font-semibold text-blueprint" : "border-transparent text-muted"}`}>{t}</span>)}
        </div>
      </div>
    </section>
  );
}
