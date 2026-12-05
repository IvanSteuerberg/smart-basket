"""Token usage of every model call, and the sinks that persist it (I20).

Each provider call reports an `LlmUsage` to a `UsageSink`: a no-op sink in the tests, an
in-memory list for assertions, or `DbUsageSink` for the `llm_usage` table that feeds the BI
view `bi.v_llm_usage_daily`. Recording spend must never take the agent down: a failing sink
logs a warning and swallows the error.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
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
