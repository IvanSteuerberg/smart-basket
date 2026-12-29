"""The reader of the shelves of this process: one index, its two models and the waiting."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable

from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.db.engine import session_scope
from smart_basket.reader.service import ShelfReader, wait_for
from smart_basket.reader.shelves import load_shelves

#: The names on sale change with the nightly crawl.
SHELVES_SECONDS = 21_600.0

#: A list asks for some twenty things at once, and the provider refuses those beyond its limit.
RETRIES = 6

_lock = threading.Lock()
_reader: ShelfReader | None = None
_built = 0.0


def shelf_reader(session: Session) -> ShelfReader | None:
    """The reader, or None when it is off or has no model to ask."""
    from smart_basket.llm.claude import AnthropicProvider
    from smart_basket.llm.openai import openai_provider

    global _reader, _built
    settings = get_settings()
    use_openai = settings.llm_provider == "openai"
    key = settings.openai_api_key if use_openai else settings.anthropic_api_key
    if not settings.line_reader or not key:
        return None
    with _lock:
        if _reader is None or time.monotonic() - _built > SHELVES_SECONDS:
            timeout = settings.llm_timeout_seconds
            if use_openai:
                model = settings.openai_model
                lines = openai_provider(settings)
                judge = openai_provider(settings, timeout=2 * timeout)
            else:
                model = settings.anthropic_model
                lines = AnthropicProvider(
                    key, model, timeout, effort=settings.line_reader_effort, retries=RETRIES
                )
                judge = AnthropicProvider(
                    key,
                    model,
                    2 * timeout,
                    effort=settings.line_reader_effort,
                    thinking="adaptive",
                    retries=RETRIES,
                )
            _reader = ShelfReader(
                lines,
                judge,
                load_shelves(session),
                session_scope,
                model,
            )
            _built = time.monotonic()
        return _reader


def wait_for_reading(session: Session, lines: Iterable[str]) -> None:
    """Holds a plan until its lines are judged, within the time the settings give."""
    settings = get_settings()
    if settings.line_reader:
        wait_for(session, lines, settings.line_reader_wait_seconds)
