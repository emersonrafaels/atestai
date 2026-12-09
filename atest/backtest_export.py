"""Exportação do backtest: Excel com uma aba por recorte (para análise em planilha/BI) e JSON completo.

Abas do Excel:
    Resumo · Chamados · Apontamentos · Itens do orçamento · Tipos de apontamento · Por categoria · Por esteira ·
    Por fornecedor · Por mês · Matrizes · Operação · Chamadas ao modelo · (Comparação, quando pedida)

O JSON leva o relatório inteiro (mesmo conteúdo da tela) e os pareceres completos, sem o corpo das respostas do modelo.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .backtest import BacktestComparison, BacktestReport, GroupStats
from .domain import CONFIDENCE_PT, SEVERITY_PT, Assessment, Recommendation

BRL = '"R$" #,##0.00'
BRL4 = '"R$" #,##0.0000'
USD = '"US$" #,##0.0000'
PCT = "0.0%"
INT = "#,##0"
DEC = "#,##0.00"
DATE = "dd/mm/yyyy"
DATETIME = "dd/mm/yyyy hh:mm"
MAX_CELL = 32_000  # limite do Excel por célula: 32.767 caracteres

HEADER_FILL = PatternFill("solid", fgColor="1D44A0")
SECTION_FILL = PatternFill("solid", fgColor="E8EEF9")
CLASSIFICATION_PT = {"compliant": "conforme", "out_of_scope": "fora do escopo", "to_justify": "a justificar"}
VALIDATION_PT = {"scope": "escopo", "quote": "orçamento", "photos": "fotos"}
EXPECTED_PT = {"yes": "esperado", "optional": "opcional", "no": "não esperado"}
MODE_PT = {"api": "API", "simulated": "simulado"}


def rec(r: Recommendation | str | None) -> str:
    return Recommendation(r).label if r else ""


def yes(v: bool | None) -> str:
    return "" if v is None else "sim" if v else "não"


def _clean(v: Any) -> Any:
    if isinstance(v, str):
        return v[:MAX_CELL]
    if isinstance(v, list | tuple | set):
        return "; ".join(str(x) for x in v)[:MAX_CELL]
    return v


# ============================================================================ planilha
class Sheet:
    """Aba com cabeçalho, formatos por coluna, filtro, painel congelado e larguras."""

    def __init__(self, wb: Workbook, title: str, columns: Sequence[tuple[str, str | None, int]]):
        """
        Args:
            columns: (cabeçalho, formato numérico ou None, largura).
        """
        self.ws: Worksheet = wb.create_sheet(title)
        self.columns = columns
        self.ws.append([c[0] for c in columns])
        for i, (_, _, width) in enumerate(columns, start=1):
            cell = self.ws.cell(1, i)
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), HEADER_FILL
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            self.ws.column_dimensions[get_column_letter(i)].width = width
        self.ws.freeze_panes = "A2"

    def add(self, values: Sequence[Any]) -> None:
        self.ws.append([_clean(v) for v in values])
        row = self.ws.max_row
        for i, (_, fmt, _) in enumerate(self.columns, start=1):
            if fmt:
                self.ws.cell(row, i).number_format = fmt

    def rows(self, rows: Iterable[Sequence[Any]]) -> Sheet:
        for r in rows:
            self.add(r)
        if self.ws.max_row > 1:
            self.ws.auto_filter.ref = f"A1:{get_column_letter(len(self.columns))}{self.ws.max_row}"
        return self


def _summary(wb: Workbook, r: BacktestReport, comparison: BacktestComparison | None) -> None:
    ws = wb.active
    ws.title = "Resumo"
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 46, 60

    def section(title: str) -> None:
        ws.append([])
        ws.append([title])
        c = ws.cell(ws.max_row, 1)
        c.font, c.fill = Font(bold=True), SECTION_FILL
        ws.cell(ws.max_row, 2).fill = SECTION_FILL

    def line(label: str, value: Any, fmt: str | None = None) -> None:
        ws.append([label, _clean(value)])
        if fmt:
            ws.cell(ws.max_row, 2).number_format = fmt
        ws.cell(ws.max_row, 2).alignment = Alignment(horizontal="left")

    m, o, s, q, ops = r.meta, r.options, r.score, r.quote, r.operations
    ws.append([f"Backtest {m.label or r.run_id}"])
    ws.cell(1, 1).font = Font(bold=True, size=14)
    section("Rodada")
    line("Id da execução", r.run_id)
    line("Início", m.created_at, DATETIME)
    line("Fim", m.completed_at, DATETIME)
    line("Modo", f"{MODE_PT.get(m.mode, m.mode)}{' em lote' if m.batch_mode == 'batch' else ''}")
    line("Modelo principal", m.models.get("main", ""))
    line("Modelo rápido", m.models.get("fast", ""))
    line("Modelos efetivamente usados", ", ".join(ops.models))
    line("Assinatura da configuração", m.signature)
    line("Versão da régua / dos prompts", f"{m.rubric_version} / {m.prompts_version}")
    line("Fase da régua", m.phase)
    if o:
        line("Ordem", ("abertura, mesmo dia em paralelo" if o.same_day_parallel else "abertura, um a um") if o.chronological else "sem ordem")
        line("Base de comparação", "só os chamados do backtest + histórico" if o.universe == "selection" else "toda a base")
        line("Situação na data (encerramento)", yes(o.point_in_time))
    if r.period:
        line("Aberturas de", r.period[0], DATE)
        line("Aberturas até", r.period[1], DATE)

    section("Resultado")
    line("Chamados", r.n, INT)
    line("Analisados", r.done, INT)
    line("Com erro", r.errors, INT)
    for k, v in sorted(r.by_recommendation.items(), key=lambda x: -x[1]):
        line(f"Recomendação: {rec(k)}", v, INT)
    line("Parariam (não seguem direto)", r.stops, INT)
    line("Taxa de parada", r.stops / r.done if r.done else None, PCT)
    line("Possíveis duplicidades (chamados)", r.duplicates_flagged, INT)
    line("Fotos reaproveitadas (chamados)", r.reused_photos, INT)

    section("Score")
    line("Média", s.mean, DEC)
    line("Mediana", s.median, DEC)
    line("Desvio padrão", s.stdev, DEC)
    line("P10 / P25 / P75 / P90", f"{s.p10} / {s.p25} / {s.p75} / {s.p90}")
    line("Mínimo / máximo", f"{s.min} / {s.max}")
    for g, label in (("scope", "escopo"), ("quote", "orçamento"), ("photos", "fotos")):
        line(f"Nota média de {label}", s.grades.get(g), DEC)
    for k, v in s.by_recommendation.items():
        line(f"Score médio: {rec(k)}", v, DEC)
    for k, v in s.confidence.items():
        line(f"Confiança {CONFIDENCE_PT.get(k, k)}", v, INT)
    for i, n in enumerate(s.histogram):
        line(f"Score {i * 10}–{i * 10 + 9 if i < 9 else 100}", n, INT)

    section("Orçamento")
    line("Valor orçado", q.quoted_total, BRL)
    line("Valor em questão apontado", q.amount_at_issue_total, BRL)
    line("Valor em questão / orçado", q.amount_at_issue_pct_of_quoted, PCT)
    line("Chamados com valor em questão", q.tickets_with_amount_at_issue, INT)
    line("Itens conferidos", q.items, INT)
    for k, v in q.by_classification.items():
        line(f"Itens {CLASSIFICATION_PT.get(k, k)}", v, INT)
    line("Itens LPU / fora da LPU", f"{q.lpu_items} / {q.non_lpu_items}")
    line("Itens com preço de referência", q.items_with_reference, INT)
    line("Itens acima da referência", q.items_above_reference, INT)
    line("Sobrepreço contra a referência", q.overprice_total, BRL)
    line("Sobrepreço / orçado", q.overprice_pct_of_quoted, PCT)
    line("Itens com quantidade acima do esperado", q.items_above_max_quantity, INT)

    for title, a in (("Atest.AI × decisão real", r.actual_decision), ("Atest.AI × gabarito", r.ground_truth)):
        section(title)
        line("Chamados com referência", a.n, INT)
        if a.n:
            line("Mesma direção (segue × para)", a.direction / a.n, PCT)
            line("Mesma recomendação", a.exact / a.n, PCT)
            line("Kappa de Cohen", a.kappa, "0.00")
            line("Precisão das paradas", a.stop_precision, PCT)
            line("Cobertura das paradas (recall)", a.stop_recall, PCT)
            line("Deixaria passar (referência parou)", a.missed_stops, INT)
            line("Pararia à toa (referência seguiu)", a.extra_stops, INT)
    if s.gt_n:
        line("Erro médio do score (gabarito)", s.gt_mae, DEC)
        line("Viés do score (Atest.AI − gabarito)", s.gt_bias, DEC)
    if q.gt_n:
        line("Valor em questão esperado (gabarito)", q.gt_expected_total, BRL)
        line("Valor em questão obtido", q.gt_obtained_total, BRL)
        line("Erro médio do valor em questão", q.gt_mae, BRL)
        line("Viés do valor em questão", q.gt_bias, BRL)

    section("Operação")
    line("Custo total", ops.cost_brl, BRL4)
    line("Custo total (US$)", ops.cost_usd, USD)
    line("Custo médio por chamado", ops.avg_cost_brl, BRL4)
    line("Tempo médio por chamado (s)", ops.duration_avg_s, DEC)
    line("Tempo p50 / p95 (s)", f"{ops.duration_p50_s} / {ops.duration_p95_s}")
    line("Chamadas ao modelo (do cache)", f"{ops.calls} ({ops.from_cache})")
    line("Tokens de entrada / saída", f"{ops.input_tokens:,} / {ops.output_tokens:,}".replace(",", "."))
    for err, n in ops.errors.items():
        line(f"Erro: {err}", n, INT)

    if comparison:
        c = comparison
        section(f"Comparação com {c.a.meta.label or c.a.run_id}")
        line("Chamados em comum", c.n_common, INT)
        line("Mesma recomendação", c.same_recommendation / c.n_common if c.n_common else None, PCT)
        line("Mesma direção", c.same_direction / c.n_common if c.n_common else None, PCT)
        line("Variação média do score (esta − outra)", c.score_delta_mean, DEC)
        line("Variação absoluta média do score", c.score_abs_delta_mean, DEC)
        line("Chamados que mudaram (aba Comparação)", len(c.changed), INT)

        def pair(label: str, a: Any, b: Any, fmt: str) -> None:
            ws.append([label, _clean(a), _clean(b)])
            for col in (2, 3):
                ws.cell(ws.max_row, col).number_format = fmt
                ws.cell(ws.max_row, col).alignment = Alignment(horizontal="left")

        ws.column_dimensions["C"].width = max(ws.column_dimensions["C"].width or 0, 40)
        ws.append(["Lado a lado (chamados em comum)", f"A: {c.a.meta.label or c.a.run_id}", f"B (esta): {c.b.meta.label or c.b.run_id}"])
        for col in (1, 2, 3):
            ws.cell(ws.max_row, col).font = Font(bold=True)
        pair("Modelos", ", ".join(v for v in c.a.meta.models.values() if v), ", ".join(v for v in c.b.meta.models.values() if v), "@")
        pair("Paradas", c.a.stops, c.b.stops, INT)
        pair("Score médio", c.a.avg_score, c.b.avg_score, DEC)
        pair("Valor em questão", c.a.amount_at_issue, c.b.amount_at_issue, BRL)
        pair("Apontamentos (tipos por chamado, somados)", c.a.findings, c.b.findings, INT)
        for name, ga, gb in (("decisão real", c.a.actual, c.b.actual), ("gabarito", c.a.ground_truth, c.b.ground_truth)):
            if ga.n or gb.n:
                pair(f"Mesma direção da {name}", ga.direction / ga.n if ga.n else None, gb.direction / gb.n if gb.n else None, PCT)
                pair(f"Mesma recomendação da {name}", ga.exact / ga.n if ga.n else None, gb.exact / gb.n if gb.n else None, PCT)
                pair(f"Deixaria passar ({name})", ga.missed_stops, gb.missed_stops, INT)
                pair(f"Pararia à toa ({name})", ga.extra_stops, gb.extra_stops, INT)
        pair("Custo", c.a.cost_brl, c.b.cost_brl, BRL4)
        pair("Tempo médio por chamado (s)", c.a.duration_avg_s, c.b.duration_avg_s, DEC)
        names = {k.kind: k.label for k in r.kinds}
        for k, v in c.kinds_delta.items():
            line(f"{names.get(k, k)}: chamados em B − A", v, INT)


def _group_sheet(wb: Workbook, title: str, groups: list[GroupStats], labels: dict[str, str]) -> None:
    Sheet(wb, title, [
        ("Recorte", None, 34), ("Chamados", INT, 10), ("Analisados", INT, 11), ("Paradas", INT, 10), ("Taxa de parada", PCT, 13),
        ("Score médio", DEC, 12), ("Valor orçado", BRL, 16), ("Valor em questão", BRL, 16), ("Apontamentos", INT, 13),
        ("Tipos mais frequentes", None, 50), ("Com decisão real", INT, 14), ("Mesma direção da decisão real", PCT, 18),
    ]).rows(
        [g.label, g.n, g.done, g.stops, g.stop_rate, g.avg_score, g.quoted, g.amount_at_issue, g.findings,
         [labels.get(k, k) for k in g.top_findings], g.actual_n, g.actual_direction]
        for g in groups
    )  # fmt: skip


def to_xlsx(
    r: BacktestReport,
    assessments: list[Assessment],
    labels: dict[str, str],
    comparison: BacktestComparison | None = None,
) -> bytes:
    """Excel do backtest.

    Args:
        r: relatório do backtest.
        assessments: pareceres da rodada (para as chamadas ao modelo).
        labels: tipo de apontamento → nome na régua.
        comparison: comparação com outra rodada (esta = B), que vira a aba Comparação.
    """
    wb = Workbook()
    _summary(wb, r, comparison)
    lab = lambda ks: [labels.get(k, k) for k in ks]  # noqa: E731

    Sheet(wb, "Chamados", [
        ("Abertura", DATE, 11), ("Encerramento", DATE, 12), ("Chamado", None, 11), ("Referência", None, 14), ("Lote", None, 18),
        ("Esteira", None, 8), ("Categoria", None, 20), ("Sintoma", None, 22), ("Etapa", None, 10), ("Tipo", None, 10),
        ("Agência", None, 28), ("Fornecedor", None, 28), ("Valor orçado (planilha)", BRL, 14), ("Valor do chamado", BRL, 14),
        ("Situação", None, 10),
        ("Recomendação", None, 22), ("Motivo da recomendação", None, 50), ("Score", INT, 7), ("Nota escopo", INT, 8),
        ("Nota orçamento", INT, 9), ("Nota fotos", INT, 8), ("Confiança", None, 9), ("Redutores de confiança", None, 26),
        ("Valor em questão", BRL, 14), ("% em questão", PCT, 10), ("Sobrepreço dos itens", BRL, 14), ("Nº de tipos", INT, 8),
        ("Tipos de apontamento", None, 40), ("Apontamentos (manchetes)", None, 70), ("Checklist completo", None, 10),
        ("Faltando no checklist", None, 26), ("Fotos analisadas", INT, 8), ("Chamados da agência comparados", INT, 10),
        ("Possível duplicidade com", None, 18), ("Foto reaproveitada", None, 10), ("Decisão real", None, 20),
        ("Mesma direção da decisão real", None, 12), ("Gabarito", None, 20), ("Igual ao gabarito", None, 10),
        ("Score do gabarito", INT, 9), ("Erro do score", INT, 9), ("Valor em questão do gabarito", BRL, 14),
        ("Erro do valor em questão", BRL, 14), ("Faltaram (gabarito)", None, 30), ("A mais (gabarito)", None, 30),
        ("Resumo do parecer", None, 70), ("Mensagem ao fornecedor", None, 60), ("Duração (s)", DEC, 9),
        ("Chamadas ao modelo", INT, 9), ("Tokens de entrada", INT, 11), ("Tokens de saída", INT, 10), ("Custo", BRL4, 11),
        ("Erro da análise", None, 40), ("Id do parecer", INT, 9),
    ]).rows(
        [x.opened_at, x.closed_at, x.ticket_id, x.external_ref, x.import_batch, x.workstream, x.category_label,
         x.symptom_label, "orçamento" if x.moment == "quote" else "atestação" if x.moment else "",
         {"corrective": "corretiva", "preventive": "preventiva"}.get(x.maintenance_type, x.maintenance_type),
         x.branch, x.supplier, x.quoted_value, x.registered_value, {"done": "analisado", "error": "erro", "missing": "sem parecer"}[x.status],
         rec(x.recommendation), x.recommendation_reason, x.score,
         x.grades and x.grades.get("scope"), x.grades and x.grades.get("quote"), x.grades and x.grades.get("photos"),
         CONFIDENCE_PT.get(x.confidence or "", x.confidence), x.confidence_reducers,
         x.amount_at_issue, x.amount_at_issue_pct / 100,
         x.overprice, len(x.findings), lab(x.findings),
         "\n".join(f"• {f.headline or f.description}" for f in x.finding_details if not f.absorbed_by),
         yes(x.checklist_complete), x.checklist_missing, x.n_photos, x.related_compared, x.duplicates, yes(x.reused_photo),
         rec(x.actual), yes(x.actual.proceeds == x.recommendation.proceeds) if x.actual and x.recommendation else "",
         rec(x.expected), yes(x.expected == x.recommendation) if x.expected and x.recommendation else "",
         x.expected_score, (x.score - x.expected_score) if x.score is not None and x.expected_score is not None else None,
         x.expected_amount_at_issue,
         (x.amount_at_issue - x.expected_amount_at_issue) if x.expected_amount_at_issue is not None and x.recommendation else None,
         lab(x.missed_findings), lab(x.extra_findings), x.summary, x.supplier_message, x.duration_s, x.llm_calls,
         x.input_tokens, x.output_tokens, x.cost_brl, x.error, x.assessment_id]
        for x in r.rows
    )  # fmt: skip

    Sheet(wb, "Apontamentos", [
        ("Chamado", None, 11), ("Abertura", DATE, 11), ("Categoria", None, 20), ("Agência", None, 26), ("Recomendação", None, 20),
        ("Score", INT, 7), ("Tipo", None, 26), ("Nome do tipo", None, 34), ("Validação", None, 11), ("Severidade", None, 10),
        ("Desconto", INT, 9), ("Trava", None, 7), ("Absorvido por", None, 18), ("Item", INT, 6), ("Valor em questão", BRL, 14),
        ("Abrangência", None, 20), ("Manchete", None, 60), ("Descrição", None, 80), ("Evidência", None, 60),
        ("Referência", None, 22), ("Gabarito", None, 12), ("Decisão real", None, 20),
    ]).rows(
        [x.ticket_id, x.opened_at, x.category_label, x.branch, rec(x.recommendation), x.score, f.kind, f.label,
         VALIDATION_PT.get(f.validation, f.validation), SEVERITY_PT.get(f.severity, f.severity), f.discount, yes(f.lock),
         f.absorbed_by, f.item, f.amount_at_issue, f.extent_label, f.headline, f.description, f.evidence, f.reference,
         EXPECTED_PT.get(f.expected or "", ""), rec(x.actual)]
        for x in r.rows for f in x.finding_details
    )  # fmt: skip

    Sheet(wb, "Itens do orçamento", [
        ("Chamado", None, 11), ("Categoria", None, 20), ("Recomendação", None, 20), ("Item", INT, 6), ("Descrição", None, 50),
        ("Unidade", None, 8), ("LPU", None, 6), ("Quantidade", DEC, 10), ("Valor unitário", BRL, 13), ("Valor total", BRL, 13),
        ("Classificação", None, 14), ("Motivo", None, 60), ("Código LPU", None, 12), ("Preço de referência", BRL, 13),
        ("Origem da referência", None, 10), ("Diferença unitária", BRL, 13), ("Sobrepreço", BRL, 13), ("Sobrepreço %", PCT, 11),
        ("Quantidade máx. esperada", DEC, 12), ("Quantidade em excesso", DEC, 12), ("Valor em questão", BRL, 13),
        ("Apontamentos do item", None, 40),
    ]).rows(
        [x.ticket_id, x.category_label, rec(x.recommendation), i.n, i.description, i.unit, yes(i.lpu), i.quantity,
         i.unit_value, i.total_value, CLASSIFICATION_PT.get(i.classification, i.classification), i.reason, i.lpu_code,
         i.reference_price, {"contract": "contrato", "lpu": "LPU"}.get(i.reference_source, ""), i.unit_diff, i.overprice,
         i.overprice_pct, i.expected_quantity_max, i.excess_quantity, i.amount_at_issue, lab(i.findings)]
        for x in r.rows for i in x.items
    )  # fmt: skip

    Sheet(wb, "Tipos de apontamento", [
        ("Tipo", None, 26), ("Nome", None, 36), ("Validação", None, 11), ("Severidade", None, 10), ("Apontamentos", INT, 12),
        ("Chamados", INT, 10), ("% dos chamados", PCT, 12), ("Absorvidos", INT, 10), ("Travas", INT, 8), ("Desconto médio", DEC, 12),
        ("Valor em questão", BRL, 15), ("Com decisão real", INT, 12), ("Decisão real parou", INT, 12),
        ("% que a decisão real parou", PCT, 14), ("Gabarito: VP", INT, 10), ("Gabarito: FP", INT, 10), ("Gabarito: FN", INT, 10),
        ("Precisão (gabarito)", PCT, 12), ("Cobertura (gabarito)", PCT, 12),
    ]).rows(
        [k.kind, k.label, VALIDATION_PT.get(k.validation, k.validation), SEVERITY_PT.get(k.severity, k.severity), k.n_findings,
         k.n_tickets, k.share_tickets, k.absorbed, k.locks, k.avg_discount, k.amount_at_issue, k.actual_n, k.actual_stopped,
         k.actual_stopped / k.actual_n if k.actual_n else None, k.gt_tp, k.gt_fp, k.gt_fn, k.gt_precision, k.gt_recall]
        for k in r.kinds
    )  # fmt: skip

    _group_sheet(wb, "Por categoria", r.by_category, labels)
    _group_sheet(wb, "Por esteira", r.by_workstream, labels)
    _group_sheet(wb, "Por fornecedor", r.by_supplier, labels)
    Sheet(wb, "Por mês", [
        ("Mês", None, 10), ("Chamados", INT, 10), ("Paradas", INT, 10), ("Score médio", DEC, 12), ("Valor orçado", BRL, 16),
        ("Valor em questão", BRL, 16), *[(rec(k), INT, 14) for k in Recommendation],
    ]).rows(
        [m.month, m.n, m.stops, m.avg_score, m.quoted, m.amount_at_issue, *[m.by_recommendation.get(k.value, 0) for k in Recommendation]]
        for m in r.months
    )  # fmt: skip

    ws = wb.create_sheet("Matrizes")
    matrices = (
        ("Decisão real (linhas) × Atest.AI (colunas)", r.matrix_actual),
        ("Gabarito (linhas) × Atest.AI (colunas)", r.matrix_ground_truth),
    )
    for title, mat in matrices:
        ws.append([title])
        ws.cell(ws.max_row, 1).font = Font(bold=True)
        ws.append(["", *[rec(c) for c in mat.classes], "Total"])
        for i, c in enumerate(mat.classes):
            ws.append([rec(c), *mat.counts[i], sum(mat.counts[i])])
        ws.append([])
    ws.column_dimensions["A"].width = 34
    for i in range(2, 10):
        ws.column_dimensions[get_column_letter(i)].width = 16

    ops = r.operations
    Sheet(wb, "Operação", [
        ("Tarefa", None, 22), ("Chamadas", INT, 10), ("Do cache", INT, 9), ("Modelos", None, 40), ("Tokens de entrada", INT, 14),
        ("Tokens de saída", INT, 13), ("Custo (US$)", USD, 12), ("Tempo médio (s)", DEC, 12), ("Tempo p95 (s)", DEC, 12),
    ]).rows(
        [t.task, t.calls, t.from_cache, t.models, t.input_tokens, t.output_tokens, t.cost_usd, t.avg_duration_s, t.p95_duration_s]
        for t in ops.by_task
    )  # fmt: skip
    Sheet(wb, "Chamadas ao modelo", [
        ("Chamado", None, 11), ("Tarefa", None, 22), ("Provedor", None, 10), ("Modelo", None, 30), ("Snapshot", None, 30),
        ("Versão do prompt", None, 12), ("Início", DATETIME, 16), ("Duração (s)", DEC, 10), ("Tokens de entrada", INT, 12),
        ("Tokens de saída", INT, 11), ("Cache lido", INT, 10), ("Custo (US$)", USD, 12), ("Do cache", None, 8), ("Via lote", None, 8),
    ]).rows(
        [a.ticket_id, c.task, c.provider, c.model, c.resolved_model, c.prompt_version, c.start.replace(tzinfo=None),
         c.duration_s, c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cost_usd, yes(c.from_cache), yes(c.via_batch)]
        for a in sorted(assessments, key=lambda a: a.ticket_id) for c in a.llm_calls
    )  # fmt: skip

    if comparison:
        c = comparison
        Sheet(wb, "Comparação", [
            ("Chamado", None, 11), ("Abertura", DATE, 11), ("Categoria", None, 20),
            (f"Recomendação ({c.a.meta.label or c.a.run_id})", None, 24), (f"Recomendação ({c.b.meta.label or c.b.run_id})", None, 24),
            ("Score A", INT, 8), ("Score B", INT, 8), ("Variação do score", INT, 10), ("Valor em questão A", BRL, 14),
            ("Valor em questão B", BRL, 14), ("Só em B", None, 36), ("Só em A", None, 36), ("Referência", None, 20),
        ]).rows(
            [x.ticket_id, x.opened_at, x.category_label, rec(x.recommendation_a), rec(x.recommendation_b), x.score_a, x.score_b,
             (x.score_b - x.score_a) if x.score_a is not None and x.score_b is not None else None, x.amount_a, x.amount_b,
             lab(x.added), lab(x.removed), rec(x.reference)]
            for x in c.changed
        )  # fmt: skip

    for ws in wb.worksheets:  # textos longos legíveis sem esticar as linhas do Excel demais
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str) and len(cell.value) > 60:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_json(r: BacktestReport, assessments: list[Assessment], comparison: BacktestComparison | None = None) -> bytes:
    """JSON do backtest: relatório inteiro e pareceres completos (sem o corpo das respostas do modelo)."""
    payload = {
        "format": "atest.backtest/1",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "report": r.model_dump(mode="json"),
        "comparison": comparison.model_dump(mode="json") if comparison else None,
        "assessments": [
            a.model_dump(mode="json", exclude={"llm_calls": {"__all__": {"response"}}})
            for a in sorted(assessments, key=lambda a: a.ticket_id)
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=1, default=_default).encode("utf-8")


def _default(v: Any) -> Any:
    if isinstance(v, date | datetime):
        return v.isoformat()
    raise TypeError(type(v))
