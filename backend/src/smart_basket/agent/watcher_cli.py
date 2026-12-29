"""Command line of the price watcher (ADR 0022, iteration 19). Implemented in E1."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from smart_basket.agent.watcher_executors import run_watcher_agent
from smart_basket.agent.watcher_policies import watcher_policy_from_settings
from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.llm.usage import install_db_usage_sink


def build_parser() -> argparse.ArgumentParser:
    """The command-line parser, also used by the tests to check the options parse."""
    parser = argparse.ArgumentParser(
        prog="smart-basket-watcher",
        description="Ejecuta el agente vigilante de precios (ADR 0022).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="evalúa las observaciones sin escribir anomalías ni traza",
    )
    parser.add_argument(
        "--policy",
        choices=(
            "default",
            "gemini_chat",
            "deepseek_chat",
            "anthropic_chat",
            "openai_chat",
            "ollama_chat",
        ),
        default=None,
        help="política del vigilante; sin valor, la configurada en el entorno",
    )
    parser.add_argument("--model", default=None, help="modelo de la política elegida")
    parser.add_argument("--chain", default=None, help="procesa solo esta cadena")
    parser.add_argument("--limit", type=int, default=None, help="máximo de observaciones")
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="imprime el resumen como JSON"
    )
    parser.add_argument(
        "--output", type=Path, default=None, help="escribe el resumen en un fichero"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command line entry point of `smart-basket-watcher`."""
    install_db_usage_sink()
    args = build_parser().parse_args(argv)
    settings = get_settings()
    policy = watcher_policy_from_settings(
        settings, policy_override=args.policy, model_override=args.model
    )
    with session_scope() as session:
        summary = run_watcher_agent(
            session,
            policy=policy,
            settings=settings,
            chain_code=args.chain,
            dry_run=args.dry_run,
            limit=args.limit,
        )
    printable = {
        **summary,
        "run_id": None if summary["run_id"] is None else str(summary["run_id"]),
    }
    if args.output is not None:
        _write_json(args.output, printable)
    if args.as_json:
        print(json.dumps(printable, ensure_ascii=False))
    else:
        print(_summary_line(summary))
    return 0


def _summary_line(summary: dict[str, Any]) -> str:
    counts = ", ".join(
        f"{name}={count}" for name, count in sorted(summary["by_classification"].items())
    )
    run_label = "dry-run" if summary["run_id"] is None else str(summary["run_id"])
    return (
        f"watcher {run_label}: observaciones {summary['observations']}, "
        f"escritas {summary['written']}, refrescadas {summary['refreshed']}, "
        f"resueltas {summary['resolved']}, clasificación [{counts or 'ninguna'}], "
        f"estado {summary['status']}"
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
