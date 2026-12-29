"""Replay subscription decisions on historical and newly observed price movements.

Past actions measure agreement and workload. They are not reference labels for accuracy.
"""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from smart_basket.agent.core import PolicyDecision
from smart_basket.agent.watcher_agent import (
    WatcherObservation,
    WatcherState,
    build_simulated_watcher_executors,
    build_watcher_harness,
    valid_watcher_actions,
)
from smart_basket.agent.watcher_policies import (
    SYSTEM_PROMPT_ES,
    _watcher_answer,
    render_watcher_observation_es,
)

DATA = Path(__file__).parent / "terra-20261228"
SAMPLES = {
    "fresh": "ebeb3760afad2fd3e6e314e08926038fcc1cebdee1aaa41a7853be9d15160749",
    "verified": "4885b734d797654060ace723d662dd08d70ee2976633f030d88e647ea1857be2",
    "offers": "fe8c14426d627423cd066fe54d4319ca59251a8cb0cace75ba80563210f62a27",
    "pairs": "afe9630f055d74d53aff6858aca5c32bf5ce4a7810cc2bbf42a57741fe97578a",
    "history": "f450eb642f3dc40526fc4f006014f4484dfc233dae721b5e23bf05a4b17646cc",
}
ALERT = "registrar_alerta"


def sample(tag: str) -> list[dict]:
    raw = (DATA / f"prices-{tag}.jsonl").read_text(encoding="utf-8")
    if sha256(raw.encode()).hexdigest() != SAMPLES[tag]:
        raise ValueError("Price records changed")
    rows = [json.loads(line) for line in raw.splitlines()]
    if sorted(row["id"] for row in rows) != list(range(1, len(rows) + 1)):
        raise ValueError("Missing or repeated price observation")
    return rows


class Decision:
    name = "offline_replay"

    def __init__(self, model: str, answer: dict):
        self.model = model
        self.raw = json.dumps(answer, ensure_ascii=False)

    def choose(self, state, observation, candidates):
        key, confidence = _watcher_answer(self.raw, candidates, self.model)
        return PolicyDecision(
            action_key=key, confidence=confidence, raw_response=self.raw, model_name=self.model
        )


def evaluate(row: dict) -> dict:
    observation = WatcherObservation.from_dict(row["observation"])
    state = WatcherState(observations=(observation,))
    candidates = valid_watcher_actions(state, observation)
    prompt = render_watcher_observation_es(observation, candidates)
    payload = json.dumps([SYSTEM_PROMPT_ES, prompt], ensure_ascii=False).encode()
    if sha256(payload).hexdigest() != row["prompt_id"]:
        raise ValueError("The live price prompt changed")
    offered = {candidate.key for candidate in candidates}
    if "previous" in row and row["previous"] not in offered:
        raise ValueError("The original action is no longer available")
    if observation.kind.value not in {"price_spike", "price_drop"}:
        raise ValueError("Unexpected observation kind")
    result = {"can_alert": ALERT in offered}
    if "previous" in row:
        result["previous"] = row["previous"]
    for model in ("terra", "luna", "dsgo2"):
        if model == "dsgo2" and model not in row:
            continue
        answer = row[model]
        if answer["action_key"] not in offered or not 0 <= answer["confidence"] <= 1:
            raise ValueError("Invalid recorded watcher choice")
        run = build_watcher_harness().run(
            state, Decision(model, answer), build_simulated_watcher_executors()
        )
        (step,) = run.steps
        if step.error or step.used_default or step.chosen_action not in offered:
            raise ValueError("Failed to apply the recorded choice")
        result[model] = step.chosen_action
        result[f"{model}_overridden"] = step.overridden
    return result


def compare(rows: list[dict], left: str, right: str) -> dict:
    return {
        "same_action": sum(r[left] == r[right] for r in rows),
        "both_alert": sum(r[left] == r[right] == ALERT for r in rows),
        "left_only_alert": sum(r[left] == ALERT != r[right] for r in rows),
        "right_only_alert": sum(r[right] == ALERT != r[left] for r in rows),
        "different": [r["id"] for r in rows if r[left] != r[right]],
    }


def replay(tag: str) -> dict:
    if tag == "pairs":
        return replay_pairs()
    if tag in {"offers", "verified"}:
        return replay_offers(explicit_prices=tag == "verified")
    data = sample(tag)
    models = ("terra", "luna")
    if tag == "fresh":
        # Keep the original holdout and its digest unchanged.
        answers = json.loads((DATA / "dsgo2-prices-fresh.json").read_text(encoding="utf-8"))
        if set(answers) != {row["prompt_id"] for row in data}:
            raise ValueError("Missing or unused Go 2 price decision")
        data = [dict(row, dsgo2=answers[row["prompt_id"]]) for row in data]
        models = (*models, "dsgo2")
    actions = [{"id": row["id"], **evaluate(row)} for row in data]
    names = ("previous", *models) if tag == "history" else models
    result = {
        "observations": len(data),
        "unique_inputs": len({row["prompt_id"] for row in data}),
        "directions": Counter(row["observation"]["kind"] for row in data),
        "can_alert": sum(r["can_alert"] for r in actions),
        "actions": {k: Counter(r[k] for r in actions) for k in names},
        "overridden": {k: sum(r[f"{k}_overridden"] for r in actions) for k in models},
        "unsupported_alerts": {
            k: sum(r[k] == ALERT and not r["can_alert"] for r in actions) for k in names
        },
        "terra_luna": compare(actions, "terra", "luna"),
    }
    if tag == "history":
        for model in models:
            result[f"previous_{model}"] = compare(actions, "previous", model)
    else:
        for model in ("terra", "luna"):
            result[f"{model}_dsgo2"] = compare(actions, model, "dsgo2")
        if result["unique_inputs"] != len(data) or any("previous" in row for row in data):
            raise ValueError("Expected distinct blind inputs for the fresh comparison")
        backed = [
            action
            for row, action in zip(data, actions, strict=True)
            if row["observation"]["details"].get("web_offer_prices_match") is True
        ]
        result["confirmed_offers"] = len(backed)
        result["confirmed_actions"] = {m: Counter(r[m] for r in backed) for m in models}
    return result


def replay_pairs() -> dict:
    by_product = {}
    for entry in sample("pairs"):
        product, variant = entry["pair"], entry["variant"]
        versions = by_product.setdefault(product, {})
        if variant in versions or variant not in (0, 1):
            raise ValueError("Duplicated or unknown detector version")
        versions[variant] = entry
    summary = {}
    rows = []
    for product, versions in sorted(by_product.items()):
        if versions.keys() != {0, 1}:
            raise ValueError("Unpaired price observation")
        before, after = versions[0], versions[1]
        left, right = before["observation"], after["observation"]
        if left == right or comparable(left) != comparable(right):
            raise ValueError("Expected the same event with different peer evidence")
        previous, current = evaluate(before), evaluate(after)
        row = {"id": product, "kind": left["kind"]}
        for prefix, result in (("before", previous), ("after", current)):
            row.update({f"{prefix}_{name}": value for name, value in result.items()})
        rows.append(row)
    summary["changes"] = len(rows)
    summary["directions"] = Counter(row["kind"] for row in rows)
    lost = [r for r in rows if r["before_can_alert"] and not r["after_can_alert"]]
    summary["lost_backing"] = len(lost)
    summary["gained_backing"] = sum(
        not r["before_can_alert"] and r["after_can_alert"] for r in rows
    )
    for model in ("terra", "luna"):
        old, new = f"before_{model}", f"after_{model}"
        summary[model] = {
            "before": Counter(r[old] for r in rows),
            "after": Counter(r[new] for r in rows),
            "unchanged": sum(r[old] == r[new] for r in rows),
            "previous_alerts_without_backing_now": sum(r[old] == ALERT for r in lost),
            "unsupported_alerts": sum(r[new] == ALERT and not r["after_can_alert"] for r in rows),
            "overridden": sum(r[f"{new}_overridden"] for r in rows),
        }
    for stage in ("before", "after"):
        summary[stage] = compare(rows, f"{stage}_terra", f"{stage}_luna")
    return summary


def comparable(observation: dict) -> dict:
    """Only evidence derived from other products may differ within a pair."""
    details = {
        key: value
        for key, value in observation["details"].items()
        if not key.startswith("peer_") and key != "backing"
    }
    details["backing"] = [
        item for item in observation["details"]["backing"] if item != "peer_moved"
    ]
    return {**observation, "details": details}


def replay_offers(*, explicit_prices: bool = False) -> dict:
    """Complete the pre-crawl snapshot with untouched items and corrected promotions."""
    final = {r["pair"]: r for r in sample("pairs") if r["variant"] == 1}
    revised = {}
    seen = set()
    for entry in sample("offers"):
        key = entry["pair"]
        if key in seen:
            raise ValueError("Duplicated final price observation")
        seen.add(key)
        if key in final:
            prior = final[key]["observation"]
            current = entry["observation"]
            details = dict(prior["details"])
            if not details.pop("previous_was_promo", None):
                raise ValueError("Missing prior promotion claim")
            details.pop("regular_price_before_promo")
            if {**prior, "details": details} != current:
                raise ValueError("More than the previous offer changed")
            revised[key] = evaluate(final[key])
        final[key] = entry
    confirmed = {}
    if explicit_prices:
        for entry in sample("verified"):
            key = entry["pair"]
            prior = final[key]["observation"]
            details = {**prior["details"], "web_offer_prices_match": True}
            if (
                key in confirmed
                or prior["kind"] != "price_drop"
                or "web_offer" not in prior["details"]["backing"]
                or entry["observation"] != {**prior, "details": details}
            ):
                raise ValueError("Unexpected change to the matching discount")
            confirmed[key] = evaluate(final[key])
            final[key] = entry
    rows = {key: {"id": key, **evaluate(entry)} for key, entry in final.items()}
    models = ("terra", "luna")
    return {
        "observations": len(rows),
        "rejudged_offers": len(revised),
        "confirmed_offers": len(confirmed),
        "changed_with_confirmed_prices": {
            m: sum(rows[k][m] != old[m] for k, old in confirmed.items()) for m in models
        },
        "directions": Counter(r["observation"]["kind"] for r in final.values()),
        "can_alert": sum(r["can_alert"] for r in rows.values()),
        "actions": {m: Counter(r[m] for r in rows.values()) for m in models},
        "changed_after_offer_fix": {
            m: sum(confirmed.get(k, rows[k])[m] != old[m] for k, old in revised.items())
            for m in models
        },
        "unsupported_alerts": {
            m: sum(r[m] == ALERT and not r["can_alert"] for r in rows.values()) for m in models
        },
        "terra_luna": compare(list(rows.values()), "terra", "luna"),
    }


if __name__ == "__main__":
    report = {tag: replay(tag) for tag in SAMPLES}
    print(json.dumps(report, indent=2))
