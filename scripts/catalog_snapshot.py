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
  back its variant key, usual quantity and unit, and lists each canonical again under the
  sibling leaves it was linked to (decision 0030), with the links that were turned down. It
  then stores the characteristics of the products and the consolidations in force (decision
  0036) and refreshes the columns derived from them.
* `compare FILE` says how much of the file the database already reproduces.

The characteristics of the products go to a second file, `catalog-characteristics.json` next
to FILE unless `--characteristics` says otherwise, with one line per product and family:
`["huevos","dia","<fingerprint of the SKU>","3f2a color=rubio talla=l|91bc ecologico-"]`. Each
part starts with the code of its origin (source, models and schema version, in the header) and
`key=value` is a value, `key-` not applicable and `key?` unknown.

The undo trail of the consolidations stays out: a restored one cannot be undone.

It reads the database from `DATABASE_URL`, like every command of the backend.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.matching.canonical_facets import refresh_canonical_facets
from smart_basket.matching.canonical_ordinary import refresh_canonical_ordinary
from smart_basket.matching.comparable import sync_comparable_sizes

FORMAT = 4
#: Format 2 had no links and format 3 no consolidations nor characteristics; both are still read.
_READABLE = (2, 3, 4)
_LISTS = (
    "categories",
    "canonicals",
    "links",
    "consolidations",
    "consolidation_leaves",
    "consolidation_links",
    "consolidation_emptied",
)
CHARACTERISTICS_NAME = "catalog-characteristics.json"
#: How a status is written after the key; a value is written `key=value`.
_MARKS = {"not_applicable": "-", "unknown": "?"}
_STATUSES = {mark: status for status, mark in _MARKS.items()}
#: Hex digits kept of each fingerprint: the SKU finds the product, the name is the fallback.
SKU_DIGITS = 16
NAME_DIGITS = 12


def _fingerprint(chain: str, value: str, digits: int) -> str:
    return hashlib.sha256(f"{chain}|{value}".encode()).hexdigest()[:digits]


def _number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def moved_of(canonicals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [canonical["consolidated"] for canonical in canonicals if "consolidated" in canonical]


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
            # The seed empties the words of a leaf that is neither its own nor a proposal's.
            "proposed": row.proposed,
        }
        for row in session.execute(
            text(
                "select c.key, c.name, p.key as parent_key, c.level, c.base_unit, "
                "  c.default_quantity, c.forms, c.is_vague, c.options, c.exact_only, "
                "  exists (select 1 from catalog_leaf_proposal lp "
                "          where lp.category_key = c.key and lp.status = 'applied') as proposed "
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
    moved = {
        row.canonical_id: {
            "family": row.family,
            "old": row.old_key,
            "new": row.new_key,
            "old_variant": row.old_variant_key,
            "new_variant": row.new_variant_key,
            "arrived": row.arrived,
        }
        for row in session.execute(
            text(
                "select m.canonical_id, f.key as family, o.key as old_key, n.key as new_key, "
                "  m.old_variant_key, m.new_variant_key, m.arrived "
                "from category_consolidation_canonical m "
                "join category_consolidation k on k.id = m.consolidation_id "
                "  and k.undone_at is null "
                "join category f on f.id = k.family_category_id "
                "join category o on o.id = m.old_category_id "
                "join category n on n.id = m.new_category_id order by k.id"
            )
        )
    }
    canonicals = [
        {
            "name": row.name,
            "category": row.key,
            "base_unit": row.base_unit,
            "default_quantity": _number(row.default_quantity),
            "variant_key": row.variant_key,
            "products": sorted(products[row.id], key=lambda entry: (entry[0], entry[1])),
            **({"consolidated": moved[row.id]} if row.id in moved else {}),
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
    # Python orders what the collation of the database would order its own way.
    canonicals.sort(key=lambda c: (c["category"], c["name"], c["variant_key"]))
    links.sort(key=lambda link: (link["category"], link["canonical"]))
    consolidations = [
        {"family": row.key, "source": row.source}
        for row in session.execute(
            text(
                "select f.key, k.source from category_consolidation k "
                "join category f on f.id = k.family_category_id "
                "where k.undone_at is null"
            )
        )
    ]
    consolidations.sort(key=lambda entry: entry["family"])
    leaves = [
        {"family": row.family, "old": row.old_key, "new": row.new_key, "implied": row.implied}
        for row in session.execute(
            text(
                "select f.key as family, o.key as old_key, n.key as new_key, "
                "  l.implied_values as implied "
                "from category_consolidation_leaf l "
                "join category_consolidation k on k.id = l.consolidation_id "
                "  and k.undone_at is null "
                "join category f on f.id = k.family_category_id "
                "join category o on o.id = l.old_category_id "
                "join category n on n.id = l.new_category_id"
            )
        )
    ]
    leaves.sort(key=lambda entry: (entry["family"], entry["old"]))
    exported = {(c["category"], c["name"], c["variant_key"]) for c in canonicals}
    # A type whose every arrival was emptied later is still a type that received some, and the
    # recommender asks: one of them is kept for each such type.
    received = {
        entry["new"]
        for entry in moved_of(canonicals)
        if entry["arrived"] or entry["old"] != entry["new"]
    }
    emptied: dict[str, dict[str, Any]] = {}
    for row in session.execute(
        text(
            "select f.key as family, o.key as old_key, n.key as new_key, m.arrived, c.name "
            "from category_consolidation_canonical m "
            "join category_consolidation k on k.id = m.consolidation_id and k.undone_at is null "
            "join canonical_product c on c.id = m.canonical_id "
            "join category f on f.id = k.family_category_id "
            "join category o on o.id = m.old_category_id "
            "join category n on n.id = m.new_category_id "
            "where m.arrived or m.old_category_id <> m.new_category_id"
        )
    ):
        if row.new_key in received:
            continue
        entry = {
            "family": row.family,
            "old": row.old_key,
            "new": row.new_key,
            "arrived": row.arrived,
            "name": row.name,
        }
        first = emptied.setdefault(row.new_key, entry)
        if tuple(entry.values()) < tuple(first.values()):
            emptied[row.new_key] = entry
    consolidation_links = [
        {
            "canonical": [row.leaf, row.name, row.variant_key],
            "family": row.family,
            "category": row.key,
            "accepted": row.accepted,
            "source": row.source,
            "model": row.model,
        }
        for row in session.execute(
            text(
                "select own.key as leaf, c.name, c.variant_key, f.key as family, g.key, "
                "  l.accepted, l.source, l.model "
                "from category_consolidation_link l "
                "join category_consolidation k on k.id = l.consolidation_id "
                "  and k.undone_at is null "
                "join category f on f.id = k.family_category_id "
                "join canonical_product c on c.id = l.canonical_id and c.merged_into is null "
                "join category own on own.id = c.category_id "
                "join category g on g.id = l.category_id"
            )
        )
        if (row.leaf, row.name, row.variant_key) in exported
    ]
    consolidation_links.sort(key=lambda link: (link["family"], link["category"], link["canonical"]))
    revision = session.execute(text("select version_num from alembic_version")).scalar_one()
    return {
        "format": FORMAT,
        "schema_revision": revision,
        "counts": {
            "categories": len(categories),
            "canonicals": len(canonicals),
            "products": sum(len(c["products"]) for c in canonicals),
            "links": sum(link["accepted"] for link in links),
            "links turned down": sum(not link["accepted"] for link in links),
            "consolidations": len(consolidations),
            "consolidated leaves": len(leaves),
            "consolidated canonicals": sum("consolidated" in c for c in canonicals),
            "consolidated links": len(consolidation_links),
        },
        "categories": categories,
        "canonicals": canonicals,
        "links": links,
        "consolidations": consolidations,
        "consolidation_leaves": leaves,
        "consolidation_links": consolidation_links,
        "consolidation_emptied": [emptied[key] for key in sorted(emptied)],
    }


def _origin_code(source: str, models: list[str], version: int) -> str:
    # Taken from the content, so a new origin does not renumber the lines of the others.
    content = json.dumps([source, models, version], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()[:4]


def export_characteristics(session: Session) -> dict[str, Any]:
    """The values of every product but the flyers', which are made again every night."""
    origins: dict[str, list[Any]] = {}
    lines: dict[tuple[str, str, str], dict[str, list[str]]] = defaultdict(dict)
    fingerprints: dict[tuple[str, str], str] = {}
    values = 0
    for row in session.execute(
        text(
            "select f.key as family, ch.code, p.chain_sku, c.key, pc.value_key, pc.status, "
            "  pc.source, pc.models, pc.schema_version "
            "from product_characteristic pc "
            "join characteristic c on c.id = pc.characteristic_id "
            "join category f on f.id = c.family_category_id "
            "join chain_product p on p.id = pc.chain_product_id "
            "join chain ch on ch.id = p.chain_id "
            "where p.match_method is distinct from 'flyer'"
        )
    ):
        origin = [row.source, list(row.models), row.schema_version]
        code = _origin_code(*origin)
        if origins.setdefault(code, origin) != origin:
            raise SystemExit("two origins share a code: keep more digits in _origin_code")
        product = (row.code, row.chain_sku)
        if product not in fingerprints:
            fingerprints[product] = _fingerprint(row.code, row.chain_sku, SKU_DIGITS)
        state = f"={row.value_key}" if row.status == "value" else _MARKS[row.status]
        line = lines[(row.family, row.code, fingerprints[product])]
        line.setdefault(code, []).append(f"{row.key}{state}")
        values += 1
    return {
        "format": FORMAT,
        "counts": {"lines": len(lines), "values": values},
        "origins": dict(sorted(origins.items())),
        "products": [
            [*key, "|".join(" ".join([code, *sorted(line[code])]) for code in sorted(line))]
            for key, line in sorted(lines.items())
        ],
    }


def read_characteristics(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"characteristics file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != FORMAT or "origins" not in data:
        raise SystemExit(f"{path} is not a characteristics file of format {FORMAT}")
    return data


def _states(line: str) -> Iterator[tuple[str, str, str, str | None]]:
    """(origin code, characteristic key, status, value key) of each state of a line."""
    for part in line.split("|"):
        code, *states = part.split(" ")
        for state in states:
            key, separator, value = state.partition("=")
            if separator:
                yield code, key, "value", value
            else:
                yield code, state[:-1], _STATUSES[state[-1]], None


def write_snapshot(path: Path, snapshot: dict[str, Any], lists: tuple[str, ...] = _LISTS) -> None:
    def line(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    head = {key: value for key, value in snapshot.items() if key not in lists}
    parts = [line(head)[:-1]]
    for name in lists:
        entries = ",\n".join(line(entry) for entry in snapshot[name])
        parts.append(f',"{name}":[\n{entries}\n]')
    path.write_text("".join(parts) + "}\n", encoding="utf-8", newline="\n")


def read_snapshot(path: Path) -> dict[str, Any]:
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if snapshot.get("format") not in _READABLE:
        raise SystemExit(f"unknown snapshot format: {snapshot.get('format')!r}")
    for name in _LISTS:
        snapshot.setdefault(name, [])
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
    session.execute(
        text(
            "insert into catalog_leaf_proposal (category_key, category_name, parent_category_id, "
            "  signals_json, product_ids_json) "
            "select c.key, c.name, c.parent_id, '[\"snapshot\"]', '[]' from category c "
            "where c.key = any(:keys) and not exists (select 1 from catalog_leaf_proposal lp "
            "  where lp.category_key = c.key and lp.status = 'applied') order by c.key"
        ),
        {"keys": [entry["key"] for entry in snapshot["categories"] if entry.get("proposed")]},
    )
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
EMPTIED_VARIANT = "catalog-snapshot-emptied"


NO_PRODUCTS = (
    "the database has no products: let the first daily cycle finish and run this again "
    "(nothing stored)"
)


def has_products(session: Session) -> bool:
    """Whether there is something to restore onto.

    Without products `finish` would record the consolidations with nothing in them, and a
    family with a consolidation in force is left as it is when the products come.
    """
    return bool(
        session.execute(text("select exists (select 1 from chain_product)")).scalar_one()
    )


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


Identity = tuple[str, str, str]


def _identity(canonical: dict[str, Any]) -> Identity:
    return canonical["category"], canonical["name"], canonical["variant_key"]


def finish(
    session: Session, snapshot: dict[str, Any], characteristics: dict[str, Any] | None = None
) -> Counter[str]:
    """After the regroup: what a regroup does not carry comes back from the snapshot.

    Withdrawn products join their group (in a canonical of their own when nothing of the
    group is on sale), and every canonical gets back its usual quantity and its unit. The
    unit matters where as many products state one measure as another: the size
    synchronization then keeps the one the canonical has. The characteristics and the
    consolidations follow, and the columns derived from them.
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
    targets: dict[Identity, int] = {}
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
            identity = _identity(canonical)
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
        targets[_identity(canonical)] = target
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
                    "confidence": entry[5] if len(entry) > 5 else None,
                }
            )
    if moves:
        session.execute(
            text(
                "update chain_product set canonical_id = :target, "
                "  match_confidence = case when match_method is null "
                "    then cast(:confidence as real) else match_confidence end, "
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
    restore_identities(session, targets, leaves, stats)
    restore_links(session, snapshot, targets, stats)
    if characteristics is not None:
        restore_characteristics(session, characteristics, located, stats)
    restore_consolidations(session, snapshot, targets, stats)
    print(refresh_canonical_ordinary(session).message())
    print(refresh_canonical_facets(session).message())
    stats["products still in the staging canonical"] = session.execute(
        text(
            "select count(*) from chain_product p join canonical_product c "
            "  on c.id = p.canonical_id where c.variant_key = :variant and c.name = :name"
        ),
        {"variant": STAGING_VARIANT, "name": STAGING_NAME},
    ).scalar_one()
    return stats


def restore_identities(
    session: Session, targets: dict[Identity, int], leaves: dict[str, int], stats: Counter[str]
) -> None:
    """Give each canonical the leaf, name and variant key of the snapshot.

    The regroup names the canonicals it creates `regroup:<id>:<index>`. A canonical that holds
    the products of two of the snapshot is left as it is.
    """
    claims = Counter(targets.values())
    wanted = {
        target: (leaves[identity[0]], identity[1], identity[2])
        for identity, target in targets.items()
        if claims[target] == 1
    }
    stored = {
        row.id: (row.category_id, row.name, row.variant_key)
        for row in session.execute(
            text("select id, category_id, name, variant_key from canonical_product")
        )
    }
    changes = {target: want for target, want in wanted.items() if stored[target] != want}
    # Those that stay hold their name; a clash can only be with one of them.
    kept = {identity for canonical, identity in stored.items() if canonical not in changes}
    clashing = [target for target, want in changes.items() if want in kept]
    while clashing:
        stats["canonicals whose name and variant another one holds"] += len(clashing)
        for target in clashing:
            del changes[target]
            kept.add(stored[target])
        clashing = [target for target, want in changes.items() if want in kept]
    if changes:
        # Aside first: two canonicals may swap their keys.
        session.execute(
            text(
                "update canonical_product set variant_key = 'catalog-snapshot:' || id "
                "where id = any(:ids)"
            ),
            {"ids": sorted(changes)},
        )
        session.execute(
            text(
                "update canonical_product set category_id = :category, name = :name, "
                "  variant_key = :variant where id = :id"
            ),
            [
                {"id": target, "category": want[0], "name": want[1], "variant": want[2]}
                for target, want in changes.items()
            ],
        )
    stats["variant keys set from the snapshot"] = len(changes)
    stats["canonicals of the snapshot sharing one of the database"] = sum(
        count for count in claims.values() if count > 1
    )


def _canonical_ids(session: Session, targets: dict[Identity, int]) -> dict[Identity, int]:
    """Canonicals by leaf, name and variant key; where the products are found, they decide."""
    by_identity = {
        (row.key, row.name, row.variant_key): row.id
        for row in session.execute(
            text(
                "select c.id, k.key, c.name, c.variant_key from canonical_product c "
                "join category k on k.id = c.category_id where c.merged_into is null"
            )
        )
    }
    return by_identity | targets


def restore_links(
    session: Session,
    snapshot: dict[str, Any],
    targets: dict[Identity, int],
    stats: Counter[str],
) -> None:
    """List each canonical again under the leaves it was linked to (decision 0030).

    A link whose canonical or leaf is gone is counted and left out. A stored link keeps its
    verdict.
    """
    canonicals = _canonical_ids(session, targets)
    leaves = dict(session.execute(text("select key, id from category")).all())
    for link in snapshot["links"]:
        canonical = canonicals.get(tuple(link["canonical"]))
        category = leaves.get(link["category"])
        if canonical is None or category is None:
            stats["links whose canonical or leaf is gone"] += 1
            continue
        stats["links restored"] += session.execute(
            text(
                "insert into canonical_category_link "
                "  (canonical_id, category_id, accepted, source, model, batch) "
                "values (:canonical, :category, :accepted, :source, :model, 'snapshot') "
                "on conflict (canonical_id, category_id) do nothing"
            ),
            {
                "canonical": canonical,
                "category": category,
                "accepted": link["accepted"],
                "source": link["source"],
                "model": link["model"],
            },
        ).rowcount


_CHUNK = 50_000


def _product_index(session: Session, located: list[Any]) -> dict[tuple[str, str], int]:
    """Stored products by chain and exported SKU fingerprint, those found by name included."""
    found = {
        (entry[0], entry[1]): product for _canonical, items in located for product, entry in items
    }
    taken = set(found.values())
    by_sku, _by_name = _stored_products(session)
    # The products without a canonical are only in the characteristics file.
    return found | {key: product for key, product in by_sku.items() if product not in taken}


def _schema(session: Session) -> tuple[dict[tuple[str, str], int], set[tuple[int, str]]]:
    keys = {
        (row.family, row.key): row.id
        for row in session.execute(
            text(
                "select c.id, f.key as family, c.key from characteristic c "
                "join category f on f.id = c.family_category_id"
            )
        )
    }
    values = {
        (row.characteristic_id, row.key)
        for row in session.execute(text("select characteristic_id, key from characteristic_value"))
    }
    return keys, values


def restore_characteristics(
    session: Session, data: dict[str, Any], located: list[Any], stats: Counter[str]
) -> None:
    """Store the characteristics of each product; the file wins over what a crawl guessed."""
    products = _product_index(session, located)
    keys, values = _schema(session)
    rows: dict[str, list[tuple[int, int, str | None, str]]] = defaultdict(list)
    for family, chain, sku, line in data["products"]:
        product = products.get((chain, sku))
        if product is None:
            stats["characteristic lines whose product is not in the database"] += 1
            continue
        for code, key, status, value in _states(line):
            characteristic = keys.get((family, key))
            if characteristic is None or (
                value is not None and (characteristic, value) not in values
            ):
                stats["characteristic values the schema no longer has"] += 1
                continue
            rows[code].append((product, characteristic, value, status))
    for code, entries in rows.items():
        source, models, version = data["origins"][code]
        for start in range(0, len(entries), _CHUNK):
            chunk = entries[start : start + _CHUNK]
            stats["characteristic values stored"] += session.execute(
                text(
                    "insert into product_characteristic as stored (chain_product_id, "
                    "  characteristic_id, value_key, status, source, models, schema_version) "
                    "select product, characteristic, value, status, :source, "
                    "  cast(:models as text[]), :version "
                    "from unnest(cast(:products as bigint[]), cast(:characteristics as bigint[]), "
                    "  cast(:values as text[]), cast(:statuses as text[])) "
                    "  as given(product, characteristic, value, status) "
                    "on conflict (chain_product_id, characteristic_id) do update set "
                    "  value_key = excluded.value_key, status = excluded.status, "
                    "  source = excluded.source, models = excluded.models, "
                    "  schema_version = excluded.schema_version, entry_run_id = null, "
                    "  consolidation_id = null "
                    "where (stored.value_key, stored.status, stored.source, stored.models, "
                    "  stored.schema_version) is distinct from (excluded.value_key, "
                    "  excluded.status, excluded.source, excluded.models, "
                    "  excluded.schema_version)"
                ),
                {
                    "source": source,
                    "models": models,
                    "version": version,
                    "products": [entry[0] for entry in chunk],
                    "characteristics": [entry[1] for entry in chunk],
                    "values": [entry[2] for entry in chunk],
                    "statuses": [entry[3] for entry in chunk],
                },
            ).rowcount


def restore_consolidations(
    session: Session,
    snapshot: dict[str, Any],
    targets: dict[Identity, int],
    stats: Counter[str],
) -> None:
    """Record the consolidations in force, so a leaf that went to a type keeps its meaning.

    The categories and canonicals are already where the consolidation left them: only its
    record is missing. A family with a consolidation in force in the database keeps its own.
    """
    canonicals = _canonical_ids(session, targets)
    categories = dict(session.execute(text("select key, id from category")).all())
    active = set(
        session.execute(
            text("select family_category_id from category_consolidation where undone_at is null")
        ).scalars()
    )
    leaves: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in snapshot["consolidation_leaves"]:
        leaves[entry["family"]].append({key: entry[key] for key in ("old", "new", "implied")})
    ids: dict[str, int] = {}
    for entry in snapshot["consolidations"]:
        family = entry["family"]
        if categories[family] in active:
            stats["families already consolidated, left as they are"] += 1
            continue
        ids[family] = session.execute(
            text(
                "insert into category_consolidation (family_category_id, source, mapping, summary) "
                "values (:family, :source, cast(:mapping as jsonb), "
                "  '{\"restored_from_snapshot\": true}') returning id"
            ),
            {
                "family": categories[family],
                "source": entry["source"],
                "mapping": json.dumps(
                    {"family": family, "leaves": leaves[family]}, ensure_ascii=False
                ),
            },
        ).scalar_one()
    stats["consolidations restored"] = len(ids)
    leaf_rows = [
        {
            "id": ids[family],
            "old": categories[entry["old"]],
            "new": categories[entry["new"]],
            "implied": json.dumps(entry["implied"], ensure_ascii=False),
        }
        for family, entries in leaves.items()
        if family in ids
        for entry in entries
    ]
    if leaf_rows:
        session.execute(
            text(
                "insert into category_consolidation_leaf "
                "  (consolidation_id, old_category_id, new_category_id, implied_values) "
                "values (:id, :old, :new, cast(:implied as jsonb))"
            ),
            leaf_rows,
        )
    moved: dict[tuple[int, int], dict[str, Any]] = {}
    for canonical in snapshot["canonicals"]:
        entry = canonical.get("consolidated")
        if entry is None or entry["family"] not in ids:
            continue
        target = canonicals.get(_identity(canonical))
        if target is None:
            stats["consolidated canonicals with no product in the database"] += 1
            continue
        moved[(ids[entry["family"]], target)] = {
            "id": ids[entry["family"]],
            "canonical": target,
            "old": categories[entry["old"]],
            "new": categories[entry["new"]],
            "old_variant": entry["old_variant"],
            "new_variant": entry["new_variant"],
            "arrived": entry["arrived"],
        }
    shelves: dict[str, int] = {}
    for identity, canonical in sorted(canonicals.items(), key=lambda item: item[0]):
        shelves.setdefault(identity[0], canonical)
    for entry in snapshot["consolidation_emptied"]:
        if entry["family"] not in ids or not shelves:
            continue
        # Merged away from the start: it only witnesses that the type received canonicals.
        witness = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit, "
                "  merged_into) "
                "select :category, :name, :variant, base_unit, id from canonical_product "
                "where id = :into "
                "on conflict (category_id, name, variant_key) do update "
                "  set merged_into = excluded.merged_into returning id"
            ),
            {
                "name": entry["name"],
                "variant": f"{EMPTIED_VARIANT}:{entry['old']}",
                "category": categories[entry["new"]],
                # A type can be empty today; any live canonical closes the witness as well.
                "into": shelves.get(entry["new"]) or min(shelves.values()),
            },
        ).scalar_one()
        moved[(ids[entry["family"]], witness)] = {
            "id": ids[entry["family"]],
            "canonical": witness,
            "old": categories[entry["old"]],
            "new": categories[entry["new"]],
            # Told apart, since an entry that changes neither leaf nor variant is refused.
            "old_variant": "",
            "new_variant": EMPTIED_VARIANT,
            "arrived": entry["arrived"],
        }
    if moved:
        session.execute(
            text(
                "insert into category_consolidation_canonical (consolidation_id, canonical_id, "
                "  old_category_id, new_category_id, old_variant_key, new_variant_key, arrived) "
                "values (:id, :canonical, :old, :new, :old_variant, :new_variant, :arrived)"
            ),
            list(moved.values()),
        )
    stats["consolidated canonicals recorded"] = len(moved)
    links: dict[tuple[int, int, int], dict[str, Any]] = {}
    for link in snapshot["consolidation_links"]:
        if link["family"] not in ids:
            continue
        target = canonicals.get(tuple(link["canonical"]))
        if target is None:
            stats["consolidated links with no product in the database"] += 1
            continue
        key = (ids[link["family"]], target, categories[link["category"]])
        links[key] = {
            "id": key[0],
            "canonical": key[1],
            "category": key[2],
            "accepted": link["accepted"],
            "source": link["source"],
            "model": link["model"],
        }
    if links:
        session.execute(
            text(
                "insert into category_consolidation_link (consolidation_id, canonical_id, "
                "  category_id, accepted, source, model, batch, created_at) "
                "values (:id, :canonical, :category, :accepted, :source, :model, 'snapshot', "
                "  now())"
            ),
            list(links.values()),
        )
    stats["consolidated links recorded"] = len(links)


def compare_characteristics(
    session: Session, snapshot: dict[str, Any], data: dict[str, Any]
) -> Counter[str]:
    """How many of the characteristic values of the file the database holds."""
    products = _product_index(session, _locate(session, snapshot, Counter()))
    keys, _values = _schema(session)
    stored = {
        (row.chain_product_id, row.characteristic_id): (row.status, row.value_key)
        for row in session.execute(
            text(
                "select chain_product_id, characteristic_id, status, value_key "
                "from product_characteristic"
            )
        )
    }
    stats: Counter[str] = Counter()
    for family, chain, sku, line in data["products"]:
        product = products.get((chain, sku))
        for _code, key, status, value in _states(line):
            current = stored.get((product, keys.get((family, key))))
            if current is None:
                stats["characteristic values missing"] += 1
            elif current == (status, value):
                stats["same characteristic value"] += 1
            else:
                stats["another characteristic value"] += 1
    return stats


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
    parser.add_argument("file", type=Path, help="the snapshot (.json)")
    parser.add_argument(
        "--characteristics",
        type=Path,
        help=f"the characteristics of the products (default: {CHARACTERISTICS_NAME} next to file)",
    )
    parser.add_argument("--grouping", type=Path, help="where restore writes the grouping")
    parser.add_argument("--apply", action="store_true", help="store what restore or finish do")
    args = parser.parse_args()
    beside = args.characteristics or args.file.with_name(CHARACTERISTICS_NAME)

    with session_scope() as session:
        if args.command == "export":
            snapshot = export(session)
            write_snapshot(args.file, snapshot)
            print(f"snapshot written to {args.file}")
            _print(Counter(snapshot["counts"]))
            characteristics = export_characteristics(session)
            write_snapshot(beside, characteristics, ("products",))
            print(f"characteristics written to {beside}")
            _print(Counter(characteristics["counts"]))
            return 0
        if args.command in ("restore", "finish") and not has_products(session):
            print(NO_PRODUCTS, file=sys.stderr)
            return 1
        snapshot = read_snapshot(args.file)
        print(f"snapshot of format {snapshot['format']} (schema {snapshot['schema_revision']})")
        characteristics = None
        if args.command in ("finish", "compare") and snapshot["format"] >= 4:
            characteristics = read_characteristics(beside)
        if args.command == "compare":
            _print(compare(session, snapshot))
            if characteristics is not None:
                _print(compare_characteristics(session, snapshot, characteristics))
        elif args.command == "finish":
            _print(finish(session, snapshot, characteristics))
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
            print("next: uv run smart-basket-catalog-agent regroup --grouping <it>, then finish")
        if args.command != "compare" and not args.apply:
            session.rollback()
            print("nothing stored (run it again with --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
