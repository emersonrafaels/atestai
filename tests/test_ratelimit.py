"""Limite de uso da IARA (429): fila por modelo, pausa compartilhada, espera fora do vigia e etapas sem repetição inútil."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from atest.batch import BatchRunner, ComponentFactory
from atest.config import BatchMode, Mode
from atest.llm import BatchClient, LlmTimeout, run_with_deadline
from atest.photos import PhotoStage
from atest.providers import ProviderError, Request, TextPart, iara
from atest.providers.iara import IaraProvider
from atest.providers.ratelimit import is_rate_limit, rate_limit_delay, retry_after
from atest.repository import load_ticket
from atest.score import ScoreCalculator


class Output(BaseModel):
    response: str


class RateLimitError(Exception):
    def __init__(self, msg="Error code: 429", headers=None):
        super().__init__(msg)
        self.status_code = 429
        self.response = SimpleNamespace(status_code=429, headers=headers or {})


OK = '{"response": "ok"}'


def completion(text: str = OK) -> dict:
    return {
        "id": "1",
        "model": "m",
        "choices": [{"finish_reason": "stop", "message": {"content": text}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


def sdk(create):
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def request(model: str = "gpt-4.1") -> Request:
    return Request(task="scope", system="s", parts=[TextPart("x")], model=model, max_tokens=100)


def test_detects_rate_limit_and_the_wait_the_provider_asked():
    assert is_rate_limit(RateLimitError())
    # gateway repassando o limite do backend com outro status
    wrapped = RuntimeError("ThrottlingException: Too many tokens, please wait before trying again.")
    wrapped.status_code = 400
    assert is_rate_limit(wrapped)
    assert not is_rate_limit(RuntimeError("400: prompt has too many tokens"))
    assert retry_after(RateLimitError(headers={"retry-after": "26"})) == 26
    assert retry_after(RateLimitError(headers={"retry-after-ms": "1500"})) == 1.5
    assert retry_after(RateLimitError("Please retry after 26 seconds.")) == 26
    assert retry_after(RateLimitError("Try again in 500ms")) == 0.5
    assert retry_after(RateLimitError()) is None
    # vale a maior: um Retry-After curto não vira uma rajada de tentativas
    short = RateLimitError(headers={"retry-after": "1"})
    assert 5 <= rate_limit_delay(short, 0) <= 5.5 and 60 <= rate_limit_delay(short, 9) <= 66
    # as primeiras esperas passam do minuto em que a cota se renova
    assert sum(rate_limit_delay(RateLimitError(), n) for n in range(4)) > 60


def test_default_budget_outlives_a_one_minute_quota(monkeypatch):
    """Antes, as 4 tentativas cabiam em 15 s e a cota por minuto ainda não tinha voltado."""
    now = [0.0]
    monkeypatch.setattr(iara.RateGate, "block", lambda self, s: now.__setitem__(0, now[0] + s))

    def create(**_):
        if now[0] < 60:
            raise RateLimitError()
        return completion()

    assert IaraProvider(client=sdk(create)).generate(request(), Output).obj.response == "ok"


def test_parallel_calls_share_the_queue_and_the_quota(monkeypatch):
    """12 chamados de uma vez contra uma cota de 4 chamadas por janela: todos terminam e ninguém passa de 2 ao mesmo tempo."""
    monkeypatch.setattr(iara, "rate_limit_delay", lambda e, n: 0.1)
    lock, running, peak, refused = threading.Lock(), [0], [0], [0]
    window = [time.monotonic(), 0]

    def create(**_):
        with lock:
            if time.monotonic() - window[0] > 0.3:
                window[:] = [time.monotonic(), 0]
            if window[1] >= 4:
                refused[0] += 1
                raise RateLimitError()
            window[1] += 1
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.01)
        with lock:
            running[0] -= 1
        return completion()

    p = IaraProvider(client=sdk(create))
    with ThreadPoolExecutor(12) as pool:
        out = list(pool.map(lambda _: p.generate(request(), Output).obj.response, range(12)))
    assert out == ["ok"] * 12 and peak[0] == 2
    # a pausa é de todos: cada janela cheia custa poucas recusas, não uma por chamado na fila
    assert 0 < refused[0] <= 20


def test_gives_up_with_a_clear_message_when_the_quota_does_not_return():
    calls = []

    def create(**_):
        calls.append(1)
        raise RateLimitError("cota diária", headers={"retry-after": "86400"})

    with pytest.raises(ProviderError, match="limite de uso.*cota diária") as e:
        IaraProvider(client=sdk(create)).generate(request(), Output)
    assert e.value.rate_limited and e.value.transient and len(calls) == 1


def test_waiting_for_quota_does_not_trip_the_watchdog(monkeypatch):
    monkeypatch.setattr(iara, "rate_limit_delay", lambda e, n: 0.6)
    answers = [RateLimitError(), completion()]

    def create(**_):
        r = answers.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    p = IaraProvider(client=sdk(create))
    r = run_with_deadline(lambda: p.generate(request(), Output), 0.3, "[scope] O modelo")
    assert r.obj.response == "ok"


def test_hung_call_returns_its_slot():
    """Chamada travada que o vigia abandonou não segura a fila das seguintes."""
    hang = threading.Event()
    calls = []

    def create(**_):
        calls.append(1)
        if len(calls) == 1:
            hang.wait(10)
        return completion()

    p = IaraProvider(client=sdk(create), max_concurrent=1)
    with pytest.raises(LlmTimeout):
        run_with_deadline(lambda: p.generate(request(), Output), 0.2, "[scope] O modelo")
    r = run_with_deadline(lambda: p.generate(request(), Output), 2, "[scope] O modelo")
    assert r.obj.response == "ok"
    hang.set()
    time.sleep(0.1)
    (gate,) = p._gates.values()
    assert gate._running == 0  # a chamada presa, ao terminar, não devolve a vaga de novo


def test_schema_that_keeps_failing_stops_costing_two_calls():
    modes = []

    def create(**kw):
        modes.append(kw["response_format"]["type"])
        return completion("{}" if modes[-1] == "json_schema" else OK)

    p = IaraProvider(client=sdk(create))
    for _ in range(4):
        p.generate(request(), Output)
    assert modes == ["json_schema", "json_object"] * 2 + ["json_object"] * 2


def test_stages_do_not_repeat_a_call_without_quota(cfg, ref, monkeypatch):
    monkeypatch.setattr("atest.photos.attachment_parts", lambda a, side: [])
    monkeypatch.setattr("atest.photos.ScopeStage.describe", staticmethod(lambda s: ""))
    calls = []

    def ask(*_, **__):
        calls.append(1)
        raise ProviderError("[photos] limite de uso", transient=True, rate_limited=True)

    photos = [
        SimpleNamespace(index=i, name=f"{i}.jpg", path=None, content_type="image/jpeg", is_image=True)
        for i in range(1, 14)
    ]
    stage = PhotoStage(cfg, ref, ScoreCalculator(ref.rubric))
    ticket = load_ticket(cfg.tickets_dir / "04164650")
    scope = SimpleNamespace(before_evidence_applicable=True)
    assert stage.analyze_resilient(SimpleNamespace(ask=ask), ticket, scope, [], photos) is None
    assert len(calls) == 1


def test_batch_mode_without_native_batch_keeps_the_normal_parallelism(cfg, demo):
    """No modo Lote com a IARA saía uma thread por chamado, todas chamando ao mesmo tempo."""
    c = cfg.with_overrides(
        **{
            "execution.mode": Mode.API,
            "batch.kind": BatchMode.BATCH,
            "pipeline.parallel": 3,
            "models.main": "iara:gpt-4.1",
            "models.fast": "iara:gpt-4.1",
        }
    )
    client = BatchClient(c, {"iara": IaraProvider(client=sdk(None))})
    assert not client.sends_batch("iara:gpt-4.1")
    lock, running, peak = threading.Lock(), [0], [0]

    def analyze(*_):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        raise RuntimeError("basta contar")

    orchestrator = ComponentFactory(c).orchestrator(client)
    orchestrator.analyze = analyze
    BatchRunner(c, orchestrator).run(demo)
    assert peak[0] == 3
