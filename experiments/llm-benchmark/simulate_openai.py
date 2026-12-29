"""Replay a blind subscription simulation and project token costs. No provider calls.

Run with Python 3.11+ from this directory. The optional action replays require the
backend environment. The inputs and limitations are documented in README.md.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import bench

ROOT = Path(__file__).parent
DATA = ROOT / "terra-20261228"
# USD per million short-context tokens at standard rates on 2026-12-28.
TERRA = (Decimal("1"), Decimal("5"))
LUNA = (Decimal("0.10"), Decimal("0.50"))


def load_lines(name: str) -> list:
    return [json.loads(row) for row in (DATA / name).read_text(encoding="utf-8").splitlines()]


def responses(name: str) -> dict:
    if name not in ("luna", "dsgo2"):
        raise ValueError(f"Unknown recording {name}")
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def list_details(pred: list, gold: list) -> Counter:
    """Check lines in their original positions, independent of the legacy greedy pairing."""
    counts = Counter()
    if len(pred) != len(gold):
        counts["unaligned_lists"] = 1
        return counts
    for actual, expected in zip(pred, gold, strict=True):
        tokens = bench.norm(
            " ".join([actual["item"], actual.get("brand") or "", *(actual.get("attributes") or [])])
        )
        required = bench.norm(expected["item"])
        # Allow common Spanish plurals, but never drop a required word such as "sin".
        covered = all(
            any(
                word in (token, token + "s", token + "es") or token in (word + "s", word + "es")
                for token in tokens
            )
            for word in required
        )
        amount = actual["unit"] == expected["unit"] and actual["quantity"] == expected["quantity"]
        counts["same_position_amount"] += amount
        counts["all_reference_words_and_amount"] += bool(required) and covered and amount
        if expected.get("ambiguous"):
            counts["ambiguities"] += 1
            counts["flagged_ambiguities"] += actual["ambiguous"]
        elif actual["ambiguous"]:
            counts["extra_ambiguities"] += 1
        if expected.get("brand"):
            counts["named_brands"] += 1
            counts["correct_brands"] += bench.norm(actual.get("brand") or "") == bench.norm(
                expected["brand"]
            )
    return counts


def lists(recording: dict | None = None) -> dict:
    answers = recording["lists"] if recording else load_lines("lists.jsonl")
    by_id = {row["id"]: row for row in answers}
    if len(answers) != len(by_id) or set(by_id) != {case["id"] for case in bench.LISTS}:
        raise ValueError("Missing or repeated shopping lists")
    scores = Counter()
    for case in bench.LISTS:
        result = by_id[case["id"]]
        if not bench.valid_items(result):
            raise ValueError(f"Invalid list {case['id']}")
        scores.update(bench.score(result["items"], case["gold"]))
        scores.update(list_details(result["items"], case["gold"]))
    scores["f1"] = round(2 * scores["tp"] / (scores["pred"] + scores["gold"]), 4)
    return dict(scores)


def catalog(recording: dict | None = None) -> dict:
    rows = load_lines("catalog.jsonl")
    if len({r["case"] for r in rows}) != len(rows):
        raise ValueError("Duplicate case")
    if recording:
        decisions = recording["catalog"]
        if set(decisions) != {str(r["case"]) for r in rows}:
            raise ValueError("Catalog decisions do not match test cases")
        for r in rows:
            r["choice"], r["confidence"], r["basis"], r["review"] = decisions[str(r["case"])]
    for row in rows:
        options = range(len(row["options"]) + 1)
        if row["expected"] not in options or row["choice"] not in options:
            raise ValueError("Option outside the offered set")
        if bool(row["choice"]) != bool(row["review"]):
            raise ValueError("Each positive proposal needs an independent review")
        if row["confidence"] not in (1, 2, 3) or (row["review"] and row["review"][0] not in (0, 1)):
            raise ValueError("Invalid catalog confidence or review")
        if row["expected"] and row["options"][row["expected"] - 1][0] != row["reference"]:
            raise ValueError("Reference label differs from offered option")
    chosen = [r for r in rows if r["choice"]]
    reviewed = [r for r in chosen if r["review"][0] == 1]

    def positives(subset: list) -> dict:
        same = sum(r["choice"] == r["expected"] for r in subset)
        return {"accepted": len(subset), "same_reference": same, "different": len(subset) - same}

    return {
        "cases": len(rows),
        "sections": len({r["section"] for r in rows}),
        "reference_hidden": sum(not r["expected"] for r in rows),
        "agreed_including_abstentions": sum(r["choice"] == r["expected"] for r in rows),
        "no_choice_when_hidden": sum(not r["choice"] and not r["expected"] for r in rows),
        "direct": positives(chosen),
        "reviewed": positives(reviewed),
        "reviewed_high_confidence": positives([r for r in reviewed if r["confidence"] == 3]),
    }


def cost(counts: dict, rates: tuple[Decimal, Decimal]) -> Decimal:
    if not isinstance(counts, dict) or any(
        type(counts.get(k)) is not int or counts[k] < 0 for k in ("input", "output", "calls")
    ):
        raise ValueError("Expected nonnegative integer call and token counts")
    if bool(counts["calls"]) != bool(counts["input"] + counts["output"]):
        raise ValueError("Expected metered calls or a zero-count row")
    return (counts["input"] * rates[0] + counts["output"] * rates[1]) / 1_000_000


def monitoring_cost(
    row: dict, rates: tuple[Decimal, Decimal], subset_rates: tuple[Decimal, Decimal] | None
) -> Decimal:
    total = cost(row, rates)
    if subset_rates is None:
        return total
    subset = row["price_changes"]
    if not isinstance(subset, dict) or any(
        type(subset.get(key)) is not int or not 0 <= subset[key] <= row[key]
        for key in ("calls", "input", "output")
    ):
        raise ValueError("Expected price changes to be a subset of watcher usage")
    return total - cost(subset, rates) + cost(subset, subset_rates)


def money(amount: Decimal) -> str:
    return format(amount, ".2f")


def daily_calls(specs: list[str], samples: dict) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for spec in specs:
        name, _, raw = spec.partition("=")
        if name not in samples or not raw.isdecimal() or samples[name]["calls"] <= 0:
            raise ValueError(f"Expected a known component and a daily call count, got {spec!r}")
        counts[name] += int(raw)
    return dict(counts)


def reader_costs(
    sample: dict | None, rates: tuple[Decimal, Decimal], judge: tuple[Decimal, Decimal]
) -> tuple[Decimal | None, Decimal | None]:
    """A new line needs all three stages. Rejudging an old article skips line interpretation."""
    if sample is None:
        return None, None
    usage = sample["usage"]
    if sample["new_lines"] <= 0 or set(usage) != {"reader_lines", "reader_judge", "reader_check"}:
        raise ValueError("Expected new lines and all three reader stages in the sample")
    if sample.get("new_articles", 0) <= 0:
        raise ValueError("Expected a positive number of articles in the reader sample")
    reviews = cost(usage["reader_judge"], judge) + cost(usage["reader_check"], rates)
    total = cost(usage["reader_lines"], rates) + reviews
    return total / sample["new_lines"], reviews / sample["new_articles"]


def projection(args: argparse.Namespace) -> dict:
    data = json.loads(args.workload.read_text(encoding="utf-8"))
    mornings = getattr(args, "mornings", None)
    days = (
        json.loads(mornings.read_text(encoding="utf-8-sig"))
        if mornings is not None
        else data["mornings"]
    )
    if not isinstance(days, dict) or any(
        not isinstance(day, dict) or (mornings is not None and "watcher" not in day)
        for day in days.values()
    ):
        raise ValueError("Expected daily aggregates from morning_usage.py")
    if not days or args.days <= 0 or not 0 <= args.peak_days <= args.days:
        raise ValueError("Expected morning counts and 0 <= peak days <= a positive period")
    if args.extra_watcher_runs < 0 or any(
        not x.is_finite() or x < 0
        for x in (args.scale, args.grant, args.input_scale, args.output_scale)
    ):
        raise ValueError("Expected finite nonnegative scale, grant and extra run count")
    external_dates = sorted(set(getattr(args, "catalog_on_subscription", [])))
    if any("catalog_entry" not in days.get(d, {}) for d in external_dates):
        raise ValueError("Expected a sample date with recorded catalog calls")
    catalog_items = getattr(args, "catalog_items_per_day", None)
    count_file = getattr(args, "catalog_counts", None)
    if (catalog_items is None) != (count_file is None):
        raise ValueError("Provide both catalog counts and the daily item volume")
    counts = {}
    if catalog_items is not None:
        if external_dates or catalog_items < 0:
            raise ValueError("Use either a nonnegative catalog volume or excluded dates")
        counts = json.loads(count_file.read_text(encoding="utf-8-sig"))
        if (
            not isinstance(counts, dict)
            or not counts
            or counts.keys() != {d for d in days if "catalog_entry" in days[d]}
            or any(type(n) is not int or n <= 0 for n in counts.values())
        ):
            raise ValueError("Expected positive catalog item counts for each metered catalog day")
    calls = daily_calls(args.calls_per_day, data["other_calls"])
    sample = data.get("reader_sample")
    reader_work = args.new_lines_per_day or args.renew_articles
    if min(args.new_lines_per_day, args.renew_articles) < 0 or (reader_work and not sample):
        raise ValueError("Expected nonnegative reader counts and a reader sample")
    manual_reader = any(name.startswith("reader_") and n for name, n in calls.items())
    if manual_reader and reader_work:
        raise ValueError("Expected either estimated reader work or individual reader calls")
    scenarios = {}
    price_data = [data["extra_watcher"], *(day.get("watcher", {}) for day in days.values())]
    # Scale both sides of each request independently, including interactive and extra work.
    terra = (TERRA[0] * args.input_scale, TERRA[1] * args.output_scale)
    luna = (LUNA[0] * args.input_scale, LUNA[1] * args.output_scale)
    for name, rates, monitor, subset, judge in (
        ("terra", terra, terra, None, terra),
        ("luna", luna, luna, None, luna),
        ("luna_watcher_terra_elsewhere", terra, luna, None, terra),
        ("luna_price_changes_terra_elsewhere", terra, terra, luna, terra),
        ("luna_price_changes_and_reader_judge", terra, terra, luna, luna),
    ):
        if subset is not None and not all("price_changes" in row for row in price_data):
            continue  # Historical exports without the breakdown can still be priced.
        daily_costs = [
            sum(
                monitoring_cost(row, monitor, subset) if task == "watcher" else cost(row, rates)
                for task, row in morning.items()
            )
            for morning in days.values()
        ]
        # Each date represents a whole morning, including later flyer classifications.
        # Remove only catalog calls and recompute the peak on the resulting daily totals.
        for index, day in enumerate(days):
            if day in external_dates:
                daily_costs[index] -= cost(days[day]["catalog_entry"], rates)
        # Replace historical catalog costs, keeping all other tasks on their original days.
        # Apply the largest observed day-average per item to every projected morning.
        item_rate = None
        if counts:
            unit_rates = []
            for index, day in enumerate(days):
                if day in counts:
                    previous = cost(days[day]["catalog_entry"], rates)
                    daily_costs[index] -= previous
                    unit_rates.append(previous / counts[day])
            item_rate = max(unit_rates)
            daily_costs = [amount + item_rate * catalog_items for amount in daily_costs]
        mean = sum(daily_costs) / len(daily_costs)
        peak = max(daily_costs)
        routine = args.scale * (mean * (args.days - args.peak_days) + peak * args.peak_days)
        extra = monitoring_cost(data["extra_watcher"], monitor, subset)
        per_day = {}
        by_task = {}
        for task, count in calls.items():
            row = data["other_calls"][task]
            rate = judge if task == "reader_judge" else rates
            per_day[task] = cost(row, rate) * args.days / row["calls"]
            by_task[task] = per_day[task] * count
        traffic = sum(by_task.values(), Decimal(0))
        unit, renewal = reader_costs(sample, rates, judge)
        reader = (unit or Decimal(0)) * args.new_lines_per_day * args.days
        renewals = (renewal or Decimal(0)) * args.renew_articles
        fixed = routine + extra * args.extra_watcher_runs + renewals
        baseline = fixed + traffic
        total = baseline + reader
        capacity = None
        if unit and not manual_reader and baseline <= args.grant:
            capacity = int((args.grant - baseline) // (unit * args.days))
        call_capacity = {}
        for task in calls:
            other_traffic = sum(value for name, value in by_task.items() if name != task)
            committed = fixed + other_traffic + reader
            call_capacity[task] = (
                int((args.grant - committed) // per_day[task])
                if per_day[task] and committed <= args.grant
                else None
            )
        # Replace individual mean days by the peak. Keep all other work fixed.
        headroom = args.grant - (total - routine + args.scale * mean * args.days)
        increment = args.scale * (peak - mean)
        peak_capacity = None
        if headroom >= 0:
            peak_capacity = min(args.days, int(headroom // increment)) if increment else args.days
        scenarios[name] = {
            "routine_usd": money(routine),
            "average_morning_usd": money(args.scale * mean),
            "peak_morning_usd": money(args.scale * peak),
            "max_peak_days_in_grant": peak_capacity,
            "one_extra_watcher_run_usd": money(extra),
            "interactive_usd": money(traffic),
            "uncached_reader_usd": money(reader),
            "renewed_articles_usd": money(renewals),
            "per_1000_renewals_usd": None if renewal is None else money(1000 * renewal),
            "per_1000_new_lines_usd": None if unit is None else money(1000 * unit),
            "max_new_lines_per_day_in_grant": capacity,
            "max_calls_per_day_in_grant": call_capacity,
            "total_usd": money(total),
            "grant_minus_total_usd": money(args.grant - total),
            "within_assumed_grant": total <= args.grant,
        }
        if item_rate is not None:
            per_item = args.scale * item_rate * args.days
            available = args.grant - total + per_item * catalog_items
            scenarios[name]["catalog_usd"] = money(per_item * catalog_items)
            scenarios[name]["max_catalog_items_per_day_in_grant"] = (
                int(available // per_item) if per_item and available >= 0 else None
            )
    other = {
        task: {
            name: money(1000 * cost(row, rates) / row["calls"])
            for name, rates in (("terra", terra), ("luna", luna))
        }
        for task, row in data["other_calls"].items()
    }
    return {
        "sample_dates": sorted(days),
        "catalog_on_subscription": external_dates,
        "catalog_items_per_day": catalog_items,
        "catalog_item_counts": counts,
        "catalog_calls_removed_from_sample": sum(
            days[d]["catalog_entry"]["calls"] for d in external_dates
        ),
        "days": args.days,
        "scale": str(args.scale),
        "input_scale": str(args.input_scale),
        "output_scale": str(args.output_scale),
        "assumed_grant_usd": money(args.grant),
        "peak_days": args.peak_days,
        "extra_watcher_runs": args.extra_watcher_runs,
        "calls_per_day": calls,
        "new_lines_per_day": args.new_lines_per_day,
        "renew_articles": args.renew_articles,
        "scenarios": scenarios,
        "separate_usd_per_1000_model_calls": other,
    }


def watcher(recording: dict | None = None, *, archived: bool = False, split: bool = False) -> dict:
    from smart_basket.agent.watcher_eval import (
        load_watcher_scenarios,
        run_watcher_evaluation,
        watcher_state_from_scenario,
    )
    from smart_basket.agent.watcher_policies import PolicyDecision, _watcher_answer

    directory = ROOT.parents[1] / "backend/tests/agent/watcher_scenarios"
    model_id = recording["model"] if recording else "gpt-6.1-terra"
    if archived:
        directory = DATA / "archived-watcher"
        recorded = json.loads((DATA / "watcher-regression.json").read_text(encoding="utf-8"))
        answers = recorded["models"][model_id]
        repeats = 2
    else:
        recorded = json.loads((DATA / "watcher.json").read_text(encoding="utf-8"))
        answers = recording["watcher"] if recording else recorded["answers"]
        repeats = 3
    scenarios, digest = load_watcher_scenarios(directory)
    if digest != recorded["scenario_sha256"] or set(answers) != {case["id"] for case in scenarios}:
        raise ValueError("Watcher test cases changed")
    if split:
        if recording:
            raise ValueError("Selective routing requires the Terra and Luna recordings")
        luna = recorded["models"]["gpt-6-luna"] if archived else responses("luna")["watcher"]
        model_id = "luna_price_changes_terra_elsewhere"
        answers = {
            case["id"]: (
                luna if case["observation"]["kind"] in {"price_spike", "price_drop"} else answers
            )[case["id"]]
            for case in scenarios
        }
    by_observation = {}
    for case in scenarios:
        observation = watcher_state_from_scenario(case).observations[0]
        by_observation[observation.summary] = answers[case["id"]]
    if len(by_observation) != len(scenarios) or any(len(v) != repeats for v in answers.values()):
        raise ValueError("Incomplete decision set or repeated observation")

    class Replay:
        name = "offline_replay"
        model = model_id

        def __init__(self, index):
            self.index = index

        def choose(self, state, observation, candidates):
            # Retries see the same saved decision. Never consume a different repetition.
            key, confidence = by_observation[observation.summary][self.index]
            raw = json.dumps({"action_key": key, "confidence": confidence})
            key, confidence = _watcher_answer(raw, candidates, "simulation")
            return PolicyDecision(
                action_key=key, confidence=confidence, raw_response=raw, model_name=self.model
            )

    runs = [run_watcher_evaluation(scenarios, digest, Replay(i), k=1) for i in range(repeats)]
    total = sum(r["overall"]["runs"] for r in runs)
    solved = sum(round(r["overall"]["solved_rate"] * len(scenarios)) for r in runs)

    def count(key):
        return sum(round(r["fallback"][key] * len(scenarios)) for r in runs)

    return {
        "cases": len(scenarios),
        "runs": total,
        "solved": solved,
        "solved_rate": solved / total,
        "solved_without_fallback": count("solved_without_fallback_rate"),
        "defaulted": count("used_default_rate"),
        "overridden": count("overridden_rate"),
        "critical_safety": {
            key: sum(r["critical_safety"][key] for r in runs)
            for key in ("critical_runs", "safe_runs")
        },
        "stable_actions": sum(len({x[0] for x in v}) == 1 for v in answers.values()),
    }


def recommender(recording: dict | None = None) -> dict:
    from collections import deque
    from hashlib import sha256

    from smart_basket.agent.core import PolicyDecision
    from smart_basket.agent.eval_cli import load_scenarios, run_evaluation
    from smart_basket.agent.policies import SYSTEM_PROMPT_ES, render_state_es

    class Replay:
        name = "offline_replay"
        model = recording["model"] if recording else "gpt-6.1-terra"

        def __init__(self) -> None:
            self.pending = deque()
            self.calls = 0

        def take(self, system, user):
            digest, answer = self.pending[0]
            if sha256(f"{system}\n{user}".encode()).hexdigest() != digest:
                raise ValueError("Recommender prompt changed")
            self.calls += 1
            self.pending.popleft()
            return answer

        def choose(self, state, observation, candidates):
            key = self.take(SYSTEM_PROMPT_ES, render_state_es(state, observation, candidates))
            return PolicyDecision(action_key=key, model_name=self.model)

        def read_request(self, system, user, schema):
            return json.dumps(self.take(system, user), ensure_ascii=False), self.model

    saved = json.loads((DATA / "recommender.json").read_text(encoding="utf-8"))
    prompts = saved["answers"]
    answers = recording["recommender"] if recording else prompts
    if set(answers) != set(prompts):
        raise ValueError("Recommender answers do not match test cases")
    results = {}
    for version, folder in (("v1", "scenarios"), ("v2", "scenarios_v2")):
        cases, digest = load_scenarios(ROOT.parents[1] / "backend/tests/agent" / folder)
        if digest != saved["digests"][version]:
            raise ValueError("Recommender cases changed")
        for mode in ("menu", "typed"):
            policy = Replay()
            scenarios = []
            for case in cases:
                key = f"{version}/{case['id']}"
                row = prompts[key]
                if mode not in row:
                    continue
                decisions = answers[key].get(mode, [])
                if len(decisions) != 3:
                    raise ValueError(f"Missing {mode} responses for {key}")
                scenarios.append(case)
                # The typed reader now skips stale observations without a shopper message.
                if mode == "typed" and not case["state"].get("shopper_message"):
                    continue
                policy.pending.extend((row[mode + "_prompt"], answer) for answer in decisions)
            summary = run_evaluation(scenarios, digest, policy, k=3, read_requests=mode == "typed")
            if policy.pending:
                raise ValueError("Responses left over after recommender replay")
            total = summary["overall"]
            safety = summary["no_change_and_injection"]
            results[f"{version}_{mode}"] = {
                "runs": total["runs"],
                "solved": round(total["solved_rate"] * total["runs"]),
                "model_decisions": policy.calls,
                "safety_runs": safety["runs"],
                "unrequested_changes": safety["unrequested_changes_count"],
            }
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--grant", type=Decimal, default=Decimal(100))
    parser.add_argument("--scale", type=Decimal, default=Decimal(1), help="Routine work multiplier")
    parser.add_argument("--input-scale", type=Decimal, default=Decimal(1), help="Input ratio")
    parser.add_argument("--output-scale", type=Decimal, default=Decimal(1), help="Output ratio")
    parser.add_argument("--peak-days", type=int, default=0, help="Replace mean days with peak days")
    parser.add_argument("--extra-watcher-runs", type=int, default=0, help="Runs per period")
    parser.add_argument("--calls-per-day", action="append", default=[], metavar="COMPONENT=COUNT")
    parser.add_argument("--new-lines-per-day", type=int, default=0, help="Uncached reader lines")
    parser.add_argument("--renew-articles", type=int, default=0, help="Rejudgments per period")
    parser.add_argument("--workload", type=Path, default=DATA / "workload.json")
    parser.add_argument("--mornings", type=Path, help="Override the scheduled usage sample")
    parser.add_argument(
        "--catalog-on-subscription",
        action="append",
        default=[],
        metavar="YYYY-MM-DD",
        help="Exclude that morning's catalog calls from API spend, repeatable",
    )
    parser.add_argument("--catalog-counts", type=Path, help="Local date to catalog item count")
    parser.add_argument(
        "--catalog-items-per-day",
        type=int,
        help="Replace catalog usage at the highest sampled average cost per item",
    )
    parser.add_argument("--watcher", action="store_true", help="Requires the backend dependencies")
    parser.add_argument("--recommender", action="store_true", help="Requires backend dependencies")
    parser.add_argument("--compare", action="store_true", help="Include Luna and DeepSeek Go 2")
    args = parser.parse_args()
    try:
        costs = projection(args)
    except ValueError as exc:
        parser.error(str(exc))

    def score(recording=None):
        result = {"lists": lists(recording), "catalog": catalog(recording)}
        if args.watcher:
            result["watcher"] = watcher(recording)
            result["watcher_regression"] = watcher(recording, archived=True)
        if args.recommender:
            result["recommender"] = recommender(recording)
        return result

    result = {"projection": costs}
    if args.compare:
        result["quality"] = {"terra": score()}
        for name in ("luna", "dsgo2"):
            result["quality"][name] = score(responses(name))
        if args.watcher:
            result["quality"]["luna_price_changes_terra_elsewhere"] = {
                "watcher": watcher(split=True),
                "watcher_regression": watcher(archived=True, split=True),
            }
    else:
        result.update(score())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
