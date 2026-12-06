"""Token usage of every model call, and the sinks that persist it (I20).

Each provider call reports an `LlmUsage` to a `UsageSink`: a no-op sink in the tests, an
in-memory list for assertions, or `DbUsageSink` for the `llm_usage` table that feeds the BI
view `bi.v_llm_usage_daily`. Recording spend must never take the agent down: a failing sink
logs a warning and swallows the error.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LlmUsage:
    """One model call: what was asked, how many tokens it billed and how long it took."""

    component: str
    provider: str
    model: str
    input_tokens: int = 0  # includes cached input tokens
    cached_input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    batch: bool = False
    latency_ms: int = 0
    error: str | None = None


class UsageSink(Protocol):
    """Anything that accepts one `LlmUsage` per model call."""

    def record(self, usage: LlmUsage) -> None: ...


class NullUsageSink:
    """Sink that discards every record; the default when nothing is configured."""

    def record(self, usage: LlmUsage) -> None:
        return None


@dataclass(slots=True)
class InMemoryUsageSink:
    """Sink that keeps every record in a list, for the tests."""

    records: list[LlmUsage] = field(default_factory=list)

    def record(self, usage: LlmUsage) -> None:
        self.records.append(usage)


class DbUsageSink:
    """Sink that inserts one `llm_usage` row per call; never raises."""

    def __init__(self, session_factory: Callable[[], AbstractContextManager[Session]]) -> None:
        self._session_factory = session_factory

    def record(self, usage: LlmUsage) -> None:
        try:
            with self._session_factory() as session:
                session.execute(
                    text(
                        "insert into llm_usage "
                        "(component, provider, model, input_tokens, cached_input_tokens, "
                        "output_tokens, thinking_tokens, batch, latency_ms, error) "
                        "values (:component, :provider, :model, :input_tokens, "
                        ":cached_input_tokens, :output_tokens, :thinking_tokens, :batch, "
                        ":latency_ms, :error)"
                    ),
                    {
                        "component": usage.component,
                        "provider": usage.provider,
                        "model": usage.model,
                        "input_tokens": usage.input_tokens,
                        "cached_input_tokens": usage.cached_input_tokens,
                        "output_tokens": usage.output_tokens,
                        "thinking_tokens": usage.thinking_tokens,
                        "batch": usage.batch,
                        "latency_ms": usage.latency_ms,
                        "error": usage.error,
                    },
                )
                session.commit()
        except Exception as exc:  # spend logging must not take the agent down
            logger.warning("could not record llm usage: %s", exc)


#: Process-wide sink; `NullUsageSink` until an entry point installs the database one.
_sink: UsageSink = NullUsageSink()

#: Component of the call in progress: a policy sets it, the providers read it.
_component: ContextVar[str] = ContextVar("llm_usage_component", default="unknown")


def set_usage_sink(sink: UsageSink) -> UsageSink:
    """Install `sink`, returning the previous one so tests can restore it."""
    global _sink
    previous = _sink
    _sink = sink
    return previous


def get_usage_sink() -> UsageSink:
    """The sink currently installed."""
    return _sink


def record_usage(usage: LlmUsage) -> None:
    """Report one call to the sink; a failing sink is logged and never propagated."""
    try:
        _sink.record(usage)
    except Exception as exc:  # spend logging must not take the agent down
        logger.warning("could not record llm usage: %s", exc)


@contextmanager
def usage_component(name: str) -> Iterator[None]:
    """Label the model calls made inside the block with `name` (nesting restores the parent)."""
    token = _component.set(name)
    try:
        yield
    finally:
        _component.reset(token)


def current_component() -> str:
    """The component of the call in progress."""
    return _component.get()


@contextmanager
def timed() -> Iterator[Callable[[], int]]:
    """Measure elapsed milliseconds with `time.perf_counter`; yields the reading function."""
    start = time.perf_counter()
    yield lambda: int((time.perf_counter() - start) * 1000)


def install_db_usage_sink() -> None:
    """Install `DbUsageSink` on the application database (imported here to avoid a cycle)."""
    from smart_basket.db import session_scope

    set_usage_sink(DbUsageSink(session_scope))
