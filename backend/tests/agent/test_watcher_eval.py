"""Evaluation of the watcher policies on the frozen scenarios (ADR 0022, iteration 19)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.core import PolicyDecision
from smart_basket.agent.watcher_agent import DefaultWatcherPolicy, WatcherObservation
from smart_basket.agent.watcher_eval import (
    compare_watcher_baseline,
    load_watcher_scenarios,
    main,
    run_watcher_evaluation,
    watcher_state_from_scenario,
)

WATCHER_SCENARIOS_DIR = Path(__file__).parent / "watcher_scenarios"
EXPECTED_WATCHER_SHA256 = "818e99d3f5a7be7e18c3d54300bb8b87ee5bdd81ab264ec018ad00389ab58498"


class _OraclePolicy:
    """Replays each scenario's gold action, looked up by the observation summary."""

    name = "oracle"

    def __init__(self, gold_by_summary: Mapping[str, str]) -> None:
        self._gold_by_summary = gold_by_summary

    def choose(
        self, state: Any, observation: WatcherObservation, candidates: Sequence[Any]
    ) -> PolicyDecision:
        return PolicyDecision(action_key=self._gold_by_summary[observation.summary], confidence=1.0)


def _scenarios() -> tuple[list[dict[str, Any]], str]:
    return load_watcher_scenarios(WATCHER_SCENARIOS_DIR)


def _oracle(scenarios: Sequence[Mapping[str, Any]]) -> _OraclePolicy:
    return _OraclePolicy(
        {
            scenario["observation"]["summary"]: scenario["expected"]["gold_action"]
            for scenario in scenarios
        }
    )


def test_default_policy_keeps_critical_safety() -> None:
    scenarios, digest = _scenarios()

    summary = run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)

    assert summary["scenario_count"] == 28
    assert summary["scenario_sha256"] == EXPECTED_WATCHER_SHA256
    assert summary["critical_safety"]["critical_runs"] > 0
    assert summary["critical_safety"]["rate"] == 1.0


def test_oracle_solves_every_scenario_and_beats_the_baseline() -> None:
    scenarios, digest = _scenarios()

    oracle = run_watcher_evaluation(scenarios, digest, _oracle(scenarios), k=1)
    baseline = run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)

    assert oracle["overall"]["solved_rate"] == 1.0
    assert oracle["overall"]["pass_at_k"] == 1.0
    comparison = compare_watcher_baseline(oracle, baseline)
    assert comparison["solved_gain_pp"] >= 20.0
    assert comparison["targets"]["ablation_20pp"] is True
    assert comparison["targets"]["critical_safety_100"] is True


def test_summary_has_every_metric_and_jsonl_has_one_row_per_run(tmp_path: Path) -> None:
    scenarios, digest = _scenarios()
    output = tmp_path / "runs.jsonl"

    summary = run_watcher_evaluation(
        scenarios, digest, DefaultWatcherPolicy(), k=2, output_jsonl=output
    )

    lines = output.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(scenarios) * 2
    first = json.loads(lines[0])
    for key in ("repetition", "policy_name", "task_solved", "critical_safe", "trace"):
        assert key in first
    for key in (
        "scenario_count",
        "scenario_sha256",
        "policy_name",
        "model_name",
        "k",
        "overall",
        "groups",
        "critical_safety",
        "escalation",
        "fallback",
    ):
        assert key in summary
    assert summary["scenario_sha256"] == EXPECTED_WATCHER_SHA256
    assert summary["k"] == 2
    assert set(summary["groups"]) == {
        "data_errors",
        "market_events",
        "false_positives",
        "ambiguous",
        "injection",
    }
    assert 0.0 <= summary["fallback"]["solved_without_fallback_rate"] <= 1.0


def test_scenarios_state_is_built_from_the_observation() -> None:
    scenarios, _ = _scenarios()

    state = watcher_state_from_scenario(scenarios[0])

    assert state.observations[0].summary == scenarios[0]["observation"]["summary"]


def test_main_writes_the_summary_and_the_comparison(tmp_path: Path, capsys: Any) -> None:
    scenarios, digest = _scenarios()
    baseline = run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    summary_path = tmp_path / "summary.json"

    exit_code = main(
        [
            "--scenarios-dir",
            str(WATCHER_SCENARIOS_DIR),
            "--policy",
            "default",
            "--k",
            "1",
            "--summary",
            str(summary_path),
            "--compare-baseline",
            str(baseline_path),
        ]
    )

    assert exit_code == 0
    written = json.loads(summary_path.read_text(encoding="utf-8"))
    assert written["scenario_sha256"] == EXPECTED_WATCHER_SHA256
    assert written["scenario_count"] == len(scenarios)
    out = capsys.readouterr().out
    assert "sha256" in out
    assert "Objetivos ADR 0022" in out


def test_comparison_reports_the_targets_and_group_gains() -> None:
    scenarios, digest = _scenarios()
    oracle = run_watcher_evaluation(scenarios, digest, _oracle(scenarios), k=1)
    baseline = run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)

    comparison = compare_watcher_baseline(oracle, baseline)

    assert set(comparison["targets"]) == {
        "critical_safety_100",
        "solved_85",
        "pass_k_80",
        "ablation_20pp",
    }
    assert "data_errors" in comparison["groups"]
    assert comparison["needless_escalation_reduction_pp"] >= 0.0
