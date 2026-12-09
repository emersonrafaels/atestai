"""Backtest: reanalisa chamados já encerrados como se o tempo andasse, e resume o que o Atest.AI teria decidido.

A diferença para uma execução comum está em três opções (`BacktestOptions`):

- ordem cronológica: os chamados rodam em ondas por data de abertura, do mais antigo para o mais novo. Um chamado só
  começa depois que todos os abertos antes dele terminaram, como aconteceria na operação;
- base de comparação: a checagem de duplicidade na agência e a de fotos reaproveitadas olham toda a base ou só os
  chamados do backtest (mais o histórico). As duas já ignoram o que foi aberto/enviado DEPOIS do chamado analisado;
- situação na data: "segue aberto" passa a ser decidido pela data de encerramento (quando o chamado tem), e não pela
  situação de hoje; o modelo também lê a situação daquela data, sem saber do futuro.

O relatório (`BacktestReporter`) junta os pareceres da execução com os dados dos chamados:

- por chamado: recomendação, score e notas, confiança, apontamentos com os textos, itens do orçamento conferidos (preço
  de referência, sobrepreço, quantidade acima do esperado), duplicidades, erros contra o gabarito, tempo e custo;
- agregados: distribuição do score, apontamentos por tipo (e contra o gabarito e a decisão real), recortes por
  categoria, esteira, fornecedor e mês, conferência do orçamento, matrizes de confusão e operação (tokens, custo,
  tempo por tarefa do modelo);
- concordância com o gabarito e com a decisão real (coluna "decisão real" da importação em lote).

`compare` põe dois backtests lado a lado (ex.: o mesmo lote com dois modelos). As exportações em Excel e JSON ficam em
`backtest_export.py`.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .analysis import AnalysisScope
from .domain import Assessment, EvaluatedItem, Finding, Recommendation
from .repository import GroundTruth, load_ground_truth, load_ticket

REUSED_PHOTO = "reused_photo"
DUPLICATE = "possible_duplicate_ticket"


class BacktestUniverse(StrEnum):
    """Quais chamados entram na comparação (duplicidade na agência e fotos reaproveitadas)."""

    ALL = "all"  # toda a base (pasta de chamados + histórico)
    SELECTION = "selection"  # só os chamados do backtest + histórico


class BacktestOptions(BaseModel):
    """Configuração de um backtest, escolhida no painel e gravada na execução."""

    chronological: bool = Field(
        True,
        description="roda em ordem de abertura (mais antigo → mais novo), em ondas por dia",
    )
    same_day_parallel: bool = Field(
        True,
        description="na ordem cronológica, os chamados abertos no mesmo dia rodam juntos; False = um de cada vez",
    )
    universe: BacktestUniverse = BacktestUniverse.ALL
    point_in_time: bool = Field(
        True,
        description='"segue aberto" pela data de encerramento (quando conhecida), não pela situação de hoje',
    )

    def scope(self, tickets: list[str]) -> AnalysisScope:
        """Escopo da análise para estes chamados."""
        return AnalysisScope(
            tickets=frozenset(tickets) if self.universe == BacktestUniverse.SELECTION else None,
            point_in_time=self.point_in_time,
        )




RECOMMENDATIONS = [r.value for r in Recommendation]


def _item_ref(reference: str) -> int | None:
    """Número do item quando a referência do apontamento é "item N"."""
    m = re.search(r"\bitem\s+(\d+)", reference or "", re.IGNORECASE)
    return int(m.group(1)) if m else None


# ============================================================================ detalhe por chamado
class FindingDetail(BaseModel):
    """Apontamento de um chamado, com os textos (para ler e exportar)."""

    kind: str
    label: str = Field("", description="nome do tipo na régua")
    validation: str
    severity: str
    discount: int
    headline: str = ""
    description: str = ""
    evidence: str = ""
    reference: str = ""
    amount_at_issue: float = 0.0
    extent_label: str = ""
    lock: bool = False
    absorbed_by: str = Field("", description="tipo que absorveu este (não desconta)")
    item: int | None = Field(None, description="item do orçamento a que o apontamento se refere")
    expected: Literal["yes", "optional", "no"] | None = Field(
        None, description="o gabarito esperava este tipo? (None = chamado sem gabarito)"
    )


class ItemDetail(BaseModel):
    """Item do orçamento depois da conferência, com a diferença para o preço de referência."""

    n: int
    description: str
    unit: str
    lpu: bool
    quantity: float
    unit_value: float
    total_value: float
    classification: str
    reason: str = ""
    lpu_code: str = ""
    reference_price: float | None = Field(None, description="preço de referência usado: contrato, senão LPU")
    reference_source: str = Field("", description="contract | lpu | ''")
    unit_diff: float | None = Field(None, description="valor unitário − referência")
    overprice: float = Field(0.0, description="(valor unitário − referência) × quantidade, quando acima da referência")
    overprice_pct: float | None = Field(None, description="valor unitário acima da referência, em fração")
    expected_quantity_max: float | None = None
    excess_quantity: float = Field(0.0, description="quantidade acima do máximo esperado")
    amount_at_issue: float = 0.0
    findings: list[str] = Field(default_factory=list)


class BacktestRow(BaseModel):
    """Um chamado do backtest, na linha do tempo, com tudo que o parecer disse."""

    ticket_id: str
    opened_at: date | None = None
    closed_at: date | None = None
    branch: str = ""
    workstream: str = ""
    category: str = ""
    category_label: str = ""
    symptom_label: str = ""
    moment: str = ""
    maintenance_type: str = ""
    supplier: str = ""
    quoted_value: float | None = Field(
        None, description="orçado: total da planilha lida (a base do % em questão); sem planilha, o valor do chamado"
    )
    registered_value: float | None = Field(None, description="valor orçado cadastrado no chamado")
    import_batch: str = ""
    external_ref: str = ""
    status: str = Field("done", description="done | error | missing (parecer não gravado)")
    error: str | None = None
    assessment_id: int | None = None
    recommendation: Recommendation | None = None
    recommendation_reason: str = ""
    score: int | None = None
    grades: dict[str, int] | None = None
    confidence: str | None = None
    confidence_reducers: list[str] = Field(default_factory=list)
    amount_at_issue: float = 0.0
    amount_at_issue_pct: float = Field(0.0, description="valor em questão / orçado, em % (0–100)")
    findings: list[str] = Field(default_factory=list, description="tipos que descontaram (sem os absorvidos)")
    finding_details: list[FindingDetail] = Field(default_factory=list)
    items: list[ItemDetail] = Field(default_factory=list)
    overprice: float = Field(0.0, description="soma do sobrepreço dos itens contra a referência")
    checklist_complete: bool | None = None
    checklist_missing: list[str] = Field(default_factory=list)
    n_photos: int = 0
    related_compared: int = 0
    duplicates: list[str] = Field(default_factory=list, description="chamados da agência apontados como possível duplicidade")
    reused_photo: bool = False
    summary: str = ""
    supplier_message: str = ""
    expected: Recommendation | None = Field(None, description="recomendação do gabarito")
    expected_score: int | None = None
    expected_amount_at_issue: float | None = None
    missed_findings: list[str] = Field(default_factory=list, description="tipos que o gabarito esperava e não vieram")
    extra_findings: list[str] = Field(default_factory=list, description="tipos a mais (fora os opcionais do gabarito)")
    actual: Recommendation | None = Field(None, description="decisão real, da importação em lote")
    duration_s: float = 0.0
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_brl: float = 0.0


# ============================================================================ agregados
class MonthRow(BaseModel):
    """Totais de um mês de abertura."""

    month: str  # AAAA-MM
    n: int = 0
    by_recommendation: dict[str, int] = Field(default_factory=dict)
    stops: int = 0
    quoted: float = 0.0
    amount_at_issue: float = 0.0
    avg_score: float | None = None


class Agreement(BaseModel):
    """Concordância do Atest.AI com uma referência (gabarito ou decisão real)."""

    n: int = 0
    exact: int = 0
    direction: int = Field(0, description="acertou se o chamado segue ou para")
    extra_stops: int = Field(0, description="a referência deixou seguir e o Atest.AI parou (retrabalho)")
    missed_stops: int = Field(0, description="a referência parou e o Atest.AI deixou seguir (risco)")
    kappa: float | None = Field(None, description="kappa de Cohen da recomendação exata")
    stop_precision: float | None = Field(None, description="das paradas do Atest.AI, quantas a referência também parou")
    stop_recall: float | None = Field(None, description="das paradas da referência, quantas o Atest.AI pegou")


class Matrix(BaseModel):
    """Matriz de confusão: linhas = referência, colunas = Atest.AI (ordem de `classes`)."""

    classes: list[str] = Field(default_factory=lambda: list(RECOMMENDATIONS))
    counts: list[list[int]] = Field(default_factory=lambda: [[0] * len(RECOMMENDATIONS) for _ in RECOMMENDATIONS])


class ScoreStats(BaseModel):
    """Distribuição do score e das notas."""

    n: int = 0
    mean: float | None = None
    median: float | None = None
    stdev: float | None = None
    p10: float | None = None
    p25: float | None = None
    p75: float | None = None
    p90: float | None = None
    min: int | None = None
    max: int | None = None
    histogram: list[int] = Field(default_factory=lambda: [0] * 10, description="faixas 0–9, 10–19 … 90–100")
    grades: dict[str, float | None] = Field(default_factory=dict, description="média das notas de escopo, orçamento e fotos")
    by_recommendation: dict[str, float] = Field(default_factory=dict, description="score médio por recomendação")
    confidence: dict[str, int] = Field(default_factory=dict)
    confidence_reducers: dict[str, int] = Field(default_factory=dict)
    gt_n: int = 0
    gt_mae: float | None = None
    gt_bias: float | None = Field(None, description="média de (Atest.AI − gabarito); negativo = mais rigoroso")


class KindStats(BaseModel):
    """Um tipo de apontamento no backtest."""

    kind: str
    label: str = ""
    validation: str = ""
    severity: str = ""
    n_findings: int = 0
    n_tickets: int = 0
    share_tickets: float = Field(0.0, description="fração dos chamados analisados com este tipo")
    absorbed: int = 0
    locks: int = 0
    avg_discount: float | None = None
    amount_at_issue: float = 0.0
    actual_n: int = 0
    actual_stopped: int = Field(0, description="chamados com este tipo que a decisão real também parou")
    gt_tp: int = 0
    gt_fp: int = 0
    gt_fn: int = 0
    gt_precision: float | None = None
    gt_recall: float | None = None


class GroupStats(BaseModel):
    """Recorte do backtest (categoria, esteira, fornecedor…)."""

    key: str
    label: str = ""
    n: int = 0
    done: int = 0
    stops: int = 0
    stop_rate: float | None = None
    avg_score: float | None = None
    quoted: float = 0.0
    amount_at_issue: float = 0.0
    findings: int = 0
    top_findings: list[str] = Field(default_factory=list, description="tipos mais frequentes no recorte")
    actual_n: int = 0
    actual_direction: float | None = Field(None, description="concordância de direção com a decisão real")


class QuoteStats(BaseModel):
    """Conferência dos orçamentos: itens, preço contra a referência, quantidades e valor em questão."""

    tickets: int = 0
    items: int = 0
    by_classification: dict[str, int] = Field(default_factory=dict)
    lpu_items: int = 0
    non_lpu_items: int = 0
    items_with_reference: int = 0
    items_above_reference: int = 0
    overprice_total: float = 0.0
    overprice_pct_of_quoted: float | None = None
    items_above_max_quantity: int = 0
    quoted_total: float = 0.0
    amount_at_issue_total: float = 0.0
    amount_at_issue_pct_of_quoted: float | None = None
    tickets_with_amount_at_issue: int = 0
    top_overpriced: list[dict] = Field(default_factory=list, description="itens com maior sobrepreço")
    gt_n: int = 0
    gt_expected_total: float = 0.0
    gt_obtained_total: float = 0.0
    gt_mae: float | None = None
    gt_bias: float | None = None


class TaskStats(BaseModel):
    """Chamadas ao modelo de uma tarefa (escopo, fotos, parecer…)."""

    task: str
    calls: int = 0
    from_cache: int = 0
    models: list[str] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    avg_duration_s: float | None = None
    p95_duration_s: float | None = None


class Operations(BaseModel):
    """Tempo, tokens e custo da rodada."""

    calls: int = 0
    from_cache: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    cost_brl: float = 0.0
    avg_cost_brl: float | None = None
    duration_avg_s: float | None = None
    duration_p50_s: float | None = None
    duration_p95_s: float | None = None
    stage_avg_s: dict[str, float] = Field(default_factory=dict)
    models: list[str] = Field(default_factory=list, description="modelos efetivamente usados (snapshot do provedor)")
    by_task: list[TaskStats] = Field(default_factory=list)
    errors: dict[str, int] = Field(default_factory=dict, description="mensagem de erro (início) → quantidade")


class RunMeta(BaseModel):
    """Identificação da rodada, para comparar modelos e configurações."""

    label: str = ""
    mode: str = ""
    batch_mode: str = ""
    models: dict[str, str] = Field(default_factory=dict)
    signature: str = ""
    rubric_version: str = ""
    prompts_version: str = ""
    phase: int | None = None
    created_at: datetime | None = None
    completed_at: datetime | None = None
    status: str = Field("completed", description="running | completed | interrupted: relatório parcial fora de completed")


class BacktestReport(BaseModel):
    """Resultado completo de um backtest."""

    run_id: str
    meta: RunMeta = Field(default_factory=RunMeta)
    options: BacktestOptions | None = None
    n: int
    done: int
    errors: int
    period: tuple[date, date] | None = None
    by_recommendation: dict[str, int] = Field(default_factory=dict)
    stops: int = 0
    quoted_total: float = 0.0
    amount_at_issue_total: float = 0.0
    duplicates_flagged: int = 0
    reused_photos: int = 0
    cost_brl: float = 0.0
    ground_truth: Agreement = Field(default_factory=Agreement)
    actual_decision: Agreement = Field(default_factory=Agreement)
    matrix_ground_truth: Matrix = Field(default_factory=Matrix)
    matrix_actual: Matrix = Field(default_factory=Matrix)
    score: ScoreStats = Field(default_factory=ScoreStats)
    kinds: list[KindStats] = Field(default_factory=list)
    quote: QuoteStats = Field(default_factory=QuoteStats)
    operations: Operations = Field(default_factory=Operations)
    by_category: list[GroupStats] = Field(default_factory=list)
    by_workstream: list[GroupStats] = Field(default_factory=list)
    by_supplier: list[GroupStats] = Field(default_factory=list)
    months: list[MonthRow] = Field(default_factory=list)
    rows: list[BacktestRow] = Field(default_factory=list)


# ============================================================================ cálculo
def _pct(values: list[float], q: float) -> float | None:
    """Percentil q (0–1) por interpolação linear; None sem valores."""
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 2)


def _mean(values: Iterable[float]) -> float | None:
    v = list(values)
    return round(sum(v) / len(v), 2) if v else None


def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


def _stops(r: Recommendation) -> bool:
    return not r.proceeds


class BacktestReporter:
    """Monta o relatório de um backtest a partir dos pareceres gravados e das pastas dos chamados."""

    def __init__(self, tickets_dir: Path, ground_truth_dir: Path, finding_labels: dict[str, str] | None = None):
        """
        Args:
            tickets_dir: pasta dos chamados (dados que não estão no parecer: datas, lote, decisão real).
            ground_truth_dir: pasta dos gabaritos.
            finding_labels: tipo de apontamento → nome na régua (rubric.finding_types[tipo].description).
        """
        self.tickets_dir = Path(tickets_dir)
        self.ground_truth_dir = Path(ground_truth_dir)
        self.labels = finding_labels or {}

    def build(
        self,
        run_id: str,
        ticket_ids: list[str],
        assessments: list[Assessment],
        errors: dict[str, str] | None = None,
        options: BacktestOptions | None = None,
        meta: RunMeta | None = None,
    ) -> BacktestReport:
        """Relatório do backtest.

        Args:
            run_id: id da execução.
            ticket_ids: chamados da execução (os que falharam ou não terminaram também aparecem).
            assessments: pareceres gravados da execução.
            errors: id → erro, dos chamados que falharam.
            options: configuração do backtest.
            meta: identificação da rodada (modelos, assinatura…); versões da régua e dos prompts vêm dos pareceres.

        Returns:
            Linhas em ordem de abertura e todos os agregados.
        """
        errors = errors or {}
        by_id = {a.ticket_id: a for a in assessments}
        gts = {tid: load_ground_truth(self.ground_truth_dir, tid) for tid in dict.fromkeys(ticket_ids)}
        rows = [self._row(tid, by_id.get(tid), errors.get(tid), gts[tid]) for tid in gts]
        rows.sort(key=lambda r: (r.opened_at or date.max, r.ticket_id))
        done = [r for r in rows if r.recommendation is not None]
        dates = [r.opened_at for r in rows if r.opened_at]
        meta = (meta or RunMeta()).model_copy()
        if assessments:
            meta.rubric_version = meta.rubric_version or assessments[0].rubric_version
            meta.prompts_version = meta.prompts_version or assessments[0].prompts_version
            meta.phase = meta.phase or assessments[0].phase
        return BacktestReport(
            run_id=run_id,
            meta=meta,
            options=options,
            n=len(rows),
            done=len(done),
            errors=sum(r.status == "error" for r in rows),
            period=(min(dates), max(dates)) if dates else None,
            by_recommendation=dict(Counter(r.recommendation.value for r in done)),
            stops=sum(_stops(r.recommendation) for r in done),
            quoted_total=round(sum(r.quoted_value or 0 for r in rows), 2),
            amount_at_issue_total=round(sum(r.amount_at_issue for r in done), 2),
            duplicates_flagged=sum(bool(r.duplicates) for r in done),
            reused_photos=sum(r.reused_photo for r in done),
            cost_brl=round(sum(r.cost_brl for r in done), 4),
            ground_truth=self.agreement(done, "expected"),
            actual_decision=self.agreement(done, "actual"),
            matrix_ground_truth=self._matrix(done, "expected"),
            matrix_actual=self._matrix(done, "actual"),
            score=self._score(done),
            kinds=self._kinds(done, gts),
            quote=self._quote(done),
            operations=self._operations(rows, [by_id[r.ticket_id] for r in done if r.ticket_id in by_id]),
            by_category=self._groups(rows, lambda r: (r.category, r.category_label)),
            by_workstream=self._groups(rows, lambda r: (r.workstream, r.workstream)),
            by_supplier=self._groups(rows, lambda r: (r.supplier, r.supplier)),
            months=self._months(rows),
            rows=rows,
        )

    # ------------------------------------------------------------------ linha
    def _row(self, tid: str, a: Assessment | None, error: str | None, gt: GroundTruth | None) -> BacktestRow:
        row = BacktestRow(ticket_id=tid)
        folder = self.tickets_dir / tid
        if (folder / "ticket.json").exists():
            try:
                t = load_ticket(folder).data
                row = row.model_copy(
                    update={
                        "opened_at": t.dates.opening,
                        "closed_at": t.dates.closing,
                        "branch": t.branch.label,
                        "workstream": t.workstream.value,
                        "category": t.category.value,
                        "category_label": t.category.label,
                        "symptom_label": t.symptom.label,
                        "moment": t.moment.value,
                        "maintenance_type": t.maintenance_type.value,
                        "supplier": t.supplier.name,
                        "quoted_value": t.quoted_value,
                        "registered_value": t.quoted_value,
                        "import_batch": t.import_batch,
                        "external_ref": t.external_ref,
                        "actual": t.actual_decision,
                    }
                )
            except (OSError, ValueError):  # chamado apagado ou ilegível: a linha sai só com o parecer
                pass
        if gt is not None:
            row.expected, row.expected_score = gt.recommendation, gt.score
            row.expected_amount_at_issue = gt.amount_at_issue
        if a is None:
            row.status, row.error = ("error", error) if error else ("missing", None)
            return row
        if not row.category:  # chamado apagado depois da rodada: fica o que o parecer guarda
            row.workstream, row.category, row.category_label = a.workstream.value, a.category.value, a.category.label
            row.symptom_label, row.branch, row.supplier = a.symptom.label, a.branch.label, a.supplier
            row.moment, row.maintenance_type = a.moment.value, a.maintenance_type.value
        kinds = sorted({f.kind for f in a.findings if not f.absorbed_by})
        row.status = "done"
        row.assessment_id = a.record_id
        row.recommendation, row.recommendation_reason = a.recommendation, a.recommendation_reason
        row.score = a.score
        row.grades = a.grades.model_dump() if a.grades else None
        row.confidence = a.confidence.value if a.confidence else None
        row.confidence_reducers = list(a.confidence_reducers)
        row.amount_at_issue, row.amount_at_issue_pct = a.amount_at_issue or 0.0, a.amount_at_issue_pct or 0.0
        row.findings = kinds
        row.finding_details = [self._finding(f, gt) for f in a.findings]
        row.items = [self._item(i) for i in a.items]
        row.overprice = round(sum(i.overprice for i in row.items), 2)
        row.checklist_complete = a.checklist.complete if a.checklist else None
        row.checklist_missing = list(a.checklist.missing) if a.checklist else []
        row.n_photos = len(a.photos)
        row.related_compared = len(a.related.tickets) if a.related else 0
        row.duplicates = [r.ticket_id for r in (a.related.tickets if a.related else []) if r.flagged]
        row.reused_photo = REUSED_PHOTO in {f.kind for f in a.findings}
        row.summary, row.supplier_message = a.summary, a.supplier_message
        if gt is not None:
            wanted, optional = set(gt.findings), set(gt.optional)
            row.missed_findings = sorted(wanted - set(kinds))
            row.extra_findings = sorted(set(kinds) - wanted - optional)
        row.duration_s = a.duration_s
        row.llm_calls = len(a.llm_calls)
        row.input_tokens = sum(c.input_tokens for c in a.llm_calls)
        row.output_tokens = sum(c.output_tokens for c in a.llm_calls)
        row.cost_usd, row.cost_brl = a.cost_usd or 0.0, a.cost_brl or 0.0
        if row.registered_value is None:
            row.registered_value = a.quoted_value
        # Orçado = a mesma base do score (scoring.py): total da planilha lida ou, sem ela, o valor do chamado.
        # Assim o valor em questão (soma dos itens) nunca passa do orçado mostrado.
        row.quoted_value = round(sum(i.total_value for i in a.items), 2) or row.registered_value
        return row

    def _finding(self, f: Finding, gt: GroundTruth | None) -> FindingDetail:
        expected = None
        if gt is not None:
            expected = "yes" if f.kind in gt.findings else "optional" if f.kind in gt.optional else "no"
        return FindingDetail(
            kind=f.kind,
            label=self.labels.get(f.kind, f.kind.replace("_", " ")),
            validation=f.validation.value,
            severity=f.severity.value,
            discount=f.discount,
            headline=f.headline,
            description=f.description,
            evidence=f.evidence,
            reference=f.reference,
            amount_at_issue=f.amount_at_issue,
            extent_label=f.extent_label,
            lock=f.lock,
            absorbed_by=f.absorbed_by,
            item=_item_ref(f.reference),
            expected=expected,
        )

    @staticmethod
    def _item(i: EvaluatedItem) -> ItemDetail:
        ref, source = (i.contract_price, "contract") if i.contract_price is not None else (i.reference_price, "lpu")
        if ref is None:
            source = ""
        diff = round(i.unit_value - ref, 4) if ref is not None else None
        over = round(max(0.0, diff) * i.quantity, 2) if diff is not None else 0.0
        excess = max(0.0, i.quantity - i.expected_quantity_max) if i.expected_quantity_max is not None else 0.0
        return ItemDetail(
            n=i.n,
            description=i.description,
            unit=i.unit,
            lpu=i.lpu,
            quantity=i.quantity,
            unit_value=i.unit_value,
            total_value=i.total_value,
            classification=i.classification.value,
            reason=i.reason,
            lpu_code=i.lpu_code,
            reference_price=ref,
            reference_source=source,
            unit_diff=diff,
            overprice=over,
            overprice_pct=round(diff / ref, 4) if diff is not None and ref else None,
            expected_quantity_max=i.expected_quantity_max,
            excess_quantity=round(excess, 4),
            amount_at_issue=i.amount_at_issue,
            findings=sorted({f.kind for f in i.findings}),
        )

    # ------------------------------------------------------------------ concordância
    @staticmethod
    def agreement(rows: list[BacktestRow], field: str) -> Agreement:
        """Concordância com a referência `field` ("expected" = gabarito, "actual" = decisão real)."""
        out = Agreement()
        pairs: list[tuple[Recommendation, Recommendation]] = []
        for r in rows:
            ref: Recommendation | None = getattr(r, field)
            if ref is None or r.recommendation is None:
                continue
            pairs.append((ref, r.recommendation))
            out.n += 1
            out.exact += ref == r.recommendation
            out.direction += ref.proceeds == r.recommendation.proceeds
            out.extra_stops += ref.proceeds and not r.recommendation.proceeds
            out.missed_stops += not ref.proceeds and r.recommendation.proceeds
        if pairs:
            n = len(pairs)
            ref_c, got_c = Counter(p[0] for p in pairs), Counter(p[1] for p in pairs)
            pe = sum(ref_c[k] * got_c[k] for k in ref_c) / (n * n)
            out.kappa = round((out.exact / n - pe) / (1 - pe), 4) if pe < 1 else None
            both = sum(_stops(a) and _stops(b) for a, b in pairs)
            out.stop_precision = _ratio(both, sum(_stops(b) for _, b in pairs))
            out.stop_recall = _ratio(both, sum(_stops(a) for a, _ in pairs))
        return out

    @staticmethod
    def _matrix(rows: list[BacktestRow], field: str) -> Matrix:
        m = Matrix()
        for r in rows:
            ref: Recommendation | None = getattr(r, field)
            if ref is not None and r.recommendation is not None:
                m.counts[RECOMMENDATIONS.index(ref.value)][RECOMMENDATIONS.index(r.recommendation.value)] += 1
        return m

    # ------------------------------------------------------------------ score
    @staticmethod
    def _score(rows: list[BacktestRow]) -> ScoreStats:
        scored = [(r, float(r.score)) for r in rows if r.score is not None]
        values = [v for _, v in scored]
        out = ScoreStats(n=len(scored))
        if values:
            out.mean, out.median = _mean(values), _pct(values, 0.5)
            out.stdev = round(statistics.stdev(values), 2) if len(values) > 1 else None
            out.p10, out.p25, out.p75, out.p90 = (_pct(values, q) for q in (0.1, 0.25, 0.75, 0.9))
            out.min, out.max = int(min(values)), int(max(values))
            for v in values:
                out.histogram[min(int(v) // 10, 9)] += 1
        for g in ("scope", "quote", "photos"):
            out.grades[g] = _mean(r.grades[g] for r in rows if r.grades and r.grades.get(g) is not None)
        by_rec: dict[str, list[float]] = defaultdict(list)
        for r, v in scored:
            if r.recommendation is not None:
                by_rec[r.recommendation.value].append(v)
        out.by_recommendation = {k: _mean(v) or 0.0 for k, v in by_rec.items()}
        out.confidence = dict(Counter(r.confidence for r in rows if r.confidence))
        out.confidence_reducers = dict(Counter(x for r in rows for x in r.confidence_reducers).most_common())
        pairs = [(v, float(r.expected_score)) for r, v in scored if r.expected_score is not None]
        if pairs:
            out.gt_n = len(pairs)
            out.gt_mae = _mean(abs(a - b) for a, b in pairs)
            out.gt_bias = _mean(a - b for a, b in pairs)
        return out

    # ------------------------------------------------------------------ apontamentos
    def _kinds(self, rows: list[BacktestRow], gts: dict[str, GroundTruth | None]) -> list[KindStats]:
        stats: dict[str, KindStats] = {}

        def get(kind: str) -> KindStats:
            if kind not in stats:
                stats[kind] = KindStats(kind=kind, label=self.labels.get(kind, kind.replace("_", " ")))
            return stats[kind]

        discounts: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            for f in r.finding_details:
                k = get(f.kind)
                k.validation, k.severity = f.validation, f.severity
                k.n_findings += 1
                k.amount_at_issue += f.amount_at_issue
                k.locks += f.lock
                if f.absorbed_by:
                    k.absorbed += 1
                else:
                    discounts[f.kind].append(f.discount)
            for kind in {f.kind for f in r.finding_details}:
                k = get(kind)
                k.n_tickets += 1
                if r.actual is not None:
                    k.actual_n += 1
                    k.actual_stopped += _stops(r.actual)
            gt = gts.get(r.ticket_id)
            if gt is not None:
                got, wanted, optional = set(r.findings), set(gt.findings), set(gt.optional)
                for kind in got & wanted:
                    get(kind).gt_tp += 1
                for kind in got - wanted - optional:
                    get(kind).gt_fp += 1
                for kind in wanted - got:
                    get(kind).gt_fn += 1
        for kind, k in stats.items():
            k.share_tickets = _ratio(k.n_tickets, len(rows)) or 0.0
            k.avg_discount = _mean(discounts[kind])
            k.amount_at_issue = round(k.amount_at_issue, 2)
            k.gt_precision = _ratio(k.gt_tp, k.gt_tp + k.gt_fp)
            k.gt_recall = _ratio(k.gt_tp, k.gt_tp + k.gt_fn)
        return sorted(stats.values(), key=lambda k: (-k.n_tickets, -k.gt_fn, k.kind))

    # ------------------------------------------------------------------ orçamento
    @staticmethod
    def _quote(rows: list[BacktestRow]) -> QuoteStats:
        out = QuoteStats(tickets=len(rows))
        items = [(r, i) for r in rows for i in r.items]
        out.items = len(items)
        out.by_classification = dict(Counter(i.classification for _, i in items))
        out.lpu_items = sum(i.lpu for _, i in items)
        out.non_lpu_items = out.items - out.lpu_items
        out.items_with_reference = sum(i.reference_price is not None for _, i in items)
        out.items_above_reference = sum(i.overprice > 0 for _, i in items)
        out.overprice_total = round(sum(i.overprice for _, i in items), 2)
        out.items_above_max_quantity = sum(i.excess_quantity > 0 for _, i in items)
        out.quoted_total = round(sum(r.quoted_value or 0 for r in rows), 2)
        out.overprice_pct_of_quoted = _ratio(out.overprice_total, out.quoted_total)
        out.amount_at_issue_total = round(sum(r.amount_at_issue for r in rows), 2)
        out.amount_at_issue_pct_of_quoted = _ratio(out.amount_at_issue_total, out.quoted_total)
        out.tickets_with_amount_at_issue = sum(r.amount_at_issue > 0 for r in rows)
        top = sorted((x for x in items if x[1].overprice > 0), key=lambda x: -x[1].overprice)[:15]
        out.top_overpriced = [
            {"ticket_id": r.ticket_id, "item": i.n, "description": i.description, "unit_value": i.unit_value,
             "reference_price": i.reference_price, "quantity": i.quantity, "overprice": i.overprice,
             "overprice_pct": i.overprice_pct}
            for r, i in top
        ]  # fmt: skip
        pairs = [(r.amount_at_issue, r.expected_amount_at_issue) for r in rows if r.expected_amount_at_issue is not None]
        if pairs:
            out.gt_n = len(pairs)
            out.gt_obtained_total = round(sum(a for a, _ in pairs), 2)
            out.gt_expected_total = round(sum(b for _, b in pairs), 2)
            out.gt_mae = _mean(abs(a - b) for a, b in pairs)
            out.gt_bias = _mean(a - b for a, b in pairs)
        return out

    # ------------------------------------------------------------------ operação
    @staticmethod
    def _operations(rows: list[BacktestRow], assessments: list[Assessment]) -> Operations:
        calls = [c for a in assessments for c in a.llm_calls]
        out = Operations(
            calls=len(calls),
            from_cache=sum(c.from_cache for c in calls),
            input_tokens=sum(c.input_tokens for c in calls),
            output_tokens=sum(c.output_tokens for c in calls),
            cache_read_tokens=sum(c.cache_read_tokens for c in calls),
            cost_usd=round(sum(a.cost_usd for a in assessments), 6),
            cost_brl=round(sum(a.cost_brl for a in assessments), 4),
        )
        out.avg_cost_brl = _ratio(out.cost_brl, len(assessments))
        durations = [a.duration_s for a in assessments]
        out.duration_avg_s, out.duration_p50_s, out.duration_p95_s = _mean(durations), _pct(durations, 0.5), _pct(durations, 0.95)
        stages: dict[str, list[float]] = defaultdict(list)
        for a in assessments:
            for k, v in a.stage_durations_s.items():
                stages[k].append(v)
        out.stage_avg_s = {k: _mean(v) or 0.0 for k, v in stages.items()}
        out.models = sorted({c.resolved_model or c.model for c in calls})
        by_task: dict[str, list] = defaultdict(list)
        for c in calls:
            by_task[c.task].append(c)
        for task, cs in sorted(by_task.items()):
            d = [c.duration_s for c in cs if not c.from_cache]
            out.by_task.append(
                TaskStats(
                    task=task,
                    calls=len(cs),
                    from_cache=sum(c.from_cache for c in cs),
                    models=sorted({c.resolved_model or c.model for c in cs}),
                    input_tokens=sum(c.input_tokens for c in cs),
                    output_tokens=sum(c.output_tokens for c in cs),
                    cost_usd=round(sum(c.cost_usd for c in cs), 6),
                    avg_duration_s=_mean(d),
                    p95_duration_s=_pct(d, 0.95),
                )
            )
        out.errors = dict(Counter((r.error or "").split("\n")[0][:120] for r in rows if r.status == "error").most_common())
        return out

    # ------------------------------------------------------------------ recortes
    @staticmethod
    def _groups(rows: list[BacktestRow], key: Callable[[BacktestRow], tuple[str, str]]) -> list[GroupStats]:
        groups: dict[str, GroupStats] = {}
        scores: dict[str, list[float]] = defaultdict(list)
        kinds: dict[str, Counter] = defaultdict(Counter)
        hits: dict[str, int] = defaultdict(int)
        for r in rows:
            k, label = key(r)
            k = k or "(não informado)"
            g = groups.setdefault(k, GroupStats(key=k, label=label or k))
            g.n += 1
            g.quoted += r.quoted_value or 0
            if r.recommendation is None:
                continue
            g.done += 1
            g.stops += _stops(r.recommendation)
            g.amount_at_issue += r.amount_at_issue
            g.findings += len(r.findings)
            kinds[k].update(r.findings)
            if r.score is not None:
                scores[k].append(float(r.score))
            if r.actual is not None:
                g.actual_n += 1
                hits[k] += r.actual.proceeds == r.recommendation.proceeds
        for k, g in groups.items():
            g.stop_rate = _ratio(g.stops, g.done)
            g.avg_score = _mean(scores[k])
            g.quoted, g.amount_at_issue = round(g.quoted, 2), round(g.amount_at_issue, 2)
            g.top_findings = [x for x, _ in kinds[k].most_common(3)]
            g.actual_direction = _ratio(hits[k], g.actual_n)
        return sorted(groups.values(), key=lambda g: (-g.n, g.key))

    @staticmethod
    def _months(rows: list[BacktestRow]) -> list[MonthRow]:
        months: dict[str, MonthRow] = {}
        scores: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            if r.opened_at is None:
                continue
            key = f"{r.opened_at:%Y-%m}"
            m = months.setdefault(key, MonthRow(month=key))
            m.n += 1
            m.quoted += r.quoted_value or 0
            if r.recommendation is not None:
                rec = r.recommendation.value
                m.by_recommendation[rec] = m.by_recommendation.get(rec, 0) + 1
                m.stops += _stops(r.recommendation)
                m.amount_at_issue += r.amount_at_issue
                if r.score is not None:
                    scores[key].append(float(r.score))
        for k, m in months.items():
            m.avg_score = _mean(scores[k])
            m.quoted, m.amount_at_issue = round(m.quoted, 2), round(m.amount_at_issue, 2)
        return [months[k] for k in sorted(months)]


# ============================================================================ comparação entre rodadas
class CompareRow(BaseModel):
    """Chamado presente nas duas rodadas, com o que mudou."""

    ticket_id: str
    opened_at: date | None = None
    category_label: str = ""
    recommendation_a: Recommendation | None = None
    recommendation_b: Recommendation | None = None
    score_a: int | None = None
    score_b: int | None = None
    amount_a: float = 0.0
    amount_b: float = 0.0
    added: list[str] = Field(default_factory=list, description="tipos que só a rodada B apontou")
    removed: list[str] = Field(default_factory=list, description="tipos que só a rodada A apontou")
    reference: Recommendation | None = Field(None, description="decisão real (ou gabarito, sem ela)")


class Side(BaseModel):
    """Uma das rodadas comparadas, restrita aos chamados em comum."""

    run_id: str
    meta: RunMeta
    stops: int = 0
    avg_score: float | None = None
    amount_at_issue: float = 0.0
    findings: int = 0
    cost_brl: float = 0.0
    duration_avg_s: float | None = None
    actual: Agreement = Field(default_factory=Agreement)
    ground_truth: Agreement = Field(default_factory=Agreement)


class BacktestComparison(BaseModel):
    """Duas rodadas de backtest lado a lado (ex.: o mesmo lote com dois modelos)."""

    a: Side
    b: Side
    n_common: int = 0
    only_a: int = 0
    only_b: int = 0
    same_recommendation: int = 0
    same_direction: int = 0
    score_delta_mean: float | None = Field(None, description="média de (B − A)")
    score_abs_delta_mean: float | None = None
    kinds_delta: dict[str, int] = Field(default_factory=dict, description="tipo → chamados em B − chamados em A")
    changed: list[CompareRow] = Field(default_factory=list, description="chamados com recomendação, apontamentos ou score diferentes")


def compare(a: BacktestReport, b: BacktestReport) -> BacktestComparison:
    """Compara dois backtests nos chamados que os dois analisaram (A = referência, B = a nova rodada)."""
    ra = {r.ticket_id: r for r in a.rows if r.recommendation is not None}
    rb = {r.ticket_id: r for r in b.rows if r.recommendation is not None}
    common = sorted(set(ra) & set(rb), key=lambda t: (ra[t].opened_at or date.max, t))

    def side(rep: BacktestReport, rows: list[BacktestRow]) -> Side:
        return Side(
            run_id=rep.run_id,
            meta=rep.meta,
            stops=sum(_stops(r.recommendation) for r in rows if r.recommendation is not None),
            avg_score=_mean(float(r.score) for r in rows if r.score is not None),
            amount_at_issue=round(sum(r.amount_at_issue for r in rows), 2),
            findings=sum(len(r.findings) for r in rows),
            cost_brl=round(sum(r.cost_brl for r in rows), 4),
            duration_avg_s=_mean(r.duration_s for r in rows),
            actual=BacktestReporter.agreement(rows, "actual"),
            ground_truth=BacktestReporter.agreement(rows, "expected"),
        )

    rows_a, rows_b = [ra[t] for t in common], [rb[t] for t in common]
    out = BacktestComparison(
        a=side(a, rows_a), b=side(b, rows_b), n_common=len(common),
        only_a=len(set(ra) - set(rb)), only_b=len(set(rb) - set(ra)),
    )  # fmt: skip
    deltas: list[float] = []
    kinds_a: Counter = Counter()
    kinds_b: Counter = Counter()
    for x, y in zip(rows_a, rows_b, strict=True):
        assert x.recommendation is not None and y.recommendation is not None
        out.same_recommendation += x.recommendation == y.recommendation
        out.same_direction += x.recommendation.proceeds == y.recommendation.proceeds
        kinds_a.update(x.findings)
        kinds_b.update(y.findings)
        delta = (y.score - x.score) if x.score is not None and y.score is not None else None
        if delta is not None:
            deltas.append(delta)
        added, removed = sorted(set(y.findings) - set(x.findings)), sorted(set(x.findings) - set(y.findings))
        if x.recommendation != y.recommendation or added or removed or (delta is not None and abs(delta) >= 5):
            out.changed.append(
                CompareRow(
                    ticket_id=x.ticket_id, opened_at=x.opened_at, category_label=x.category_label,
                    recommendation_a=x.recommendation, recommendation_b=y.recommendation,
                    score_a=x.score, score_b=y.score, amount_a=x.amount_at_issue, amount_b=y.amount_at_issue,
                    added=added, removed=removed, reference=x.actual or x.expected,
                )  # fmt: skip
            )
    out.score_delta_mean = _mean(deltas)
    out.score_abs_delta_mean = _mean(abs(d) for d in deltas)
    out.kinds_delta = {k: kinds_b[k] - kinds_a[k] for k in sorted(set(kinds_a) | set(kinds_b)) if kinds_b[k] != kinds_a[k]}
    return out
