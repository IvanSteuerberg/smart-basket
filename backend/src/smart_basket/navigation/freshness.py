"""When an answer kept in memory is too old.

On its own, a cache forgets an entry after its time to live and the next shopper waits for the
new one. While the API watches the catalog (`api/warmup.py`), an entry is good until the
watcher replaces it, which it does behind the requests: they read the old one meanwhile. An
entry the refresh did not reach is read again by the first request after it.
"""

from __future__ import annotations

import time
from contextvars import ContextVar

#: When the running refresh started, only inside the requests the watcher makes.
refresh_started: ContextVar[float | None] = ContextVar("refresh_started", default=None)


class CatalogWatch:
    """Whether somebody replaces the entries when the catalog changes, and how many times it has.

    `generation` grows with every finished refresh: an answer of an older one is not reused.
    """

    def __init__(self) -> None:
        self.active = False
        self.generation = 0
        #: When the last finished refresh started: what is older belongs to the old catalog.
        self.refreshed_from = float("-inf")


watch = CatalogWatch()


def expired(stored_at: float, ttl_seconds: float, now: float) -> bool:
    """Whether an entry stored at `stored_at` has to be read again by this request."""
    started = refresh_started.get()
    if started is not None:
        return stored_at < started
    if watch.active:
        return stored_at < watch.refreshed_from
    return now - stored_at >= ttl_seconds


def refresh_now() -> float:
    """The clock the refresh is measured with, the one of the caches."""
    return time.monotonic()
