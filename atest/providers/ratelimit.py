"""Limite de uso (rate limit) dos provedores: fila de chamadas, pausa compartilhada e tempo de espera fora do vigia.

- `RateGate`: uma por modelo. Limita quantas chamadas saem ao mesmo tempo e, quando uma recebe 429, segura todas até a
  cota voltar (cada chamada tentando por conta própria só gastaria mais cota).
- `WaitClock`: mede quanto a chamada ficou parada esperando vaga ou cota. O vigia de `llm.run_with_deadline` desconta
  esse tempo: esperar a cota não é API travada.
"""

from __future__ import annotations

import random
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .base import ProviderError

# Esperas sem indicação do provedor: 5, 10, 20, 40, 60, 60... s. A cota costuma ser por minuto, então a soma das
# primeiras precisa passar de 60 s.
BASE_DELAY_S = 5.0
MAX_DELAY_S = 60.0

_RATE_LIMIT_RE = re.compile(
    r"rate.?limit|throttl|too many requests|too many tokens,? please wait", re.I
)
# "Please retry after 26 seconds", "Try again in 12.5s"
_RETRY_TEXT_RE = re.compile(
    r"(?:retry|try again) (?:after|in) (\d+(?:\.\d+)?)\s*(ms|milliseconds?|s\b|sec|minutes?)?",
    re.I,
)


# --------------------------------------------------------------------------- leitura do erro
def is_rate_limit(exc: Exception) -> bool:
    """Erro de limite de uso: status 429 ou nome/mensagem que falam em rate limit ou throttling.

    A mensagem também conta porque gateways repassam o limite do backend com outro status (ex.: ThrottlingException do
    Bedrock dentro de um erro 400 ou 500).
    """
    for source in (exc, getattr(exc, "response", None)):
        for attr in ("status_code", "status", "http_status"):
            if getattr(source, attr, None) == 429:
                return True
    return bool(_RATE_LIMIT_RE.search(f"{type(exc).__name__}: {exc}"))


def retry_after(exc: Exception) -> float | None:
    """Segundos que o provedor pediu para esperar (cabeçalho Retry-After ou texto do erro); None se não disse."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        try:
            return max(0.0, float(headers.get(name)) * scale)
        except (TypeError, ValueError, AttributeError):
            continue  # ausente ou em formato de data
    if m := _RETRY_TEXT_RE.search(str(exc)):
        unit = (m.group(2) or "s").lower()
        scale = 0.001 if unit.startswith(("ms", "milli")) else 60 if unit.startswith("min") else 1
        return float(m.group(1)) * scale
    return None


def rate_limit_delay(exc: Exception, attempt: int) -> float:
    """Espera antes da nova tentativa: a pedida pelo provedor ou a exponencial, a que for maior, com até 10% de sorteio.

    Args:
        exc: erro de limite de uso recebido.
        attempt: quantas vezes esta chamada já tinha sido recusada (0 na primeira).
    """
    backoff = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** min(attempt, 10))
    return max(backoff, retry_after(exc) or 0.0) * (1 + random.random() / 10)


# --------------------------------------------------------------------------- tempo de espera da chamada
class WaitClock:
    """Tempo que uma chamada passou esperando vaga ou cota, e o aviso de que ela foi abandonada pelo vigia."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = 0.0
        self._since: float | None = None
        self._release: Callable[[], None] | None = None
        self.abandoned = False

    @contextmanager
    def pause(self) -> Iterator[None]:
        """Conta como espera o tempo dentro do bloco."""
        with self._lock:
            self._since = time.monotonic()
        try:
            yield
        finally:
            with self._lock:
                self._total += time.monotonic() - (self._since or 0.0)
                self._since = None

    def total(self) -> float:
        """Segundos de espera até agora, incluindo a que está em andamento."""
        with self._lock:
            ongoing = time.monotonic() - self._since if self._since is not None else 0.0
            return self._total + ongoing

    def hold(self, release: Callable[[], None]) -> None:
        """Guarda como devolver a vaga ocupada pela chamada; se ela já foi abandonada, devolve na hora."""
        with self._lock:
            self._release = release
            abandoned = self.abandoned
        if abandoned:
            release()

    def abandon(self) -> None:
        """O vigia desistiu da chamada: devolve a vaga (a thread presa não bloqueia as outras) e impede novas tentativas."""
        with self._lock:
            self.abandoned = True
            release = self._release
        if release:
            release()


# relógio da chamada em andamento (llm.run_with_deadline); None fora do vigia
wait_clock: ContextVar[WaitClock | None] = ContextVar("atest_wait_clock", default=None)


# --------------------------------------------------------------------------- fila por modelo
class RateGate:
    """Fila de um modelo: no máximo `max_concurrent` chamadas ao mesmo tempo, e nenhuma durante a pausa por cota."""

    def __init__(self, max_concurrent: int):
        self.max_concurrent = max_concurrent
        self._cond = threading.Condition()
        self._running = 0
        self._blocked_until = 0.0

    def block(self, seconds: float) -> None:
        """Segura as próximas chamadas do modelo por `seconds` (vale a pausa que terminar por último)."""
        with self._cond:
            self._blocked_until = max(self._blocked_until, time.monotonic() + seconds)

    @contextmanager
    def slot(self, task: str) -> Iterator[None]:
        """Espera a pausa e uma vaga, e ocupa a vaga durante o bloco.

        Raises:
            ProviderError: o vigia já desistiu desta chamada (ninguém espera a resposta; não gasta cota com ela).
        """
        clock = wait_clock.get() or WaitClock()
        with clock.pause():
            self._acquire(task, clock)
        release = self._releaser()
        clock.hold(release)
        try:
            yield
        finally:
            release()

    def _acquire(self, task: str, clock: WaitClock) -> None:
        with self._cond:
            while True:
                if clock.abandoned:
                    raise ProviderError(f"[{task}] chamada abandonada", transient=True)
                pause = self._blocked_until - time.monotonic()
                if pause <= 0 and self._running < self.max_concurrent:
                    self._running += 1
                    return
                # acorda quando uma vaga abre, quando a pausa termina ou, no máximo, a cada 5 s
                self._cond.wait(min(pause, 5.0) if pause > 0 else 5.0)

    def _releaser(self) -> Callable[[], None]:
        """Função que devolve a vaga uma única vez (a chamada e o vigia podem chamá-la)."""
        done = False

        def release() -> None:
            nonlocal done
            with self._cond:
                if not done:
                    done = True
                    self._running -= 1
                    self._cond.notify_all()

        return release
