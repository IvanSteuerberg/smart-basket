"""Database executors and runner of the price watcher (ADR 0022, iteration 19). Implemented in E1b.

Contract fixed in Ola 0, used by the worker job (E3):

`run_watcher_agent(session, *, policy=None, settings=None, chain_code=None, dry_run=False,
limit=None, observations=None)` returns a dict with the keys `run_id` (UUID or None on dry run),
`observations`, `written`, `refreshed`, `resolved`, `by_classification` (dict of classification
to count), `steps`, `status`, `stopped_reason`, `policy_name`, `model_name` and `dry_run`.
`policy=None` resolves the policy with `watcher_policy_from_settings(settings)`;
`observations=None` collects them with `collect_watcher_observations`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from smart_basket.agent.core import Policy
from smart_basket.agent.watcher_agent import WatcherObservation
from smart_basket.config import Settings


def run_watcher_agent(
    session: Session,
    *,
    policy: Policy | None = None,
    settings: Settings | None = None,
    chain_code: str | None = None,
    dry_run: bool = False,
    limit: int | None = None,
    observations: Sequence[WatcherObservation] | None = None,
) -> dict[str, Any]:
    """Run the watcher over the detector's observations and persist anomalies and trace.

    Stub until E1b.
    """
    del session, policy, settings, chain_code, dry_run, limit, observations
    raise NotImplementedError("run_watcher_agent is implemented in I19 E1b")
