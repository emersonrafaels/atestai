"""Resposta cortada no limite de tokens de saída: nova tentativa com o dobro do limite, e limite do orçamento pelo tamanho."""

import logging

import pytest

from atest.domain import QuoteItem
from atest.llm import MAX_OUTPUT_TOKENS, LlmSession
from atest.llm_schemas import ItemReview, QuoteReview, ScopeReading
from atest.providers import ProviderError
from atest.providers.anthropic import AnthropicProvider
from atest.providers.base import Request
from atest.quote import QuoteStage
from atest.repository import load_ticket, read_ticket_quote
from atest.score import ScoreCalculator


def _session(cfg, errors: list[Exception]) -> tuple[LlmSession, list[int]]:
    session, seen = LlmSession(None, cfg, "04171245"), []

    def fake(task, parts, output, *, system, fast, max_tokens, meta):
        seen.append(max_tokens)
        if errors:
            raise errors.pop(0)
        return "ok"

    session._ask = fake
    return session, seen


def test_truncated_answer_retries_once_with_a_bigger_limit(cfg):
    session, seen = _session(cfg, [ProviderError("cortada", truncated=True)])
    assert session.ask(
        "quote_review", [], QuoteReview, max_tokens=5000
    ) == "ok" and seen == [5000, 10000]
    session, seen = _session(cfg, [ProviderError("cortada", truncated=True)])
    assert session.ask(
        "photos", [], QuoteReview, max_tokens=12000
    ) == "ok" and seen == [12000, MAX_OUTPUT_TOKENS]


def test_other_errors_and_a_second_cut_are_not_retried(cfg):
    session, seen = _session(cfg, [ProviderError("recusa")])
    with pytest.raises(ProviderError):
        session.ask("quote_review", [], QuoteReview, max_tokens=4000)
    assert seen == [4000]
    session, seen = _session(
        cfg,
        [
            ProviderError("cortada", truncated=True),
            ProviderError("cortada de novo", truncated=True),
        ],
    )
    with pytest.raises(ProviderError):
        session.ask("quote_review", [], QuoteReview, max_tokens=4000)
    assert seen == [4000, 8000]  # uma tentativa a mais só
    session, seen = _session(cfg, [ProviderError("cortada", truncated=True)])
    with pytest.raises(ProviderError):
        session.ask(
            "photos", [], QuoteReview, max_tokens=MAX_OUTPUT_TOKENS
        )  # já no teto: não há como dar mais espaço


def test_anthropic_marks_max_tokens_as_truncated():
    req = Request(task="quote_review", system="", parts=[], model="m", max_tokens=4000)
    with pytest.raises(ProviderError) as e:
        AnthropicProvider._check("max_tokens", req)
    assert e.value.truncated
    with pytest.raises(ProviderError) as e:
        AnthropicProvider._check("refusal", req)
    assert not e.value.truncated


# --------------------------------------------------------------------------- orçamento grande em lotes
class _QuoteSession:
    """Sessão falsa do quote_review: responde os itens pedidos em meta; pode falhar nas primeiras chamadas."""

    def __init__(self, errors: list[Exception] | None = None):
        self.calls: list[dict] = []
        self.errors = errors or []

    def system(self, task):
        return task

    def ask(self, task, parts, output, system=None, max_tokens=None, meta=None):
        self.calls.append({"text": parts[0].text, "max_tokens": max_tokens, **meta})
        if self.errors:
            raise self.errors.pop(0)
        return QuoteReview(
            items=[_item(n) for n in meta["items"]]
            + [_item(999)],  # o modelo vê o orçamento todo e às vezes classifica a mais
            service_coverage=[
                {"n": 1, "service": "s", "items": [1], "covered": "yes", "note": ""}
            ],
            notes=f"lote {len(self.calls)}",
        )


def _item(n: int) -> ItemReview:
    return ItemReview(
        n=n,
        classification="compliant",
        reason="",
        expected_quantity_max=-1,
        plausible_quantity=True,
        duplicate_of=0,
        lpu_code="NO_REFERENCE",
        similar_lpu_code="NO_REFERENCE",
    )


def _big_quote(cfg, n: int):
    ch = load_ticket(cfg.tickets_dir / "04159084")
    q = read_ticket_quote(ch)
    items = [
        QuoteItem(
            n=k, description=f"Item {k}", unit="un", quantity=1, unit_value=10, total_value=10
        )
        for k in range(1, n + 1)
    ]
    return ch, q.model_copy(update={"items": items})


def _scope() -> ScopeReading:
    return ScopeReading(
        local="agência",
        environment="quadro",
        equipment="",
        requested_services=["Trocar o quadro"],
        mentioned_quantities=[],
        acceptance_criteria=[],
        expected_evidence=[],
        before_evidence_applicable=True,
        consistent_with_category_symptom=True,
        coherence_note="",
        vague_scope=False,
        vague_reason="",
    )


def test_big_quote_is_reviewed_in_chunks_with_coverage_only_in_the_first(cfg, ref):
    ch, q = _big_quote(cfg, 45)
    session = _QuoteSession()
    st = QuoteStage(cfg, ref, ScoreCalculator(ref.rubric))
    review = st.review_items(session, ch, _scope(), q)
    assert [len(c["items"]) for c in session.calls] == [20, 20, 5]
    assert [c["coverage"] for c in session.calls] == [True, False, False]
    assert all(c["max_tokens"] <= MAX_OUTPUT_TOKENS for c in session.calls)
    assert "SERVIÇOS PEDIDOS" in session.calls[0]["text"]
    assert "SERVIÇOS PEDIDOS" not in session.calls[1]["text"]
    assert "service_coverage como lista vazia" in session.calls[1]["text"]
    assert "Item 45" in session.calls[0]["text"]  # o orçamento inteiro vai como contexto
    assert [i.n for i in review.items] == list(range(1, 46))  # sem o 999 classificado a mais
    assert len(review.service_coverage) == 1
    assert review.notes == "lote 1 lote 2 lote 3"


def test_small_quote_is_one_call_and_a_cut_splits_it_in_halves(cfg, ref):
    st = QuoteStage(cfg, ref, ScoreCalculator(ref.rubric))
    ch, q = _big_quote(cfg, 15)
    session = _QuoteSession()
    st.review_items(session, ch, _scope(), q)
    assert len(session.calls) == 1 and "Classifique todos os itens" in session.calls[0]["text"]
    session = _QuoteSession([ProviderError("cortada", truncated=True)])
    review = st.review_items(session, ch, _scope(), q)
    assert [len(c["items"]) for c in session.calls] == [15, 8, 7]
    assert [c["coverage"] for c in session.calls] == [True, True, False]
    assert [i.n for i in review.items] == list(range(1, 16))
    assert len(review.service_coverage) == 1


def test_quote_errors_other_than_a_cut_are_not_split(cfg, ref):
    st = QuoteStage(cfg, ref, ScoreCalculator(ref.rubric))
    ch, q = _big_quote(cfg, 15)
    session = _QuoteSession([ProviderError("recusa")])
    with pytest.raises(ProviderError):
        st.review_items(session, ch, _scope(), q)
    assert len(session.calls) == 1
    ch, q = _big_quote(cfg, 6)  # poucos itens: dividir não ajuda
    session = _QuoteSession([ProviderError("cortada", truncated=True)])
    with pytest.raises(ProviderError):
        st.review_items(session, ch, _scope(), q)


def test_iara_cut_reports_how_many_tokens_the_model_produced():
    from types import SimpleNamespace

    from atest.providers.iara import IaraProvider

    class Records(logging.Handler):
        def __init__(self):
            super().__init__()
            self.events = []

        def emit(self, record):
            self.events.append(record)

    resp = SimpleNamespace(
        id="x",
        model="claude",
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(content='{"items": [', refusal=None),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=4096),
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp))
    )
    h, log = Records(), logging.getLogger("atest")
    log.addHandler(h)
    old = log.level
    log.setLevel(logging.INFO)
    try:
        req = Request(task="quote_review", system="", parts=[], model="m", max_tokens=12000)
        with pytest.raises(ProviderError, match="o modelo gerou 4096") as e:
            IaraProvider(client=client).generate(req, QuoteReview)
    finally:
        log.removeHandler(h)
        log.setLevel(old)
    assert e.value.truncated
    cut = [r for r in h.events if getattr(r, "event", "") == "iara_truncated"]
    assert cut and cut[0].levelno == logging.WARNING and cut[0].clamped
    assert cut[0].completion_tokens == 4096 and cut[0].max_tokens == 12000
