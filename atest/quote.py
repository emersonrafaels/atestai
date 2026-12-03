"""Validação 2 — Orçamento: o que foi cobrado faz sentido para o que foi pedido?

1. A planilha Excel é lida por regra (repository.read_ticket_quote), sem LLM; o que ela não trouxer vem do chamado.
2. O modelo principal confere cada item contra o escopo: aderente / fora do escopo / a justificar, quantidade
   plausível, duplicidade e código equivalente na LPU.
3. Regras determinísticas: preço × LPU, item Não LPU com similar na LPU (preço comparado ao do similar),
   duplicidade textual, coerência planilha × chamado e valor em questão (item inteiro ou só o excedente, conforme
   config/rubric.toml).
"""

from __future__ import annotations

import difflib
import logging

from .analysis import AnalysisContext, AnalysisStage
from .attachments import chunked
from .domain import (
    AmountAtIssue,
    EvaluatedItem,
    Finding,
    ItemClassification,
    LpuItem,
    Match,
    Quote,
    QuoteItem,
    Rubric,
    Stage,
)
from .formatting import brl, normalize_text, normalize_unit, same_unit
from .llm import MAX_OUTPUT_TOKENS, LlmSession
from .llm_schemas import ItemReview, QuoteReview, ScopeReading
from .observability import event
from .providers import ProviderError, TextPart
from .repository import LoadedTicket, QuoteError, read_ticket_quote
from .scope import ScopeStage

DUPLICATE_SIMILARITY = 0.8  # descrição ≥ 80% parecida conta como duplicidade (com mesma unidade, quantidade e preço)
# apontamentos que já questionam o item inteiro: com eles, não adianta sugerir o similar da LPU
WHOLE_ITEM = {"out_of_scope_item", "duplicate_item", "unjustified_replacement"}


class QuoteStage(AnalysisStage):
    """Confere o orçamento contra o escopo e contra a LPU, item a item."""

    name = "quote"
    progress = Stage.QUOTE
    ITEMS_PER_CALL = 20  # itens classificados por chamada; orçamento maior vai em lotes (a resposta não caberia)
    MIN_SPLIT = 8  # lote cortado no limite de saída com mais itens que isso é refeito em duas metades

    def run(self, ctx: AnalysisContext) -> None:
        """Preenche `ctx.items`, `ctx.quote_notes` e `ctx.service_coverage` e acrescenta os apontamentos do orçamento.

        Planilha ilegível não derruba o chamado: vira o redutor de confiança "unreadable_quote" e uma observação.
        """
        # 1. Lê a planilha por regra; sem planilha legível, segue sem orçamento e com confiança reduzida.
        try:
            quote = read_ticket_quote(ctx.ticket)
        except (QuoteError, IndexError) as e:
            ctx.confidence_reducers.append("unreadable_quote")
            ctx.quote_notes.append(f"Orçamento não lido: {e}")
            return
        assert ctx.scope is not None
        # 2. O modelo principal confere cada item contra o escopo e a LPU, e a cobertura de cada serviço pedido.
        review = self.review_items(ctx.session, ctx.ticket, ctx.scope, quote)
        # 3. As regras transformam a conferência em itens avaliados, apontamentos e observações.
        items, findings, notes = self.flag(ctx.ticket, quote, review)
        # Serviço pedido que o modelo não conferiu também vira observação.
        ctx.items, ctx.quote_notes = items, notes + self.unchecked_services(
            ctx.scope, review
        )
        ctx.service_coverage = sorted(review.service_coverage, key=lambda c: c.n)
        ctx.findings += findings

    @staticmethod
    def requested_services(scope: ScopeReading) -> list[str]:
        """Serviços pedidos (escopo e descrição da solução), numerados no pedido ao modelo."""
        return [s.strip() for s in scope.requested_services if s.strip()]

    def unchecked_services(self, scope: ScopeReading, review: QuoteReview) -> list[str]:
        """Serviço pedido que o modelo não conferiu contra o orçamento: fica como observação (nada passa calado)."""
        done = {c.n for c in review.service_coverage}
        missing = [
            s for n, s in enumerate(self.requested_services(scope), 1) if n not in done
        ]
        if missing:
            event("quote_coverage_incomplete", logging.WARNING, missing=missing)
            return [
                "Serviço pedido não conferido contra o orçamento: " + "; ".join(missing)
            ]
        return []

    # ------------------------------------------------------------------ conferência pelo modelo
    def review_items(
        self,
        session: LlmSession,
        ticket: LoadedTicket,
        scope: ScopeReading,
        quote: Quote,
    ) -> QuoteReview:
        """Pede ao modelo principal a classificação de cada item, com a LPU da esteira no prompt de sistema.

        Até ITEMS_PER_CALL itens: uma chamada. Mais que isso: lotes desse tamanho desde o início (a resposta de um
        orçamento grande não cabe no limite de saída, sobretudo com Claude via IARA/Bedrock). Lote cortado no limite
        de saída é refeito em duas metades (até MIN_SPLIT itens). A cobertura dos serviços pedidos vem só do primeiro
        lote, que vê o orçamento inteiro.

        Args:
            session: sessão de LLM do chamado.
            ticket: chamado (resumo e esteira, que escolhe a LPU).
            scope: leitura do escopo (serviços pedidos, numerados para a conferência de cobertura).
            quote: orçamento lido da planilha.

        Returns:
            Para cada item: classificação (aderente / fora do escopo / a justificar), motivo, quantidade plausível,
            quantidade máxima esperada, duplicidade e código da LPU; para cada serviço pedido, a cobertura.
            Feita em lotes, a leitura juntada (`merge`).

        Raises:
            ProviderError: erro do provedor que a divisão em lotes não resolveu.
        """
        chunks = chunked(quote.items, self.ITEMS_PER_CALL)
        if len(chunks) > 1:
            event(
                "quote_chunked",
                items=len(quote.items),
                chunks=len(chunks),
                proactive=True,
            )
        parts: list[QuoteReview] = []
        for n, chunk in enumerate(chunks):
            parts += self._review_resilient(
                session, ticket, scope, quote, chunk, coverage=n == 0
            )
        return parts[0] if len(parts) == 1 else self.merge(parts)

    def _review_resilient(
        self,
        session: LlmSession,
        ticket: LoadedTicket,
        scope: ScopeReading,
        quote: Quote,
        chunk: list[QuoteItem],
        coverage: bool,
    ) -> list[QuoteReview]:
        """Um lote de itens; resposta cortada no limite de saída refaz o lote em duas metades (só a 1ª com cobertura)."""
        try:
            return [self._review_chunk(session, ticket, scope, quote, chunk, coverage)]
        except ProviderError as e:
            if not e.truncated or len(chunk) <= self.MIN_SPLIT:
                raise
            half = (len(chunk) + 1) // 2
            event(
                "quote_chunked",
                logging.WARNING,
                items=len(chunk),
                chunks=2,
                error=str(e)[:300],
            )
            return self._review_resilient(
                session, ticket, scope, quote, chunk[:half], coverage
            ) + self._review_resilient(
                session, ticket, scope, quote, chunk[half:], False
            )

    def _review_chunk(
        self,
        session: LlmSession,
        ticket: LoadedTicket,
        scope: ScopeReading,
        quote: Quote,
        chunk: list[QuoteItem],
        coverage: bool,
    ) -> QuoteReview:
        """Uma chamada quote_review: classifica os itens de `chunk` (o orçamento inteiro vai como contexto).

        Args:
            chunk: itens a classificar nesta chamada (todos, se o orçamento cabe numa chamada).
            coverage: True pede a cobertura dos serviços pedidos; False pede service_coverage vazia (lotes 2+).

        Os argumentos passados ao session.ask:
            task: "quote_review".
            parts: resumo do chamado + leitura do escopo + itens do orçamento (+ serviços pedidos numerados, com
                cobertura) + quais itens classificar.
            output: `QuoteReview`.
            system: prompt da tarefa + a tabela LPU da esteira (fica no sistema para aproveitar o cache de prompt).
            max_tokens: 2500 + 450 por item do lote + 300 por serviço (só com cobertura), até MAX_OUTPUT_TOKENS.
            meta: números dos itens do lote e se pede cobertura, para o rastro.
        """
        whole = len(chunk) == len(quote.items)
        # Uma linha por item; item marcado como fora da LPU na planilha não tem preço de referência para comparar.
        items = "\n".join(
            f"{i.n}. {i.description} | {i.quantity:g} {i.unit} | unit. R$ {i.unit_value:.2f} | total R$ {i.total_value:.2f}"
            + ("" if i.lpu else " | FORA DA LPU")
            for i in quote.items
        )
        # Serviços pedidos numerados; se a leitura do escopo não listou nenhum, o próprio escopo do chamado vira o serviço 1.
        services = (
            "\n".join(
                f"{n}. {s}" for n, s in enumerate(self.requested_services(scope), 1)
            )
            or "1. " + ticket.data.requested_scope
        )
        workstream = ticket.data.workstream.value
        system = (
            f"{session.system('quote_review')}\n\nLPU (LISTA DE PREÇOS UNITÁRIOS) DA ESTEIRA {workstream}:\n"
            f"{self.references.lpu_text(workstream)}"
        )
        numbers = ", ".join(str(i.n) for i in chunk)
        if whole:
            ask = "Classifique todos os itens e confira a cobertura de todos os serviços pedidos."
        elif coverage:
            ask = (
                f"O orçamento é grande e vai em partes: classifique SÓ os itens {numbers} (os demais são contexto, "
                "classificados em outra chamada) e confira a cobertura de todos os serviços pedidos considerando "
                "o orçamento inteiro."
            )
        else:
            ask = (
                f"O orçamento é grande e vai em partes: classifique SÓ os itens {numbers} (os demais são contexto, "
                "classificados em outra chamada). A cobertura dos serviços já foi conferida em outra chamada: "
                "devolva service_coverage como lista vazia."
            )
        text = (
            f"{ticket.data.summary_text()}\n\nLEITURA DO ESCOPO:\n{ScopeStage.describe(scope)}"
            f"\n\nITENS DO ORÇAMENTO:\n{items}"
            + (
                f"\n\nSERVIÇOS PEDIDOS (um registro em service_coverage para cada número):\n{services}"
                if coverage
                else ""
            )
            + f"\n\n{ask}"
        )
        # a resposta cresce com os itens do lote (classificação e motivo de cada um) e com os serviços pedidos
        # (cobertura): limite fixo cortava orçamentos maiores
        n_services = max(1, services.count("\n") + 1) if coverage else 0
        max_tokens = min(MAX_OUTPUT_TOKENS, 2500 + 450 * len(chunk) + 300 * n_services)
        review = session.ask(
            "quote_review",
            [TextPart(text)],
            QuoteReview,
            system=system,
            max_tokens=max_tokens,
            meta={"items": [i.n for i in chunk], "coverage": coverage},
        )
        if whole:
            return review
        # Em lotes: só os itens pedidos (o modelo vê o orçamento inteiro e pode classificar a mais) e, sem cobertura
        # pedida, nenhuma cobertura.
        wanted = {i.n for i in chunk}
        return review.model_copy(
            update={
                "items": [i for i in review.items if i.n in wanted],
                "service_coverage": review.service_coverage if coverage else [],
            }
        )

    @staticmethod
    def merge(parts: list[QuoteReview]) -> QuoteReview:
        """Junta a leitura dos lotes: itens em ordem e sem repetição, a cobertura do 1º lote e as observações."""
        seen: set[int] = set()
        items: list[ItemReview] = []
        for p in parts:
            for i in p.items:
                if i.n not in seen:
                    seen.add(i.n)
                    items.append(i)
        return QuoteReview(
            items=sorted(items, key=lambda i: i.n),
            service_coverage=parts[0].service_coverage,
            notes=" ".join(p.notes.strip() for p in parts if p.notes.strip()),
        )

    # ------------------------------------------------------------------ regras
    def spreadsheet_mismatches(self, ticket: LoadedTicket, quote: Quote) -> list[str]:
        """Diferenças entre o que o fornecedor pôs na planilha e o que está no chamado.

        Args:
            ticket: chamado.
            quote: orçamento lido da planilha.

        Returns:
            Uma frase por divergência (id do chamado, categoria, sintoma, escopo e valor total acima de
            [spreadsheet_value_tolerance]); vazia se tudo confere.
        """
        t = ticket.data
        diffs = []
        if quote.ticket_id != t.ticket_id:
            diffs.append(
                f"planilha indica o chamado {quote.ticket_id}, não {t.ticket_id}"
            )
        if quote.category != t.category:
            diffs.append(
                f"categoria na planilha é {quote.category.label}, no chamado é {t.category.label}"
            )
        if quote.symptom != t.symptom:
            diffs.append(
                f"sintoma na planilha é {quote.symptom.label}, no chamado é {t.symptom.label}"
            )
        if normalize_text(quote.scope) != normalize_text(t.requested_scope):
            diffs.append("escopo da planilha diferente do escopo do chamado")
        if (
            t.quoted_value is not None
            and abs(quote.total_value - t.quoted_value)
            > self.rubric.spreadsheet_value_tolerance
        ):
            diffs.append(
                f"soma dos itens {brl(quote.total_value)} × valor orçado no chamado {brl(t.quoted_value)}"
            )
        return diffs

    def flag(
        self, ticket: LoadedTicket, quote: Quote, review: QuoteReview
    ) -> tuple[list[EvaluatedItem], list[Finding], list[str]]:
        """Itens avaliados, apontamentos e observações (não pontuadas).

        Combina a leitura do modelo com as regras: planilha × chamado, serviço pedido sem item, classificação do
        item, quantidade, preço × LPU (com [price_tolerance_pct]) e duplicidade (do modelo ou textual).

        Args:
            ticket: chamado (esteira define a LPU).
            quote: orçamento lido da planilha.
            review: conferência do modelo (por item e por serviço pedido).

        Returns:
            (itens avaliados com seus apontamentos e valor em questão; todos os apontamentos, gerais primeiro e
            depois os dos itens; observações que não viram apontamento).
        """
        # LPU da esteira (código → item de referência) e a conferência do modelo por número do item.
        lpu = self.references.lpu.get(ticket.data.workstream.value, {})
        by_n: dict[int, ItemReview] = {r.n: r for r in review.items}
        items: list[EvaluatedItem] = []
        notes: list[str] = []
        # Apontamentos do orçamento como um todo (não de um item específico).
        general: list[Finding] = []

        # Planilha que não bate com o chamado (outro chamado, outra categoria, valor diferente...).
        if diffs := self.spreadsheet_mismatches(ticket, quote):
            general.append(
                self.scorer.finding(
                    "spreadsheet_mismatch", "; ".join(diffs).capitalize(), quote.file
                )
            )
        # Serviço pedido sem nenhum item no orçamento: um apontamento listando todos.
        uncovered = [
            c.service.strip()
            for c in review.service_coverage
            if c.covered == Match.NO and c.service.strip()
        ]
        if uncovered and "scope_not_quoted" in self.rubric.finding_types:
            evidence = "Pedido no chamado sem item no orçamento: " + "; ".join(
                uncovered
            )
            general.append(
                self.scorer.finding("scope_not_quoted", evidence, "escopo × orçamento")
            )
        for (
            c
        ) in (
            review.service_coverage
        ):  # item que resolve só parte do pedido: o engenheiro registra o que falta
            if c.covered == Match.PARTIAL and c.service.strip():
                notes.append(
                    f"Coberto só em parte: {c.service.strip()}"
                    + (f" ({c.note.strip()})" if c.note.strip() else "")
                )

        # Item a item: classificação do modelo, quantidade, preço × LPU e duplicidade.
        for item in quote.items:
            r = by_n.get(item.n)
            label = f"item {item.n}: {item.description}"
            findings = self._classification_findings(item, r, label)
            findings += self._quantity_findings(item, r, label)
            ref = (
                lpu.get(r.lpu_code) if r and item.lpu else None
            )  # item fora da LPU não tem preço de referência na tabela
            price_finding, note = self._price_check(item, ref, label)
            findings += price_finding
            notes += note
            # Item Não LPU que tem similar na LPU: o fornecedor poderia ter usado o item da tabela.
            similar = self._similar_lpu(item, r, lpu)
            if similar and not any(f.kind in WHOLE_ITEM for f in findings):
                findings += self._similar_check(item, similar)
            # Duplicidade apontada pelo modelo ou, se ele não viu, pela comparação de texto com os itens anteriores.
            if dup := (r.duplicate_of if r else 0) or self._textual_duplicate(
                item, items
            ):
                findings.append(
                    self.scorer.finding(
                        "duplicate_item",
                        f"Mesmo item já cobrado na linha {dup}",
                        label,
                        item.total_value,
                    )
                )
            qmax = (
                r.expected_quantity_max if r and r.expected_quantity_max > 0 else None
            )
            items.append(
                EvaluatedItem(
                    **item.model_dump(),
                    classification=(
                        r.classification if r else ItemClassification.COMPLIANT
                    ),
                    reason=r.reason if r else "",
                    lpu_code=(
                        (r.lpu_code if r else "NO_REFERENCE")
                        if item.lpu
                        else "NO_REFERENCE"
                    ),
                    reference_price=ref.reference_price if ref else None,
                    similar_lpu=similar,
                    expected_quantity_max=qmax,
                    amount_at_issue=self._amount_at_issue(item, findings),
                    findings=findings,
                )
            )
        if review.notes:
            notes.append(review.notes)
        return items, general + [f for i in items for f in i.findings], notes

    def _classification_findings(
        self, item: QuoteItem, r: ItemReview | None, label: str
    ) -> list[Finding]:
        """Item fora do escopo → `out_of_scope_item`; item a justificar (troca sem laudo) → `unjustified_replacement`."""
        if r and r.classification == ItemClassification.OUT_OF_SCOPE:
            return [
                self.scorer.finding(
                    "out_of_scope_item", r.reason, label, item.total_value
                )
            ]
        if r and r.classification == ItemClassification.TO_JUSTIFY:
            return [
                self.scorer.finding(
                    "unjustified_replacement", r.reason, label, item.total_value
                )
            ]
        return []

    def _quantity_findings(
        self, item: QuoteItem, r: ItemReview | None, label: str
    ) -> list[Finding]:
        """Quantidade acima do esperado para o escopo (sobre o excedente) ou impossível de conferir (sobre o item).

        Args:
            item: item do orçamento.
            r: conferência do modelo para o item (None se o modelo não devolveu).
            label: referência do item usada nos apontamentos.

        Returns:
            Zero ou um apontamento (`quantity_above_expected` ou `unverifiable_quantity`).
        """
        # Quantidade máxima que o modelo estimou para o escopo (None se ele não conseguiu estimar).
        qmax = r.expected_quantity_max if r and r.expected_quantity_max > 0 else None
        # Quantidade plausível e dentro do máximo: nada a apontar.
        if not r or (
            r.plausible_quantity and not (qmax and item.quantity > qmax + 1e-9)
        ):
            return []
        # Acima do máximo: o valor em questão é só o excedente (quantidade a mais × preço unitário).
        if qmax and item.quantity > qmax:
            excess = round((item.quantity - qmax) * item.unit_value, 2)
            evidence = f"Cobrado {item.quantity:g} {item.unit}; esperado até {qmax:g} {item.unit} para o escopo (excedente {brl(excess)})"
            return [
                self.scorer.finding("quantity_above_expected", evidence, label, excess)
            ]
        if not qmax:
            # o modelo não consegue estimar a quantidade pelo escopo: não é "acima", é "não dá para conferir"
            evidence = f"Cobrado {item.quantity:g} {item.unit}; o escopo não informa a quantidade, então não dá para conferir"
            return [
                self.scorer.finding(
                    "unverifiable_quantity", evidence, label, item.total_value
                )
            ]
        evidence = (
            f"Cobrado {item.quantity:g} {item.unit}, acima do plausível para o escopo"
        )
        return [
            self.scorer.finding(
                "quantity_above_expected", evidence, label, item.total_value
            )
        ]

    def _price_check(
        self, item: QuoteItem, ref: LpuItem | None, label: str
    ) -> tuple[list[Finding], list[str]]:
        """Preço unitário × preço de referência da LPU, com a tolerância de [price_tolerance_pct].

        Args:
            item: item do orçamento.
            ref: item equivalente na LPU (None se não há equivalente ou o item é fora da LPU).
            label: referência do item usada no apontamento.

        Returns:
            (apontamento `price_above_reference` sobre o excedente, se houver; observação quando as unidades diferem).
        """
        # Sem equivalente na LPU: não há com o que comparar.
        if ref is None:
            return [], []
        # Unidades diferentes (ex.: m² × un): comparar o preço seria enganoso, só registra a observação.
        if not same_unit(item.unit, ref.unit, item.quantity):
            msg = f"Item {item.n}: cobrado em '{item.unit}' e a referência {ref.code} da LPU é em '{ref.unit}'; o preço não foi comparado"
            return [], [msg]
        # Dentro da tolerância: preço aceito.
        if item.unit_value <= ref.reference_price * (
            1 + self.rubric.price_tolerance_pct / 100
        ):
            return [], []
        # Acima: o valor em questão é a diferença de preço × quantidade.
        p, rp = item.unit_value, ref.reference_price
        excess = round((p - rp) * item.quantity, 2)
        evidence = f"{brl(p)} por {item.unit} contra referência {ref.code} de {brl(rp)} (+{(p / rp - 1) * 100:.0f}%; excedente {brl(excess)})"
        f = self.scorer.finding("price_above_reference", evidence, label, excess)
        headline = f"item {item.n}: {(p / rp - 1) * 100:.0f}% acima da LPU ({brl(excess)})"
        return [f.model_copy(update={"headline": headline})], []

    @staticmethod
    def _similar_lpu(
        item: QuoteItem, r: ItemReview | None, lpu: dict[str, LpuItem]
    ) -> LpuItem | None:
        """Item da LPU que cumpre a mesma função de um item Não LPU (ex.: parede removível → parede de drywall).

        Vem só de `similar_lpu_code`, que o modelo preenche para itens Não LPU (o `lpu_code` deles fica sem uso, para
        a tabela nunca ser aplicada como se o item fosse da LPU). Código que não existe na LPU da esteira é ignorado.
        """
        if item.lpu or r is None:
            return None
        return lpu.get(r.similar_lpu_code.strip())

    def _similar_check(self, item: QuoteItem, ref: LpuItem) -> list[Finding]:
        """Apontamento `similar_lpu_item`: o item Não LPU tem similar na LPU; o preço é comparado ao do similar.

        Args:
            item: item Não LPU do orçamento.
            ref: item similar da LPU.

        Returns:
            Um apontamento; o valor em questão é o que passa do preço do similar (com [price_tolerance_pct]) quando as
            unidades são comparáveis, senão zero.
        """
        p, rp = item.unit_value, ref.reference_price
        excess = 0.0
        if not same_unit(item.unit, ref.unit, item.quantity):
            price = f"cobrado em '{item.unit}' e o similar é em '{ref.unit}': preço não comparado"
        elif p > rp * (1 + self.rubric.price_tolerance_pct / 100):
            excess = round((p - rp) * item.quantity, 2)
            price = f"{brl(p)} por {item.unit} contra {brl(rp)} do similar (+{(p / rp - 1) * 100:.0f}%; excedente {brl(excess)})"
        else:
            price = f"{brl(p)} por {item.unit}, dentro do preço do similar ({brl(rp)})"
        evidence = (
            f"Item {item.n} ({item.description}) é Não LPU, mas a LPU tem item similar: {ref.code} "
            f"({ref.description}); {price}"
        )
        f = self.scorer.finding("similar_lpu_item", evidence, f"item {item.n}", excess)
        return [f.model_copy(update={"headline": f"item {item.n}: Não LPU com similar {ref.code}"})]

    @staticmethod
    def _textual_duplicate(item: QuoteItem, previous: list[EvaluatedItem]) -> int:
        """Número da linha anterior com mesma unidade, quantidade e preço e descrição parecida; 0 se não houver."""
        for prev in previous:
            same_terms = (
                normalize_unit(prev.unit) == normalize_unit(item.unit)
                and prev.quantity == item.quantity
                and abs(prev.unit_value - item.unit_value) < 0.01
            )
            if same_terms:
                similarity = difflib.SequenceMatcher(
                    None,
                    normalize_text(prev.description),
                    normalize_text(item.description),
                ).ratio()
                if similarity >= DUPLICATE_SIMILARITY:
                    return prev.n
        return 0

    def _amount_at_issue(self, item: QuoteItem, findings: list[Finding]) -> float:
        return amount_at_issue(item, findings, self.rubric)


def amount_at_issue(item: QuoteItem, findings: list[Finding], rubric: Rubric) -> float:
    """Item inteiro se algum apontamento questiona o item; senão a soma dos excedentes (limitada ao total do item).

    Args:
        item: item do orçamento.
        findings: apontamentos do item.
        rubric: régua; `amount_at_issue` de cada tipo diz se ele questiona o item inteiro ou só o excedente.

    Returns:
        Valor em questão do item, em R$ (0 sem apontamentos).
    """
    if not findings:
        return 0.0
    kinds = rubric.finding_types
    # Algum apontamento questiona o item em si (ex.: fora do escopo, duplicado): o item inteiro está em questão.
    if any(kinds[f.kind].amount_at_issue == AmountAtIssue.ITEM for f in findings):
        return item.total_value
    # Senão, só os excedentes (preço acima da referência, quantidade a mais), sem passar do total do item.
    excess = sum(
        f.amount_at_issue
        for f in findings
        if kinds[f.kind].amount_at_issue == AmountAtIssue.EXCESS
    )
    return round(min(item.total_value, excess), 2)
