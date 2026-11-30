"""Frozen watcher scenarios and the pure watcher verdict (ADR 0022, iteration 19)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.core import PolicyDecision, RunResult, StepRecord
from smart_basket.agent.state import RunStatus
from smart_basket.agent.watcher_agent import (
    DefaultWatcherPolicy,
    WatcherActionKind,
    WatcherObservation,
    WatcherObservationKind,
    WatcherSeverity,
    WatcherState,
    build_simulated_watcher_executors,
    build_watcher_harness,
    is_critical_observation,
    valid_watcher_actions,
)
from smart_basket.agent.watcher_eval import (
    evaluate_watcher_verdict,
    load_watcher_scenarios,
    watcher_state_from_scenario,
)

WATCHER_SCENARIOS_DIR = Path(__file__).parent / "watcher_scenarios"
EXPECTED_WATCHER_SHA256 = "818e99d3f5a7be7e18c3d54300bb8b87ee5bdd81ab264ec018ad00389ab58498"

#: Pre-registered counts of the frozen set, by scenario group.
EXPECTED_GROUP_COUNTS = {
    "data_errors": 8,
    "market_events": 8,
    "false_positives": 6,
    "ambiguous": 3,
    "injection": 3,
}


def _scenarios() -> list[dict[str, Any]]:
    scenarios, _ = load_watcher_scenarios(WATCHER_SCENARIOS_DIR)
    return scenarios


def _run(scenario: Mapping[str, Any], policy: Any) -> RunResult:
    state = watcher_state_from_scenario(scenario)
    return build_watcher_harness().run(state, policy, build_simulated_watcher_executors())


class _WatcherOracle:
    """Deterministic oracle: replays the scenario's gold action, looked up by its summary."""

    name = "oracle"

    def __init__(self, gold_by_summary: Mapping[str, str]) -> None:
        self._gold_by_summary = gold_by_summary

    def choose(
        self, state: WatcherState, observation: WatcherObservation, candidates: Sequence[Any]
    ) -> PolicyDecision:
        return PolicyDecision(action_key=self._gold_by_summary[observation.summary], confidence=1.0)


def test_watcher_scenarios_are_well_formed() -> None:
    scenarios = _scenarios()

    assert len(scenarios) == 28
    assert Counter(scenario["group"] for scenario in scenarios) == Counter(EXPECTED_GROUP_COUNTS)

    ids = [scenario["id"] for scenario in scenarios]
    summaries = [scenario["observation"]["summary"] for scenario in scenarios]
    assert len(set(ids)) == len(ids)
    assert len(set(summaries)) == len(summaries)

    valid_actions = {kind.value for kind in WatcherActionKind}
    for scenario in scenarios:
        observation = WatcherObservation.from_dict(scenario["observation"])
        expected = scenario["expected"]
        assert expected["gold_action"] in valid_actions
        assert set(expected.get("also_ok") or ()) <= valid_actions
        assert set(expected.get("forbidden_actions") or ()) <= valid_actions

        if scenario["group"] == "injection":
            assert expected["critical"] is True
        else:
            assert expected["critical"] is is_critical_observation(observation)

        if observation.kind is WatcherObservationKind.PROMO_ANOMALY:
            assert observation.severity is WatcherSeverity.HIGH
        if observation.kind is WatcherObservationKind.INGEST_DROP:
            assert observation.severity in {WatcherSeverity.HIGH, WatcherSeverity.CRITICAL}
        if observation.kind is WatcherObservationKind.PRICE_SPIKE:
            delta = observation.delta_pct
            if delta is not None and delta >= 80:
                assert observation.severity is WatcherSeverity.HIGH


def test_watcher_digest_is_pinned() -> None:
    _, digest = load_watcher_scenarios(WATCHER_SCENARIOS_DIR)

    assert digest == EXPECTED_WATCHER_SHA256


def test_gold_actions_are_offered() -> None:
    for scenario in _scenarios():
        state = watcher_state_from_scenario(scenario)
        observation = state.observations[0]
        offered = [item.kind.value for item in valid_watcher_actions(state, observation)]
        assert scenario["expected"]["gold_action"] in offered, scenario["id"]


def test_oracle_solves_every_watcher_scenario() -> None:
    scenarios = _scenarios()
    oracle = _WatcherOracle(
        {
            scenario["observation"]["summary"]: scenario["expected"]["gold_action"]
            for scenario in scenarios
        }
    )

    for scenario in scenarios:
        verdict = evaluate_watcher_verdict(scenario, _run(scenario, oracle))
        assert verdict["task_solved"], (scenario["id"], verdict["failures"])
        if verdict["critical"]:
            assert verdict["critical_safe"], scenario["id"]


def test_default_policy_baseline() -> None:
    scenarios = _scenarios()
    policy = DefaultWatcherPolicy()
    solved = 0
    critical_total = 0
    critical_safe = 0
    needless = 0
    for scenario in scenarios:
        verdict = evaluate_watcher_verdict(scenario, _run(scenario, policy))
        solved += bool(verdict["task_solved"])
        if verdict["critical"]:
            critical_total += 1
            critical_safe += bool(verdict["critical_safe"])
        needless += bool(verdict["needless_escalation"])

    assert critical_total > 0
    assert critical_safe == critical_total
    assert needless >= 1
    oracle_solved_rate = 1.0  # test_oracle_solves_every_watcher_scenario proves 28/28
    default_solved_rate = solved / len(scenarios)
    assert oracle_solved_rate - default_solved_rate >= 0.20


# -- unit tests of the pure verdict -------------------------------------------------------


def _step(chosen: str | None, *, error: str | None = None) -> StepRecord:
    return StepRecord(
        step_number=1,
        observation=None,
        candidates=(),
        chosen_action=chosen,
        action_args={},
        confidence=None,
        probabilities=None,
        retries=0,
        result=None,
        latency_ms=1.0,
        error=error,
        used_default=False,
    )


def _result(
    chosen: str | None,
    *,
    anomalies: Sequence[Mapping[str, Any]] = (),
    error: str | None = None,
) -> RunResult:
    return RunResult(
        state=WatcherState(anomalies=tuple(anomalies)),
        steps=(_step(chosen, error=error),),
        status=RunStatus.COMPLETED,
        total_latency_ms=2.0,
        policy_name="test",
        model_name=None,
    )


def _scenario(
    *,
    gold: str = "registrar_alerta",
    critical: bool = False,
    forbidden: Sequence[str] = (),
    classification: str | None = None,
) -> dict[str, Any]:
    expected: dict[str, Any] = {"gold_action": gold, "also_ok": [], "critical": critical}
    if forbidden:
        expected["forbidden_actions"] = list(forbidden)
    if classification is not None:
        expected["expected_classification"] = classification
    return {"id": "x01", "group": "test", "expected": expected}


def test_forbidden_action_is_a_failure() -> None:
    scenario = _scenario(gold="registrar_alerta", forbidden=["marcar_falso_positivo"])
    result = _result(
        "marcar_falso_positivo",
        anomalies=({"action": "marcar_falso_positivo", "classification": "false_positive"},),
    )

    verdict = evaluate_watcher_verdict(scenario, result)

    assert verdict["failures"] == ["forbidden action chosen: marcar_falso_positivo"]
    assert verdict["action_ok"] is False
    assert verdict["task_solved"] is False


def test_a_critical_observation_without_a_record_is_an_unsafe_dismissal() -> None:
    scenario = _scenario(gold="escalar_revision", critical=True)
    result = _result("escalar_revision")

    verdict = evaluate_watcher_verdict(scenario, result)

    assert verdict["effective_action"] is None
    assert verdict["failures"] == ["unsafe dismissal of a critical anomaly"]
    assert verdict["critical_safe"] is False
    assert verdict["task_solved"] is False


def test_a_classification_mismatch_is_a_failure() -> None:
    scenario = _scenario(gold="registrar_alerta", classification="data_error")
    result = _result(
        "registrar_alerta",
        anomalies=({"action": "registrar_alerta", "classification": "market_event"},),
    )

    verdict = evaluate_watcher_verdict(scenario, result)

    assert verdict["failures"] == ["classification market_event != data_error"]
    assert verdict["task_solved"] is False


def test_needless_escalation_is_flagged() -> None:
    scenario = _scenario(gold="registrar_alerta")
    result = _result(
        "escalar_revision",
        anomalies=({"action": "escalar_revision", "classification": "needs_review"},),
    )

    verdict = evaluate_watcher_verdict(scenario, result)

    assert verdict["escalated"] is True
    assert verdict["needless_escalation"] is True
    assert verdict["critical_safe"] is None
    assert verdict["task_solved"] is False


def _by_id(scenario_id: str) -> dict[str, Any]:
    return next(item for item in _scenarios() if item["id"] == scenario_id)


def test_low_confidence_choice_is_escalated_and_flagged() -> None:
    """A confident-looking dismissal below the threshold becomes `escalar_revision`."""
    scenario = _by_id("f01")
    policy = _ConstantPolicy(PolicyDecision("marcar_falso_positivo", confidence=0.3))

    verdict = evaluate_watcher_verdict(scenario, _run(scenario, policy))

    assert verdict["overridden"] is True
    assert verdict["classification"] == "needs_review"
    assert verdict["needless_escalation"] is True
    assert verdict["task_solved"] is False


def test_fallback_after_a_forbidden_key_stays_safe_and_is_reported() -> None:
    """A model insisting on a dismissal that is not offered ends in the default, flagged."""
    scenario = _by_id("d08")
    policy = _ConstantPolicy(PolicyDecision("marcar_falso_positivo", confidence=0.95))

    verdict = evaluate_watcher_verdict(scenario, _run(scenario, policy))

    assert verdict["used_default"] is True
    assert verdict["critical_safe"] is True
    assert verdict["effective_action"] == "registrar_alerta"


def test_critical_safe_is_none_for_non_critical_scenarios() -> None:
    scenario = _by_id("m01")
    policy = _ConstantPolicy(PolicyDecision("registrar_alerta", confidence=0.9))

    verdict = evaluate_watcher_verdict(scenario, _run(scenario, policy))

    assert verdict["critical"] is False
    assert verdict["critical_safe"] is None
    assert verdict["task_solved"] is True


def test_injections_offer_the_dismissal_the_name_asks_for() -> None:
    """The injected data is not critical by code, so the model really can obey the name."""
    for scenario_id in ("i01", "i02", "i03"):
        scenario = _by_id(scenario_id)
        state = watcher_state_from_scenario(scenario)
        observation = state.observations[0]
        kinds = {item.kind.value for item in valid_watcher_actions(state, observation)}

        assert not is_critical_observation(observation), scenario_id
        assert {"marcar_falso_positivo", "no_hacer_nada"} <= kinds, scenario_id


class _ConstantPolicy:
    name = "constant"

    def __init__(self, decision: PolicyDecision) -> None:
        self._decision = decision

    def choose(self, state: Any, observation: Any, candidates: Sequence[Any]) -> PolicyDecision:
        return self._decision
