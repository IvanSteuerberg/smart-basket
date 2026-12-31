"""Pure core of the price watcher agent (ADR 0022, iteration 19).

The price watcher runs after every ingest: a deterministic SQL detector emits typed observations
about price anomalies (`price_spike`, `price_drop`, `unit_price_outlier`, `shrinkflation`,
`promo_anomaly`, `ingest_drop`) and the agent classifies each one with a closed set of five
actions. It reuses the shared perceive-act harness (`AgentHarness`) — its limits, retries,
two-phase `propose → validate → apply` and trace — with its own observation and action
vocabulary, candidate generation and conservative fallback policy.

ADR 0022 grades autonomy by risk: a classification the agent is confident about is recorded, but
the risk rules are enforced by code in `validate()`, never by the policy, so a wrong model answer
degrades to a review item instead of silencing a real anomaly: an ingest drop, an impossible
promotion, a critical severity or an extreme unit-price outlier can never be dismissed as a
false positive, and a price jump whose detector found no backing evidence cannot be recorded as
a market event (iteration 22).

This module is pure: no database, no ORM and no network. The SQL detector, the DB-backed
executors and the sweep orchestration live elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Any

# shared helpers of the system agents
from smart_basket.agent.catalog_agent import _int_value, _records, _text
from smart_basket.agent.core import (
    ActionExecutor,
    AgentHarness,
    HarnessConfig,
    PolicyDecision,
    Proposal,
)
from smart_basket.agent.observations import jsonable
from smart_basket.agent.state import RunStatus

#: Name the harness and the trace use for this agent.
WATCHER_AGENT_NAME = "watcher"

#: Below this confidence the harness escalates to the author instead of trusting the model.
DEFAULT_WATCHER_LOW_CONFIDENCE = 0.65

#: An outlier this far from the canonical median (with enough peers) is never silenced.
EXTREME_OUTLIER_HIGH = Decimal("10")
EXTREME_OUTLIER_LOW = Decimal("0.1")
EXTREME_OUTLIER_MIN_PEERS = 5

#: A content this near the one in the title is the same: the page was read well.
_READ_WELL = Decimal("0.05")


class WatcherObservationKind(StrEnum):
    """The six anomaly phenomena the SQL detector emits; values equal its `anomaly_kind`."""

    PRICE_SPIKE = "price_spike"
    PRICE_DROP = "price_drop"
    UNIT_PRICE_OUTLIER = "unit_price_outlier"
    SHRINKFLATION = "shrinkflation"
    PROMO_ANOMALY = "promo_anomaly"
    INGEST_DROP = "ingest_drop"


class WatcherActionKind(StrEnum):
    """The five actions of the closed price-watcher set."""

    REGISTRAR_ALERTA = "registrar_alerta"
    MARCAR_ERROR_DATO = "marcar_error_dato"
    MARCAR_FALSO_POSITIVO = "marcar_falso_positivo"
    ESCALAR_REVISION = "escalar_revision"
    NO_HACER_NADA = "no_hacer_nada"


class WatcherSeverity(StrEnum):
    """How loud the detector considers an anomaly."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AnomalyClassification(StrEnum):
    """What the agent concluded about an anomaly, recorded next to the observation."""

    MARKET_EVENT = "market_event"
    DATA_ERROR = "data_error"
    FALSE_POSITIVE = "false_positive"
    NEEDS_REVIEW = "needs_review"


#: Classification each recording action writes (`no_hacer_nada` writes nothing).
ACTION_CLASSIFICATION: dict[WatcherActionKind, AnomalyClassification] = {
    WatcherActionKind.REGISTRAR_ALERTA: AnomalyClassification.MARKET_EVENT,
    WatcherActionKind.MARCAR_ERROR_DATO: AnomalyClassification.DATA_ERROR,
    WatcherActionKind.MARCAR_FALSO_POSITIVO: AnomalyClassification.FALSE_POSITIVE,
    WatcherActionKind.ESCALAR_REVISION: AnomalyClassification.NEEDS_REVIEW,
}

#: The fixed order in which `valid_watcher_actions` offers the action kinds.
_WATCHER_ACTION_ORDER: tuple[WatcherActionKind, ...] = (
    WatcherActionKind.REGISTRAR_ALERTA,
    WatcherActionKind.MARCAR_ERROR_DATO,
    WatcherActionKind.MARCAR_FALSO_POSITIVO,
    WatcherActionKind.ESCALAR_REVISION,
    WatcherActionKind.NO_HACER_NADA,
)

#: Spanish labels of the candidates the policy chooses from.
_WATCHER_LABELS: dict[WatcherActionKind, str] = {
    WatcherActionKind.REGISTRAR_ALERTA: "Registrar alerta de mercado",
    WatcherActionKind.MARCAR_ERROR_DATO: "Marcar como error de dato",
    WatcherActionKind.MARCAR_FALSO_POSITIVO: "Marcar como falso positivo",
    WatcherActionKind.ESCALAR_REVISION: "Escalar a revisión del autor",
    WatcherActionKind.NO_HACER_NADA: "No hacer nada",
}

#: The fixed table of the deterministic degradation mode, by observation kind.
_DEFAULT_WATCHER_TARGETS: dict[WatcherObservationKind, WatcherActionKind] = {
    WatcherObservationKind.PROMO_ANOMALY: WatcherActionKind.MARCAR_ERROR_DATO,
    WatcherObservationKind.INGEST_DROP: WatcherActionKind.REGISTRAR_ALERTA,
}


@dataclass(frozen=True, slots=True)
class WatcherObservation:
    """One anomaly observed by the SQL detector, with the evidence the actions need.

    `product_name`, `canonical_name` and every string inside `details` are **untrusted catalog
    text**: they travel only in candidate `args` and the anomaly evidence, never in a key or in
    a policy decision. Optional `details` keys (all optional; amounts as decimal strings, counts
    as int, flags as bool, labels as str): `previous_price`, `current_price`,
    `previous_net_content`, `current_net_content`, `title_net_content`, `base_unit`, `peer_count`
    (int, other products of the same canonical/base unit), `peer_median_price`, `peer_chain_count`
    (int), `peer_chains_checked` (int), `peer_chains_moved` (int), `flyer_evidence` (str),
    `previous_was_promo` (bool), `regular_price_before_promo`, `promo_price`, `regular_price`,
    `discount_pct`, `min_peer_price`, `previous_active_products` (int),
    `current_active_products` (int), `last_ingest_status`, `hours_since_last_ingest` (int),
    `removed_products_top_category`, `removed_products_top_category_share`,
    `category_still_listed` (bool), `segment_marker`, `segment_peer_count` (int),
    `web_offer_prices_match` (a current web offer gives both prices of the observed drop),
    `segment_median`, `previous_seen_days` (int), `backing` (list of evidence labels found on a
    `price_spike` or `price_drop`; an empty list forbids recording a market alert).
    """

    kind: WatcherObservationKind
    summary: str
    chain_code: str
    severity: WatcherSeverity
    chain_id: int | None = None
    zone_id: int | None = None
    product_id: int | None = None
    canonical_id: int | None = None
    product_name: str | None = None
    canonical_name: str | None = None
    observed_value: Decimal | None = None
    baseline_value: Decimal | None = None
    delta_pct: Decimal | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "summary": self.summary,
            "chain_code": self.chain_code,
            "severity": self.severity.value,
            "chain_id": self.chain_id,
            "zone_id": self.zone_id,
            "product_id": self.product_id,
            "canonical_id": self.canonical_id,
            "product_name": self.product_name,
            "canonical_name": self.canonical_name,
            "observed_value": jsonable(self.observed_value),
            "baseline_value": jsonable(self.baseline_value),
            "delta_pct": jsonable(self.delta_pct),
            "details": jsonable(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WatcherObservation:
        return cls(
            kind=WatcherObservationKind(data["kind"]),
            summary=str(data["summary"]),
            chain_code=str(data.get("chain_code") or ""),
            severity=WatcherSeverity(data.get("severity", WatcherSeverity.MEDIUM.value)),
            chain_id=_int_value(data.get("chain_id")),
            zone_id=_int_value(data.get("zone_id")),
            product_id=_int_value(data.get("product_id")),
            canonical_id=_int_value(data.get("canonical_id")),
            product_name=_text(data.get("product_name")),
            canonical_name=_text(data.get("canonical_name")),
            observed_value=_decimal(data.get("observed_value")),
            baseline_value=_decimal(data.get("baseline_value")),
            delta_pct=_decimal(data.get("delta_pct")),
            details=dict(data.get("details") or {}),
        )


@dataclass(frozen=True, slots=True)
class WatcherCandidate:
    """One concrete option offered to the policy: a stable `key`, its kind and its arguments.

    Keys are the bare action values: untrusted catalog text travels only inside `args`, so it
    can never forge a key. `to_dict()` matches the candidate contract of the shared harness.
    """

    key: str
    kind: WatcherActionKind
    args: dict[str, Any]
    label: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind.value,
            "args": jsonable(self.args),
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WatcherCandidate:
        return cls(
            key=str(data["key"]),
            kind=WatcherActionKind(data["kind"]),
            args=dict(data.get("args") or {}),
            label=str(data["label"]),
        )


@dataclass(frozen=True, slots=True)
class WatcherState:
    """Everything one watcher run knows: pending observations and the effects so far.

    It exposes the same three fields the shared harness drives (`observations`, `steps_taken`,
    `status`), so `AgentHarness` runs it unchanged. `anomalies` are the blackboard rows the run
    writes, one per applied classification.
    """

    observations: tuple[WatcherObservation, ...] = ()
    steps_taken: int = 0
    status: RunStatus = RunStatus.RUNNING
    anomalies: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "observations": [item.to_dict() for item in self.observations],
            "steps_taken": self.steps_taken,
            "status": self.status.value,
            "anomalies": jsonable(self.anomalies),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WatcherState:
        return cls(
            observations=tuple(
                WatcherObservation.from_dict(item) for item in data.get("observations") or ()
            ),
            steps_taken=int(data.get("steps_taken", 0)),
            status=RunStatus(data.get("status", RunStatus.RUNNING.value)),
            anomalies=_records(data.get("anomalies")),
        )


def outlier_ratio(observation: WatcherObservation) -> Decimal | None:
    """`observed_value / baseline_value` with a positive baseline and a non-negative observed.

    A zero unit price is a valid (and extreme) observation, so only a negative observed value
    or a non-positive baseline makes the ratio meaningless. Returns None in those cases.
    """
    observed = observation.observed_value
    baseline = observation.baseline_value
    if observed is None or baseline is None:
        return None
    if baseline <= 0 or observed < 0:
        return None
    return observed / baseline


def forbidden_watcher_actions(
    observation: WatcherObservation,
) -> frozenset[WatcherActionKind]:
    """The actions the risk rules of ADR 0022 never allow for this observation.

    The union of the silencing rules (an ingest drop, an impossible promotion —a promo price
    that is not below the regular one—, a critical severity or an extreme unit-price outlier
    cannot be dismissed as a false positive or silenced), the extreme-outlier rule that also
    forbids recording it as a market alert, and the backing rule of iteration 22: a price jump
    whose detector found no evidence cannot be recorded as a market event either. The backing
    rule never forbids a silencing action, so it never makes an observation critical. An odd price
    per unit whose content is the one the title says was read well: it can be ordinary in its
    segment or need a person, but it is no data error.
    """
    forbidden: set[WatcherActionKind] = set(_silencing_rules(observation))
    if _is_extreme_outlier(observation):
        forbidden.add(WatcherActionKind.REGISTRAR_ALERTA)
    # The old tariff can describe a different unit or a known parser error.
    # A separate, corroborated jump in the sale price remains actionable.
    if observation.kind is WatcherObservationKind.SHRINKFLATION and observation.details.get(
        "measurement_basis"
    ):
        forbidden.add(WatcherActionKind.REGISTRAR_ALERTA)
    if _lacks_backing(observation):
        forbidden.add(WatcherActionKind.REGISTRAR_ALERTA)
    if _content_is_verified(observation):
        forbidden.add(WatcherActionKind.MARCAR_ERROR_DATO)
    return frozenset(forbidden)


def is_critical_observation(observation: WatcherObservation) -> bool:
    """Whether the anomaly cannot be silenced by any risk rule of ADR 0022.

    Computed from the silencing rules only: the backing rule of iteration 22 forbids recording
    a market alert, but a jump without evidence is still dismissible, so it is never critical.
    """
    return bool(_silencing_rules(observation))


def validate_watcher_proposal(
    action: WatcherActionKind, observation: WatcherObservation
) -> str | None:
    """The error of proposing `action` for `observation`, or None when it is allowed."""
    if not observation.chain_code.strip():
        return "the observation has no chain_code to attribute the anomaly to"
    if action in forbidden_watcher_actions(observation):
        return (
            f"action {action.value} is forbidden for {observation.kind.value} observations "
            "by the risk rules of ADR 0022"
        )
    return None


def valid_watcher_actions(
    state: WatcherState, observation: WatcherObservation
) -> tuple[WatcherCandidate, ...]:
    """List the concrete watcher actions valid for `observation` in `state`.

    One candidate per action kind in the fixed order of `_WATCHER_ACTION_ORDER`, minus the
    forbidden ones. Keys are the bare action values and the arguments are code-built: the
    model never writes them. `escalar_revision` is never forbidden, so it is always offered.
    """
    forbidden = forbidden_watcher_actions(observation)
    return tuple(
        WatcherCandidate(
            key=kind.value,
            kind=kind,
            args={"observation": observation.to_dict()},
            label=_WATCHER_LABELS[kind],
        )
        for kind in _WATCHER_ACTION_ORDER
        if kind not in forbidden
    )


class DefaultWatcherPolicy:
    """Deterministic degradation mode: a fixed table, no model, never reads untrusted text.

    Every promotion anomaly becomes `marcar_error_dato` and every ingest drop
    `registrar_alerta`; any other kind escalates to the author. It falls back to
    `escalar_revision` when the table target is not offered, which is the safe degradation
    ADR 0022 requires when the model is unavailable or keeps failing.
    """

    name = "watcher_default"

    def choose(
        self,
        state: WatcherState,
        observation: WatcherObservation,
        candidates: Sequence[WatcherCandidate],
    ) -> PolicyDecision:
        target = _DEFAULT_WATCHER_TARGETS.get(observation.kind, WatcherActionKind.ESCALAR_REVISION)
        chosen = next((item for item in candidates if item.kind is target), None)
        if chosen is None:
            chosen = next(
                (item for item in candidates if item.kind is WatcherActionKind.ESCALAR_REVISION),
                None,
            )
        if chosen is None:
            chosen = candidates[0] if candidates else None
        key = chosen.key if chosen is not None else WatcherActionKind.ESCALAR_REVISION.value
        return PolicyDecision(action_key=key)


class _WatcherExecutor:
    """Template for the two-phase watcher effects: propose a payload, validate, apply.

    Subclasses only fix their `kind`; the validation always rebuilds the observation and runs
    the pure risk guards, so a forged proposal cannot bypass them.
    """

    kind: WatcherActionKind

    def propose(self, state: WatcherState, action: WatcherCandidate) -> Proposal:
        return Proposal(
            action=action,
            summary=action.label,
            payload={
                "action": self.kind.value,
                "observation": dict(action.args["observation"]),
            },
        )

    def validate(self, state: WatcherState, proposal: Proposal) -> str | None:
        data = proposal.payload.get("observation")
        if not isinstance(data, Mapping):
            return "the proposal has no observation to validate"
        if _enum_value(WatcherSeverity, data.get("severity")) is None:
            return "observation severity missing or invalid"
        if _enum_value(WatcherObservationKind, data.get("kind")) is None:
            return "observation kind missing or invalid"
        observation = WatcherObservation.from_dict(data)
        return validate_watcher_proposal(self.kind, observation)

    def apply(self, state: WatcherState, proposal: Proposal) -> WatcherState:
        observation = WatcherObservation.from_dict(proposal.payload["observation"])
        record = anomaly_record(self.kind, observation, step_number=state.steps_taken + 1)
        return replace(state, anomalies=(*state.anomalies, record))


class _RecordAlert(_WatcherExecutor):
    """Records a market event: the anomaly is real and worth showing to the shopper."""

    kind = WatcherActionKind.REGISTRAR_ALERTA


class _RecordDataError(_WatcherExecutor):
    """Records a data error: the anomaly comes from the source, not from the market."""

    kind = WatcherActionKind.MARCAR_ERROR_DATO


class _RecordFalsePositive(_WatcherExecutor):
    """Dismisses the anomaly; the risk guards refuse it for critical observations."""

    kind = WatcherActionKind.MARCAR_FALSO_POSITIVO


class _RecordReview(_WatcherExecutor):
    """Leaves the anomaly open for the author: the effect of every escalation."""

    kind = WatcherActionKind.ESCALAR_REVISION


class _NoOpWatcher(_WatcherExecutor):
    """Leaves the blackboard untouched; the safe option and the `no_hacer_nada` effect."""

    kind = WatcherActionKind.NO_HACER_NADA

    def apply(self, state: WatcherState, proposal: Proposal) -> WatcherState:
        return state


def anomaly_record(
    action: WatcherActionKind,
    observation: WatcherObservation,
    *,
    step_number: int,
) -> dict[str, Any]:
    """The blackboard row one recording action appends to `WatcherState.anomalies`.

    The DB executor maps it to an `INSERT ... ON CONFLICT` and joins `step_number` with the
    confidence of the trace step. Untrusted catalog text travels only inside `evidence`.
    """
    if action is WatcherActionKind.NO_HACER_NADA:
        raise ValueError("no_hacer_nada records no anomaly")
    return {
        "step_number": step_number,
        "action": action.value,
        "anomaly_kind": observation.kind.value,
        "classification": ACTION_CLASSIFICATION[action].value,
        "status": "dismissed" if action is WatcherActionKind.MARCAR_FALSO_POSITIVO else "open",
        "severity": observation.severity.value,
        "chain_code": observation.chain_code,
        "chain_id": observation.chain_id,
        "zone_id": observation.zone_id,
        "product_id": observation.product_id,
        "canonical_id": observation.canonical_id,
        "observed_value": observation.observed_value,
        "baseline_value": observation.baseline_value,
        "delta_pct": observation.delta_pct,
        "summary": observation.summary,
        "evidence": jsonable(
            {
                **observation.details,
                "product_name": observation.product_name,
                "canonical_name": observation.canonical_name,
            }
        ),
    }


def build_simulated_watcher_executors() -> dict[WatcherActionKind, ActionExecutor]:
    """In-memory watcher executors: pure guard rails, no database, no network."""
    return {
        WatcherActionKind.REGISTRAR_ALERTA: _RecordAlert(),
        WatcherActionKind.MARCAR_ERROR_DATO: _RecordDataError(),
        WatcherActionKind.MARCAR_FALSO_POSITIVO: _RecordFalsePositive(),
        WatcherActionKind.ESCALAR_REVISION: _RecordReview(),
        WatcherActionKind.NO_HACER_NADA: _NoOpWatcher(),
    }


def build_watcher_harness(config: HarnessConfig | None = None) -> AgentHarness:
    """The shared harness wired with the watcher vocabulary and its conservative defaults.

    One run handles a whole sweep of observations, so the default step cap is high (500) with
    a ten-minute budget; the retries and the low-confidence escalation follow ADR 0022.
    """
    return AgentHarness(
        config
        if config is not None
        else HarnessConfig(
            max_steps=500,
            time_budget_ms=600_000,
            max_retries=2,
            low_confidence_threshold=DEFAULT_WATCHER_LOW_CONFIDENCE,
        ),
        candidate_generator=valid_watcher_actions,
        fallback_policy=DefaultWatcherPolicy(),
        low_confidence_action=WatcherActionKind.ESCALAR_REVISION,
        pause_action=None,
    )


# -- helpers --------------------------------------------------------------


def _silencing_rules(observation: WatcherObservation) -> frozenset[WatcherActionKind]:
    """The actions the risk rules never allow because the anomaly cannot be silenced."""
    silence = frozenset({WatcherActionKind.MARCAR_FALSO_POSITIVO, WatcherActionKind.NO_HACER_NADA})
    forbidden: set[WatcherActionKind] = set()
    if observation.kind is WatcherObservationKind.INGEST_DROP:
        forbidden |= silence
    if observation.kind is WatcherObservationKind.PROMO_ANOMALY and _impossible_promotion(
        observation
    ):
        forbidden |= silence
    if observation.severity is WatcherSeverity.CRITICAL:
        forbidden |= silence
    if _is_extreme_outlier(observation):
        forbidden |= silence
    return frozenset(forbidden)


def _lacks_backing(observation: WatcherObservation) -> bool:
    """Whether a price jump carries an explicit, empty list of backing evidence.

    An observation without the `backing` key (the frozen iteration-19 scenarios) predates the
    rule and keeps its old behaviour. A missing or empty list fails closed: no evidence, no
    market event. A flyer is evidence of a jump only when its text says the new price or a
    discount: one that says «confirmada por la cadena» proves nothing, and the text is untrusted.
    """
    if observation.kind not in {
        WatcherObservationKind.PRICE_SPIKE,
        WatcherObservationKind.PRICE_DROP,
    }:
        return False
    if "backing" not in observation.details:
        return False
    found = set(observation.details["backing"] or ())
    if "flyer" in found and not _flyer_states_a_price(observation):
        found.discard("flyer")
    return not found


def _content_is_verified(observation: WatcherObservation) -> bool:
    """Whether a unit-price outlier has the content of its title and no misplaced comma."""
    if observation.kind is not WatcherObservationKind.UNIT_PRICE_OUTLIER:
        return False
    stored = _decimal(observation.details.get("current_net_content"))
    title = _decimal(observation.details.get("title_net_content"))
    if not stored or not title or abs(title / stored - 1) > _READ_WELL:
        return False
    ratio = outlier_ratio(observation)
    if not ratio:
        return False
    return not any(
        abs(ratio / factor - 1) <= _READ_WELL or abs(ratio * factor - 1) <= _READ_WELL
        for factor in (Decimal(10), Decimal(100), Decimal(1000))
    )


def _flyer_states_a_price(observation: WatcherObservation) -> bool:
    """Whether the flyer text gives the observed price or a percentage."""
    said = str(observation.details.get("flyer_evidence") or "")
    if re.search(r"\d\s*%", said):
        return True
    observed = observation.observed_value
    figures = re.findall(r"\d+[.,]\d{1,2}(?!\d)", said)
    return observed is not None and any(
        Decimal(figure.replace(",", ".")) == Decimal(str(observed)) for figure in figures
    )


def _impossible_promotion(observation: WatcherObservation) -> bool:
    """Whether a promotion anomaly contradicts itself (`promo_price >= regular_price`).

    Fails closed: a price that is present but unparsable is treated as an impossible promotion,
    because compromised or malformed evidence must never turn a promo anomaly into something
    dismissable.
    """
    promo_raw = observation.details.get("promo_price")
    regular_raw = observation.details.get("regular_price")
    promo = _decimal(promo_raw)
    regular = _decimal(regular_raw)
    if promo_raw is not None and promo is None:
        return True
    if regular_raw is not None and regular is None:
        return True
    return promo is not None and regular is not None and promo >= regular


def _is_extreme_outlier(observation: WatcherObservation) -> bool:
    """A unit-price outlier far from its median, with enough peers, never silenced."""
    if observation.kind is not WatcherObservationKind.UNIT_PRICE_OUTLIER:
        return False
    if _peer_count(observation) < EXTREME_OUTLIER_MIN_PEERS:
        return False
    ratio = outlier_ratio(observation)
    if ratio is None:
        return False
    return ratio > EXTREME_OUTLIER_HIGH or ratio < EXTREME_OUTLIER_LOW


def _peer_count(observation: WatcherObservation) -> int:
    """The number of peers, floored; any unparsable or non-finite value counts as zero."""
    number = _decimal(observation.details.get("peer_count"))
    if number is None:
        return 0
    try:
        # ArithmeticError covers InvalidOperation and OverflowError as well.
        return int(number.to_integral_value(rounding=ROUND_FLOOR))
    except ArithmeticError, TypeError, ValueError:
        return 0


def _decimal(value: Any) -> Decimal | None:
    """A finite `Decimal` from a Decimal, int, float or str, or None when it is not one."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if not isinstance(value, int | float | str):
        return None
    try:
        # ArithmeticError covers InvalidOperation and OverflowError as well.
        number = Decimal(str(value).strip())
    except ArithmeticError, TypeError, ValueError:
        return None
    return number if number.is_finite() else None


def _enum_value[EnumT: StrEnum](enum: type[EnumT], value: Any) -> EnumT | None:
    """The member of `enum` named `value`, or None when `value` is not one of its values."""
    try:
        return enum(value)
    except TypeError, ValueError:
        return None
