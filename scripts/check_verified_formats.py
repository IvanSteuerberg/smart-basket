"""Audit verified sale formats against local catalog captures, without shop requests.

From PowerShell with a worker containing the current backend and mounted data:
Get-Content -Raw scripts/check_verified_formats.py | docker compose exec -T worker python -B -
Append --run 334 343 to audit only those closed catalog runs (repeatable).
Default: latest finished successful or partial catalog for the nine regular chains.
Use --run explicitly for a worker ECI grid with archived opening page and JSON fragments.
Use --eci-html-run 229 for historical paginated ECI HTML only, never as grid fallback.
This checks the full section sequence, declared totals and original product count.
Availability refers to the archived listing date, not the latest catalog.
Alternatively --grid-dir DIR checks just one local ECI directory without using the DB.
Each file must be a stock-aware fragment named <section>-<count>-<sha256[:12]>.json.
The filename checks accidental corruption, not provenance. This mode reports format
guards and missing SKUs only. It does not measure ingestion coverage or certify a run.
Only local files and read-only database metadata are used. No catalog writes.
JSON goes to stdout. Each input/output/target contains the title, packaging
and [quantity, unit, pack count]. A quality_only result means that the
ordinary quality fallback, not the expected guard, produced the right result.
format_ok describes the final format, not rule coverage. input_state compares
the parser reading to the original assumption independently of the photo.
An already_correct reading does not exercise a missed guard and still fails.
For a photo-bound SKU, edition distinguishes a changed asset from a missing one.
Exit 1 for incomplete evidence, failed corrections or changed guards, 2 for invalid
arguments. Missing SKUs fail the nine regular chains. In ECI grids they are reported
as absent (no evidence either way), unless --strict requires every SKU. A grid with
no available matched targets fails even without --strict. Out-of-stock rows are
audited and identified separately from absent SKUs. Check every sighting,
including repeated listings: a successful page must not mask a stale guard.
Flyer offers are not audited.
"""

import argparse
import gzip
import hashlib
import json
import zlib
from collections import Counter
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.ingestion import backfill, carrefour, dia, eci_visible, mercadona
from smart_basket.ingestion import elcorteingles as html
from smart_basket.ingestion import verified_sizes as rules
from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.sizes import product_measures, size_text
from smart_basket.ingestion.store import _quality_checked

CHAINS = ("aldi", "alimerka", "alcampo", "carrefour", "dia", "froiz", "gadis", "lupa", "mercadona")
ECI = "elcorteingles"


def targets(chain):
    keys = rules._VERIFIED.keys() | rules._PIECES.keys() | rules._ADDITIONAL.keys()
    return sorted(sku for code, sku in keys if code == chain)


def is_listing(chain, url):
    """Exclude navigation, coverage and probes even when an old endpoint returned 403."""
    if chain in ("carrefour", "alcampo"):
        return url.startswith(f"{carrefour.BASE_URL}/{chain}/c/")
    if chain == "mercadona":
        return urlsplit(url).path.rstrip("/").startswith("/api/categories/")
    if chain == "dia":
        parts = urlsplit(url)
        return "navigation" in parse_qs(parts.query) or "/c/" in parts.path
    if chain == "gadis":
        return url.startswith(backfill.SEARCH_API_URL)
    if chain == "alimerka":
        return url.startswith(f"{backfill.GRID_URL}?cgid=")
    if chain == "lupa":
        return bool(backfill._LUPA_LISTING_RE.match(url))
    if chain == "aldi":
        return url.startswith((backfill.OFFERS_CURRENT_URL, f"{backfill.ALGOLIA_QUERY_URL}?"))
    if chain == "froiz":
        return url != backfill.SITEMAP_URL and url.startswith(
            (backfill.PRODUCTS_API_URL, backfill.BASE_WEB_URL)
        )
    return False


def listings(chain, url, body):
    if chain in ("carrefour", "alcampo"):
        category = url.split("/pagina/")[0].split("/")[-1]
        products, _ = carrefour._read_listing(body.decode(), chain, category)
        return products.values()
    if chain == "mercadona":
        path = urlsplit(url).path.rstrip("/")
        rows = mercadona.parse_section(json.loads(body), parent_code=path.split("/")[-1])
        return [r for r in rows if isinstance(r, ProductObservation)]
    if chain == "dia":
        parts = urlsplit(url)
        category = parse_qs(parts.query).get("navigation")
        payload = dia._payload(body)
        if payload is None:
            payload = dia._embedded_listing(body)
        if payload is None:
            raise ValueError("unreadable Dia listing")
        code = category[0] if category else parts.path.rstrip("/").split("/")[-1]
        return dia.parse_dia_products(payload, category_code=code)
    return backfill.PROMOTION_PARSERS[chain](url, body)


def reading(p):
    return p.base_quantity, p.base_unit, p.pack_count


def review(chain, p):
    """Check primary guard on unmodified input, secondary guards after quality checks."""
    key = chain, p.sku
    primary = rules._VERIFIED.get(key)
    pieces = rules._PIECES.get(key)
    extra = rules._ADDITIONAL.get(key)
    checked = _quality_checked(p, chain_code=chain)
    guards = {}
    before = p.name, p.packaging, reading(p)
    expected_photo = rules.expected_photo(chain, p.sku)
    actual_photo = rules.photo_edition(p.image_url)
    edition = "not_guarded"
    if expected_photo:
        edition = "matches" if actual_photo == expected_photo else "changed"
        if not actual_photo:
            edition = "missing"
    if primary:
        title, label, expected, target = primary
        # A new or missing photo must not redefine the expected title or label.
        template = replace(
            p,
            name=title,
            packaging=label,
            image_url=expected_photo or p.image_url,
            base_quantity=expected[0],
            base_unit=expected[1],
            pack_count=expected[2],
        )
        title = rules.verified_name(chain, template)
        label = rules.verified_label(chain, template)
        guards["size"] = rules.verified_size(chain, p) is not None
    else:
        title, label, target = (pieces or extra)[:3]
    secondary = {}
    final = checked.name, checked.packaging, reading(checked)
    if pieces:
        guards["pieces"] = final == pieces[:3]
        secondary["ud"] = pieces[3]
    if extra:
        guards["additional"] = final == extra[:3]
        secondary[extra[3]] = extra[4]
    measures = rules.observed_measures(chain, checked)
    if chain == ECI and (measure := rules._ECI_SECONDARY.get(p.sku)):
        unit, amount = measure
        secondary[unit] = amount
        guards["secondary"] = final == (title, label, target) and measures.get(unit) == amount
    ordinary = product_measures(*reading(p), size_text(chain, p.name, p.packaging), p.packaging)
    goal = title, label, target
    if not primary:
        input_state = "secondary_only"
    elif rules.verified_size(chain, replace(p, image_url=template.image_url)) is not None:
        input_state = "expected"
    elif before == goal:
        input_state = "already_target"
    elif before[:2] != primary[:2]:
        input_state = "changed_title_or_label"
    else:
        input_state = "changed_size"
    exclusion = rules.LISTINGS[key].exclude if key in rules.LISTINGS else None
    excluded = not exclusion or exclusion not in measures
    format_ok = final == goal and secondary.items() <= measures.items() and excluded
    if not format_ok:
        status = "still_incorrect"
    elif before == goal and secondary.items() <= ordinary.items() and exclusion not in ordinary:
        status = "already_correct"
    elif all(guards.values()):
        status = "correction_applicable"
    else:
        status = "quality_only"
    return {
        "status": status,
        "format_ok": format_ok,
        "input_state": input_state,
        "edition": edition,
        "expected_photo": expected_photo,
        "actual_photo": actual_photo if expected_photo else None,
        "price_is_current": p.price_is_current,
        "guards": guards,
        "expected_input": primary[:3] if primary else None,
        "input": before,
        "price_per_unit_before": p.price_per_unit,
        "output": final,
        "target": goal,
        "measures": measures,
        "required_measures": secondary,
        "price": p.price,
        "price_per_unit": checked.price_per_unit,
    }


def archive_body(root, chain, path, sha):
    src = (root / path).resolve()
    if not src.is_relative_to(root.resolve() / "raw" / chain):
        raise ValueError("archive outside the chain directory")
    with gzip.open(src) as stream:
        body = stream.read()
    if hashlib.sha256(body).hexdigest() != sha:
        raise ValueError("SHA-256 mismatch")
    return body


def audit(chain, run, pages, root, status="succeeded", *, strict=False):
    if chain == ECI:
        return audit_grid(root, run, pages, status, strict=strict)
    evidence = {sku: [] for sku in targets(chain)}
    counts = Counter()
    seen = set()
    errors = []
    for raw_id, url, path, sha, http in pages:
        counts["responses"] += 1
        if not is_listing(chain, url):
            counts["not_listing"] += 1
            continue
        try:
            body = archive_body(root, chain, path, sha)
            counts["verified"] += 1
            if http != 200:
                raise ValueError(f"HTTP {http}")
            rows = listings(chain, url, body)
            counts["listings"] += 1
            for p in rows:
                seen.add(p.sku)
                if p.sku in evidence:
                    evidence[p.sku].append({"raw_id": raw_id, "sha256": sha, **review(chain, p)})
        except (
            OSError,
            EOFError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ArithmeticError,
            zlib.error,
        ) as exc:
            errors.append({"raw_id": raw_id, "error": f"{type(exc).__name__}: {exc}"})
    counts["products"] = len(seen)
    return summarize(chain, run, status, evidence, counts, errors)


def summarize(chain, run, status, evidence, counts, errors, *, strict=True):
    totals = Counter()
    rows = []
    for sku, entries in evidence.items():
        states = {e["status"] for e in entries}
        missed = any(not all(e["guards"].values()) for e in entries)
        current = all(e["price_is_current"] for e in entries) if entries else None
        if current is False:
            counts["not_current"] += 1
        if current:
            counts["current"] += 1
        if any(e["edition"] in {"missing", "changed"} for e in entries):
            counts["edition_mismatches"] += 1
        if any(e["input_state"] == "already_target" for e in entries):
            counts["already_target"] += 1
        state = "absent" if not entries else next(iter(states)) if len(states) == 1 else "mixed"
        totals[state] += 1
        if missed:
            counts["guard_misses"] += 1
        rows.append(
            {
                "sku": sku,
                "status": state,
                "format_ok": all(e["format_ok"] for e in entries) if entries else None,
                "price_is_current": current,
                "missed_guard": missed,
                "evidence": entries,
            }
        )
    valid = status in ("succeeded", "local_files") and bool(counts["products"]) and not errors
    failures = set(totals) - {"correction_applicable", "already_correct"}
    if not strict and len(evidence) > totals["absent"]:
        failures.discard("absent")
    has_targets = counts["current"] > 0 if chain == ECI else bool(evidence)
    ok = valid and not counts["guard_misses"] and not failures and has_targets
    return {
        "chain": chain,
        "run": run,
        "run_status": status,
        "complete": None if status == "local_files" else valid,
        "counts": counts,
        "totals": totals,
        "ok": ok,
        "errors": errors,
        "items": rows,
    }


def audit_grid(root, run=None, pages=None, status="local_files", *, strict=False):
    """Keep every sighting, even when the adapter would merge the SKU."""
    catalog = eci_visible.VisibleCatalog()
    evidence = {sku: [] for sku in targets(ECI)}
    counts = Counter()
    errors = []
    raw_id = None
    try:
        if pages is None:
            if root.is_symlink() or not root.is_dir():
                raise ValueError("Expected a directory of ECI fragments")
            pages = [(p.name, None, p, None, None) for p in sorted(root.iterdir())]
        for index, (raw_id, url, path, sha, http) in enumerate(pages):
            counts["responses"] += 1
            if run is None:
                if path.is_symlink() or not path.is_file() or path.suffix != ".json":
                    raise ValueError("Expected regular JSON fragments only")
                body = path.read_bytes()
                sha = hashlib.sha256(body).hexdigest()
                if not path.stem.endswith(f"-{sha[:12]}"):
                    raise ValueError("SHA-256 prefix mismatch")
            else:
                body = archive_body(root, ECI, path, sha)
                if not index:
                    if url != eci_visible.INITIAL_URL or http != 200:
                        raise ValueError("Missing ECI opening document")
                    counts["verified"] += 1
                    continue
                if http is not None:
                    raise ValueError("Expected an ECI grid fragment")
            counts["verified"] += 1
            data = json.loads(body)
            section = catalog.add(data, require_stock=True)
            if section.distinct > section.total:
                raise ValueError("More distinct ECI products than the declared total")
            if run is None:
                if path.name != f"{section.slug}-{data['count']}-{sha[:12]}.json":
                    raise ValueError("Unexpected fragment name")
            elif url != data["url"]:
                raise ValueError("Inconsistent ECI listing URL")
            counts["listings"] += 1
            # add() validates all rows, but keeps only one observation per SKU.
            for number, row in enumerate(data["rows"], 1):
                sku = eci_visible._PRODUCT.fullmatch(row[0])[1]
                if sku in evidence:
                    p = eci_visible._product(row, section.slug)
                    evidence[sku].append(
                        {"raw_id": raw_id, "row": number, "sha256": sha, **review(ECI, p)}
                    )
        raw_id = None
        if not counts["listings"]:
            raise ValueError("No archived ECI grid fragments")
        counts["products"] = len(catalog.products())
        if run is not None and any(s.distinct != s.total for s in catalog.sections):
            raise ValueError("Incomplete ECI archive")
    except (OSError, EOFError, ValueError, TypeError, ArithmeticError, zlib.error) as exc:
        errors.append({"raw_id": raw_id, "error": f"{type(exc).__name__}: {exc}"})
    result = summarize(ECI, run, status, evidence, counts, errors, strict=strict)
    result["absent_policy"] = "required" if strict else "informational if any target matched"
    result["source_zone"] = catalog.source_zone
    result["captured_at"] = catalog.captured_at
    if run is None:
        result["scope"] = "local format checks only, no ingestion coverage"
    return result


def audit_html(root, run, pages, status, started, finished, expected, *, strict=False):
    """Replay historical HTML in archive order. These runs begin at section one."""
    catalog = {}
    evidence = {sku: [] for sku in targets(ECI)}
    counts = Counter(responses=len(pages))
    sections = {}
    errors = []
    zone = raw_id = None
    records = iter(pages)
    try:
        if status != "succeeded" or not started or not finished or finished < started:
            raise ValueError("Invalid ECI HTML run status or dates")
        for slug, _ in html.DEFAULT_SECTIONS:
            distinct = set()
            totals = None
            number = 1
            prefix = f"{html.STORE_PREFIX}/{slug}/"
            while True:
                url = prefix if number == 1 else f"{prefix}{number}/"
                raw_id = None
                record = next(records, None)
                if not record:
                    raise ValueError(f"Missing ECI HTML page {url}")
                raw_id, actual, path, sha, http, fetched = record
                if actual != url or http != 200:
                    raise ValueError(f"Expected HTTP 200 and ECI HTML URL {url}")
                if not fetched or not started <= fetched <= finished:
                    raise ValueError("ECI HTML page outside run dates")
                page = archive_body(root, ECI, path, sha).decode()
                counts["verified"] += 1
                label = html.eci_delivery_postcode(page)
                if zone is None:
                    zone = html.online_listing_zone("24001", label)
                if label != zone:
                    raise ValueError("Missing or inconsistent delivery postcode")
                badge = html._section_totals(page)
                if not badge or (totals and totals != badge):
                    raise ValueError("Missing or inconsistent ECI HTML totals")
                totals = badge
                before = len(distinct)
                for p in html.parse_eci_products(page, category_code=f"{slug}/general"):
                    html.add_eci_product(catalog, p)
                    distinct.add(p.sku)
                    if p.sku in evidence:
                        evidence[p.sku].append(
                            {"raw_id": raw_id, "sha256": sha, "url": url, **review(ECI, p)}
                        )
                if len(distinct) == before:
                    raise ValueError("Empty or repeated ECI HTML listing")
                counts["listings"] += 1
                if number == totals[0]:
                    break
                number += 1
            # Featured cards can legitimately exceed a section's advertised total.
            sections[slug] = {"pages": number, "advertised": totals[1], "distinct": len(distinct)}
            if len(distinct) < totals[1]:
                raise ValueError(f"Incomplete ECI HTML section {slug}")
        raw_id = None
        if extra := next(records, None):
            raw_id = extra[0]
            raise ValueError("Unexpected extra ECI HTML response")
        if len(catalog) != expected:
            raise ValueError(f"Expected {expected} distinct ECI HTML products")
    except (OSError, EOFError, ValueError, TypeError, ArithmeticError, zlib.error) as exc:
        errors.append({"raw_id": raw_id, "error": f"{type(exc).__name__}: {exc}"})
    counts["products"] = len(catalog)
    counts["available_products"] = sum(p.price_is_current for p in catalog.values())
    report = summarize(ECI, run, status, evidence, counts, errors, strict=strict)
    report.update(
        scope="historical ECI HTML only",
        source_zone=zone,
        started_at=started,
        finished_at=finished,
        expected_products=expected,
        sections=sections,
        absent_policy="required" if strict else "informational if any target matched",
    )
    return report


def load(ids, *, historical=False):
    query = """
        select r.id, c.code, r.status, r.started_at, r.finished_at, r.products_seen
        from ingest_run r join chain c on c.id=r.chain_id
        where r.kind='catalog' and r.status in ('succeeded','partial')
          and r.finished_at is not null and c.code=any(:chains)
    """
    if ids:
        query += " and r.id=any(:ids)"
        query += """ and (c.code <> 'elcorteingles' or exists (
            select 1 from zone z where z.id=r.zone_id and z.chain_id=r.chain_id and z.code='24001'
        ))"""
    query += " order by c.code, r.finished_at desc, r.id desc"
    with session_scope() as session:
        session.execute(text("set transaction isolation level repeatable read, read only"))
        chains = [ECI] if historical else [*CHAINS, ECI] if ids else list(CHAINS)
        runs = session.execute(text(query), {"chains": chains, "ids": ids}).all()
        found = set()
        result = []
        for run, chain, status, started, finished, expected in runs:
            if not ids and chain in found:
                continue
            found.add(chain)
            pages = session.execute(
                text("""
                select id,url,path,sha256,status_code,fetched_at from raw_response
                where run_id=:run order by id
            """),
                {"run": run},
            ).all()
            if historical:
                result.append((chain, run, status, pages, started, finished, expected))
            else:
                result.append((chain, run, status, [page[:5] for page in pages]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run", type=int, action="extend", nargs="+", default=[])
    mode.add_argument("--grid-dir", type=Path, help="ECI files only, no ingestion coverage check")
    mode.add_argument("--eci-html-run", type=int, help="historical ECI HTML catalog only")
    parser.add_argument("--strict", action="store_true", help="also fail for absent ECI targets")
    args = parser.parse_args()
    if args.eci_html_run is not None:
        ids = [args.eci_html_run]
        runs = load(ids, historical=True)
    else:
        ids = args.run
        runs = [] if args.grid_dir else load(ids)
    if ids and (invalid := set(ids) - {r[1] for r in runs}):
        parser.error(f"not supported closed catalog runs: {sorted(invalid)}")
    missing = [] if ids or args.grid_dir else sorted(set(CHAINS) - {r[0] for r in runs})
    if args.grid_dir:
        reports = [audit_grid(args.grid_dir, strict=args.strict)]
    elif args.eci_html_run is not None:
        _, run, status, pages, started, finished, expected = runs[0]
        reports = [
            audit_html(
                get_settings().data_dir,
                run,
                pages,
                status,
                started,
                finished,
                expected,
                strict=args.strict,
            )
        ]
    else:
        root = get_settings().data_dir
        reports = [
            audit(chain, run, pages, root, status, strict=args.strict)
            for chain, run, status, pages in runs
        ]
    skipped = ["flyers"] if any(r["chain"] == ECI for r in reports) else [ECI, "flyers"]
    print(
        json.dumps(
            {"not_audited": skipped, "no_run": missing, "runs": reports},
            default=str,
        )
    )
    return int(bool(missing) or any(not report["ok"] for report in reports))


if __name__ == "__main__":
    raise SystemExit(main())
