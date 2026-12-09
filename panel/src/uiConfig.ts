import type { AppSettings, UiConfig, ViewName } from "./api";

/** Tudo visível: vale enquanto a configuração não chega e com servidor antigo (sem o campo `ui`). */
export const DEFAULT_UI: UiConfig = {
  default_view: "analysis",
  notice: "",
  sections: { scenarios: true, validation: true, backtest: true, metrics: true, admin: true },
  ticket_tabs: { scope: true, related: true, quote: true, photos: true, documents: true, calls: true },
  run_bar: { provider: true, models: true, send_mode: true, new_ticket: true, batch_import: true },
  ticket_list: { default_dataset: "scenarios", hidden_datasets: [] },
  actions: { export: true, delete_uploaded: true },
  help: { environment_badge: true, api_badge: true, help_menu: true, onboarding: true },
};

/** [ui] da configuração, completada pelo padrão (chave que o servidor não mandou = visível). */
export function uiOf(config: AppSettings | null | undefined): UiConfig {
  const u = config?.ui;
  if (!u) return DEFAULT_UI;
  return {
    ...DEFAULT_UI,
    ...u,
    sections: { ...DEFAULT_UI.sections, ...u.sections },
    ticket_tabs: { ...DEFAULT_UI.ticket_tabs, ...u.ticket_tabs },
    run_bar: { ...DEFAULT_UI.run_bar, ...u.run_bar },
    ticket_list: { ...DEFAULT_UI.ticket_list, ...u.ticket_list },
    actions: { ...DEFAULT_UI.actions, ...u.actions },
    help: { ...DEFAULT_UI.help, ...u.help },
  };
}

/** A seção aparece no topo? A Análise sempre aparece. */
export const viewVisible = (ui: UiConfig, v: ViewName) => v === "analysis" || ui.sections[v];
