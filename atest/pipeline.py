"""Orquestrador do Atest.AI: checklist → escopo → chamados da agência → orçamento → fotos → documentos (OCR) → categoria e
solução → score → parecer.

O orquestrador não conhece regra de negócio: ele roda as etapas (`AnalysisStage`) em ordem sobre um
`AnalysisContext`, mede o tempo de cada uma, avisa o progresso e monta o `Assessment` final. Trocar, remover ou
acrescentar uma etapa é passar outra lista em `stages`.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from .analysis import AnalysisContext, AnalysisScope, AnalysisStage
from .assessment import AssessmentStage
from .checklist import ChecklistStage
from .coherence import CoherenceStage
from .config import Settings
from .contracts import ContractStage
from .costs import CostCalculator
from .documents import DocumentStage
from .domain import Assessment, Stage
from .llm import LlmClient, LlmSession
from .observability import context, event, timed_stage
from .photos import PhotoIndex, PhotoStage
from .quote import QuoteStage
from .related import RelatedTicketsStage
from .repository import LoadedTicket, References
from .scope import ScopeStage
from .score import ScoreCalculator
from .scoring import ScoringStage

OnProgress = Callable[[str, Stage], None]


class Orchestrator:
    """Analisa um chamado de ponta a ponta e devolve o parecer.

    Attributes:
        cfg: configuração do ambiente.
        references: LPU, régua e checklists usados pelas etapas.
        client: cliente de LLM (provedor síncrono, lote ou simulado), compartilhado por todos os chamados.
        scorer: régua aplicada (apontamentos → notas, score, confiança e recomendação).
        costs: conversão de tokens em US$ e R$.
        stages: etapas executadas em ordem sobre o `AnalysisContext` de cada chamado.
    """

    def __init__(
        self,
        cfg: Settings,
        references: References,
        client: LlmClient,
        photo_index: PhotoIndex | None = None,
        stages: Sequence[AnalysisStage] | None = None,
        scope: AnalysisScope | None = None,
    ):
        """
        Args:
            cfg: configuração do ambiente.
            references: referências (LPU, régua, checklists) da configuração.
            client: cliente de LLM usado pelas sessões de cada chamado.
            photo_index: índice de fotos de outros chamados, para detectar reaproveitamento. Só é usado na Fase 2
                da régua ([pipeline.phase] >= 2); na Fase 1 é ignorado.
            stages: etapas a executar, em ordem; None usa `default_stages`.
            scope: o que a comparação com outros chamados enxerga (backtest); None = toda a base, situação atual.
        """
        self.cfg = cfg
        self.references = references
        self.client = client
        # Régua padrão: as etapas criam os apontamentos com ela; a etapa de score aplica a régua da esteira depois.
        self.scorer = ScoreCalculator(references.rubric)
        self.costs = CostCalculator(cfg)
        # Reaproveitamento de fotos é da Fase 2 da régua: na Fase 1 o índice é descartado mesmo se vier pronto.
        index = photo_index if cfg.pipeline.phase >= 2 else None
        self.scope = scope or AnalysisScope()
        self.stages = list(stages) if stages is not None else self.default_stages(index)

    def default_stages(self, photo_index: PhotoIndex | None) -> list[AnalysisStage]:
        """As etapas do deck, na ordem, com a comparação com os chamados da agência depois do escopo e a leitura dos
        documentos depois das fotos.

        Args:
            photo_index: índice de fotos repassado à etapa de fotos (None desliga a checagem de reaproveitamento).

        Returns:
            Checklist → escopo → chamados da agência → orçamento → contrato do fornecedor → fotos → documentos → categoria e solução → score →
            parecer.
        """
        args = (self.cfg, self.references, self.scorer)
        return [
            ChecklistStage(*args),
            ScopeStage(*args),
            RelatedTicketsStage(*args, scope=self.scope),
            QuoteStage(*args),
            ContractStage(*args),
            PhotoStage(*args, index=photo_index),
            DocumentStage(*args),
            CoherenceStage(*args),
            ScoringStage(*args),
            AssessmentStage(*args),
        ]

    def analyze(
        self,
        ticket: LoadedTicket,
        on_progress: OnProgress | None = None,
        run_id: str | None = None,
    ) -> Assessment:
        """Roda todas as etapas sobre o chamado (ou até uma etapa encerrar a análise).

        Cada etapa lê e completa o mesmo `AnalysisContext` (`ctx`); o tempo de cada uma fica em `ctx.durations`.
        Se uma etapa preenche `ctx.halt` (ex.: checklist incompleto), as seguintes não rodam e o parecer sai com
        os campos que ela deixou.

        Args:
            ticket: chamado carregado da pasta (dados, pasta e anexos numerados).
            on_progress: chamado a cada etapa com (id do chamado, etapa) e, no fim, com `Stage.DONE`.
            run_id: id da execução, gravado no parecer e no contexto do log.

        Returns:
            O parecer completo: cabeçalho de rastreabilidade, resultados das etapas, chamadas ao LLM, tempos e custo.

        Os argumentos passados ao AnalysisContext:
            ticket: o chamado analisado.
            session: sessão de LLM própria do chamado (guarda o rastro e o custo só das chamadas dele).
            run_id: id da execução, repassado ao parecer.
        """
        # Todo log emitido dentro deste bloco leva o id da execução e do chamado.
        with context(run=run_id, ticket=ticket.id):
            started = time.perf_counter()
            # Estado compartilhado pelas etapas: cada uma lê o que as anteriores deixaram e acrescenta o seu resultado.
            ctx = AnalysisContext(
                ticket=ticket,
                session=LlmSession(self.client, self.cfg, ticket.id),
                run_id=run_id,
            )
            event(
                "ticket_start",
                category=ticket.data.category.value,
                workstream=ticket.data.workstream.value,
                mode=self._mode,
            )

            for stage in self.stages:
                # Avisa o painel/terminal de qual etapa começou.
                if on_progress:
                    on_progress(ticket.id, stage.progress)
                # Roda a etapa medindo o tempo (vai para ctx.durations e para o log).
                with timed_stage(stage.name, ctx.durations):
                    stage.run(ctx)
                # Uma etapa pode encerrar a análise (ex.: checklist incompleto): as seguintes não rodam.
                if ctx.halted:
                    break

            # Junta cabeçalho, resultados, rastro das chamadas e custo no parecer final.
            assessment = self._build(ctx, started)
            if on_progress:
                on_progress(ticket.id, Stage.DONE)
            event(
                "ticket_end",
                recommendation=assessment.recommendation.value,
                score=assessment.score,
                cost_usd=assessment.cost_usd,
                duration_s=assessment.duration_s,
                findings=sorted({f.kind for f in assessment.findings}),
            )
            return assessment

    @property
    def _mode(self) -> str:
        return "simulated" if self.client.simulated else "api"

    def _header(self, ticket: LoadedTicket, run_id: str | None) -> dict[str, Any]:
        """Campos do parecer que vêm do chamado e da configuração (rastreabilidade)."""
        t = ticket.data
        return {
            "ticket_id": ticket.id,
            "workstream": t.workstream,
            "category": t.category,
            "symptom": t.symptom,
            "maintenance_type": t.maintenance_type,
            "moment": t.moment,
            "branch": t.branch,
            "supplier": t.supplier.name,
            "quoted_value": t.quoted_value,
            "requested_scope": t.requested_scope,
            "generated_at": datetime.now(),
            "rubric_version": self.references.rubric.version,
            "prompts_version": self.cfg.prompts.version,
            "config_signature": self.cfg.signature(),
            "phase": self.cfg.pipeline.phase,
            "run_id": run_id,
            "mode": self._mode,
            "batch_mode": "batch" if self.client.via_batch else "sync",
            "models": {"main": self.cfg.models.main, "fast": self.cfg.models.fast},
        }

    def _results(self, ctx: AnalysisContext) -> dict[str, Any]:
        """Campos produzidos pelas etapas (ou pela etapa que encerrou a análise)."""
        # Análise encerrada antes do fim: o parecer leva o checklist, os anexos e o que a etapa deixou em `halt`
        # (recomendação, motivo, resumo e mensagem ao fornecedor), sem score.
        if ctx.halted:
            return {
                "checklist": ctx.checklist,
                "attachments": ctx.attachments,
                **(ctx.halt or {}),
            }
        # Análise completa: todas as etapas precisam ter deixado o seu resultado.
        assert (
            ctx.score is not None
            and ctx.photo_analysis is not None
            and ctx.text is not None
            and ctx.scope is not None
        )
        return {
            "checklist": ctx.checklist,
            "attachments": ctx.attachments,
            **ctx.score.model_dump(),
            "findings": ctx.findings,
            "amount_at_issue": ctx.amount_at_issue,
            "amount_at_issue_pct": ctx.amount_at_issue_pct,
            "scope": ctx.scope.model_dump(mode="json"),
            "items": ctx.items,
            "quote_notes": ctx.quote_notes,
            "service_coverage": [
                c.model_dump(mode="json") for c in ctx.service_coverage
            ],
            "photos": PhotoStage.evaluated_photos(
                ctx.photo_analysis, ctx.photos, ctx.integrity
            ),
            "photo_summary": ctx.photo_analysis.model_dump(
                mode="json",
                include={
                    "has_before_photo",
                    "problem_assessment",
                    "done_service",
                    "done_justification",
                    "items_without_photo",
                    "quantity_checks",
                    "notes",
                },
            ),
            "documents": ctx.documents,
            "related": ctx.related,
            "coherence": (
                {
                    **ctx.coherence.model_dump(mode="json"),
                    # causa especial pela categoria/sintoma do chamado ("" = nenhuma), para a tela comparar
                    "ticket_cause": self.references.rubric.cause_of(
                        ctx.ticket.data.category.value, ctx.ticket.data.symptom.value
                    ),
                }
                if ctx.coherence
                else None
            ),
            "contract": ctx.contract,
            "summary": ctx.text.summary,
            "supplier_message": ctx.text.supplier_message,
        }

    def _build(self, ctx: AnalysisContext, started: float) -> Assessment:
        """Monta o parecer final a partir do contexto.

        Args:
            ctx: contexto do chamado depois das etapas.
            started: instante do início da análise (`time.perf_counter()`), para a duração total.

        Returns:
            O `Assessment` com cabeçalho, resultados, rastro das chamadas e custo (US$ somado das chamadas e em R$).

        Os argumentos passados ao Assessment (além dos de `_header` e `_results`):
            llm_calls: rastro de cada chamada ao LLM (tarefa, modelo, tokens, custo, hashes de prompt e schema).
            duration_s: tempo total da análise do chamado, em segundos.
            stage_durations_s: tempo de cada etapa, em segundos.
            cost_usd / cost_brl: custo somado das chamadas, em dólar e convertido pela cotação de [costs].
        """
        # Custo do chamado = soma do custo de cada chamada ao LLM (chamadas do cache e do simulado custam 0).
        usd = round(sum(c.cost_usd for c in ctx.session.calls), 6)
        return Assessment(
            **self._header(ctx.ticket, ctx.run_id),
            **self._results(ctx),
            llm_calls=ctx.session.calls,
            duration_s=round(time.perf_counter() - started, 2),
            stage_durations_s=ctx.durations,
            cost_usd=usd,
            cost_brl=self.costs.to_brl(usd),
        )
