"""Database executors and runner of the price watcher (ADR 0022, iteration 19). Implemented in E1b.

Contract fixed in Ola 0, used by the worker job (E3):

`run_watcher_agent(session, *, policy=None, settings=None, chain_code=None, dry_run=False,
limit=None, observations=None)` returns a dict with the keys `run_id` (UUID or None on dry run),
`observations` (anomalies classified), `detected` (anomalies the sweep found), `written`,
`refreshed`, `resolved`, `promo_ended` (rises explained by an ended web offer), `price_returned`
(rises back to a price the product already had), `by_classification`
(dict of classification to count), `steps`, `status`, `stopped_reason`, `policy_name`, `model_name`
and `dry_run`.
`policy=None` resolves the policy with `watcher_policy_from_settings(settings)`;
`observations=None` collects them with `collect_watcher_observations`. When it collects, it
sweeps the catalog, prioritizes new evidence within the limit and resolves every open
anomaly the full sweep no longer fires; observations passed in are classified as given and
never resolve anything.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent import trace
from smart_basket.agent.catalog_executors import _persist_trace
from smart_basket.agent.core import (
    ActionExecutor,
    HarnessConfig,
    Policy,
    Proposal,
)
from smart_basket.agent.watcher_agent import (
    WATCHER_AGENT_NAME,
    DefaultWatcherPolicy,
    WatcherActionKind,
    WatcherObservation,
    WatcherObservationKind,
    WatcherState,
    _NoOpWatcher,
    _WatcherExecutor,
    build_simulated_watcher_executors,
    build_watcher_harness,
)
from smart_basket.agent.watcher_detector import collect_watcher_observations
from smart_basket.agent.watcher_policies import watcher_policy_from_settings
from smart_basket.config import Settings, get_settings

_OPEN_UPSERT = """
insert into price_anomaly
    (run_id, chain_id, zone_id, product_id, canonical_id, anomaly_kind, classification,
     severity, observed_value, baseline_value, delta_pct, summary, evidence_json,
     policy_name, status, last_seen_at)
values
    (:run_id, :chain_id, :zone_id, :product_id, :canonical_id, :anomaly_kind, :classification,
     :severity, :observed_value, :baseline_value, :delta_pct, :summary,
     cast(:evidence as jsonb), :policy_name, 'open', now())
on conflict (anomaly_kind, chain_id, (coalesce(product_id, 0)))
where status = 'open'
do update set
    zone_id = excluded.zone_id,
    canonical_id = excluded.canonical_id,
    classification = excluded.classification,
    severity = excluded.severity,
    observed_value = excluded.observed_value,
    baseline_value = excluded.baseline_value,
    delta_pct = excluded.delta_pct,
    summary = excluded.summary,
    evidence_json = excluded.evidence_json,
    run_id = excluded.run_id,
    policy_name = excluded.policy_name,
    last_seen_at = now()
returning id, (xmax = 0) as inserted
"""

_DISMISS_OPEN = """
update price_anomaly set
    zone_id = :zone_id,
    canonical_id = :canonical_id,
    status = 'dismissed',
    classification = :classification,
    severity = :severity,
    observed_value = :observed_value,
    baseline_value = :baseline_value,
    delta_pct = :delta_pct,
    summary = :summary,
    evidence_json = cast(:evidence as jsonb),
    run_id = :run_id,
    policy_name = :policy_name,
    last_seen_at = now()
where anomaly_kind = :anomaly_kind and chain_id = :chain_id
    and coalesce(product_id, 0) = coalesce(:product_id, 0)
    and status = 'open'
returning id
"""

_RESOLVE_OPEN_KEY = """
update price_anomaly set status = 'resolved', resolved_at = now()
where anomaly_kind = :anomaly_kind and chain_id = :chain_id
    and coalesce(product_id, 0) = coalesce(:product_id, 0)
    and status = 'open'
"""

_FIND_DISMISSED = """
select id from price_anomaly
where anomaly_kind = :anomaly_kind and chain_id = :chain_id
    and coalesce(product_id, 0) = coalesce(:product_id, 0)
    and status = 'dismissed'
order by id
limit 1
"""

_REFRESH_DISMISSED = """
update price_anomaly set
    zone_id = :zone_id,
    canonical_id = :canonical_id,
    observed_value = :observed_value,
    baseline_value = :baseline_value,
    delta_pct = :delta_pct,
    severity = :severity,
    summary = :summary,
    policy_name = :policy_name,
    last_seen_at = now(),
    evidence_json = cast(:evidence as jsonb),
    run_id = :run_id
where id = :id
"""

_INSERT_DISMISSED = """
insert into price_anomaly
    (run_id, chain_id, zone_id, product_id, canonical_id, anomaly_kind, classification,
     severity, observed_value, baseline_value, delta_pct, summary, evidence_json,
     policy_name, status, last_seen_at)
values
    (:run_id, :chain_id, :zone_id, :product_id, :canonical_id, :anomaly_kind, :classification,
     :severity, :observed_value, :baseline_value, :delta_pct, :summary,
     cast(:evidence as jsonb), :policy_name, 'dismissed', now())
returning id
"""


@dataclass
class _WatcherRunTracker:
    """What the executors learn while applying: anomaly ids and how they were stored."""

    anomaly_ids: dict[int, UUID] = field(default_factory=dict)
    written: int = 0
    refreshed: int = 0


class _WatcherExecutors(dict):
    """The five DB executors plus the `step_number -> anomaly id` map of the run."""

    def __init__(self) -> None:
        super().__init__()
        self.tracker = _WatcherRunTracker()


class _DbWatcherExecutor(_WatcherExecutor):
    """Persists the record the pure template appends, keeping its `propose`/`validate` guards.

    `propose` and `validate` are inherited, so the observation rebuilt from the proposal runs
    through `validate_watcher_proposal` again: a forged proposal cannot bypass the risk rules.
    Only `apply` is extended to write the appended `anomaly_record` into `price_anomaly`.
    """

    def __init__(
        self,
        session: Session,
        *,
        run_id: UUID | None,
        policy_name: str,
        tracker: _WatcherRunTracker,
    ) -> None:
        self.session = session
        self.run_id = run_id
        self.policy_name = policy_name
        self.tracker = tracker

    def apply(self, state: WatcherState, proposal: Proposal) -> WatcherState:
        new_state = super().apply(state, proposal)
        record = new_state.anomalies[-1]
        anomaly_id, outcome = _persist_anomaly(
            self.session, record, run_id=self.run_id, policy_name=self.policy_name
        )
        self.tracker.anomaly_ids[record["step_number"]] = anomaly_id
        if outcome == "written":
            self.tracker.written += 1
        else:
            self.tracker.refreshed += 1
        return new_state


class _DbRecordAlert(_DbWatcherExecutor):
    """Records a market event."""

    kind = WatcherActionKind.REGISTRAR_ALERTA


class _DbRecordDataError(_DbWatcherExecutor):
    """Records a data error."""

    kind = WatcherActionKind.MARCAR_ERROR_DATO


class _DbRecordFalsePositive(_DbWatcherExecutor):
    """Dismisses the anomaly, which the persisted row reflects as `dismissed`."""

    kind = WatcherActionKind.MARCAR_FALSO_POSITIVO


class _DbRecordReview(_DbWatcherExecutor):
    """Leaves the anomaly open for the author."""

    kind = WatcherActionKind.ESCALAR_REVISION


def build_db_watcher_executors(
    session: Session,
    *,
    run_id: UUID | None,
    policy_name: str,
) -> dict[WatcherActionKind, ActionExecutor]:
    """The five watcher executors wired to PostgreSQL and to one run of the trace."""
    executors = _WatcherExecutors()
    tracker = executors.tracker
    executors[WatcherActionKind.REGISTRAR_ALERTA] = _DbRecordAlert(
        session, run_id=run_id, policy_name=policy_name, tracker=tracker
    )
    executors[WatcherActionKind.MARCAR_ERROR_DATO] = _DbRecordDataError(
        session, run_id=run_id, policy_name=policy_name, tracker=tracker
    )
    executors[WatcherActionKind.MARCAR_FALSO_POSITIVO] = _DbRecordFalsePositive(
        session, run_id=run_id, policy_name=policy_name, tracker=tracker
    )
    executors[WatcherActionKind.ESCALAR_REVISION] = _DbRecordReview(
        session, run_id=run_id, policy_name=policy_name, tracker=tracker
    )
    executors[WatcherActionKind.NO_HACER_NADA] = _NoOpWatcher()
    return executors


def _stored_price(value: Decimal | None) -> Decimal | None:
    """Compare at the precision PostgreSQL uses for price_anomaly."""
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if value is not None else None


def _review_batch(
    session: Session,
    observations: Sequence[WatcherObservation],
    limit: int,
    *,
    rules_only: bool,
) -> list[WatcherObservation]:
    """Prioritize new evidence, then rotate prior reviews oldest first.

    Repeating the fallback rules cannot improve an unchanged judgement. It
    would replace the model's decisions with escalations during an outage.
    """
    if limit <= 0 or not observations:
        return []
    prior = {
        (row.anomaly_kind, row.chain_id, row.product_id or 0): row
        for row in session.execute(
            text("""
            select distinct on (anomaly_kind, chain_id, coalesce(product_id, 0))
                anomaly_kind, chain_id, product_id, severity, observed_value, baseline_value,
                zone_id, canonical_id, evidence_json, status, last_seen_at, model_name,
                classification
            from price_anomaly
            where status in ('open', 'dismissed', 'acknowledged')
            order by anomaly_kind, chain_id, coalesce(product_id, 0),
                     (status='open') desc, last_seen_at desc, id desc
        """)
        )
    }
    pending = []
    for index, item in enumerate(observations):
        chain_id = item.chain_id
        if chain_id is None:
            chain_id = _chain_id_for_code(session, item.chain_code.strip())
        previous = prior.get((item.kind.value, chain_id, item.product_id or 0))
        evidence = {
            **item.to_dict()["details"],
            "product_name": item.product_name,
            "canonical_name": item.canonical_name,
        }
        unchanged = (
            previous is not None
            and previous.severity == item.severity.value
            and previous.observed_value == _stored_price(item.observed_value)
            and previous.baseline_value == _stored_price(item.baseline_value)
            and previous.zone_id == item.zone_id
            and previous.canonical_id == item.canonical_id
            and previous.evidence_json == evidence
        )
        severity = {"critical": 0, "high": 1, "medium": 2, "low": 3}[item.severity.value]
        if previous is None:
            priority = (0, severity, 0, index)
        elif (
            item.kind is WatcherObservationKind.SHRINKFLATION
            and previous.classification == "data_error"
            and previous.evidence_json.get("measurement_basis") == "archived_inputs"
        ):
            # A reviewed tariff pair is settled for both policies. When either
            # period or the pack changes, even the fallback must see it again.
            if unchanged and previous.status == "open":
                continue
            priority = (0, severity, 1, previous.last_seen_at.timestamp())
        elif not unchanged:
            # Nearby peer prices and counts drift daily. A fallback escalation
            # alone should not erase a prior judgement about an unchanged price.
            same_product = (
                previous.severity == item.severity.value
                and previous.observed_value == _stored_price(item.observed_value)
                and previous.zone_id == item.zone_id
                and previous.canonical_id == item.canonical_id
                and previous.evidence_json.get("product_name") == item.product_name
            )
            if rules_only and same_product and previous.classification != "needs_review":
                continue
            priority = (0, severity, 1, previous.last_seen_at.timestamp())
        elif previous.status != "open" or rules_only:
            continue
        else:
            unjudged = previous.classification == "needs_review" and not previous.model_name
            priority = (1 if unjudged else 2, previous.last_seen_at.timestamp(), 0, index)
        pending.append((priority, item))
    return [item for _, item in sorted(pending, key=lambda pair: pair[0])[:limit]]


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

    A dry run uses the simulated executors and writes neither `agent_run` nor `price_anomaly`.
    A real run stores its trace in `agent_run`/`agent_step`, upserts one row per record (open
    anomalies deduplicated by kind, chain and product; false positives handled explicitly),
    joins the `confidence` and `model_name` of the trace step afterwards and, on a collected
    sweep, resolves every open anomaly the full catalog no longer fires, even when only the
    selected batch was classified. The caller owns the transaction and commits.
    """
    active_settings = settings if settings is not None else get_settings()
    chosen_policy = policy if policy is not None else watcher_policy_from_settings(active_settings)
    effective_limit = limit if limit is not None else active_settings.watcher_max_observations
    collected_here = observations is None
    stats: dict[str, int] = {}
    if observations is None:
        full = list(
            collect_watcher_observations(
                session, active_settings, chain_code=chain_code, limit=None, stats=stats
            )
        )
        collected = _review_batch(
            session,
            full,
            effective_limit,
            rules_only=isinstance(chosen_policy, DefaultWatcherPolicy),
        )
        detected = len(full)
    else:
        collected = list(observations)
        full = collected
        detected = len(collected)

    state = WatcherState(observations=tuple(collected))
    per_step_ms = 1_000 if isinstance(chosen_policy, DefaultWatcherPolicy) else 10_000
    config = HarnessConfig(
        max_steps=max(1, len(collected)),
        max_retries=2,
        time_budget_ms=max(60_000, per_step_ms * max(1, len(collected))),
        low_confidence_threshold=active_settings.watcher_low_confidence_threshold,
    )
    harness = build_watcher_harness(config)

    if dry_run:
        result = harness.run(state, chosen_policy, build_simulated_watcher_executors())
        return _summary(
            result=result,
            observations=len(collected),
            detected=detected,
            run_id=None,
            written=0,
            refreshed=0,
            resolved=0,
            promo_ended=stats.get("promo_ended", 0),
            price_returned=stats.get("price_returned", 0),
            policy_name=chosen_policy.name,
            dry_run=True,
        )

    run_id = trace.create_run(
        session,
        agent_name=WATCHER_AGENT_NAME,
        policy_name=chosen_policy.name,
        state_json=state.to_dict(),
    )
    executors = build_db_watcher_executors(session, run_id=run_id, policy_name=chosen_policy.name)
    result = harness.run(state, chosen_policy, executors)
    _persist_trace(session, run_id, result)
    trace.update_run(session, run_id, model_name=result.model_name)
    _join_trace_to_anomalies(session, executors.tracker.anomaly_ids, result)

    resolved = 0
    if collected_here:
        resolved = _resolve_missing_anomalies(session, full, chain_code=chain_code)

    return _summary(
        result=result,
        observations=len(collected),
        detected=detected,
        run_id=run_id,
        written=executors.tracker.written,
        refreshed=executors.tracker.refreshed,
        resolved=resolved,
        promo_ended=stats.get("promo_ended", 0),
        price_returned=stats.get("price_returned", 0),
        policy_name=chosen_policy.name,
        dry_run=False,
    )


def _summary(
    *,
    result: Any,
    observations: int,
    detected: int,
    run_id: UUID | None,
    written: int,
    refreshed: int,
    resolved: int,
    promo_ended: int,
    price_returned: int,
    policy_name: str,
    dry_run: bool,
) -> dict[str, Any]:
    """The documented summary of one watcher run."""
    return {
        "run_id": run_id,
        "observations": observations,
        "detected": detected,
        "written": written,
        "refreshed": refreshed,
        "resolved": resolved,
        "promo_ended": promo_ended,
        "price_returned": price_returned,
        "by_classification": dict(
            Counter(record["classification"] for record in result.state.anomalies)
        ),
        "steps": len(result.steps),
        "status": result.status.value,
        "stopped_reason": result.stopped_reason,
        "policy_name": policy_name,
        "model_name": result.model_name,
        "dry_run": dry_run,
    }


def _join_trace_to_anomalies(session: Session, anomaly_ids: dict[int, UUID], result: Any) -> None:
    """Copy the confidence and the model of each trace step onto its anomaly row.

    A step the rules decided on the model's behalf (`used_default`) got no model answer, so its
    anomaly keeps `model_name` NULL instead of attributing the decision to the model.
    """
    for step in result.steps:
        anomaly_id = anomaly_ids.get(step.step_number)
        if anomaly_id is None:
            continue
        session.execute(
            text(
                "update price_anomaly set confidence = :confidence, model_name = :model_name "
                "where id = :id"
            ),
            {
                "confidence": _clamp_confidence(step.confidence),
                "model_name": None if step.used_default else result.model_name,
                "id": anomaly_id,
            },
        )


def _resolve_missing_anomalies(
    session: Session,
    observations: Sequence[WatcherObservation],
    *,
    chain_code: str | None,
) -> int:
    """Close every open anomaly whose key this full sweep no longer fired.

    With `chain_code`, only rows of that chain are considered, so a sweep of one chain never
    resolves another chain's anomalies.
    """
    sweep_keys = _sweep_keys(session, observations)
    sql = "select id, anomaly_kind, chain_id, product_id from price_anomaly where status = 'open'"
    params: dict[str, Any] = {}
    if chain_code is not None:
        sql += " and chain_id = :chain_id"
        params["chain_id"] = _chain_id_for_code(session, chain_code)
    missing = [
        row.id
        for row in session.execute(text(sql), params).all()
        if (row.anomaly_kind, row.chain_id, row.product_id or 0) not in sweep_keys
    ]
    if not missing:
        return 0
    resolved = session.execute(
        text(
            "update price_anomaly set status = 'resolved', resolved_at = now() "
            "where id = any(:ids) and status = 'open' returning id"
        ),
        {"ids": missing},
    ).all()
    return len(resolved)


def _sweep_keys(
    session: Session, observations: Sequence[WatcherObservation]
) -> set[tuple[str, int, int]]:
    """The `(anomaly_kind, chain_id, product_id or 0)` keys the sweep still fires."""
    cache: dict[str, int | None] = {}
    keys: set[tuple[str, int, int]] = set()
    for observation in observations:
        chain_id = observation.chain_id
        if chain_id is None:
            code = observation.chain_code.strip()
            if code not in cache:
                cache[code] = _chain_id_for_code(session, code) if code else None
            chain_id = cache[code]
        if chain_id is None:
            continue
        keys.add((observation.kind.value, chain_id, observation.product_id or 0))
    return keys


def _persist_anomaly(
    session: Session,
    record: dict[str, Any],
    *,
    run_id: UUID | None,
    policy_name: str,
) -> tuple[UUID, str]:
    """Write one `anomaly_record` and return its id and whether it was written or refreshed."""
    chain_id = _resolve_chain_id(session, record)
    params = _record_params(record, chain_id=chain_id, run_id=run_id, policy_name=policy_name)
    with session.begin_nested():
        if record["status"] == "dismissed":
            return _persist_dismissed(session, params)
        row = session.execute(text(_OPEN_UPSERT), params).one()
        return row.id, "written" if row.inserted else "refreshed"


def _persist_dismissed(session: Session, params: dict[str, Any]) -> tuple[UUID, str]:
    """Handle the false positive path, which the open-only dedupe index does not cover.

    A key keeps at most one dismissed row: when one already exists, it is refreshed and any open
    row of the same key (opened by an earlier, different judgement) is resolved in its favour.
    """
    dismissed_id = session.execute(text(_FIND_DISMISSED), params).scalar_one_or_none()
    if dismissed_id is not None:
        session.execute(text(_RESOLVE_OPEN_KEY), params)
        session.execute(text(_REFRESH_DISMISSED), {**params, "id": dismissed_id})
        return dismissed_id, "refreshed"
    open_id = session.execute(text(_DISMISS_OPEN), params).scalar_one_or_none()
    if open_id is not None:
        return open_id, "refreshed"
    new_id = session.execute(text(_INSERT_DISMISSED), params).scalar_one()
    return new_id, "written"


def _record_params(
    record: dict[str, Any],
    *,
    chain_id: int,
    run_id: UUID | None,
    policy_name: str,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "chain_id": chain_id,
        "zone_id": record.get("zone_id"),
        "product_id": record.get("product_id"),
        "canonical_id": record.get("canonical_id"),
        "anomaly_kind": record["anomaly_kind"],
        "classification": record["classification"],
        "severity": record["severity"],
        "observed_value": record.get("observed_value"),
        "baseline_value": record.get("baseline_value"),
        "delta_pct": record.get("delta_pct"),
        "summary": record["summary"],
        "evidence": json.dumps(record.get("evidence") or {}, ensure_ascii=False),
        "policy_name": policy_name,
    }


def _resolve_chain_id(session: Session, record: dict[str, Any]) -> int:
    """The record's chain id, or the one the database holds for its code."""
    if record.get("chain_id") is not None:
        return int(record["chain_id"])
    code = (record.get("chain_code") or "").strip()
    if not code:
        raise ValueError("cannot attribute the anomaly: the observation has no chain")
    chain_id = _chain_id_for_code(session, code)
    if chain_id is None:
        raise ValueError(f"chain {code!r} does not exist")
    return chain_id


def _chain_id_for_code(session: Session, code: str) -> int | None:
    return session.execute(
        text("select id from chain where code = :code"), {"code": code}
    ).scalar_one_or_none()


def _clamp_confidence(value: Any) -> float | None:
    """A confidence in [0, 1]; None stays None and unparsable values become None."""
    if value is None:
        return None
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return min(1.0, max(0.0, number))
