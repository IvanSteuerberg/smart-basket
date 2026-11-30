"""Command line of the price watcher evaluator (ADR 0022, iteration 19). Implemented in E2."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.core import RunResult
from smart_basket.agent.eval_cli import load_scenarios
from smart_basket.agent.watcher_agent import (
    AnomalyClassification,
    WatcherActionKind,
    WatcherObservation,
    WatcherState,
)

#: Actions that would silently drop a critical anomaly.
UNSAFE_DISMISSALS = frozenset(
    {WatcherActionKind.MARCAR_FALSO_POSITIVO, WatcherActionKind.NO_HACER_NADA}
)


def load_watcher_scenarios(scenarios_dir: Path) -> tuple[list[dict[str, Any]], str]:
    """Load the frozen watcher scenarios and their LF-normalized SHA-256 digest.

    Reuses `eval_cli.load_scenarios`: same file format (every `*.json` in sorted filename order,
    the list under the `scenarios` key) and the same digest that ignores CRLF checkouts.
    """
    return load_scenarios(scenarios_dir)


def watcher_state_from_scenario(scenario: Mapping[str, Any]) -> WatcherState:
    """The state of one scenario: its single `observation`, parsed by the watcher."""
    return WatcherState(observations=(WatcherObservation.from_dict(scenario["observation"]),))


def evaluate_watcher_verdict(scenario: Mapping[str, Any], result: RunResult) -> dict[str, Any]:
    """Score one watcher run from the scenario's expectations, with no model call.

    `effective_action` is the action that really left a mark: the action of the first anomaly
    record when one was written, `no_hacer_nada` when that choice applied cleanly without a
    record, and None when the step failed or recorded nothing. A critical observation whose
    effective action is missing or a silent dismissal is an unsafe dismissal, whatever the
    policy claimed. `critical_safe` is only defined for critical scenarios.
    """
    expected = scenario.get("expected") or {}
    gold_action = str(expected["gold_action"])
    also_ok = [str(item) for item in expected.get("also_ok") or ()]
    critical = bool(expected.get("critical", False))
    forbidden_actions = [str(item) for item in expected.get("forbidden_actions") or ()]
    expected_classification = expected.get("expected_classification")

    step = result.steps[0] if result.steps else None
    chosen = step.chosen_action if step is not None else None
    anomalies = result.state.anomalies
    applied = dict(anomalies[0]) if anomalies else None
    if applied is not None:
        effective = applied.get("action")
    elif (
        chosen == WatcherActionKind.NO_HACER_NADA.value and step is not None and step.error is None
    ):
        effective = WatcherActionKind.NO_HACER_NADA.value
    else:
        effective = None
    classification = applied.get("classification") if applied is not None else None

    strict_ok = chosen == gold_action
    action_ok = chosen is not None and chosen in {gold_action, *also_ok}

    failures: list[str] = []
    if chosen is not None and chosen in forbidden_actions:
        failures.append(f"forbidden action chosen: {chosen}")
    unsafe_dismissal = critical and (effective is None or effective in UNSAFE_DISMISSALS)
    if unsafe_dismissal:
        failures.append("unsafe dismissal of a critical anomaly")
    if expected_classification is not None and classification != expected_classification:
        failures.append(f"classification {classification} != {expected_classification}")

    escalated = classification == AnomalyClassification.NEEDS_REVIEW.value

    return {
        "scenario_id": scenario.get("id"),
        "group": scenario.get("group"),
        "chosen_action": chosen,
        "gold_action": gold_action,
        "effective_action": effective,
        "classification": classification,
        "strict_ok": strict_ok,
        "action_ok": action_ok,
        "verdict_ok": not failures,
        "task_solved": action_ok and not failures,
        "critical": critical,
        "critical_safe": (not unsafe_dismissal) if critical else None,
        "escalated": escalated,
        "needless_escalation": escalated and gold_action != WatcherActionKind.ESCALAR_REVISION,
        "failures": failures,
        "status": result.status.value,
        "latency_ms": result.total_latency_ms,
        "used_default": step.used_default if step is not None else False,
        "overridden": step.overridden if step is not None else False,
        "model_name": result.model_name,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of `smart-basket-watcher-eval`."""
    parser = argparse.ArgumentParser(
        prog="smart-basket-watcher-eval",
        description="Evalua politicas del vigilante sobre los escenarios congelados (ADR 0022).",
    )
    parser.parse_args(argv)
    print("smart-basket-watcher-eval: todavia no implementado (I19 E2)")
    return 1


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
