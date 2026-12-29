"""Time first purchases on phones without collecting names, addresses or basket contents.

Run once per first-time participant with --record from the repository root.
Use the same phone setup and list, without coaching. Enter the ten responses from the
participant's SUS questionnaire in item order. The default command reports results only.
"""

import argparse
import json
import statistics
import time
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "data" / "first-shop.jsonl"
TASK = "Obtén una recomendación para comprar 2 l de leche, 1 kg de arroz y 12 huevos en León."


def score(responses: list[int]) -> float:
    if len(responses) != 10 or any(not 1 <= value <= 5 for value in responses):
        raise ValueError("Expected ten answers in the range 1 to 5")
    return 2.5 * sum(5 - value if i % 2 else value - 1 for i, value in enumerate(responses))


def record() -> dict:
    print(TASK)
    input("Press Enter as the participant starts on the empty shopping screen.")
    start = time.monotonic()
    stop = input("Press Enter at the first recommendation, or type x to stop without one. ")
    seconds = time.monotonic() - start
    errors = int(input("Number of observed errors: "))
    if errors < 0 or stop.strip().lower() not in ("", "x"):
        raise ValueError("Invalid observations")
    responses = input("SUS answers 1 to 10, separated by spaces (empty if skipped): ").split()
    return {
        "completed": not stop.strip(),
        "seconds": seconds,
        "errors": errors,
        "sus": score([int(value) for value in responses]) if responses else None,
    }


def report(rows: list[dict]) -> None:
    completed = [r["seconds"] for r in rows if r["completed"]]
    questionnaires = [r["sus"] for r in rows if r["sus"] is not None]
    print(f"First-time participants {len(rows)} (target 5), completed {len(completed)}")
    print(f"Under 120 seconds {sum(t < 120 for t in completed)} of {len(rows)}")
    print(f"Observed errors {sum(r['errors'] for r in rows)}")
    if completed:
        print(f"Median time for completed tasks {statistics.median(completed):.2f} s")
    if questionnaires:
        print(f"Mean SUS {statistics.mean(questionnaires):.2f} on {len(questionnaires)} responses")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    if args.record:
        try:
            observation = record()
        except ValueError as exc:
            raise SystemExit(f"No results stored. {exc}") from None
        RESULTS.parent.mkdir(exist_ok=True)
        with RESULTS.open("a", encoding="utf-8") as file:
            print(json.dumps(observation), file=file)
    lines = RESULTS.read_text("utf-8").splitlines() if RESULTS.exists() else []
    report([json.loads(line) for line in lines])


if __name__ == "__main__":
    main()
