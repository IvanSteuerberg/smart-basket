"""Deterministic SQL detector of the price watcher (ADR 0022, iteration 19). Implemented in E1a.

Contract fixed in Ola 0: the detector reads the catalog and price tables and returns typed
`WatcherObservation`s; it never writes. `details` carry the evidence keys used by the frozen
scenarios in `backend/tests/agent/watcher_scenarios/` (amounts as decimal strings).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from smart_basket.agent.watcher_agent import WatcherObservation
from smart_basket.config import Settings


def collect_watcher_observations(
    session: Session,
    settings: Settings | None = None,
    *,
    chain_code: str | None = None,
    limit: int | None = None,
) -> list[WatcherObservation]:
    """All current observations, ordered by severity (critical first) and deduplicated.

    Stub until E1a: returns no observations.
    """
    del session, settings, chain_code, limit
    return []
