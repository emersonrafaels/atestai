"""Parecer explicável: resumo para a pessoa analista e apontamentos sugeridos ao fornecedor."""

from __future__ import annotations

import logging
from typing import Any

from .analysis import AnalysisContext, AnalysisStage
from .domain import (
    Confidence,
    Moment,
    Recommendation,
    Severity,
    Stage,
    ValidationResult,
)
from .formatting import align_summary, brl, drop_after_service_requests
from .llm_schemas import AssessmentText
from .providers import TextPart

log = logging.getLogger(__name__)

# Ação sugerida ao fornecedor por tipo de apontamento ({ref} = item, foto ou planilha citada).
SUPPLIER_ACTIONS = {
    "out_of_scope_item": "remover o {ref}, que está fora do escopo",
    "unjustified_replacement": "enviar laudo técnico que justifique o {ref}",
    "quantity_above_expected": "justificar ou ajustar a quantidade do {ref}",
    "price_above_reference": "ajustar o preço do {ref} à referência",
    "price_not_comparable": "enviar preço de mercado (anúncio ou cotação) do {ref}, que não está na LPU",
    "similar_lpu_item": "orçar o {ref} pelo item similar da LPU ou justificar por que ele precisa ser Não LPU",
    "item_covered_by_contract": "remover o {ref}, já coberto pelo contrato",
    "limited_contract_coverage": "demonstrar que o {ref} passa do limite coberto pelo contrato",
    "price_above_contract": "ajustar o preço do {ref} ao preço contratado",
    "service_outside_contract": "confirmar se o serviço pedido é do seu contrato ou devolver o chamado",
    "duplicate_item": "remover a cobrança duplicada do {ref}",
    "photo_mismatch": "substituir as fotos que não mostram o ambiente do escopo",
    "report_answer_contradicted": "corrigir a resposta do relatório ou enviar a foto que a comprove ({ref})",
    "missing_after_photo": "enviar foto que comprove o serviço concluído",
    "missing_before_photo": "enviar foto do estado anterior ao serviço",
    "unreadable_photo": "reenviar a foto ilegível ({ref})",
    "reused_photo": "enviar fotos originais deste chamado",
    "photo_dated_before": "enviar fotos tiradas durante a execução deste chamado",
    "spreadsheet_mismatch": "corrigir a planilha para refletir o chamado ({ref})",
    "inconsistent_scope": "confirmar com a agência a categoria e o sintoma do chamado",
    "cause_miscategorized": "confirmar a causa do problema e corrigir a categoria e o sintoma do chamado (aberto como {ref})",
    "miscategorized_ticket": "corrigir a categoria e o sintoma do chamado (aberto como {ref})",
    "solution_incoherent": "rever a solução, que não resolve o problema relatado, ou justificá-la tecnicamente",
    "solution_partially_coherent": "completar a solução ou justificar por que ela resolve todo o problema relatado",
    "vague_scope": "confirmar com a agência o equipamento, o local e o serviço pedidos",
    "after_photo_unconfirmed_location": "enviar foto do serviço concluído que mostre o ambiente do escopo",
    "unverifiable_quantity": "informar quantos equipamentos foram atendidos e enviar evidência de cada um ({ref})",
    "item_without_photo": "enviar fotos que evidenciem o que foi cobrado ({ref})",
    "relevant_amount_at_issue": "revisar o orçamento: a maior parte do valor está em questão",
}

# Na aprovação do orçamento o serviço ainda não foi feito: o pedido ao fornecedor é sobre o problema e o orçamento.
QUOTE_SUPPLIER_ACTIONS = {
    **SUPPLIER_ACTIONS,
    "photo_dated_before": "enviar fotos atuais do problema, tiradas para este chamado",
    "unverifiable_quantity": "informar quantos equipamentos serão atendidos e enviar foto de cada um ({ref})",
    "missing_before_photo": "enviar foto do problema a ser corrigido",
}


def supplier_actions(moment: str | None) -> dict[str, str]:
    """Ações sugeridas ao fornecedor conforme a etapa do chamado (aprovação do orçamento ou atestação)."""
    return QUOTE_SUPPLIER_ACTIONS if moment == Moment.QUOTE.value else SUPPLIER_ACTIONS


class AssessmentWriter:
    """Redige o parecer: pelo modelo rápido (modo API) ou por regra (simulado ou falha na redação)."""

    @staticmethod
    def prompt(result: dict[str, Any]) -> str:
        """Resultado da régua em texto, para o modelo redigir o parecer (em português).

        Args:
            result: saída de `AnalysisContext.scoring_input`.

        Returns:
            Recomendação e motivo, score, notas, confiança, valor em questão, apontamentos e, quando houver,
            o racional técnico e as observações das etapas.
        """
        findings = (
            "\n".join(
                f"- [{ValidationResult(f['validation']).label} / severidade {Severity(f['severity']).label}] {f['description']}: {f['evidence']}"
                + (f" ({f['reference']})" if f["reference"] else "")
                for f in result["findings"]
            )
            or "- nenhum"
        )
        grades = ", ".join(
            f"{ValidationResult(k).label} {v}"
            for k, v in (result["grades"] or {}).items()
        )
        return (
            f"RECOMENDAÇÃO: {Recommendation(result['recommendation']).label}. {result['recommendation_reason']}\n"
            f"Score: {result['score']} | Notas: {grades} | Confiança: {Confidence(result['confidence']).label}\n"
            f"Valor potencial divergente: {brl(result['amount_at_issue'])} ({result['amount_at_issue_pct']:.0f}% do orçamento)\n"
            f"APONTAMENTOS:\n{findings}"
            + (
                "\n\nRACIONAL TÉCNICO (conferências feitas nas etapas):\n"
                + "\n".join(f"- {r}" for r in result.get("rationale") or [])
                if result.get("rationale")
                else ""
            )
            + (
                "\n\nOBSERVAÇÕES DAS ETAPAS (não pontuadas):\n"
                + "\n".join(f"- {o}" for o in result.get("observations") or [])
                if result.get("observations")
                else ""
            )
        )

    @staticmethod
    def from_template(result: dict[str, Any]) -> AssessmentText:
        """Parecer por regra, sem modelo.

        Args:
            result: saída de `AnalysisContext.scoring_input`.

        Returns:
            Resumo (recomendação, até 4 apontamentos, valor em questão, primeira observação) e, quando a
            recomendação pede ação do fornecedor, a mensagem com as ações de `supplier_actions`.
        """
        rec = Recommendation(result["recommendation"])
        findings = result["findings"]
        # Resumo: recomendação e motivo, depois exemplos de apontamentos, valor em questão e a primeira observação.
        parts = [f"{rec.label}. {result['recommendation_reason']}."]
        if findings:
            examples = "; ".join(
                f"{f['description'].lower()} ({f['reference'] or f['evidence']})"
                for f in findings[:4]
            )
            parts.append(f"{len(findings)} apontamento(s): {examples}.")
        if result["amount_at_issue"]:
            parts.append(
                f"Valor potencial divergente: {brl(result['amount_at_issue'])} ({result['amount_at_issue_pct']:.0f}% do orçamento)."
            )
        if obs := result.get("observations"):
            parts.append(f"Atenção: {obs[0]}")
        # Mensagem ao fornecedor: só quando a recomendação pede ajuste, com uma ação por tipo de apontamento (sem repetir).
        message = ""
        needs_action = rec in (
            Recommendation.RETURN_TO_SUPPLIER,
            Recommendation.RETURN_LOCKED,
            Recommendation.APPROVE_WITH_CAVEATS,
        )
        if needs_action and findings:
            table = supplier_actions(result.get("moment"))
            actions = [
                table[f["kind"]].format(ref=f["reference"] or "item")
                for f in findings
                if f["kind"] in table
            ]
            message = "; ".join(dict.fromkeys(actions)) + "."
            message = message[0].upper() + message[1:]
        return AssessmentText(summary=" ".join(parts), supplier_message=message)


class AssessmentStage(AnalysisStage):
    """Última etapa: redação do parecer. A redação nunca derruba o parecer (cai para o texto por regra)."""

    name = "assessment"
    progress = Stage.ASSESSMENT

    def run(self, ctx: AnalysisContext) -> None:
        """Preenche `ctx.text` com o resumo e a mensagem ao fornecedor, pelo modelo rápido ou por regra se ele falhar.

        Na aprovação do orçamento, remove dos textos qualquer pedido de foto do depois ou de termo de conclusão.

        Os argumentos passados ao session.ask:
            task: "assessment".
            parts: resumo do chamado + resultado da régua em texto (`AssessmentWriter.prompt`).
            output: `AssessmentText` (resumo para a pessoa analista e mensagem ao fornecedor).
            fast: True, usa o modelo rápido (só redação: a decisão já foi tomada pela régua).
            max_tokens: 1200.
            meta: o resultado da régua, para o rastro.
        """
        # O modelo só redige: score, apontamentos e recomendação já vêm prontos da régua.
        result = ctx.scoring_input()
        text = f"{ctx.ticket.data.summary_text()}\n\n{AssessmentWriter.prompt(result)}"
        try:
            ctx.text = ctx.session.ask(
                "assessment",
                [TextPart(text)],
                AssessmentText,
                fast=True,
                max_tokens=1200,
                meta={"result": result},
            )
        # Qualquer falha na redação cai para o texto por regra: o parecer sai de qualquer forma.
        except Exception:
            log.exception("falha ao redigir o parecer; usando o texto por regra")
            ctx.text = AssessmentWriter.from_template(result)
        # a recomendação é da régua: a manchete do resumo não pode dizer outra
        rec = Recommendation(result["recommendation"])
        aligned = align_summary(
            ctx.text.summary, rec.label, [r.label for r in Recommendation]
        )
        if aligned != ctx.text.summary:
            log.info(
                "manchete do resumo trocada para a recomendação da régua (%s)",
                rec.value,
            )
            ctx.text = ctx.text.model_copy(update={"summary": aligned})
        if (
            ctx.ticket.data.moment == Moment.QUOTE
        ):  # serviço ainda não feito: nada de cobrar foto do depois ou termo de conclusão
            ctx.text = ctx.text.model_copy(
                update={
                    "summary": drop_after_service_requests(ctx.text.summary),
                    "supplier_message": drop_after_service_requests(
                        ctx.text.supplier_message
                    ),
                }
            )
