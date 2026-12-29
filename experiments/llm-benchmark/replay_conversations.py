"""Replay 40 previously opened conversations with the in-memory shopping agent.

This checks the request reader, its corrections and the resulting list and settings.
Prices, actual availability and the response prose are outside the comparison.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from smart_basket.agent.core import AgentHarness
from smart_basket.agent.executors import build_simulated_executors
from smart_basket.agent.observations import Observation, ObservationKind
from smart_basket.agent.requests import follow_request
from smart_basket.agent.state import AgentState, LineState, RunStatus
from smart_basket.preprocessor.text import same_word, words

DATA = Path(__file__).parent / "terra-20261228"
SAMPLE = "22e5f594bd277807d097a5f82629bf378fac886c59bd0f73f7ea35228b754221"
CHAINS = (
    "mercadona",
    "dia",
    "gadis",
    "lupa",
    "alimerka",
    "froiz",
    "carrefour",
    "alcampo",
    "elcorteingles",
    "aldi",
    "lidl",
    "eleclerc",
)
PRIORITY = {"ahorro": "savings", "equilibrio": "balanced", "rapidez": "time"}
UNITS = {"kg": ("g", 1000), "g": ("g", 1), "l": ("ml", 1000), "ml": ("ml", 1), "ud": ("ud", 1)}


def sample() -> list[dict]:
    data = (DATA / "conversations.jsonl").read_text(encoding="utf-8")
    if sha256(data.encode()).hexdigest() != SAMPLE:
        raise ValueError("Conversation fixtures changed")
    return [json.loads(row) for row in data.splitlines()]


def initial_line(index: int, raw: str) -> LineState:
    # The sample starts with plain labels, single counts or an explicit number of kg or l.
    match = re.fullmatch(r"(?:(\d+) (?:(kg|l) de )?)?(.+)", raw)
    if not match:
        raise ValueError("Missing initial product")
    quantity, unit, label = match.groups()
    brand = next(
        (b for b in ("Gallo", "Orlando", "Danone", "Asturiana") if label.endswith(" " + b)), None
    )
    return LineState(
        index=index,
        raw_text=label,
        quantity=Decimal(quantity or "1"),
        unit=unit or "ud",
        brand=brand,
        brand_pinned=brand is not None,
    )


def contains(line: LineState, phrase: str, *, prefix: bool = True) -> bool:
    # Archived inclusion checks accept stems of at least five letters. Exclusions
    # compare whole words. Both read a hyphenated brand as separate words.
    tokens = words(f"{line.raw_text} {line.brand or ''}".replace("-", " "))
    return all(
        any(same_word(t, w) or (prefix and len(w) > 4 and t.startswith(w)) for t in tokens)
        for w in words(phrase.replace("-", " "))
    )


def has_amount(line: LineState, amount: int | float | list) -> bool:
    if not isinstance(amount, list):
        return line.quantity == Decimal(str(amount))
    value, unit = amount
    actual, factor = UNITS[line.unit]
    expected, scale = UNITS[unit]
    return actual == expected and line.quantity * factor == Decimal(str(value)) * scale


def snapshot(state: AgentState) -> tuple:
    lines = sorted((x.raw_text, x.quantity, x.unit, x.brand or "") for x in state.lines)
    return (
        lines,
        state.mode,
        state.priority,
        state.max_stores,
        sorted(state.allowed_chains),
        sorted(state.excluded_chains),
    )


def failures(expected: dict, state: AgentState, previous: AgentState) -> list[str]:
    checks = dict(expected)
    choices = checks.pop("alternativas", None)
    if choices:
        return min((failures(checks | option, state, previous) for option in choices), key=len)
    errors = []
    for key in ("tiene", "no_tiene"):
        for phrase in checks.pop(key, ()):
            required = key == "tiene"
            if any(contains(line, phrase, prefix=required) for line in state.lines) != required:
                errors.append(f"{key} {phrase}")
    for phrase, amount in checks.pop("cantidad", {}).items():
        if not any(contains(x, phrase) and has_amount(x, amount) for x in state.lines):
            errors.append(f"cantidad {phrase}")
    if checks.pop("igual", False) and snapshot(state) != snapshot(previous):
        errors.append("unexpected change")
    if checks.pop("pregunta", False) and state.status != RunStatus.WAITING_SHOPPER:
        errors.append("no clarification")
    if checks.pop("modo", state.mode) != state.mode:
        errors.append("travel mode")
    if checks.pop("max_tiendas", state.max_stores) != state.max_stores:
        errors.append("store count")
    if "prioridad" in checks and PRIORITY[checks.pop("prioridad")] != state.priority:
        errors.append("priority")
    allowed = set(state.allowed_chains or CHAINS) - set(state.excluded_chains)
    if "solo_cadenas" in checks:
        only = set(checks.pop("solo_cadenas"))
        if (only and only != allowed) or (not only and state.allowed_chains):
            errors.append("allowed chains")
    if "sin_cadenas" in checks:
        excluded = set(checks.pop("sin_cadenas"))
        if allowed & excluded or (not excluded and state.excluded_chains):
            errors.append("excluded chains")
    if checks:
        raise ValueError(f"Unknown expectations {checks.keys()}")
    return errors


class MissingReading(BaseException):
    """Stop a partial replay before the harness can retry an absent recording."""


class Reader:
    name = "offline_conversation"

    def __init__(self, model: str, answers: dict):
        self.model = model
        self.answers = answers
        self.consumed = set()
        self.pending = {}
        self.calls = 0

    def read_request(self, system, user, schema):
        contract = json.dumps([system, user, schema], sort_keys=True, ensure_ascii=False)
        key = sha256(contract.encode()).hexdigest()
        if key not in self.answers:
            self.pending[key] = user
            raise MissingReading
        self.calls += 1
        self.consumed.add(key)
        return json.dumps(self.answers[key], ensure_ascii=False), self.model


def run(reader: Reader) -> dict:
    harness = AgentHarness(request_handler=follow_request)
    turns = solved = zero_change = corrections = fallback = completed = 0
    missed = {}
    for case in sample():
        state = AgentState(
            lines=tuple(initial_line(i, name) for i, name in enumerate(case["lista"])),
            mode=case["modo"],
            max_stores=case["max_tiendas"],
        )
        executors = build_simulated_executors(chains=CHAINS)
        for turn, row in enumerate(case["turnos"], 1):
            previous = state
            message = row["mensaje"]
            event = Observation(kind=ObservationKind.SHOPPER_REQUEST, summary=message)
            request = replace(
                state,
                shopper_message=message,
                observations=(event,),
                pending_question=None,
                status=RunStatus.RUNNING,
                steps_taken=0,
            )
            before = reader.calls
            try:
                result = harness.run(request, reader, executors)
            except MissingReading:
                break
            state = result.state
            reasons = failures(row["espera"], state, previous)
            if result.status not in (RunStatus.COMPLETED, RunStatus.WAITING_SHOPPER):
                reasons.append(result.status.value)
            if any(step.used_default for step in result.steps):
                fallback += 1
                reasons.append("fallback")
            corrections += int(reader.calls > before + 1)
            turns += 1
            solved += not reasons
            zero_change += int(row["espera"].get("igual", False))
            if reasons:
                missed.setdefault(case["id"], {})[turn] = reasons
        else:
            completed += 1
    return {
        "completed": completed,
        "turns": turns,
        "correct_turns": solved,
        "calls": reader.calls,
        "turns_with_correction": corrections,
        "fallbacks": fallback,
        "must_not_change": zero_change,
        "missed": missed,
    }


def replay(name: str) -> dict:
    saved = json.loads((DATA / f"{name}-conversations.json").read_text(encoding="utf-8"))
    reader = Reader(saved["model"], saved["answers"])
    results = run(reader)
    if reader.pending or reader.consumed != set(reader.answers):
        raise ValueError("Conversation prompts or recorded responses changed")
    results["solved"] = results["completed"] - len(results["missed"])
    return results


if __name__ == "__main__":
    print(json.dumps({tag: replay(tag) for tag in ("terra", "luna", "dsgo2")}, indent=2))
