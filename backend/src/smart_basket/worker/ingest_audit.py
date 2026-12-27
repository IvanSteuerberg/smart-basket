"""Reconstruct one catalog batch from ingest_run. Intervals include persistence."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from smart_basket.ingestion.aldi import OFFERS_CURRENT_URL
from smart_basket.worker.catalog_sources import (
    CARREFOUR_OFFERS,
    catalog_source,
    refused_source,
    rejected_zone,
)


@dataclass(frozen=True)
class Run:
    id: int
    chain: str
    zone: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    products_seen: int
    errors: list[dict]

    @property
    def target(self) -> str:
        return f"{self.chain}/{self.zone}"


def _warning_kind(chain: str, url: str | None, reason: str) -> str:
    """Only expose fixed labels, even if a stored error contains personal data."""
    if reason.startswith("category ") and reason.endswith(
        "its unseen products stay available for up to a week"
    ):
        return "category_retention"
    if chain == "carrefour" and (url or "").startswith(f"{CARREFOUR_OFFERS}/"):
        return "carrefour_offers"
    if chain == "aldi" and url == OFFERS_CURRENT_URL:
        return "aldi_offers"
    if chain == "elcorteingles":
        if url == "https://www.elcorteingles.es/api/food-firefly/set-delivery-cp/":
            return "eci_delivery"
        if rejected_zone(chain, reason):
            return "eci_zone_unverified"
        if reason == "Initial navigation HTTP 403":
            return "eci_initial_403"
    return "catalog"


def audit(runs: list[Run], expected: set[str], limit: int, require_parallel: bool) -> dict:
    """Audit recorded attempts. Only closed, non-abandoned runs have reliable timings."""
    issues = []
    attempts = Counter()
    latest = {}
    warnings = {}
    refused = set()
    rejected = set()
    events = []
    details = []
    first_pass_end = None
    retries = []
    for run in sorted(runs, key=lambda r: (r.started_at, r.id)):
        target = run.target
        source = catalog_source(run.chain)
        if source in refused or target in rejected:
            issues.append(f"{run.id}: read after refusal or zone rejection")
        attempts[target] += 1
        if attempts[target] > 2 or (target in latest and latest[target] != "failed"):
            issues.append(f"{run.id}: unexpected repeat of {target}")
        latest[target] = run.status
        warnings[target] = Counter()
        denied = set()
        abandoned = False
        zone_rejected = False
        for error in run.errors:
            reason = error.get("error", "")
            warnings[target][_warning_kind(run.chain, error.get("url"), reason)] += 1
            if host := refused_source(run.chain, error.get("url"), reason):
                denied.add(host)
            if rejected_zone(run.chain, reason):
                rejected.add(target)
                zone_rejected = True
            if reason == "abandoned run":
                abandoned = True
        refused.update(denied)
        duration = None
        if abandoned or run.finished_at is None or run.finished_at < run.started_at:
            issues.append(f"{run.id}: unreliable interval")
        else:
            duration = (run.finished_at - run.started_at).total_seconds()
            if attempts[target] == 1:
                if first_pass_end is None or run.finished_at > first_pass_end:
                    first_pass_end = run.finished_at
            else:
                retries.append(run)
            if duration > 0:
                # End events precede starts at the same instant (half-open intervals).
                events.append((run.started_at, 1, source, run.id))
                events.append((run.finished_at, -1, source, run.id))
        details.append(
            {
                "id": run.id,
                "target": target,
                "source": source,
                "started_at": run.started_at.isoformat(),
                "status": run.status,
                "seconds": duration,
                "products_seen": run.products_seen,
                "errors": len(run.errors),
                "denied": sorted(denied),
                "zone_rejected": zone_rejected,
            }
        )

    for retry in retries:
        if first_pass_end is not None and retry.started_at < first_pass_end:
            issues.append(f"{retry.id}: retry before first pass finished")

    active = {}
    peak = peak_sources = 0
    parallel = 0.0
    events.sort()
    previous = events[0][0] if events else None
    for instant, delta, source, run_id in events:
        if len(set(active.values())) > 1:
            parallel += (instant - previous).total_seconds()
        previous = instant
        if delta < 0:
            del active[run_id]
            continue
        if source in active.values():
            issues.append(f"{run_id}: concurrent reads of {source}")
        active[run_id] = source
        peak = max(peak, len(active))
        peak_sources = max(peak_sources, len(set(active.values())))

    if not events:
        issues.append("no timed runs")
    if peak > limit:
        issues.append(f"peak {peak} exceeds limit {limit}")
    if require_parallel and not parallel:
        issues.append("no overlap between independent sources")
    if set(latest) != expected:
        issues.append("targets differ from current configuration")
    if any(status != "succeeded" for status in latest.values()):
        issues.append("incomplete final coverage")
    warning_counts = Counter()
    warning_targets = {}
    for target, counts in warnings.items():
        if counts:
            warning_counts.update(counts)
            warning_targets[target] = {"status": latest[target], "counts": dict(counts)}
    return {
        "issues": issues,
        "limit": limit,
        "span_seconds": (events[-1][0] - events[0][0]).total_seconds() if events else None,
        "parallel_seconds": round(parallel, 6),
        "peak_runs": peak,
        "peak_sources": peak_sources,
        "final_status": dict(Counter(latest.values())),
        "warning_counts": dict(warning_counts),
        "warning_target_count": len(warning_targets),
        "warning_targets": warning_targets,
        "missing": sorted(expected - latest.keys()),
        "unexpected": sorted(latest.keys() - expected),
        "repeated": sorted(target for target, n in attempts.items() if n > 1),
        "runs": details,
    }
