"""`smart-basket-catalog-agent`: embed, calibrate, run, undo and audit the catalog agent.

Every subcommand opens the configured database for the duration of one operation:

* `embed` fills the missing `vector(768)` columns with the configured embedding provider;
* `calibrate` reports precision and coverage per similarity threshold;
* `run` lets the agent assign, propose leaves and queue reviews over unmatched products;
* `undo-leaf` reverses one applied `catalog_leaf_proposal`;
* `split-units` separates broad canonicals by unit and `undo-split` reverses that split;
* `split-segments` asks the model for comparable segments inside a broad canonical;
* `audit-sample` produces a blind, deterministic sample of matched products;
* `reembed` recomputes every vector with a new embedding model, resumably.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent import trace
from smart_basket.agent.catalog_executors import (
    calibrate_thresholds,
    export_audit_sample,
    run_catalog_agent,
    undo_leaf_proposal,
)
from smart_basket.agent.catalog_expand import expand_catalog_taxonomy
from smart_basket.agent.catalog_gate import (
    GatedCatalogPolicy,
    audit_auto_assignments,
    load_auto_tau,
)
from smart_basket.agent.catalog_merge import (
    MergeGroup,
    MergeKind,
    apply_merge,
    drops_model_classified_tokens,
    judge_candidates,
    judged_candidates,
    plan_key_merges,
    undo_merge,
    undo_merge_run,
)
from smart_basket.agent.catalog_metrics import CatalogMetrics, Ratio, catalog_metrics
from smart_basket.agent.catalog_policies import LLMVerifiedCatalogPolicy
from smart_basket.agent.catalog_split import (
    BroadClass,
    apply_split,
    detect_broad_canonicals,
    plan_unit_split,
    run_unit_splits,
    undo_split_detail,
)
from smart_basket.agent.catalog_split_llm import run_segment_splits
from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.llm.base import provider_from_settings
from smart_basket.llm.deepseek import DeepSeekProvider
from smart_basket.llm.embeddings import embedding_provider_from_settings
from smart_basket.llm.gemini import GeminiProvider
from smart_basket.llm.usage import install_db_usage_sink
from smart_basket.matching.attributes import (
    AttributeClasses,
    classify_variant_tokens,
    load_attribute_classes,
)
from smart_basket.matching.embeddings import (
    embed_missing_canonicals,
    embed_missing_products,
    reembed,
    refresh_centroids,
)


def build_parser() -> argparse.ArgumentParser:
    """The command-line parser, also used by the tests to check every subcommand parses."""
    parser = argparse.ArgumentParser(
        prog="smart-basket-catalog-agent",
        description="Catalog Agent: pgvector embeddings, calibration, runs and audits (ADR 0022).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    embed = commands.add_parser("embed", help="fill the missing canonical and product embeddings")
    embed.add_argument("--chain", default=None, help="only embed products of this chain code")
    embed.add_argument("--batch-size", type=int, default=100, help="rows per provider call")
    embed.add_argument(
        "--skip-canonicals", action="store_true", help="do not embed canonical products"
    )
    embed.add_argument("--skip-products", action="store_true", help="do not embed chain products")

    calibrate = commands.add_parser(
        "calibrate", help="precision and coverage per similarity threshold"
    )
    calibrate.add_argument("--chain", default=None, help="only use products of this chain")
    calibrate.add_argument("--sample-size", type=int, default=200, help="matched products to use")
    calibrate.add_argument("--output", type=Path, default=None, help="write the JSON summary")

    run = commands.add_parser("run", help="run the catalog agent over unmatched products")
    run.add_argument("--chain", default=None, help="only process products of this chain")
    run.add_argument(
        "--tau-high", type=float, default=0.88, help="similarity that assigns without review"
    )
    run.add_argument("--top-k", type=int, default=8, help="canonicals offered per product")
    run.add_argument("--limit", type=int, default=None, help="maximum products to process")
    run.add_argument(
        "--policy",
        choices=("threshold", "llm", "gated"),
        default="threshold",
        help=(
            "threshold: calibrated cosine; llm: a model verifies the top-k candidates; "
            "gated: the model must pick the top-1 above the stored tau"
        ),
    )
    run.add_argument(
        "--model",
        default="gemini-3.5-flash-lite",
        help="Gemini model of `--policy llm` (settings decide the Ollama model)",
    )
    run.add_argument("--output", type=Path, default=None, help="write the JSON summary")

    undo = commands.add_parser("undo-leaf", help="reverse an applied leaf proposal")
    undo.add_argument("proposal_id", type=int, help="catalog_leaf_proposal id")

    expand = commands.add_parser(
        "expand", help="create missing variants and reversible leaves for remaining unmatched items"
    )
    expand.add_argument("--chain", default=None, help="only process products of this chain")
    expand.add_argument(
        "--model",
        default="gemini-3.5-flash-lite",
        help="Gemini model for taxonomy expansion (settings decide the Ollama model)",
    )
    expand.add_argument("--workers", type=int, default=8, help="concurrent LLM workers")

    audit = commands.add_parser("audit-sample", help="blind deterministic audit sample")
    audit.add_argument("--chain", required=True, help="chain code to sample")
    audit.add_argument("--sample-size", type=int, default=250, help="products to sample")
    audit.add_argument("--seed", type=int, default=42, help="sampling seed")
    audit.add_argument("--output", type=Path, default=None, help="write the JSON sample")

    split_units = commands.add_parser("split-units", help="split broad canonicals by unit")
    split_units.add_argument("--limit", type=int, default=None, help="maximum canonicals to split")
    split_units.add_argument("--dry-run", action="store_true", help="plan without applying")
    split_units.add_argument(
        "--canonical-id", type=int, default=None, help="split only this canonical"
    )

    undo_split = commands.add_parser("undo-split", help="reverse one applied split")
    undo_target = undo_split.add_mutually_exclusive_group(required=True)
    undo_target.add_argument("--split-id", type=int, default=None, help="canonical_split id")
    undo_target.add_argument("--run-id", default=None, help="UUID of the run to undo")

    split_segments = commands.add_parser(
        "split-segments", help="split broad canonicals into LLM-proposed segments"
    )
    split_segments.add_argument(
        "--limit", type=int, default=None, help="maximum canonicals to split"
    )
    split_segments.add_argument("--dry-run", action="store_true", help="plan without applying")
    split_segments.add_argument(
        "--canonical-id", type=int, default=None, help="split only this canonical"
    )

    reembed = commands.add_parser("reembed", help="recompute embeddings of an older model")
    reembed.add_argument("--model", required=True, help="embedding model to re-embed with")
    reembed.add_argument("--batch-size", type=int, default=256, help="rows per provider call")
    reembed.add_argument("--limit", type=int, default=None, help="maximum rows to re-embed")

    # I21 reserved subcommands; each is implemented by its own delivery.
    classify_attributes = commands.add_parser(
        "classify-attributes", help="classify the canonicals' variant tokens (I21)"
    )
    classify_attributes.add_argument(
        "--dry-run", action="store_true", help="classify without writing the attributes"
    )
    classify_attributes.add_argument(
        "--limit", type=int, default=None, help="maximum canonicals to classify"
    )
    classify_attributes.add_argument(
        "--batch-size", type=int, default=150, help="tokens per model call"
    )
    classify_attributes.add_argument(
        "--report", type=Path, default=None, help="write the classification report"
    )

    merge_keys = commands.add_parser(
        "merge-keys", help="merge canonicals with the same identity key (I21)"
    )
    merge_keys.add_argument("--dry-run", action="store_true", help="plan without applying")
    merge_keys.add_argument("--section", default=None, help="only canonicals of this section")
    merge_keys.add_argument("--limit", type=int, default=None, help="maximum merge groups to apply")
    merge_keys.add_argument("--report", type=Path, default=None, help="write the merge report")
    merge_keys.add_argument(
        "--skip-model-drops",
        action="store_true",
        help="leave out groups that drop a preference or size token classified by a model",
    )

    merge_judged = commands.add_parser(
        "merge-judged", help="merge near-duplicate canonicals accepted by the model (I21)"
    )
    merge_judged.add_argument("--dry-run", action="store_true", help="plan without applying")
    merge_judged.add_argument("--section", default=None, help="only canonicals of this section")
    merge_judged.add_argument(
        "--limit", type=int, default=None, help="maximum merge groups to apply"
    )
    merge_judged.add_argument(
        "--tau", type=float, default=0.90, help="minimum centroid cosine of a candidate"
    )
    merge_judged.add_argument(
        "--min-trigram", type=float, default=0.40, help="minimum name trigram similarity"
    )
    merge_judged.add_argument("--report", type=Path, default=None, help="write the merge report")

    undo_merge = commands.add_parser("undo-merge", help="reverse one applied merge (I21)")
    undo_merge_target = undo_merge.add_mutually_exclusive_group(required=True)
    undo_merge_target.add_argument("--merge-id", type=int, default=None, help="canonical_merge id")
    undo_merge_target.add_argument("--run-id", default=None, help="UUID of the run to undo")

    centroids = commands.add_parser(
        "centroids", help="refresh the canonicals' centroid embeddings (I21)"
    )
    centroids.add_argument(
        "--dry-run", action="store_true", help="compute without writing the embeddings"
    )
    centroids.add_argument("--limit", type=int, default=None, help="maximum canonicals to refresh")

    audit_auto = commands.add_parser(
        "audit-auto", help="audit a sample of automatic assignments (I21)"
    )
    audit_auto.add_argument("--dry-run", action="store_true", help="audit without recording")
    audit_auto.add_argument("--sample", type=int, default=50, help="products to sample")
    audit_auto.add_argument("--window-days", type=int, default=1, help="look back this many days")

    metrics = commands.add_parser(
        "metrics", help="merge precision and recall against a gold set (I21)"
    )
    metrics.add_argument("--gold", type=Path, default=None, help="gold-standard file")
    metrics.add_argument("--json", action="store_true", help="print the metrics as JSON")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    install_db_usage_sink()
    args = build_parser().parse_args(argv)
    if args.command == "embed":
        provider = embedding_provider_from_settings(get_settings())
        with session_scope() as session:
            canonicals = (
                0
                if args.skip_canonicals
                else embed_missing_canonicals(session, provider, batch_size=args.batch_size)
            )
            products = (
                0
                if args.skip_products
                else embed_missing_products(
                    session, provider, chain_code=args.chain, batch_size=args.batch_size
                )
            )
        print(f"canonicals embedded: {canonicals}; products embedded: {products}")
    elif args.command == "calibrate":
        with session_scope() as session:
            summary = calibrate_thresholds(
                session, chain_code=args.chain, sample_size=args.sample_size
            )
        if args.output is not None:
            _write_json(args.output, summary)
        _print_calibration(summary)
    elif args.command == "run":
        with session_scope() as session:
            policy = None
            if args.policy == "llm":
                policy = _llm_policy(args.model)
            elif args.policy == "gated":
                policy = GatedCatalogPolicy(_llm_policy(args.model), tau=load_auto_tau(session))
            summary = run_catalog_agent(
                session,
                chain_code=args.chain,
                tau_high=args.tau_high,
                top_k=args.top_k,
                limit=args.limit,
                policy=policy,
            )
        printable = {**summary, "run_id": str(summary["run_id"])}
        if args.output is not None:
            _write_json(args.output, printable)
        print(
            f"run {printable['run_id']}: assigned {summary['assigned']}, "
            f"leaves {summary['proposed_leaves']}, review {summary['sent_to_review']}, "
            f"steps {summary['steps']} ({summary['status']})"
        )
    elif args.command == "undo-leaf":
        with session_scope() as session:
            try:
                summary = undo_leaf_proposal(session, args.proposal_id)
            except ValueError as error:
                raise SystemExit(str(error)) from error
        print(
            f"proposal {summary['proposal_id']}: {summary['status']}, "
            f"products cleared {summary['products_cleared']}, "
            f"reviews queued {summary['reviews_queued']}"
        )
    elif args.command == "expand":
        policy = _llm_policy(args.model)

        def _factory():
            return _llm_policy(args.model).provider

        with session_scope() as session:
            summary = expand_catalog_taxonomy(
                session,
                _factory,
                chain_code=args.chain,
                max_workers=args.workers,
            )
        print(
            f"expand ({policy.model_name}): assigned {summary['assigned']}, "
            f"new leaves {summary['new_leaves']}, new variants {summary['new_variants']}"
        )
    elif args.command == "audit-sample":
        with session_scope() as session:
            sample = export_audit_sample(
                session, chain_code=args.chain, sample_size=args.sample_size, seed=args.seed
            )
        if args.output is not None:
            _write_json(args.output, sample)
        print(f"{args.chain}: {len(sample)} products sampled for audit")
    elif args.command == "split-units":
        # I20 E2
        error_message: str | None = None
        with session_scope() as session:
            detected = detect_broad_canonicals(session)
            counts: dict[str, int] = {}
            for canonical in detected:
                counts[canonical.classification.value] = (
                    counts.get(canonical.classification.value, 0) + 1
                )
            print(
                "detector: "
                f"mixed_units={counts.get(BroadClass.MIXED_UNITS.value, 0)}, "
                f"price_spread={counts.get(BroadClass.PRICE_SPREAD.value, 0)}"
            )
            if args.canonical_id is not None:
                try:
                    results = _split_one(session, args.canonical_id, dry_run=args.dry_run)
                except ValueError as error:
                    results = []
                    error_message = str(error)
            else:
                results = run_unit_splits(session, limit=args.limit, dry_run=args.dry_run)
            for result in results:
                labels = [group.label for group in result.plan.groups if not group.keeps_source]
                split_id = result.split_id if result.split_id is not None else "dry-run"
                print(
                    f"canonical {result.plan.source_canonical_id}: split {split_id} "
                    f"into {', '.join(labels)} ({result.moved_products} products moved)"
                )
            created = sum(len(result.created_canonical_ids) for result in results)
            moved = sum(result.moved_products for result in results)
            summary = (
                f"split {len(results)} canonicals, created {created} children, "
                f"moved {moved} products"
            )
            run_id = next((result.run_id for result in results if result.run_id is not None), None)
            if run_id is not None:
                summary += f", run_id {run_id}"
            print(summary)
        if error_message is not None:
            print(f"split-units: {error_message}", file=sys.stderr)
            return 1
        return 0
    elif args.command == "undo-split":
        # I20 E2
        with session_scope() as session:
            try:
                if args.split_id is not None:
                    details = [undo_split_detail(session, args.split_id)]
                else:
                    split_ids = (
                        session.execute(
                            text(
                                "select id from canonical_split "
                                "where run_id = :run and undone_at is null order by id desc"
                            ),
                            {"run": UUID(args.run_id)},
                        )
                        .scalars()
                        .all()
                    )
                    details = [undo_split_detail(session, split_id) for split_id in split_ids]
            except ValueError as error:
                raise SystemExit(str(error)) from error
        restored = sum(detail.products_returned for detail in details)
        kept_active = sorted({child for detail in details for child in detail.kept_active})
        print(f"products restored: {restored}")
        if kept_active:
            print(f"kept active: {', '.join(str(child) for child in kept_active)}")
        return 0
    elif args.command == "split-segments":
        # I20 E3
        settings = get_settings()
        provider = provider_from_settings(settings)
        if provider is None:
            raise SystemExit("split-segments needs LLM_PROVIDER (deepseek)")
        reports_dir = settings.data_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        report_path = reports_dir / f"split-segments-{stamp}.jsonl"
        canonical_ids = [args.canonical_id] if args.canonical_id is not None else None
        with session_scope() as session:
            results = run_segment_splits(
                session,
                provider,
                canonical_ids=canonical_ids,
                limit=args.limit,
                dry_run=args.dry_run,
                report_path=report_path,
            )
        counts = _report_counts(report_path)
        print(
            "segments: "
            f"seen={counts.get('seen', 0)}, split={counts.get('split_segment', 0)}, "
            f"no_split={counts.get('no_split', 0)}, invalid={counts.get('invalid', 0)}, "
            f"conflicts={counts.get('conflict', 0)}, errors={counts.get('error', 0)}"
        )
        print(f"report: {report_path}")
        run_id = next((result.run_id for result in results if result.run_id is not None), None)
        if run_id is not None:
            print(f"run_id {run_id}")
    elif args.command == "reembed":
        settings = get_settings().model_copy(update={"embedding_model": args.model})
        provider = embedding_provider_from_settings(settings)
        with session_scope() as session:
            canonicals, products = reembed(
                session,
                provider,
                model=args.model,
                batch_size=args.batch_size,
                limit=args.limit,
            )
        print(f"reembedded canonicals: {canonicals}; products: {products}")
    elif args.command == "merge-keys":
        return _merge_keys(args)
    elif args.command == "merge-judged":
        return _merge_judged(args)
    elif args.command == "undo-merge":
        return _undo_merge(args)
    elif args.command == "classify-attributes":
        settings = get_settings()
        provider = provider_from_settings(settings)
        reports_dir = settings.data_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        report_path = (
            args.report
            if args.report is not None
            else reports_dir / f"classify-attributes-{stamp}.json"
        )
        with session_scope() as session:
            report = classify_variant_tokens(
                session,
                provider,
                dry_run=args.dry_run,
                limit=args.limit,
                batch_size=args.batch_size,
            )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(dataclasses.asdict(report), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            "attributes: "
            f"tokens={report.tokens_total}, rule={report.by_rule}, llm={report.by_llm}, "
            f"unclassified={report.unclassified}, calls={report.llm_calls}"
        )
        return 0
    elif args.command == "centroids":
        provider = embedding_provider_from_settings(get_settings())
        with session_scope() as session:
            canonical_ids = (
                None if args.limit is None else _canonical_ids_with_products(session, args.limit)
            )
            if args.dry_run:
                nested = session.begin_nested()
                changed = refresh_centroids(session, canonical_ids, model=provider.model)
                nested.rollback()
                print(f"canonicals that would change: {changed}")
            else:
                changed = refresh_centroids(session, canonical_ids, model=provider.model)
                print(f"canonicals updated: {changed}")
        return 0
    elif args.command == "audit-auto":
        settings = get_settings()
        judge = provider_from_settings(settings)
        if judge is None:
            raise SystemExit("audit-auto needs LLM_PROVIDER")
        with session_scope() as session:
            result = audit_auto_assignments(
                session,
                judge,
                sample=args.sample,
                window_days=args.window_days,
                dry_run=args.dry_run,
            )
        precision = "n/a" if result.window_precision is None else f"{result.window_precision:.3f}"
        print(
            f"audit-auto: sample={result.sample_size}, correct={result.correct}, "
            f"wrong={result.wrong}, unsure={result.unsure}, "
            f"window_precision={precision}, "
            f"tau={result.tau_before:.2f}->{result.tau_after:.2f}"
            + (" (dry-run)" if result.dry_run else "")
        )
        reports_dir = settings.data_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        payload = dataclasses.asdict(result)
        payload["day"] = result.day.isoformat()
        (reports_dir / f"audit-auto-{stamp}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return 0
    elif args.command == "metrics":
        gold = None
        if args.gold is not None:
            gold = json.loads(args.gold.read_text(encoding="utf-8"))
        with session_scope() as session:
            measured = catalog_metrics(session, gold=gold)
        if args.json:
            print(json.dumps(dataclasses.asdict(measured), ensure_ascii=False, indent=2))
        else:
            _print_metrics(measured)
        return 0
    return 0


def _canonical_ids_with_products(session: Session, limit: int) -> list[int]:
    """The first `limit` canonicals that have an embedded active product (I21 E3)."""
    return list(
        session.execute(
            text(
                "select distinct cp.canonical_id from chain_product cp "
                "where cp.canonical_id is not null and cp.is_active "
                "  and cp.embedding is not null "
                "order by cp.canonical_id limit :limit"
            ),
            {"limit": limit},
        ).scalars()
    )


def _print_metrics(metrics: CatalogMetrics) -> None:
    """One line per metric for humans; R4 appears only when a gold set was measured."""
    for label, ratio in (("R1", metrics.r1), ("R2", metrics.r2)):
        print(_ratio_line(label, ratio))
    if metrics.r4_top8 is not None and metrics.r4_top1 is not None:
        print(
            f"R4 top-8 {_format_ratio(metrics.r4_top8)}, "
            f"top-1 {_format_ratio(metrics.r4_top1)}, skipped {metrics.r4_skipped}"
        )
    print(_ratio_line("R5", metrics.r5))
    print(
        f"R6 auto {_format_ratio(metrics.r6_auto)}, "
        f"review {_format_ratio(metrics.r6_review)}, new {metrics.new_products}"
    )


def _ratio_line(label: str, ratio: Ratio | None) -> str:
    return f"{label} n/a" if ratio is None else f"{label} {_format_ratio(ratio)}"


def _format_ratio(ratio: Ratio) -> str:
    percent = "n/a" if ratio.value is None else f"{ratio.value * 100:.1f}%"
    return f"{percent} ({ratio.numerator}/{ratio.denominator})"


def _report_counts(report_path: Path) -> dict[str, int]:
    """Count the outcomes of the segment report, one JSON line per canonical."""
    counts: dict[str, int] = {}
    with report_path.open(encoding="utf-8") as handle:
        for line in handle:
            entry = json.loads(line)
            outcome = entry.get("outcome", "unknown")
            counts[outcome] = counts.get(outcome, 0) + 1
            counts["seen"] = counts.get("seen", 0) + 1
    return counts


def _split_one(session, canonical_id: int, *, dry_run: bool):
    """Plan and apply the unit split of one canonical, tracing the step unless `dry_run`."""
    plan = plan_unit_split(session, canonical_id)
    if plan is None:
        if not dry_run:
            run_id = trace.create_run(session, agent_name="catalog_split", policy_name="unit_rules")
            trace.update_run(
                session,
                run_id,
                status="completed",
                steps_count=0,
                finished_at=datetime.now(UTC),
            )
        return []
    if dry_run:
        return [apply_split(session, plan, dry_run=True)]
    run_id = trace.create_run(session, agent_name="catalog_split", policy_name="unit_rules")
    try:
        result = apply_split(session, plan, run_id=run_id)
    except ValueError as error:
        trace.append_step(
            session,
            run_id=run_id,
            step_number=1,
            observation_json={"canonical_id": canonical_id},
            candidates_json=[],
            chosen_action="split_unit",
            action_args_json={"canonical_id": canonical_id},
            result_json={},
            error=str(error),
        )
        trace.update_run(
            session, run_id, status="completed", steps_count=1, finished_at=datetime.now(UTC)
        )
        raise
    trace.append_step(
        session,
        run_id=run_id,
        step_number=1,
        observation_json={"canonical_id": canonical_id},
        candidates_json=[],
        chosen_action="split_unit",
        action_args_json={"canonical_id": canonical_id},
        result_json={
            "split_id": result.split_id,
            "children": [
                {"canonical_id": created_id} for created_id in result.created_canonical_ids
            ],
            "moved_products": result.moved_products,
        },
    )
    trace.update_run(
        session, run_id, status="completed", steps_count=1, finished_at=datetime.now(UTC)
    )
    return [result]


def _merge_keys(args: argparse.Namespace) -> int:
    """Plan and apply the deterministic merges of canonicals that share an identity key."""
    settings = get_settings()
    report_path = _merge_report_path(args.report, "merge-keys", settings)
    entries: list[dict[str, Any]] = []
    run_id: UUID | None = None
    steps = 0
    with session_scope() as session:
        classes = load_attribute_classes(session)
        groups = plan_key_merges(session, classes, section=args.section, limit=args.limit)
        if args.skip_model_drops:
            kept = [g for g in groups if not drops_model_classified_tokens(session, classes, g)]
            print(f"skipped groups that drop model-classified tokens: {len(groups) - len(kept)}")
            groups = kept
        if groups and not args.dry_run:
            run_id = trace.create_run(
                session, agent_name="catalog_merge", policy_name="identity_key"
            )
        for group in groups:
            steps += 1
            result = None
            error: str | None = None
            try:
                result = apply_merge(session, group, run_id=run_id, dry_run=args.dry_run)
            except ValueError as exc:
                error = str(exc)
            entries.append(_merge_entry(group, result, error))
            if run_id is not None:
                _trace_merge_step(session, run_id, steps, group, result, error)
        if run_id is not None:
            trace.update_run(
                session,
                run_id,
                status="completed",
                steps_count=steps,
                finished_at=datetime.now(UTC),
            )
    _write_merge_report(report_path, entries, run_id)
    moved = sum(entry["moved_products"] for entry in entries)
    errors = sum(1 for entry in entries if entry["error"])
    created = sum(1 for entry in entries if entry["target_created"] and not entry["error"])
    print(
        f"merge-keys: groups={len(entries)}, merged={len(entries) - errors}, "
        f"created={created}, moved={moved}, errors={errors}"
    )
    print(f"report: {report_path}")
    if run_id is not None:
        print(f"run_id {run_id}")
    return 0


def _merge_judged(args: argparse.Namespace) -> int:
    """Judge near-duplicate canonicals, group the accepted pairs and merge each component."""
    settings = get_settings()
    provider = provider_from_settings(settings)
    if provider is None:
        raise SystemExit("merge-judged needs LLM_PROVIDER (deepseek)")
    report_path = _merge_report_path(args.report, "merge-judged", settings)
    entries: list[dict[str, Any]] = []
    run_id: UUID | None = None
    steps = 0
    with session_scope() as session:
        classes = load_attribute_classes(session)
        candidates = judged_candidates(
            session,
            classes,
            tau=args.tau,
            min_trigram=args.min_trigram,
            section=args.section,
        )
        verdicts = judge_candidates(provider, session, candidates) if candidates else []
        groups = _judged_groups(session, classes, verdicts)
        if args.limit is not None:
            groups = groups[: args.limit]
        if groups and not args.dry_run:
            model_name = getattr(provider, "model", None) or provider.name
            run_id = trace.create_run(
                session,
                agent_name="catalog_merge",
                policy_name="deepseek_judge",
                model_name=model_name,
            )
        for group in groups:
            steps += 1
            result = None
            error: str | None = None
            try:
                result = apply_merge(session, group, run_id=run_id, dry_run=args.dry_run)
            except ValueError as exc:
                error = str(exc)
            entries.append(_merge_entry(group, result, error))
            if run_id is not None:
                _trace_merge_step(session, run_id, steps, group, result, error)
        if run_id is not None:
            trace.update_run(
                session,
                run_id,
                status="completed",
                steps_count=steps,
                finished_at=datetime.now(UTC),
            )
    _write_merge_report(report_path, entries, run_id)
    moved = sum(entry["moved_products"] for entry in entries)
    errors = sum(1 for entry in entries if entry["error"])
    accepted = sum(1 for verdict in verdicts if verdict.same_product)
    print(
        f"merge-judged: candidates={len(candidates)}, accepted={accepted}, "
        f"groups={len(entries)}, merged={len(entries) - errors}, moved={moved}, errors={errors}"
    )
    print(f"report: {report_path}")
    if run_id is not None:
        print(f"run_id {run_id}")
    return 0


def _undo_merge(args: argparse.Namespace) -> int:
    """Reverse one merge or every merge of a run."""
    with session_scope() as session:
        try:
            if args.merge_id is not None:
                results = [undo_merge(session, args.merge_id)]
            else:
                results = undo_merge_run(session, UUID(args.run_id))
        except ValueError as error:
            raise SystemExit(str(error)) from error
    restored = sum(result.products_returned for result in results)
    print(f"products restored: {restored}")
    retired = [result.merge_id for result in results if result.target_retired]
    if retired:
        print(f"created targets retired: {', '.join(str(merge) for merge in retired)}")
    return 0


def _judged_groups(session, classes: AttributeClasses, verdicts) -> list[MergeGroup]:
    """Connected components of the accepted pairs, targeting the largest canonical.

    Only the members the judge accepted directly against the target join its group: A~B and B~C
    never merge A into C by transitivity. The others stay apart until a later run judges them
    against the merged canonical.
    """
    parent: dict[int, int] = {}

    def find(node: int) -> int:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    accepted = [verdict for verdict in verdicts if verdict.same_product]
    neighbours: dict[int, set[int]] = {}
    for verdict in accepted:
        left, right = verdict.candidate.canonical_id, verdict.candidate.other_canonical_id
        union(left, right)
        neighbours.setdefault(left, set()).add(right)
        neighbours.setdefault(right, set()).add(left)
    components: dict[int, set[int]] = {}
    for verdict in accepted:
        root = find(verdict.candidate.canonical_id)
        members = components.setdefault(root, set())
        members.add(verdict.candidate.canonical_id)
        members.add(verdict.candidate.other_canonical_id)

    groups: list[MergeGroup] = []
    for members in components.values():
        ids = sorted(members)
        counts = dict(
            session.execute(
                text(
                    "select canonical_id, count(*) from chain_product "
                    "where canonical_id = any(:ids) group by canonical_id"
                ),
                {"ids": ids},
            ).all()
        )
        target_id = max(ids, key=lambda canonical_id: (counts.get(canonical_id, 0), -canonical_id))
        sources = tuple(
            canonical_id for canonical_id in ids if canonical_id in neighbours.get(target_id, ())
        )
        target = session.execute(
            text(
                "select category_id, base_unit, coalesce(variant_key, '') as variant_key "
                "from canonical_product where id = :id"
            ),
            {"id": target_id},
        ).one()
        groups.append(
            MergeGroup(
                category_id=target.category_id,
                base_unit=target.base_unit or "",
                identity_key=classes.identity_key(target.variant_key),
                kind=MergeKind.JUDGED,
                source_canonical_ids=sources,
                target_canonical_id=target_id,
                reason=f"model judge accepted {len(sources)} pair(s) with the target",
            )
        )
    return groups


def _merge_entry(group: MergeGroup, result, error: str | None) -> dict[str, Any]:
    return {
        "category_id": group.category_id,
        "base_unit": group.base_unit,
        "identity_key": group.identity_key,
        "kind": group.kind.value,
        "target_canonical_id": (
            result.target_canonical_id if result is not None else group.target_canonical_id
        ),
        "target_created": result.target_created if result is not None else False,
        "sources": [
            {"canonical_id": source.canonical_id, "product_ids": list(source.product_ids)}
            for source in (result.sources if result is not None else ())
        ],
        "moved_products": result.moved_products if result is not None else 0,
        "error": error,
    }


def _trace_merge_step(
    session,
    run_id: UUID,
    step: int,
    group: MergeGroup,
    result,
    error: str | None,
) -> None:
    trace.append_step(
        session,
        run_id=run_id,
        step_number=step,
        observation_json={
            "category_id": group.category_id,
            "identity_key": group.identity_key,
            "sources": list(group.source_canonical_ids),
        },
        candidates_json=[],
        chosen_action="merge" if error is None else "error",
        action_args_json={
            "target_canonical_id": group.target_canonical_id,
            "kind": group.kind.value,
        },
        result_json=(
            {
                "merge_id": result.merge_id,
                "target_canonical_id": result.target_canonical_id,
                "target_created": result.target_created,
                "moved_products": result.moved_products,
            }
            if result is not None
            else {}
        ),
        error=error,
    )


def _merge_report_path(path: Path | None, command: str, settings) -> Path:
    if path is not None:
        return path
    reports_dir = settings.data_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return reports_dir / f"{command}-{stamp}.json"


def _write_merge_report(path: Path, entries: Sequence[dict[str, Any]], run_id: UUID | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": str(run_id) if run_id is not None else None,
        "groups": entries,
        "moved_products": sum(entry["moved_products"] for entry in entries),
        "errors": sum(1 for entry in entries if entry["error"]),
    }
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=1) + "\n", encoding="utf-8")


def _llm_policy(model: str) -> LLMVerifiedCatalogPolicy:
    """The verifier's provider: DeepSeek or Gemini with `--model` when available, or Ollama.

    When `GEMINI_API_KEY` is configured and `--model` names a Gemini model (or
    `LLM_PROVIDER=gemini`), Gemini is used with the requested `--model`. Otherwise, if
    `LLM_PROVIDER=ollama`, the local Ollama provider is used.
    """
    settings = get_settings()
    if model.startswith("deepseek") or settings.llm_provider == "deepseek":
        if not settings.deepseek_api_key:
            raise SystemExit("--policy llm with DeepSeek needs DEEPSEEK_API_KEY")
        deepseek_model = model if model.startswith("deepseek") else settings.deepseek_model
        deepseek = DeepSeekProvider(
            settings.deepseek_api_key, deepseek_model, timeout=settings.llm_timeout_seconds
        )
        return LLMVerifiedCatalogPolicy(deepseek, model_name=deepseek_model)
    if settings.gemini_api_key and (
        settings.llm_provider == "gemini" or model.startswith("gemini")
    ):
        gemini = GeminiProvider(
            settings.gemini_api_key,
            model,
            timeout=settings.llm_timeout_seconds,
            thinking_level=settings.gemini_thinking_level,
            max_output_tokens=settings.gemini_max_output_tokens,
        )
        return LLMVerifiedCatalogPolicy(gemini, model_name=model)
    if settings.llm_provider == "ollama":
        provider = provider_from_settings(settings)
        if provider is not None:
            return LLMVerifiedCatalogPolicy(provider)
    raise SystemExit(
        "--policy llm needs a configured provider: set GEMINI_API_KEY "
        "(LLM_PROVIDER=gemini) or run a local Ollama (LLM_PROVIDER=ollama)"
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _print_calibration(summary: dict[str, Any]) -> None:
    print(f"chain: {summary['chain_code'] or 'all'}; sample: {summary['sample_size']}")
    print(f"{'threshold':>9} {'precision':>10} {'coverage':>9} {'auto':>6}")
    for row in summary["thresholds"]:
        print(
            f"{row['threshold']:>9.2f} {row['precision']:>10.1%} "
            f"{row['coverage']:>9.1%} {row['auto_assigned']:>6}"
        )


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
