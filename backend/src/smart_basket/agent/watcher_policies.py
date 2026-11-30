"""Model policies of the price watcher (ADR 0022, iteration 19). Implemented in E2.

Contract fixed in Ola 0: `watcher_policy_from_settings` never raises for a missing key or an
unknown policy name; it degrades to `DefaultWatcherPolicy` (NFR-09).
"""

from __future__ import annotations

from smart_basket.agent.core import Policy
from smart_basket.agent.watcher_agent import DefaultWatcherPolicy
from smart_basket.config import Settings


def watcher_policy_from_settings(
    settings: Settings,
    policy_override: str | None = None,
    model_override: str | None = None,
) -> Policy:
    """The watcher policy configured in `settings` (stub until E2: always the default)."""
    del settings, policy_override, model_override
    return DefaultWatcherPolicy()
