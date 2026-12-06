"""Usage sinks: in-memory list, no-op and a database sink that never propagates errors."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from smart_basket.llm.usage import DbUsageSink, InMemoryUsageSink, LlmUsage, NullUsageSink


def _usage() -> LlmUsage:
    return LlmUsage(
        component="catalog",
        provider="deepseek",
        model="deepseek-flash",
        input_tokens=10,
        output_tokens=4,
        latency_ms=25,
    )


def test_in_memory_sink_keeps_every_record() -> None:
    sink = InMemoryUsageSink()

    sink.record(_usage())
    sink.record(_usage())

    assert len(sink.records) == 2
    assert sink.records[0].component == "catalog"
    assert sink.records[0].input_tokens == 10


def test_null_sink_does_not_fail() -> None:
    NullUsageSink().record(_usage())


class _BoomSession:
    def execute(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("database down")

    def commit(self) -> None:
        raise AssertionError("commit must not be reached")


@contextmanager
def _boom_factory() -> Iterator[_BoomSession]:
    yield _BoomSession()


def test_db_sink_swallows_database_errors() -> None:
    DbUsageSink(_boom_factory).record(_usage())
