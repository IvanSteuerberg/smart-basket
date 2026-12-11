"""Save and rebuild the curated catalog: which product belongs to which canonical and leaf.

The canonical layer is the costly part of the database: it comes from batches of model
judgements and reviews by hand, and no crawl brings it back. The products and their prices
do come back with a crawl. This script keeps the first apart from the second:

* `export FILE` writes the category tree (the leaves the agents created are not in the seed)
  and, for every live canonical, its name, leaf, unit and the products it holds. A product
  is written as its chain and a fingerprint of its SKU and of its name, never the SKU or
  the name themselves: several chains use the product name as the SKU, and what a chain
  publishes stays out of this repository. The file holds one entry per line, so a new
  export changes only the lines of what changed.
* `restore FILE --grouping OUT [--apply]` runs against a database that was crawled again:
  it creates the categories that are missing, finds each product by chain and SKU (or by
  chain and name when the SKU changed and the name is unique in the chain) and writes a grouping for
  `smart-basket-catalog-agent regroup`, which applies it reversibly and pins the products
  against the name rules. The regroup only moves products that already have a canonical, and
  after a crawl most have none, so the unmatched products of the snapshot first wait in one
  staging canonical the regroup then takes them out of. Without `--apply` it only reports
  and writes the grouping; nothing is stored.
* `finish FILE [--apply]` runs after the regroup: it puts the withdrawn products, which a
  regroup does not move, in the canonical of the rest of their group, gives every canonical
  back its usual quantity and its unit, and lists each canonical again under the sibling
  leaves it was linked to (decision 0030), with the links that were turned down.
* `compare FILE` says how much of the file the database already reproduces.

It reads the database from `DATABASE_URL`, like every command of the backend.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.matching.comparable import sync_comparable_sizes

FORMAT = 3
#: Format 2 had no links; it is still read.
_READABLE = (2, 3)
_LISTS = ("categories", "canonicals", "links")
#: Hex digits kept of each fingerprint: the SKU finds the product, the name is the fallback.
SKU_DIGITS = 16
NAME_DIGITS = 12


def _fingerprint(chain: str, value: str, digits: int) -> str:
    return hashlib.sha256(f"{chain}|{value}".encode()).hexdigest()[:digits]


def _number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def export(session: Session) -> dict[str, Any]:
    categories = [
        {
            "key": row.key,
            "name": row.name,
            "parent": row.parent_key,
            "level": row.level,
            "base_unit": row.base_unit,
            "default_quantity": _number(row.default_quantity),
            "forms": list(row.forms),
            "is_vague": row.is_vague,
            "options": list(row.options),
            "exact_only": row.exact_only,
        }
        for row in session.execute(
            text(
                "select c.key, c.name, p.key as parent_key, c.level, c.base_unit, "
                "  c.default_quantity, c.forms, c.is_vague, c.options, c.exact_only "
                "from category c left join category p on p.id = c.parent_id "
                "order by c.level, c.key"
            )
        )
    ]
    products: dict[int, list[list[Any]]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for row in session.execute(
        text("select ch.code, p.chain_sku from chain_product p join chain ch on ch.id = p.chain_id")
    ):
        mark = (row.code, _fingerprint(row.code, row.chain_sku, SKU_DIGITS))
        if mark in seen:
            raise SystemExit(f"two products of {row.code} share a fingerprint: raise SKU_DIGITS")
        seen.add(mark)
    for row in session.execute(
        text(
            "select p.canonical_id, ch.code, p.chain_sku, p.name, p.is_active, "
            "  p.match_method, p.match_confidence "
            "from chain_product p join chain ch on ch.id = p.chain_id "
            "join canonical_product c on c.id = p.canonical_id "
            # A flyer's products are made again from the flyer every night (decision 0033).
            "where c.merged_into is null and p.match_method is distinct from 'flyer'"
        )
    ):
        products[row.canonical_id].append(
            [
                row.code,
                _fingerprint(row.code, row.chain_sku, SKU_DIGITS),
                _fingerprint(row.code, row.name, NAME_DIGITS),
                row.is_active,
                row.match_method,
                None if row.match_confidence is None else round(row.match_confidence, 4),
            ]
        )
    canonicals = [
        {
            "name": row.name,
            "category": row.key,
            "base_unit": row.base_unit,
            "default_quantity": _number(row.default_quantity),
            "variant_key": row.variant_key,
            "products": sorted(products[row.id], key=lambda entry: (entry[0], entry[1])),
        }
        for row in session.execute(
            text(
                "select c.id, c.name, k.key, c.base_unit, c.default_quantity, c.variant_key "
                "from canonical_product c join category k on k.id = c.category_id "
                "where c.merged_into is null order by k.key, c.name, c.id"
            )
        )
        if row.id in products
    ]
    links = [
        {
            "canonical": [row.leaf, row.name, row.variant_key],
            "category": row.key,
            "accepted": row.accepted,
            "source": row.source,
            "model": row.model,
        }
        for row in session.execute(
            text(
                "select own.key as leaf, c.name, c.variant_key, k.key, l.accepted, l.source, "
                "  l.model "
                "from canonical_category_link l "
                "join canonical_product c on c.id = l.canonical_id and c.merged_into is null "
                "join category own on own.id = c.category_id "
                "join category k on k.id = l.category_id "
                "order by k.key, own.key, c.name, c.variant_key"
            )
        )
    ]
    revision = session.execute(text("select version_num from alembic_version")).scalar_one()
    return {
        "format": FORMAT,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "schema_revision": revision,
        "counts": {
            "categories": len(categories),
            "canonicals": len(canonicals),
            "products": sum(len(c["products"]) for c in canonicals),
            "links": sum(link["accepted"] for link in links),
            "links turned down": sum(not link["accepted"] for link in links),
        },
        "categories": categories,
        "canonicals": canonicals,
        "links": links,
    }


def write_snapshot(path: Path, snapshot: dict[str, Any]) -> None:
    def line(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    head = {key: value for key, value in snapshot.items() if key not in _LISTS}
    parts = [line(head)[:-1]]
    for name in _LISTS:
        entries = ",\n".join(line(entry) for entry in snapshot[name])
        parts.append(f',"{name}":[\n{entries}\n]')
    path.write_text("".join(parts) + "}\n", encoding="utf-8", newline="\n")


def read_snapshot(path: Path) -> dict[str, Any]:
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if snapshot.get("format") not in _READABLE:
        raise SystemExit(f"unknown snapshot format: {snapshot.get('format')!r}")
    snapshot.setdefault("links", [])
    return snapshot


def restore_categories(session: Session, snapshot: dict[str, Any]) -> tuple[int, int]:
    """Create the categories of the snapshot the database lacks; returns (created, differing)."""
    existing = {
        row.key: row
        for row in session.execute(text("select id, key, name, base_unit from category"))
    }
    ids = {key: row.id for key, row in existing.items()}
    created = differing = 0
    exported = {entry["key"] for entry in snapshot["categories"]}
    # Parents first, whatever level each row states.
    pending = sorted(snapshot["categories"], key=lambda c: (c["level"], c["key"]))
    ordered: list[dict[str, Any]] = []
    placed = set(existing)
    while pending:
        ready = [c for c in pending if c["parent"] is None or c["parent"] in placed]
        if not ready:
            orphan = pending[0]
            reason = "in a cycle" if orphan["parent"] in exported else "neither stored nor exported"
            raise SystemExit(f"category {orphan['key']}: its parent {orphan['parent']} is {reason}")
        placed.update(c["key"] for c in ready)
        ordered.extend(ready)
        pending = [c for c in pending if c["key"] not in placed]
    for entry in ordered:
        key = entry["key"]
        if key in existing:
            row = existing[key]
            if (row.name, row.base_unit) != (entry["name"], entry["base_unit"]):
                differing += 1
            continue
        parent = entry["parent"]
        parent_id = ids.get(parent) if parent is not None else None
        new_id = session.execute(
            text(
                "insert into category (key, name, level, parent_id, base_unit, "
                "  default_quantity, forms, is_vague, options, exact_only) "
                "values (:key, :name, :level, :parent, :unit, :quantity, :forms, :vague, "
                "  :options, :exact) returning id"
            ),
            {
                "key": key,
                "name": entry["name"],
                "level": entry["level"],
                "parent": parent_id,
                "unit": entry["base_unit"],
                "quantity": entry["default_quantity"],
                "forms": entry["forms"],
                "vague": entry["is_vague"],
                "options": entry["options"],
                "exact": entry["exact_only"],
            },
        ).scalar_one()
        session.execute(
            text(
                "insert into category_closure (ancestor_id, descendant_id, depth) "
                "values (:cat, :cat, 0)"
            ),
            {"cat": new_id},
        )
        if parent_id is not None:
            session.execute(
                text(
                    "insert into category_closure (ancestor_id, descendant_id, depth) "
                    "select ancestor_id, :cat, depth + 1 from category_closure "
                    "where descendant_id = :parent"
                ),
                {"cat": new_id, "parent": parent_id},
            )
        ids[key] = new_id
        created += 1
    return created, differing


def _stored_products(
    session: Session,
) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], int]]:
    """Products by the fingerprint of their SKU, and of their name where no other has it."""
    skus: dict[tuple[str, str], list[int]] = defaultdict(list)
    names: dict[tuple[str, str], list[int]] = defaultdict(list)
    for row in session.execute(
        text(
            "select p.id, ch.code, p.chain_sku, p.name from chain_product p "
            "join chain ch on ch.id = p.chain_id"
        )
    ):
        skus[(row.code, _fingerprint(row.code, row.chain_sku, SKU_DIGITS))].append(row.id)
        names[(row.code, _fingerprint(row.code, row.name, NAME_DIGITS))].append(row.id)
    # A fingerprint two products share finds neither: better unplaced than misplaced.
    by_sku = {key: ids[0] for key, ids in skus.items() if len(ids) == 1}
    by_name = {key: ids[0] for key, ids in names.items() if len(ids) == 1}
    return by_sku, by_name


STAGING_NAME = "Pendiente de restaurar (catalog snapshot)"
STAGING_VARIANT = "catalog-snapshot-staging"


def _locate(
    session: Session, snapshot: dict[str, Any], stats: Counter[str]
) -> list[tuple[dict[str, Any], list[tuple[int, list[Any]]]]]:
    """Each canonical of the snapshot with the stored products it holds, none taken twice."""
    by_sku, by_name = _stored_products(session)
    taken: set[int] = set()
    located = []
    for canonical in snapshot["canonicals"]:
        found: list[tuple[int, list[Any]]] = []
        for entry in canonical["products"]:
            chain, sku, name = entry[0], entry[1], entry[2]
            product = by_sku.get((chain, sku))
            if product is None:
                product = by_name.get((chain, name))
                if product is not None:
                    stats["found by name"] += 1
            else:
                stats["found by sku"] += 1
            if product is None:
                stats["products not in the database"] += 1
            elif product in taken:
                stats["products claimed twice"] += 1
            else:
                taken.add(product)
                found.append((product, entry))
        located.append((canonical, found))
    stats["products of the database outside the snapshot"] = len(by_sku) - len(taken)
    return located


def stage_unmatched(session: Session, located: list[Any], stats: Counter[str]) -> None:
    """Give the unmatched products on sale a canonical to be moved from.

    A regroup records every move from one canonical to another, so it leaves a product without
    a canonical where it is. They wait in one staging canonical; the regroup takes them out,
    and its largest group keeps that canonical under its own name and leaf.
    """
    state = {
        row.id: row
        for row in session.execute(text("select id, canonical_id, is_active from chain_product"))
    }
    waiting = [
        {
            "product": product,
            "method": entry[4] if len(entry) > 4 and entry[4] else "review",
            "confidence": entry[5] if len(entry) > 5 else None,
        }
        for _canonical, found in located
        for product, entry in found
        if state[product].is_active and state[product].canonical_id is None
    ]
    stats["unmatched products staged"] = len(waiting)
    if not waiting:
        return
    staging = session.execute(
        text(
            "select id from canonical_product "
            "where name = :name and variant_key = :variant and merged_into is null"
        ),
        {"name": STAGING_NAME, "variant": STAGING_VARIANT},
    ).scalar()
    if staging is None:
        staging = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "select id, :name, :variant, base_unit from category "
                "where base_unit is not null order by id limit 1 returning id"
            ),
            {"name": STAGING_NAME, "variant": STAGING_VARIANT},
        ).scalar_one()
    session.execute(
        text(
            "update chain_product set canonical_id = :staging, match_method = :method, "
            "  match_confidence = :confidence where id = :product"
        ),
        [{"staging": staging, **item} for item in waiting],
    )


def build_grouping(
    session: Session, located: list[Any], stats: Counter[str]
) -> list[dict[str, Any]]:
    active = set(session.execute(text("select id from chain_product where is_active")).scalars())
    groups: list[dict[str, Any]] = []
    for canonical, found in located:
        ids = sorted(product for product, _entry in found)
        if not ids:
            stats["canonicals with no product in the database"] += 1
        elif active.isdisjoint(ids):
            # The regroup only places canonicals that have something on sale.
            stats["canonicals with no product on sale (left for finish)"] += 1
        else:
            groups.append(
                {
                    "product_ids": ids,
                    "name": canonical["name"],
                    "category_key": canonical["category"],
                    "fiche": "catalog snapshot",
                }
            )
            stats["products grouped"] += len(ids)
    stats["groups"] = len(groups)
    return groups


def finish(session: Session, snapshot: dict[str, Any]) -> Counter[str]:
    """After the regroup: what a regroup does not carry comes back from the snapshot.

    Withdrawn products join their group (in a canonical of their own when nothing of the
    group is on sale), and every canonical gets back its usual quantity and its unit. The
    unit matters where as many products state one measure as another: the size
    synchronization then keeps the one the canonical has.
    """
    stats: Counter[str] = Counter()
    located = _locate(session, snapshot, Counter())
    state = {
        row.id: row
        for row in session.execute(text("select id, canonical_id, is_active from chain_product"))
    }
    leaves = dict(session.execute(text("select key, id from category")).all())
    stored = {
        row.id: row
        for row in session.execute(
            text(
                "select c.id, c.name, k.key, c.variant_key, c.base_unit "
                "from canonical_product c join category k on k.id = c.category_id "
                "where c.merged_into is null"
            )
        )
    }
    by_identity = {(row.key, row.name, row.variant_key): row.id for row in stored.values()}
    moves: list[dict[str, Any]] = []
    defaults: list[dict[str, Any]] = []
    units: dict[int, str] = {}
    for canonical, found in located:
        if not found:
            continue
        on_sale = Counter(
            state[product].canonical_id
            for product, _entry in found
            if state[product].is_active and state[product].canonical_id is not None
        )
        if on_sale:
            # The canonical the regroup left the group in.
            target = on_sale.most_common(1)[0][0]
        elif any(state[product].is_active for product, _entry in found):
            stats["canonicals whose products on sale have no canonical (run the regroup)"] += 1
            continue
        else:
            identity = (canonical["category"], canonical["name"], canonical["variant_key"])
            target = by_identity.get(identity)
            if target is None:
                target = session.execute(
                    text(
                        "insert into canonical_product (category_id, name, variant_key, base_unit) "
                        "values (:category, :name, :variant, :unit) returning id"
                    ),
                    {
                        "category": leaves[canonical["category"]],
                        "name": canonical["name"],
                        "variant": canonical["variant_key"],
                        "unit": canonical["base_unit"],
                    },
                ).scalar_one()
                by_identity[identity] = target
                stats["canonicals of withdrawn products created"] += 1
        if canonical["default_quantity"] is not None:
            defaults.append({"id": target, "quantity": Decimal(canonical["default_quantity"])})
        if target in stored and stored[target].base_unit != canonical["base_unit"]:
            units[target] = canonical["base_unit"]
        for product, entry in found:
            row = state[product]
            if row.is_active or row.canonical_id == target:
                continue
            moves.append(
                {
                    "product": product,
                    "target": target,
                    "method": entry[4] if len(entry) > 4 and entry[4] else "review",
                }
            )
    if moves:
        session.execute(
            text(
                "update chain_product set canonical_id = :target, "
                "  match_method = coalesce(match_method, :method) where id = :product"
            ),
            moves,
        )
    stats["withdrawn products put with their group"] = len(moves)
    for item in defaults:
        stats["usual quantities set"] += session.execute(
            text(
                "update canonical_product set default_quantity = :quantity "
                "where id = :id and default_quantity is distinct from :quantity"
            ),
            item,
        ).rowcount
    if units:
        session.execute(
            text("update canonical_product set base_unit = :unit where id = :id"),
            [{"id": canonical_id, "unit": unit} for canonical_id, unit in units.items()],
        )
    stats["canonical units set from the snapshot"] = len(units)
    print(sync_comparable_sizes(session).message())
    if units:
        kept = session.execute(
            text("select id, base_unit from canonical_product where id = any(:ids)"),
            {"ids": sorted(units)},
        ).all()
        # The measures the products state today outvote the snapshot.
        stats["of them, changed again by the measures of the products"] = sum(
            row.base_unit != units[row.id] for row in kept
        )
    restore_links(session, snapshot, stats)
    stats["products still in the staging canonical"] = session.execute(
        text(
            "select count(*) from chain_product p join canonical_product c "
            "  on c.id = p.canonical_id where c.variant_key = :variant and c.name = :name"
        ),
        {"variant": STAGING_VARIANT, "name": STAGING_NAME},
    ).scalar_one()
    return stats


def restore_links(session: Session, snapshot: dict[str, Any], stats: Counter[str]) -> None:
    """List each canonical again under the leaves it was linked to (decision 0030).

    A canonical is found by its leaf, name and variant key, as `finish` finds them; a link
    whose canonical or leaf is gone is counted and left out. A stored link keeps its verdict.
    """
    canonicals = {
        (row.key, row.name, row.variant_key): row.id
        for row in session.execute(
            text(
                "select c.id, k.key, c.name, c.variant_key from canonical_product c "
                "join category k on k.id = c.category_id where c.merged_into is null"
            )
        )
    }
    leaves = dict(session.execute(text("select key, id from category")).all())
    rows = []
    for link in snapshot["links"]:
        canonical = canonicals.get(tuple(link["canonical"]))
        category = leaves.get(link["category"])
        if canonical is None or category is None:
            stats["links whose canonical or leaf is gone"] += 1
            continue
        rows.append(
            {
                "canonical": canonical,
                "category": category,
                "accepted": link["accepted"],
                "source": link["source"],
                "model": link["model"],
            }
        )
    for row in rows:
        stats["links restored"] += session.execute(
            text(
                "insert into canonical_category_link "
                "  (canonical_id, category_id, accepted, source, model, batch) "
                "values (:canonical, :category, :accepted, :source, :model, 'snapshot') "
                "on conflict (canonical_id, category_id) do nothing"
            ),
            row,
        ).rowcount


def compare(session: Session, snapshot: dict[str, Any]) -> Counter[str]:
    """How many products of the snapshot sit in a canonical of the same name and leaf."""
    stored = {
        (row.code, _fingerprint(row.code, row.chain_sku, SKU_DIGITS)): (row.name, row.key)
        for row in session.execute(
            text(
                "select ch.code, p.chain_sku, c.name, k.key from chain_product p "
                "join chain ch on ch.id = p.chain_id "
                "join canonical_product c on c.id = p.canonical_id "
                "join category k on k.id = c.category_id where c.merged_into is null"
            )
        )
    }
    stats: Counter[str] = Counter()
    for canonical in snapshot["canonicals"]:
        wanted = (canonical["name"], canonical["category"])
        for chain, sku, *_ in canonical["products"]:
            current = stored.get((chain, sku))
            if current is None:
                stats["not in the database or without canonical"] += 1
            elif current == wanted:
                stats["same canonical and leaf"] += 1
            elif current[0] == wanted[0]:
                stats["same canonical, another leaf"] += 1
            else:
                stats["another canonical"] += 1
    return stats


def _print(stats: Counter[str]) -> None:
    for key, value in stats.items():
        print(f"  {key}: {value}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("export", "restore", "finish", "compare"))
    parser.add_argument("file", type=Path, help="the snapshot (.json.gz)")
    parser.add_argument("--grouping", type=Path, help="where restore writes the grouping")
    parser.add_argument("--apply", action="store_true", help="store what restore or finish do")
    args = parser.parse_args()

    with session_scope() as session:
        if args.command == "export":
            snapshot = export(session)
            write_snapshot(args.file, snapshot)
            print(f"snapshot written to {args.file}")
            _print(Counter(snapshot["counts"]))
            return 0
        snapshot = read_snapshot(args.file)
        print(f"snapshot of {snapshot['exported_at']} (schema {snapshot['schema_revision']})")
        if args.command == "compare":
            _print(compare(session, snapshot))
        elif args.command == "finish":
            _print(finish(session, snapshot))
        else:
            if args.grouping is None:
                parser.error("restore needs --grouping")
            created, differing = restore_categories(session, snapshot)
            print(f"categories created: {created}; stored with another name or unit: {differing}")
            stats: Counter[str] = Counter()
            located = _locate(session, snapshot, stats)
            stage_unmatched(session, located, stats)
            groups = build_grouping(session, located, stats)
            _print(stats)
            args.grouping.write_text(
                json.dumps({"groups": groups}, ensure_ascii=False), encoding="utf-8"
            )
            print(f"grouping written to {args.grouping}")
            print("next: smart-basket-catalog-agent regroup --grouping <it>, then finish")
        if args.command != "compare" and not args.apply:
            session.rollback()
            print("nothing stored (run it again with --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
