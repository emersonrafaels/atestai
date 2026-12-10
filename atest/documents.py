"""Leitura de documentos (OCR) — o que os documentos anexados dizem confere com o chamado?

Documentos chegam como foto (relatório de atendimento preenchido à mão, termo de conclusão fotografado, print de
anúncio com preço) ou PDF. O modelo principal (visão) transcreve cada um e extrai os campos que interessam à
conferência: data e horário do atendimento, agência, problema, solução, assinatura e preços citados. As regras
abaixo transformam a leitura em apontamentos, como na análise das fotos:

- documento ilegível                         → unreadable_document (reduz a confiança);
- documento de outro chamado/serviço         → document_mismatch;
- data do atendimento fora da janela do chamado → document_date_inconsistent;
- preço de mercado anexado abaixo do cobrado → price_above_market (no orçamento, sobre o excedente);
- item sem preço na LPU, sem similar na LPU e sem preço de mercado anexado → price_not_comparable (no máximo aprovar
  com ressalvas).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

from .analysis import AnalysisContext, AnalysisStage
from .attachments import attachment_parts, chunked
from .domain import (
    Attachment,
    AttachmentCategory,
    ClassifiedAttachment,
    EvaluatedDocument,
    EvaluatedItem,
    Finding,
    Match,
    Moment,
    Stage,
)
from .formatting import asks_for_after_service, brl
from .llm import MAX_OUTPUT_TOKENS, LlmSession
from .llm_schemas import DocumentAnalysis, ScopeReading
from .observability import event
from .providers import Part, ProviderError, TextPart
from .quote import amount_at_issue
from .repository import LoadedTicket
from .scope import ScopeStage

DOC_TYPES = {"application/pdf"}
NOT_DOCUMENTS = {
    AttachmentCategory.QUOTE_DOC
}  # a planilha é lida por regra (repository.read_quote)


def parse_date(text: str) -> date | None:
    """Data escrita no documento (dd/mm/aaaa, dd/mm/aa ou aaaa-mm-dd); None se não der para ler.

    Args:
        text: texto transcrito do documento; a primeira data reconhecida vale.

    Returns:
        A data, ou None se não houver data reconhecível ou ela for inválida (ex.: 31/02/2026).
    """
    text = (text or "").strip()
    # Tenta os formatos nesta ordem; o primeiro que aparecer no texto vale.
    for pattern, fmt in (
        (r"\d{1,2}/\d{1,2}/\d{4}", "%d/%m/%Y"),
        (r"\d{1,2}/\d{1,2}/\d{2}\b", "%d/%m/%y"),
        (r"\d{4}-\d{2}-\d{2}", "%Y-%m-%d"),
    ):
        if m := re.search(pattern, text):
            try:
                return datetime.strptime(m.group(0), fmt).date()
            except ValueError:
                return None
    return None


class DocumentStage(AnalysisStage):
    """Transcreve os documentos anexados (imagem ou PDF) e confere o que dizem contra o chamado e o orçamento."""

    name = "documents"
    progress = Stage.DOCUMENTS

    def run(self, ctx: AnalysisContext) -> None:
        """Preenche `ctx.documents` e acrescenta os apontamentos dos documentos e de preço de mercado.

        Tenta a leitura duas vezes; se falhar, segue sem documentos e com o redutor "documents_not_analyzed".
        Na aprovação do orçamento, divergências que cobram o serviço feito são descartadas.
        """
        # PDFs e fotos de documentos (termo, relatório, print de preço); sem documentos, não há o que ler.
        docs = self.ticket_documents(ctx.ticket, ctx.attachments)
        if not docs:
            ctx.documents = []
            ctx.findings += self.unpriced_items([], ctx.items)
            return
        assert ctx.scope is not None
        analysis = None
        for attempt in (
            1,
            2,
        ):  # falha de formato da resposta costuma ser pontual: tenta de novo antes de desistir
            try:
                analysis = self.analyze(
                    ctx.session, ctx.ticket, ctx.scope, ctx.items, docs
                )
                break
            except ProviderError as e:
                # sem cota, o provedor já esperou: repetir agora só gastaria mais
                last = attempt == 2 or e.rate_limited
                event(
                    "documents_degraded" if last else "documents_retry",
                    logging.WARNING,
                    error=str(e)[:300],
                    documents=len(docs),
                )
                if last:
                    break
        if (
            analysis is None
        ):  # segue sem a leitura dos documentos, com redutor de confiança
            ctx.documents = []
            ctx.confidence_reducers.append("documents_not_analyzed")
            return
        # Liga a leitura do modelo a cada arquivo.
        ctx.documents = self.evaluated(analysis, docs)
        # Na aprovação do orçamento, o serviço ainda não foi feito: não cobra prova de execução.
        if (
            ctx.ticket.data.moment == Moment.QUOTE
        ):  # "instalação de…" pode ser o que será feito: só registra a dúvida
            for d in ctx.documents:
                d.divergences = [
                    x for x in d.divergences if not asks_for_after_service(x)
                ]  # serviço ainda não feito: normal
                if (
                    d.service_status == Match.UNDETERMINED
                    and d.solution
                    and d.legible != Match.NO
                ):
                    d.divergences.append(
                        "Não dá para saber pelo documento se o serviço já foi feito ou se é o que será feito"
                    )
        # Apontamentos dos documentos (ilegível, de outro chamado, data fora da janela...) e de preço de mercado.
        ctx.findings += self.flag(ctx.ticket, ctx.documents)
        ctx.findings += self.market_prices(ctx.documents, ctx.items)
        ctx.findings += self.unpriced_items(ctx.documents, ctx.items)

    @staticmethod
    def ticket_documents(
        ticket: LoadedTicket, attachments: list[ClassifiedAttachment]
    ) -> list[Attachment]:
        """Anexos que são documentos: PDFs e imagens identificadas como documento (termo, relatório, print de preço)."""
        doc_names = {
            a.name
            for a in attachments
            if a.category.value.endswith("_doc") and a.category not in NOT_DOCUMENTS
        }
        return [
            a
            for a in ticket.attachments
            if not a.is_spreadsheet
            and (a.content_type in DOC_TYPES or a.name in doc_names)
        ]

    def analyze(
        self,
        session: LlmSession,
        ticket: LoadedTicket,
        scope: ScopeReading,
        items: list[EvaluatedItem],
        docs: list[Attachment],
    ) -> DocumentAnalysis:
        """Envia os documentos ao modelo principal com o chamado e os itens do orçamento (para ligar preços a itens).

        Args:
            session: sessão de LLM do chamado.
            ticket: chamado.
            scope: leitura do escopo.
            items: itens do orçamento (número, quantidade e preço unitário).
            docs: documentos a ler (imagens e PDFs).

        Returns:
            A transcrição e os campos extraídos de cada documento (data, agência, problema, solução, assinatura,
            preços citados, situação do serviço).

        Mais documentos que [llm.max_images_per_call]: lidos em lotes desse tamanho e juntados (a leitura é por
        documento, nada é agregado entre eles).

        Raises:
            ProviderError: resposta inválida ou sem resposta do modelo (em qualquer lote).
        """
        chunks = chunked(docs, self.cfg.llm.max_images_per_call)
        if len(chunks) == 1:
            return self._analyze_chunk(session, ticket, scope, items, docs)
        event("documents_chunked", documents=len(docs), chunks=len(chunks))
        parts = [
            self._analyze_chunk(
                session, ticket, scope, items, c, batch=(n, len(chunks))
            )
            for n, c in enumerate(chunks, 1)
        ]
        return DocumentAnalysis(
            documents=[d for p in parts for d in p.documents],
            notes=" ".join(p.notes.strip() for p in parts if p.notes.strip()),
        )

    def _analyze_chunk(
        self,
        session: LlmSession,
        ticket: LoadedTicket,
        scope: ScopeReading,
        items: list[EvaluatedItem],
        docs: list[Attachment],
        batch: tuple[int, int] | None = None,
    ) -> DocumentAnalysis:
        """Uma chamada ao modelo principal com um lote de documentos.

        Os argumentos passados ao session.ask:
            task: "documents".
            parts: resumo do chamado + escopo + itens do orçamento (com preço unitário) + os documentos.
            output: `DocumentAnalysis`, uma leitura por documento.
            max_tokens: 2000 + 1500 por documento, até MAX_OUTPUT_TOKENS; usa o modelo principal (visão/PDF).
            meta: nomes e números dos documentos enviados, para o rastro.
        """
        # Itens com preço unitário: o modelo liga cada preço citado num documento ao item correspondente.
        item_lines = (
            "\n".join(
                f"{i.n}. {i.description} ({i.quantity:g} {i.unit} × {brl(i.unit_value)})"
                for i in items
            )
            or "(orçamento não lido)"
        )
        part = (
            f"Lote {batch[0]} de {batch[1]} dos documentos do chamado: leia só estes. "
            if batch
            else ""
        )
        content: list[Part] = [
            TextPart(
                f"{ticket.data.summary_text()}\n\nLEITURA DO ESCOPO:\n{ScopeStage.describe(scope)}\n\n"
                f"ITENS DO ORÇAMENTO:\n{item_lines}\n\n{part}{len(docs)} documentos a seguir; use o número do anexo como "
                "'index'."
            )
        ]
        for a in docs:
            content += attachment_parts(a, self.cfg.llm.image_max_side)
        meta = {
            "attachments": [a.name for a in docs],
            "indices": [a.index for a in docs],
        }
        # a transcrição cresce com o número de documentos: limite fixo cortava a saída com muitos anexos
        max_tokens = min(MAX_OUTPUT_TOKENS, 2000 + 1500 * len(docs))
        return session.ask(
            "documents", content, DocumentAnalysis, max_tokens=max_tokens, meta=meta
        )

    @staticmethod
    def evaluated(
        analysis: DocumentAnalysis, docs: list[Attachment]
    ) -> list[EvaluatedDocument]:
        """Leitura do modelo por arquivo; documento que o modelo não devolveu fica como "não lido" (indeterminado)."""
        by_index = {d.index: d for d in analysis.documents}
        out = []
        for a in docs:
            d = by_index.get(a.index)
            if d is None:
                out.append(
                    EvaluatedDocument(
                        file=a.name,
                        legible=Match.UNDETERMINED,
                        matches_ticket=Match.UNDETERMINED,
                        reason="Documento não lido",
                    )
                )
                continue
            out.append(
                EvaluatedDocument(file=a.name, **d.model_dump(exclude={"index"}))
            )
        return out

    def flag(
        self, ticket: LoadedTicket, docs: list[EvaluatedDocument]
    ) -> list[Finding]:
        """Apontamentos a partir da leitura: ilegível, de outro chamado, data fora da janela do chamado e serviço já
        executado quando o chamado ainda está na aprovação do orçamento (só com prova explícita no documento).

        Args:
            ticket: chamado (datas de abertura e de envio definem a janela, com [photo_date_tolerance_days]).
            docs: documentos lidos.

        Returns:
            Apontamentos `unreadable_document`, `document_mismatch`, `document_date_inconsistent` e
            `service_before_approval`.
        """
        findings: list[Finding] = []
        dates = ticket.data.dates
        tol = timedelta(days=self.rubric.photo_date_tolerance_days)
        for d in docs:
            # Ilegível: não dá para conferir mais nada neste documento.
            if d.legible == Match.NO:
                findings.append(
                    self.scorer.finding(
                        "unreadable_document",
                        d.reason or "Não foi possível ler o documento",
                        d.file,
                    )
                )
                continue
            # De outro chamado ou serviço (agência, problema ou solução não batem).
            if d.matches_ticket == Match.NO:
                why = (
                    "; ".join(d.divergences)
                    or d.reason
                    or "O documento não corresponde ao chamado"
                )
                findings.append(self.scorer.finding("document_mismatch", why, d.file))
            # Data do atendimento fora da janela: antes da abertura ou depois do envio pelo fornecedor (com tolerância).
            when = parse_date(d.service_date)
            if when and (
                when < dates.opening - tol or when > dates.supplier_submission + tol
            ):
                window = f"chamado aberto em {dates.opening:%d/%m/%Y} e enviado pelo fornecedor em {dates.supplier_submission:%d/%m/%Y}"
                evidence = f"Atendimento em {when:%d/%m/%Y}, fora da janela ({window})"
                findings.append(
                    self.scorer.finding("document_date_inconsistent", evidence, d.file)
                )
            # Ainda na aprovação do orçamento, mas o documento afirma que o serviço já foi feito.
            done = ticket.data.moment == Moment.QUOTE and d.service_status == Match.YES
            if (
                done
                and "service_before_approval" in self.rubric.finding_types
                and (not when or when <= dates.supplier_submission + tol)
            ):
                what = d.solution or "o serviço"
                quando = f" em {when:%d/%m/%Y}" if when else ""
                evidence = f"O documento afirma que {what[:1].lower() + what[1:]} já foi feito{quando}, antes da aprovação do orçamento"
                findings.append(
                    self.scorer.finding("service_before_approval", evidence, d.file)
                )
        return findings

    def unpriced_items(
        self, docs: list[EvaluatedDocument], items: list[EvaluatedItem]
    ) -> list[Finding]:
        """Item sem preço na LPU e sem preço de mercado anexado: não há com o que comparar o preço.

        Não aponta item que já tem outro apontamento de preço nem item que já sai inteiro do orçamento (fora do
        escopo, duplicado ou troca sem justificativa). Se havia documentos e eles não puderam ser lidos, a etapa
        nem chega aqui (não dá para saber se veio preço de mercado).

        Args:
            docs: documentos lidos, com os preços citados e o item a que cada um se refere.
            items: itens avaliados; o apontamento também é anexado ao item.

        Returns:
            Um `price_not_comparable` por item nessa situação (referência "item N", para medir a fração de itens).
        """
        if "price_not_comparable" not in self.rubric.finding_types:
            return []
        priced = {
            p.quote_item
            for d in docs
            for p in d.prices
            if p.value > 0 and p.same_product != Match.NO
        }
        whole = {"out_of_scope_item", "duplicate_item", "unjustified_replacement"}
        out: list[Finding] = []
        for item in items:
            if (
                item.reference_price is not None
                or item.similar_lpu
                is not None  # Não LPU com similar: o preço já foi comparado ao dele
                or item.n in priced
                or item.total_value <= 0
                or any(
                    f.kind.startswith("price_") or f.kind in whole
                    for f in item.findings
                )
            ):
                continue
            f = self.scorer.finding(
                "price_not_comparable",
                f"Item {item.n} ({item.description}, {brl(item.total_value)}) não está na LPU e não veio preço de "
                "mercado (anúncio ou cotação) para comparar",
                f"item {item.n}",
            )
            item.findings.append(f)
            out.append(f)
        return out

    def market_prices(
        self, docs: list[EvaluatedDocument], items: list[EvaluatedItem]
    ) -> list[Finding]:
        """Preço de mercado anexado (print de anúncio, cotação) abaixo do cobrado: apontamento sobre o excedente.

        Não repete o que a LPU já pegou: item com "preço acima da referência" fica de fora.

        Args:
            docs: documentos lidos, com os preços citados e o item do orçamento a que cada um se refere.
            items: itens avaliados; o apontamento também é anexado ao item e o valor em questão do item é refeito.

        Returns:
            Um `price_above_market` por preço citado abaixo do cobrado além de [market_price_tolerance_pct].
        """
        if "price_above_market" not in self.rubric.finding_types:
            return []
        tol = self.rubric.market_price_tolerance_pct / 100
        by_n = {i.n: i for i in items}
        out: list[Finding] = []
        for d in docs:
            for p in d.prices:
                item = by_n.get(p.quote_item)
                # Ignora: preço sem item, sem valor, de outro produto, ou item já apontado pela LPU.
                if (
                    item is None
                    or p.value <= 0
                    or p.same_product == Match.NO
                    or any(f.kind == "price_above_reference" for f in item.findings)
                ):
                    continue
                # Cobrado acima do preço de mercado + tolerância: apontamento sobre o excedente.
                if item.unit_value > p.value * (1 + tol):
                    excess = round((item.unit_value - p.value) * item.quantity, 2)
                    pct = 100 * (item.unit_value / p.value - 1)
                    evidence = (
                        f"Item {item.n} cobrado a {brl(item.unit_value)}; o documento {d.file} mostra {p.description} a {brl(p.value)} "
                        f"({pct:.0f}% acima, tolerância {self.rubric.market_price_tolerance_pct:g}%)"
                    )
                    # sem especificação no orçamento, a comparação é indicativa: o fornecedor precisa especificar o produto
                    # (falta dele, não incerteza da entrada: não reduz a confiança)
                    if p.same_product != Match.YES:
                        evidence = (
                            "Produto não confirmado (o orçamento não traz especificação para comparar). "
                            + evidence
                        )
                    f = self.scorer.finding(
                        "price_above_market",
                        evidence,
                        f"item {item.n}: {item.description}",
                        excess,
                    ).model_copy(
                        update={"headline": f"item {item.n}: {pct:.0f}% acima do preço de mercado ({brl(excess)})"}
                    )
                    item.findings.append(f)
                    item.amount_at_issue = amount_at_issue(
                        item, item.findings, self.rubric
                    )
                    out.append(f)
        return out
