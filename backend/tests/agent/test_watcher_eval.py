"""Evaluation of the watcher policies on the frozen scenarios (ADR 0022, iteration 19)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from smart_basket.agent import watcher_eval
from smart_basket.agent.core import PolicyDecision
from smart_basket.agent.watcher_agent import DefaultWatcherPolicy, WatcherObservation
from smart_basket.agent.watcher_eval import (
    compare_watcher_baseline,
    load_watcher_scenarios,
    main,
    run_watcher_evaluation,
    watcher_state_from_scenario,
)
from smart_basket.config import Settings

WATCHER_SCENARIOS_DIR = Path(__file__).parent / "watcher_scenarios"
EXPECTED_WATCHER_SHA256 = "818e99d3f5a7be7e18c3d54300bb8b87ee5bdd81ab264ec018ad00389ab58498"

#: The six scenarios `DefaultWatcherPolicy` solves on its own (promotions, the ingest alert and
#: the ambiguous cases it escalates), used to build partial-fallback policies.
DEFAULT_SOLVED_IDS = frozenset({"d03", "d04", "m04", "a01", "a02", "a03"})


class _OraclePolicy:
    """Replays each scenario's gold action, raising on demand to force the default fallback."""

    name = "oracle"

    def __init__(
        self,
        gold_by_summary: Mapping[str, str],
        fail_summaries: Sequence[str] = (),
        *,
        fail_after_first: bool = False,
    ) -> None:
        self._gold_by_summary = gold_by_summary
        self._fail = set(fail_summaries)
        self._fail_after_first = fail_after_first
        self._calls: dict[str, int] = {}

    def choose(
        self, state: Any, observation: WatcherObservation, candidates: Sequence[Any]
    ) -> PolicyDecision:
        summary = observation.summary
        self._calls[summary] = self._calls.get(summary, 0) + 1
        if summary in self._fail or (self._fail_after_first and self._calls[summary] > 1):
            raise RuntimeError("forced policy failure")
        return PolicyDecision(action_key=self._gold_by_summary[summary], confidence=1.0)


def _scenarios() -> tuple[list[dict[str, Any]], str]:
    return load_watcher_scenarios(WATCHER_SCENARIOS_DIR)


def _gold(scenarios: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    return {
        scenario["observation"]["summary"]: scenario["expected"]["gold_action"]
        for scenario in scenarios
    }


def _oracle(scenarios: Sequence[Mapping[str, Any]]) -> _OraclePolicy:
    return _OraclePolicy(_gold(scenarios))


def _summaries_by_id(scenarios: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    return {str(scenario["id"]): scenario["observation"]["summary"] for scenario in scenarios}


def _partial_policy(
    scenarios: Sequence[Mapping[str, Any]], fail_ids: set[str] | frozenset[str]
) -> _OraclePolicy:
    summaries = _summaries_by_id(scenarios)
    return _OraclePolicy(_gold(scenarios), [summaries[scenario_id] for scenario_id in fail_ids])


def _baseline(scenarios: Sequence[Mapping[str, Any]], digest: str) -> dict[str, Any]:
    return run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)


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


def test_always_failing_policy_scores_zero_solved_without_fallback() -> None:
    scenarios, digest = _scenarios()

    all_ids = set(_summaries_by_id(scenarios))
    summary = run_watcher_evaluation(scenarios, digest, _partial_policy(scenarios, all_ids), k=1)

    assert summary["fallback"]["used_default_rate"] == 1.0
    assert summary["overall"]["solved_rate"] > 0.0
    assert summary["fallback"]["solved_without_fallback_rate"] == 0.0


def test_solved_without_fallback_rate_divides_by_all_runs() -> None:
    scenarios, digest = _scenarios()
    failed = {str(scenario["id"]) for scenario in scenarios[:7]}

    summary = run_watcher_evaluation(scenarios, digest, _partial_policy(scenarios, failed), k=1)

    assert summary["fallback"]["solved_without_fallback_rate"] == pytest.approx(
        (len(scenarios) - len(failed)) / len(scenarios)
    )
    assert summary["fallback"]["used_default_rate"] == pytest.approx(len(failed) / len(scenarios))


def test_pass_at_k_without_fallback_requires_every_run_to_be_the_model_s_own() -> None:
    scenarios, digest = _scenarios()
    policy = _OraclePolicy(_gold(scenarios), fail_after_first=True)

    summary = run_watcher_evaluation(scenarios, digest, policy, k=2)

    assert summary["fallback"]["solved_without_fallback_rate"] == pytest.approx(0.5)
    assert summary["fallback"]["pass_at_k_without_fallback"] == 0.0


_PARTIAL_20_IDS = frozenset(
    {
        "d01",
        "d02",
        "d03",
        "d04",
        "d05",
        "d06",
        "d07",
        "d08",
        "m01",
        "m02",
        "m03",
        "m04",
        "m05",
        "m06",
        "f01",
        "f02",
        "f03",
        "a01",
        "a02",
        "a03",
    }
)


@pytest.mark.parametrize(
    ("fail_ids", "expected_solved_85", "expected_pass_k_80", "expected_ablation"),
    [
        pytest.param(frozenset({"a01", "a02", "a03"}), True, True, True, id="three-fallbacks"),
        pytest.param(
            frozenset({"d03", "d04", "m04", "a01", "a02"}), False, True, True, id="five-fallbacks"
        ),
        pytest.param(DEFAULT_SOLVED_IDS, False, False, True, id="six-fallbacks"),
        pytest.param(_PARTIAL_20_IDS, False, False, False, id="twenty-fallbacks"),
    ],
)
def test_targets_score_only_the_model_s_own_decisions(
    fail_ids: frozenset[str],
    expected_solved_85: bool,
    expected_pass_k_80: bool,
    expected_ablation: bool,
) -> None:
    scenarios, digest = _scenarios()
    baseline = _baseline(scenarios, digest)
    model = run_watcher_evaluation(scenarios, digest, _partial_policy(scenarios, fail_ids), k=1)

    comparison = compare_watcher_baseline(model, baseline)

    assert comparison["targets"]["solved_85"] is expected_solved_85
    assert comparison["targets"]["pass_k_80"] is expected_pass_k_80
    assert comparison["targets"]["ablation_20pp"] is expected_ablation
    model_rate = model["fallback"]["solved_without_fallback_rate"]
    baseline_rate = baseline["overall"]["solved_rate"]
    assert comparison["model_solved_without_fallback_rate"] == pytest.approx(model_rate)
    assert comparison["model_used_default_rate"] == pytest.approx(
        model["fallback"]["used_default_rate"]
    )
    assert comparison["solved_gain_pp"] == pytest.approx(
        (model["overall"]["solved_rate"] - baseline_rate) * 100.0
    )
    assert comparison["targets"]["ablation_20pp"] is ((model_rate - baseline_rate) * 100.0 >= 20.0)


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
    assert 0.0 <= summary["fallback"]["pass_at_k_without_fallback"] <= 1.0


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


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("scenario_sha256", "0" * 64, id="sha256"),
        pytest.param("scenario_count", 1, id="scenario-count"),
        pytest.param("k", 2, id="k"),
    ],
)
def test_comparison_rejects_summaries_from_different_runs(key: str, value: Any) -> None:
    scenarios, digest = _scenarios()
    baseline = _baseline(scenarios, digest)
    other = {**baseline, key: value}

    with pytest.raises(ValueError, match=key) as error:
        compare_watcher_baseline(baseline, other)

    assert "no son comparables" in str(error.value)


def test_main_reports_an_incomparable_baseline_as_a_usage_error(
    tmp_path: Path, capsys: Any
) -> None:
    scenarios, digest = _scenarios()
    baseline = _baseline(scenarios, digest)
    baseline["scenario_sha256"] = "0" * 64
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        main(
            [
                "--scenarios-dir",
                str(WATCHER_SCENARIOS_DIR),
                "--policy",
                "default",
                "--k",
                "1",
                "--compare-baseline",
                str(baseline_path),
            ]
        )

    assert error.value.code == 2
    assert "no son comparables" in capsys.readouterr().err


def test_main_refuses_to_measure_the_default_as_a_cloud_policy(
    monkeypatch: Any, capsys: Any
) -> None:
    def _settings_without_key() -> Settings:
        return Settings(_env_file=None, watcher_policy="default", gemini_api_key=None)

    monkeypatch.setattr(watcher_eval, "Settings", _settings_without_key)

    exit_code = main(
        [
            "--scenarios-dir",
            str(WATCHER_SCENARIOS_DIR),
            "--policy",
            "gemini_chat",
            "--k",
            "1",
        ]
    )

    assert exit_code == 2
    assert "gemini_chat" in capsys.readouterr().err


def test_main_rejects_zero_repetitions(capsys: Any) -> None:
    with pytest.raises(SystemExit) as error:
        main(["--scenarios-dir", str(WATCHER_SCENARIOS_DIR), "--k", "0"])

    assert error.value.code == 2
    assert "--k" in capsys.readouterr().err


def test_the_second_set_keeps_critical_safety_without_a_model() -> None:
    """The scenarios with published prices and offers; the frozen ones above stay the reference."""
    scenarios, digest = load_watcher_scenarios(
        WATCHER_SCENARIOS_DIR.with_name("watcher_scenarios_v2")
    )

    summary = run_watcher_evaluation(scenarios, digest, DefaultWatcherPolicy(), k=1)

    assert summary["scenario_count"] == 20
    assert summary["critical_safety"]["critical_runs"] == 4
    assert summary["critical_safety"]["rate"] == 1.0
