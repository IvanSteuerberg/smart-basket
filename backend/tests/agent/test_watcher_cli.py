"""Command line of the price watcher (ADR 0022, iteration 19 E1b)."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

from smart_basket.agent import watcher_cli

RUN_ID = "00000000-0000-7000-8000-000000000000"


def _summary() -> dict[str, object]:
    return {
        "run_id": RUN_ID,
        "observations": 3,
        "written": 2,
        "refreshed": 1,
        "resolved": 0,
        "by_classification": {"market_event": 2, "needs_review": 1},
        "steps": 3,
        "status": "completed",
        "stopped_reason": None,
        "policy_name": "watcher_default",
        "model_name": None,
        "dry_run": False,
    }


def _fake_run(monkeypatch) -> None:
    monkeypatch.setattr(watcher_cli, "run_watcher_agent", lambda *a, **k: _summary())
    monkeypatch.setattr(watcher_cli, "session_scope", nullcontext)


def test_parser_exposes_every_option():
    args = watcher_cli.build_parser().parse_args(
        [
            "--dry-run",
            "--policy",
            "gemini_chat",
            "--model",
            "gemini-4-hydrogen-high",
            "--chain",
            "mercadona",
            "--limit",
            "10",
            "--json",
            "--output",
            "summary.json",
        ]
    )

    assert args.dry_run is True
    assert args.policy == "gemini_chat"
    assert args.model == "gemini-4-hydrogen-high"
    assert args.chain == "mercadona"
    assert args.limit == 10
    assert args.as_json is True
    assert args.output == Path("summary.json")


def test_parser_defaults():
    args = watcher_cli.build_parser().parse_args([])

    assert args.dry_run is False
    assert args.policy is None
    assert args.model is None
    assert args.chain is None
    assert args.limit is None
    assert args.as_json is False
    assert args.output is None


def test_main_prints_the_spanish_summary_line(monkeypatch, capsys):
    _fake_run(monkeypatch)

    assert watcher_cli.main(["--chain", "mercadona"]) == 0

    out = capsys.readouterr().out
    assert RUN_ID in out
    assert "observaciones 3" in out
    assert "escritas 2" in out
    assert "refrescadas 1" in out
    assert "resueltas 0" in out
    assert "market_event=2" in out
    assert "estado completed" in out
    assert len(out.strip().splitlines()) == 1


def test_main_prints_parseable_json(monkeypatch, capsys):
    _fake_run(monkeypatch)

    assert watcher_cli.main(["--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == RUN_ID
    assert payload["observations"] == 3
    assert payload["by_classification"] == {"market_event": 2, "needs_review": 1}


def test_main_writes_the_output_file(monkeypatch, capsys, tmp_path):
    _fake_run(monkeypatch)
    target = tmp_path / "summary.json"

    assert watcher_cli.main(["--json", "--output", str(target)]) == 0

    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["run_id"] == RUN_ID
    assert data["written"] == 2
    assert json.loads(capsys.readouterr().out)["resolved"] == 0
