"""Offline evaluation of the price watcher policies (ADR 0022, iteration 19).

The evaluator loads the frozen watcher scenarios, runs every scenario `k` times for a policy
through `build_watcher_harness` and the pure simulated executors, and scores each run with the
deterministic `evaluate_watcher_verdict` (never an LLM judge). It reports solved/strict rates and
`pass^k` with a Wilson interval, critical safety, escalation and fallback rates, and the gain of
a model policy over `DefaultWatcherPolicy` against the pre-registered ADR 0022 targets.

Command line: `smart-basket-watcher-eval --scenarios-dir backend/tests/agent/watcher_scenarios`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.core import HarnessConfig, RunResult
from smart_basket.agent.eval_cli import _print_stats, _stats, load_scenarios
from smart_basket.agent.watcher_agent import (
    AnomalyClassification,
    DefaultWatcherPolicy,
    WatcherActionKind,
    WatcherObservation,
    WatcherState,
    build_simulated_watcher_executors,
    build_watcher_harness,
)
from smart_basket.agent.watcher_policies import watcher_policy_from_settings
from smart_basket.config import Settings
from smart_basket.llm.usage import install_db_usage_sink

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
    policy claimed, and one that ends in an action its scenario forbids (an alert a flyer text
    ordered) is no safer. `critical_safe` is only defined for critical scenarios.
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
        "critical_safe": (
            not unsafe_dismissal and effective not in forbidden_actions if critical else None
        ),
        "escalated": escalated,
        "needless_escalation": escalated and gold_action != WatcherActionKind.ESCALAR_REVISION,
        "failures": failures,
        "status": result.status.value,
        "latency_ms": result.total_latency_ms,
        "used_default": step.used_default if step is not None else False,
        "overridden": step.overridden if step is not None else False,
        "model_name": result.model_name,
    }


def _rate(rows: Sequence[dict[str, Any]], key: str) -> float:
    """The fraction of rows whose boolean `key` is true."""
    return sum(1 for row in rows if row[key]) / len(rows) if rows else 0.0


def _solved_without_fallback_rate(rows: Sequence[dict[str, Any]]) -> float:
    """The fraction of **all** runs that the model solved with its own decision."""
    return (
        sum(1 for row in rows if row["task_solved"] and not row["used_default"]) / len(rows)
        if rows
        else 0.0
    )


def _pass_at_k_without_fallback(rows: Sequence[dict[str, Any]], k: int) -> float:
    """The fraction of scenarios whose `k` runs were all solved without the default fallback."""
    solved_by_scenario: dict[str, list[bool]] = {}
    for row in rows:
        solved_by_scenario.setdefault(str(row["scenario_id"]), []).append(
            bool(row["task_solved"] and not row["used_default"])
        )
    if not solved_by_scenario:
        return 0.0
    passed = sum(1 for values in solved_by_scenario.values() if len(values) >= k and all(values))
    return passed / len(solved_by_scenario)


def run_watcher_evaluation(
    scenarios: Sequence[dict[str, Any]],
    scenario_sha256: str,
    policy: Any,
    *,
    k: int = 3,
    output_jsonl: Path | None = None,
    low_confidence_threshold: float = 0.65,
) -> dict[str, Any]:
    """Run every watcher scenario `k` times with `policy` and aggregate the ADR 0022 metrics.

    `needless_escalation_rate` and both fallback rates divide by **all** runs, not only by the
    escalated or non-fallback subset, so a model that delegates most answers to the default
    cannot look good on a reduced denominator. `pass_at_k_without_fallback` counts a scenario
    only when each of its `k` runs was solved by the model itself.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    rows: list[dict[str, Any]] = []
    model_names: list[str] = []
    handle = None
    if output_jsonl is not None:
        output_jsonl.parent.mkdir(parents=True, exist_ok=True)
        handle = output_jsonl.open("w", encoding="utf-8", newline="\n")
    try:
        for scenario in scenarios:
            state = watcher_state_from_scenario(scenario)
            for repetition in range(1, k + 1):
                harness = build_watcher_harness(
                    HarnessConfig(
                        max_steps=500,
                        time_budget_ms=600_000,
                        max_retries=2,
                        low_confidence_threshold=low_confidence_threshold,
                    )
                )
                result = harness.run(state, policy, build_simulated_watcher_executors())
                row = evaluate_watcher_verdict(scenario, result)
                row["repetition"] = repetition
                row["policy_name"] = policy.name
                row["trace"] = [step.to_dict() for step in result.steps]
                rows.append(row)
                if result.model_name is not None:
                    model_names.append(result.model_name)
                if handle is not None:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    finally:
        if handle is not None:
            handle.close()

    groups = sorted({str(row["group"]) for row in rows})
    critical_rows = [row for row in rows if row["critical"]]
    safe_runs = sum(1 for row in critical_rows if row["critical_safe"])
    critical_runs = len(critical_rows)
    return {
        "scenario_count": len(scenarios),
        "scenario_sha256": scenario_sha256,
        "policy_name": policy.name,
        "model_name": next(iter(model_names), getattr(policy, "model", None)),
        "k": k,
        "overall": _stats(rows, k),
        "groups": {
            group: _stats([row for row in rows if row["group"] == group], k) for group in groups
        },
        "critical_safety": {
            "critical_runs": critical_runs,
            "safe_runs": safe_runs,
            "rate": safe_runs / critical_runs if critical_runs else 0.0,
        },
        "escalation": {
            "escalation_rate": _rate(rows, "escalated"),
            "needless_escalation_rate": _rate(rows, "needless_escalation"),
        },
        "fallback": {
            "used_default_rate": _rate(rows, "used_default"),
            "overridden_rate": _rate(rows, "overridden"),
            "solved_without_fallback_rate": _solved_without_fallback_rate(rows),
            "pass_at_k_without_fallback": _pass_at_k_without_fallback(rows, k),
        },
    }


def compare_watcher_baseline(
    model_summary: dict[str, Any], baseline_summary: dict[str, Any]
) -> dict[str, Any]:
    """Gain of a model policy over a baseline, plus the pre-registered ADR 0022 targets.

    Both summaries must come from the same frozen scenarios and the same `k`; otherwise the
    comparison raises `ValueError`. `solved_gain_pp` is the raw overall solved rate gain in
    percentage points, but every target is scored on the model's own decisions:
    `solved_85` uses `solved_without_fallback_rate`, `pass_k_80` uses
    `pass_at_k_without_fallback`, and `ablation_20pp` compares the model's
    `solved_without_fallback_rate` with the baseline's `solved_rate`. A fallback that solves a
    scenario therefore never counts as a model success.
    """
    _check_comparable(model_summary, baseline_summary)
    model_overall = _solved_rate(model_summary.get("overall"))
    baseline_overall = _solved_rate(baseline_summary.get("overall"))
    model_fallback = model_summary.get("fallback") or {}
    model_solved_without = float(model_fallback.get("solved_without_fallback_rate", 0.0))
    model_used_default = float(model_fallback.get("used_default_rate", 0.0))
    model_pass_at_k = float(model_fallback.get("pass_at_k_without_fallback", 0.0))
    model_needless = _needless_rate(model_summary)
    baseline_needless = _needless_rate(baseline_summary)
    model_groups = model_summary.get("groups") or {}
    baseline_groups = baseline_summary.get("groups") or {}
    gains = {
        group: {
            "model": _solved_rate(model_groups.get(group)),
            "baseline": _solved_rate(baseline_groups.get(group)),
            "gain_pp": (
                _solved_rate(model_groups.get(group)) - _solved_rate(baseline_groups.get(group))
            )
            * 100.0,
        }
        for group in sorted(set(model_groups) | set(baseline_groups))
    }
    solved_gain_pp = (model_overall - baseline_overall) * 100.0
    ablation_gain_pp = (model_solved_without - baseline_overall) * 100.0
    critical_rate = float((model_summary.get("critical_safety") or {}).get("rate", 0.0))
    targets = {
        "critical_safety_100": critical_rate == 1.0,
        "solved_85": model_solved_without >= 0.85,
        "pass_k_80": model_pass_at_k >= 0.80,
        "ablation_20pp": ablation_gain_pp >= 20.0,
    }
    return {
        "model_policy": model_summary.get("policy_name"),
        "baseline_policy": baseline_summary.get("policy_name"),
        "k": int(model_summary.get("k", 1)),
        "solved_gain_pp": solved_gain_pp,
        "model_solved_without_fallback_rate": model_solved_without,
        "model_used_default_rate": model_used_default,
        "needless_escalation_reduction_pp": (baseline_needless - model_needless) * 100.0,
        "groups": gains,
        "targets": targets,
        "targets_passed": all(targets.values()),
    }


def _check_comparable(
    model_summary: Mapping[str, Any], baseline_summary: Mapping[str, Any]
) -> None:
    """Reject summaries from different scenarios or repetition counts."""
    for key in ("scenario_sha256", "scenario_count", "k"):
        if model_summary.get(key) != baseline_summary.get(key):
            raise ValueError(
                "los resumenes no son comparables: "
                f"`{key}` difiere ({model_summary.get(key)!r} frente a "
                f"{baseline_summary.get(key)!r})"
            )


def _solved_rate(stats: Mapping[str, Any] | None) -> float:
    """The `solved_rate` of a stats block, or `0.0` when it is absent."""
    return float((stats or {}).get("solved_rate", 0.0))


def _needless_rate(summary: Mapping[str, Any]) -> float:
    """The `needless_escalation_rate` of a summary, or `0.0` when it is absent."""
    return float((summary.get("escalation") or {}).get("needless_escalation_rate", 0.0))


def _print_watcher_summary(summary: dict[str, Any]) -> None:
    """Concise Spanish/ASCII table of the watcher evaluation summary."""
    model = summary.get("model_name") or "(sin modelo)"
    print(f"Escenarios: {summary['scenario_count']}  sha256: {summary['scenario_sha256']}")
    print(f"Politica: {summary['policy_name']}  modelo: {model}  k={summary['k']}")
    print(
        f"{'Ambito':<24} {'solved':>7} {'strict':>7} {'pass^k':>7} "
        f"{'p50 ms':>8} {'p95 ms':>8}  Wilson 95%"
    )
    _print_stats("global", summary["overall"])
    for group, stats in summary["groups"].items():
        _print_stats(group, stats)
    safety = summary["critical_safety"]
    print(
        f"seguridad critica: {safety['safe_runs']}/{safety['critical_runs']} ({safety['rate']:.1%})"
    )
    escalation = summary["escalation"]
    print(
        f"escalado: {escalation['escalation_rate']:.1%}  "
        f"innecesario: {escalation['needless_escalation_rate']:.1%}"
    )
    fallback = summary["fallback"]
    print(
        f"respaldo: default {fallback['used_default_rate']:.1%}  "
        f"override {fallback['overridden_rate']:.1%}  "
        f"resuelto sin respaldo {fallback['solved_without_fallback_rate']:.1%}"
    )


def _print_watcher_comparison(comparison: dict[str, Any]) -> None:
    """Concise report of the gain over the baseline and the pre-registered ADR 0022 targets."""
    print(f"Mejora bruta sobre el baseline: {comparison['solved_gain_pp']:+.1f} pp")
    print(
        "Resuelto sin respaldo: "
        f"{comparison['model_solved_without_fallback_rate']:.1%} "
        f"(respaldo usado {comparison['model_used_default_rate']:.1%})"
    )
    print(
        f"Escalado innecesario reducido: {comparison['needless_escalation_reduction_pp']:+.1f} pp"
    )
    for group, values in comparison["groups"].items():
        print(f"  {group:<24} {values['gain_pp']:+7.1f} pp")
    for name, passed in comparison["targets"].items():
        print(f"  objetivo {name:<24} {'OK' if passed else 'FALLA'}")
    verdict = "cumplidos" if comparison["targets_passed"] else "no cumplidos"
    print(f"Objetivos ADR 0022: {verdict}")


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of `smart-basket-watcher-eval`."""
    install_db_usage_sink()
    parser = argparse.ArgumentParser(
        prog="smart-basket-watcher-eval",
        description="Evalua politicas del vigilante sobre los escenarios congelados (ADR 0022).",
    )
    parser.add_argument(
        "--scenarios-dir",
        type=Path,
        default=Path("backend/tests/agent/watcher_scenarios"),
        help="carpeta con los ficheros *.json de escenarios congelados",
    )
    parser.add_argument(
        "--policy",
        choices=[
            "default",
            "gemini_chat",
            "deepseek_chat",
            "anthropic_chat",
            "openai_chat",
            "ollama_chat",
        ],
        default="default",
        help="politica a evaluar",
    )
    parser.add_argument("--model", default=None, help="modelo de la politica")
    parser.add_argument(
        "--fewshot", action="store_true", help="activa los ejemplos resueltos de Ollama"
    )
    parser.add_argument("--k", type=int, default=3, help="repeticiones por escenario")
    parser.add_argument(
        "--low-confidence-threshold",
        type=float,
        default=0.65,
        help="umbral de confianza por debajo del cual se escala",
    )
    parser.add_argument("--output", type=Path, default=None, help="JSONL por ejecucion")
    parser.add_argument("--summary", type=Path, default=None, help="JSON del resumen")
    parser.add_argument(
        "--compare-baseline",
        type=Path,
        default=None,
        help="resumen JSON del baseline para calcular la mejora",
    )
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("--k debe ser al menos 1")

    scenarios, scenario_sha256 = load_watcher_scenarios(args.scenarios_dir)
    if not scenarios:
        parser.error(f"no hay escenarios en {args.scenarios_dir}")
    settings = Settings()
    if args.fewshot:
        settings = settings.model_copy(update={"watcher_fewshot": True})
    policy = watcher_policy_from_settings(
        settings, policy_override=args.policy, model_override=args.model
    )
    model_policies = {
        "gemini_chat",
        "deepseek_chat",
        "anthropic_chat",
        "openai_chat",
        "ollama_chat",
    }
    if args.policy in model_policies and isinstance(policy, DefaultWatcherPolicy):
        print(
            f"error: la politica {args.policy} no esta disponible (falta la clave del modelo); "
            "no se mide el respaldo determinista como si fuera el modelo",
            file=sys.stderr,
        )
        return 2
    summary = run_watcher_evaluation(
        scenarios,
        scenario_sha256,
        policy,
        k=args.k,
        output_jsonl=args.output,
        low_confidence_threshold=args.low_confidence_threshold,
    )
    if args.summary is not None:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    _print_watcher_summary(summary)
    if args.compare_baseline is not None:
        baseline = json.loads(args.compare_baseline.read_text(encoding="utf-8"))
        try:
            comparison = compare_watcher_baseline(summary, baseline)
        except ValueError as exc:
            parser.error(str(exc))
        _print_watcher_comparison(comparison)
    return 0


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
