"""Consolidate the leaves of a family into disjoint article types, reversibly (decision 0036).

A family's fine leaves cross two axes («Queso gouda», «Queso en lonchas», «Queso de oveja»).
Iteration 24 turns them into mutually exclusive article types («Queso») plus characteristic
values. The work comes as one table per family, written and reviewed outside the app:

    {"family": "quesos",
     "leaves": [{"old": "queso_gouda", "new": "queso", "implied": {"variedad": "gouda"}},
                {"old": "queso_lonchas", "new": "queso", "implied": {"presentacion": "lonchas"}},
                {"old": "tabla_de_quesos", "new": "tabla_de_quesos"}]}

An entry whose `new` is its `old` keeps that leaf as a type. The table must name every category
of the family that holds a canonical, so a consolidated family has no canonical left in a leaf
nobody looked at.

`plan_consolidation` reads the database and decides, without writing:

* the canonicals that move to their new type, and the retired ones that change `variant_key`
  because they would share name and variant with a twin there (two live twins block the plan:
  they are merged first, with the usual duplicate protocol);
* the values each product gets from its old leaf, and from the old leaves its canonical was
  linked to (decision 0030, accepted links only). A product that already states the value keeps
  its row; one whose value is `unknown`, or that has no row, gets the implied value with
  `source = 'leaf_migration'`; one that states another value, or `not_applicable`, is a conflict
  reported for review and never overwritten;
* the sibling-leaf links that point at an old leaf and are removed, since the leaf will be empty.

`apply_consolidation` writes all of it and records the previous state, and `undo_consolidation`
puts the family back with one call. A family has one active consolidation at a time.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.canonical_facets import refresh_canonical_facets
from smart_basket.matching.canonical_ordinary import refresh_canonical_ordinary
from smart_basket.matching.characteristic_rules import extract_by_rules
from smart_basket.matching.characteristics import schema_from_db

_KEY = re.compile(r"^[a-z0-9_]+$")

#: The `variant_key` a retired canonical takes when a twin would share its name and variant in
#: the new type; the canonical id keeps it unique.
RENAMED_VARIANT = "consolidated:{canonical_id}"


@dataclass(frozen=True, slots=True)
class LeafEntry:
    """One row of the table: an old leaf, the type it goes to and the values its name implied."""

    old: str
    new: str
    #: `(characteristic key, value key)` pairs, sorted.
    implied: tuple[tuple[str, str], ...] = ()

    @property
    def kept(self) -> bool:
        """The leaf is already a clean type and keeps its canonicals."""
        return self.old == self.new


@dataclass(frozen=True, slots=True)
class CanonicalEntry:
    """One canonical sent to another type than its leaf's, with its own values.

    A catch-all leaf («Otras conservas de pescado») holds articles of several types: the table
    sends each of them where it belongs instead of moving the whole leaf to one type.

    One that `arrived` was in another leaf until a review found it misplaced and regrouped it
    into the type itself. It is recorded even when it does not move, so the type's own line
    keeps reading what the leaf held and the verdict uses every characteristic of the type.
    """

    canonical_id: int
    new: str
    implied: tuple[tuple[str, str], ...] = ()
    arrived: bool = False


@dataclass(frozen=True, slots=True)
class ConsolidationMapping:
    family: str
    leaves: tuple[LeafEntry, ...]
    canonicals: tuple[CanonicalEntry, ...] = ()
    #: `(product id, characteristic key)` pairs whose stated value a review found wrong: the
    #: implied value replaces it, recorded, instead of being reported as a conflict.
    resolved: frozenset[tuple[int, str]] = frozenset()

    def as_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "family": self.family,
            "leaves": [
                {"old": entry.old, "new": entry.new, "implied": dict(entry.implied)}
                for entry in self.leaves
            ],
        }
        if self.canonicals:
            data["canonicals"] = [
                {"id": entry.canonical_id, "new": entry.new, "implied": dict(entry.implied)}
                | ({"arrived": True} if entry.arrived else {})
                for entry in self.canonicals
            ]
        if self.resolved:
            data["resolved"] = [
                {"product": product, "characteristic": key}
                for product, key in sorted(self.resolved)
            ]
        return data


@dataclass(frozen=True, slots=True)
class PlannedLeaf:
    old_category_id: int
    new_category_id: int
    implied: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class CanonicalChange:
    """A canonical that changes leaf, `variant_key` or both, or that `arrived` at the type."""

    canonical_id: int
    old_category_id: int
    new_category_id: int
    old_variant_key: str
    new_variant_key: str
    arrived: bool = False

    @property
    def renamed(self) -> bool:
        return self.old_variant_key != self.new_variant_key


@dataclass(frozen=True, slots=True)
class PriorValue:
    """The row a written value replaces, so undo can put it back."""

    status: str
    value_key: str | None
    source: str
    models: tuple[str, ...]
    schema_version: int
    entry_run_id: UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ValueWrite:
    product_id: int
    characteristic_id: int
    #: None writes `not_applicable`: a characteristic the product's old leaf did not have.
    value_key: str | None
    #: The old leaf whose name implied the value: the canonical's own, or a linked one.
    via_category_id: int
    #: None when the product had no row for the characteristic.
    prior: PriorValue | None
    #: A characteristic of the type the product had no row for: the value the rules read in
    #: its name, or `not_applicable`, as its old leaf did not have it. Not implied by a leaf.
    filled: bool = False


@dataclass(frozen=True, slots=True)
class ValueConflict:
    """A product that states something else than its old leaf implies; it is not overwritten."""

    product_id: int
    canonical_id: int
    characteristic: str
    implied: str
    via: str
    #: The product's value key, or `not_applicable`.
    existing: str


@dataclass(frozen=True, slots=True)
class LinkRow:
    canonical_id: int
    category_id: int
    accepted: bool
    source: str
    model: str | None
    batch: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ConsolidationPlan:
    mapping: ConsolidationMapping
    family_category_id: int | None
    leaves: tuple[PlannedLeaf, ...] = ()
    changes: tuple[CanonicalChange, ...] = ()
    writes: tuple[ValueWrite, ...] = ()
    #: Product values that already said what the old leaf implies.
    already: int = 0
    conflicts: tuple[ValueConflict, ...] = ()
    #: `(canonical id, characteristic key, values)` where its old leaf and a linked old leaf
    #: imply different values; none of them is written.
    disagreements: tuple[tuple[int, str, tuple[str, ...]], ...] = ()
    links: tuple[LinkRow, ...] = ()
    #: `(canonical id, leaf key)` of accepted links into a type of the family that stay in
    #: place: a canonical listed under two types breaks disjointness and is reviewed.
    cross_links: tuple[tuple[int, str], ...] = ()
    #: Old leaves that go to the same type implying the same values: whatever told them apart
    #: is lost unless they are synonyms («bagel», «bagels»). Reported for review, not blocking.
    same_values: tuple[tuple[str, ...], ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def moved(self) -> tuple[int, ...]:
        return tuple(c.canonical_id for c in self.changes if c.old_category_id != c.new_category_id)

    @property
    def renamed(self) -> tuple[int, ...]:
        return tuple(c.canonical_id for c in self.changes if c.renamed)

    def summary(self) -> dict[str, Any]:
        return {
            "leaves": len(self.leaves),
            "canonicals_moved": len(self.moved),
            "canonicals_renamed": len(self.renamed),
            "values_written": sum(1 for write in self.writes if not write.filled),
            "values_filled": sum(1 for write in self.writes if write.filled),
            "values_already": self.already,
            "conflicts": len(self.conflicts),
            "disagreements": len(self.disagreements),
            "canonicals_arrived": sum(1 for change in self.changes if change.arrived),
            "links_removed": len(self.links),
            "cross_links": len(self.cross_links),
            "same_values": len(self.same_values),
        }


@dataclass(frozen=True, slots=True)
class ConsolidationResult:
    consolidation_id: int | None  # None on a dry run
    summary: dict[str, Any]


@dataclass(frozen=True, slots=True)
class UndoConsolidationResult:
    consolidation_id: int
    canonicals_restored: int
    values_restored: int
    #: Values written by the consolidation that something else changed since; left as they are.
    values_kept: int
    links_restored: int


def load_mapping(path: Path) -> ConsolidationMapping:
    """Read and validate a consolidation table from a JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error}") from error
    return parse_mapping(data, str(path))


def parse_mapping(data: object, where: str = "mapping") -> ConsolidationMapping:
    """Validate the shape of a table; what it names is checked against the database later."""
    if not isinstance(data, dict):
        raise ValueError(f"{where}: expected an object with `family` and `leaves`")
    family = data.get("family")
    if not isinstance(family, str) or not _KEY.match(family):
        raise ValueError(f"{where}: invalid family key {family!r}")
    raw = data.get("leaves")
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}: `leaves` must be a non-empty list")

    entries: list[LeafEntry] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{where}: leaf {index} is not an object")
        old, new = item.get("old"), item.get("new")
        if not isinstance(old, str) or not _KEY.match(old):
            raise ValueError(f"{where}: leaf {index} has an invalid `old` {old!r}")
        if not isinstance(new, str) or not _KEY.match(new):
            raise ValueError(f"{where}: leaf {index} has an invalid `new` {new!r}")
        if old in seen:
            raise ValueError(f"{where}: leaf {old} appears twice")
        seen.add(old)
        pairs = _pairs(item.get("implied", {}), f"{where}: leaf {old}")
        if old == new and pairs:
            raise ValueError(f"{where}: leaf {old} is kept as a type and cannot imply values")
        entries.append(LeafEntry(old, new, pairs))

    moving = {entry.old for entry in entries if not entry.kept}
    for entry in entries:
        if not entry.kept and entry.new in moving:
            raise ValueError(f"{where}: {entry.old} goes to {entry.new}, which is itself moved")

    raw_canonicals = data.get("canonicals", [])
    if not isinstance(raw_canonicals, list):
        raise ValueError(f"{where}: `canonicals` must be a list")
    singles: list[CanonicalEntry] = []
    for index, item in enumerate(raw_canonicals):
        if not isinstance(item, dict):
            raise ValueError(f"{where}: canonical {index} is not an object")
        canonical_id, new = item.get("id"), item.get("new")
        if not isinstance(canonical_id, int) or isinstance(canonical_id, bool):
            raise ValueError(f"{where}: canonical {index} has an invalid `id` {canonical_id!r}")
        if not isinstance(new, str) or not _KEY.match(new):
            raise ValueError(f"{where}: canonical {canonical_id} has an invalid `new` {new!r}")
        if new in moving:
            raise ValueError(f"{where}: canonical {canonical_id} goes to {new}, which is moved")
        if any(single.canonical_id == canonical_id for single in singles):
            raise ValueError(f"{where}: canonical {canonical_id} appears twice")
        implied = _pairs(item.get("implied", {}), f"{where}: canonical {canonical_id}")
        arrived = item.get("arrived", False)
        if not isinstance(arrived, bool):
            raise ValueError(f"{where}: canonical {canonical_id} has an invalid `arrived`")
        singles.append(CanonicalEntry(canonical_id, new, implied, arrived))
    raw_resolved = data.get("resolved", [])
    if not isinstance(raw_resolved, list):
        raise ValueError(f"{where}: `resolved` must be a list")
    resolved: set[tuple[int, str]] = set()
    for index, item in enumerate(raw_resolved):
        product = item.get("product") if isinstance(item, dict) else None
        key = item.get("characteristic") if isinstance(item, dict) else None
        if (
            not isinstance(product, int)
            or isinstance(product, bool)
            or not isinstance(key, str)
            or not _KEY.match(key)
        ):
            raise ValueError(f"{where}: resolved {index} needs a product id and a characteristic")
        resolved.add((product, key))
    return ConsolidationMapping(family, tuple(entries), tuple(singles), frozenset(resolved))


def _pairs(implied: object, where: str) -> tuple[tuple[str, str], ...]:
    """The sorted `(characteristic, value)` pairs of an `implied` object, validated."""
    if not isinstance(implied, dict):
        raise ValueError(f"{where} has an invalid `implied`")
    pairs: list[tuple[str, str]] = []
    for characteristic, value in implied.items():
        if not _KEY.match(characteristic) or not isinstance(value, str) or not _KEY.match(value):
            raise ValueError(f"{where} implies an invalid value {characteristic}={value!r}")
        pairs.append((characteristic, value))
    return tuple(sorted(pairs))


def plan_consolidation(session: Session, mapping: ConsolidationMapping) -> ConsolidationPlan:
    """Decide moves, renames, values and links of a table; read only.

    A plan with `errors` cannot be applied: an unknown leaf or value, a type that is not a leaf
    of the family, a category holding canonicals the table leaves out, or two live canonicals
    that would share name and variant in their new type.
    """
    family = session.execute(
        text("select id, level from category where key = :key"), {"key": mapping.family}
    ).one_or_none()
    if family is None:
        return ConsolidationPlan(mapping, None, errors=(f"family {mapping.family} does not exist",))
    if family.level != 2:
        return ConsolidationPlan(
            mapping, family.id, errors=(f"{mapping.family} is not a family (level 2)",)
        )

    subtree = {row.key: row for row in session.execute(_SUBTREE, {"family": family.id})}
    key_of = {row.id: key for key, row in subtree.items()}
    characteristics = _family_characteristics(session, family.id)

    errors: list[str] = []
    for entry in mapping.leaves:
        for key in (entry.old, entry.new):
            if key not in subtree:
                errors.append(f"{key} is not a category of family {mapping.family}")
        if entry.new in subtree and (
            subtree[entry.new].has_children or subtree[entry.new].id == family.id
        ):
            errors.append(f"type {entry.new} is not a leaf")
        errors.extend(_unknown_values(entry.old, entry.implied, characteristics))
    for single in mapping.canonicals:
        label = f"canonical {single.canonical_id}"
        if single.new not in subtree:
            errors.append(f"{label}: {single.new} is not a category of family {mapping.family}")
        elif subtree[single.new].has_children or subtree[single.new].id == family.id:
            errors.append(f"{label}: type {single.new} is not a leaf")
        errors.extend(_unknown_values(label, single.implied, characteristics))
    # A type the table sends leaves to is a type: its own canonicals stay where they are.
    covered = {entry.old for entry in mapping.leaves} | {entry.new for entry in mapping.leaves}
    errors.extend(
        f"{key} holds canonicals and is not in the table"
        for key, row in sorted(subtree.items())
        if row.holds and key not in covered
    )
    if errors:
        return ConsolidationPlan(mapping, family.id, errors=tuple(errors))

    leaves = tuple(
        PlannedLeaf(subtree[entry.old].id, subtree[entry.new].id, entry.implied)
        for entry in mapping.leaves
        if not entry.kept
    )
    destination = {leaf.old_category_id: leaf.new_category_id for leaf in leaves}
    implied_of = {leaf.old_category_id: dict(leaf.implied) for leaf in leaves}
    receiving = set(destination.values()) | {
        subtree[entry.old].id for entry in mapping.leaves if entry.kept
    }
    single_of = {single.canonical_id: single for single in mapping.canonicals}
    receiving |= {subtree[single.new].id for single in mapping.canonicals}

    canonicals = session.execute(
        text(
            "select id, category_id, name, variant_key, merged_into from canonical_product "
            "where category_id = any(:ids) order by id"
        ),
        {"ids": sorted(set(destination) | receiving)},
    ).all()
    tabled = {subtree[entry.old].id for entry in mapping.leaves}
    held = {row.id for row in canonicals if row.category_id in tabled}
    errors.extend(
        f"canonical {canonical_id} is not in a leaf of the table"
        for canonical_id in sorted(set(single_of) - held)
    )
    if errors:
        return ConsolidationPlan(mapping, family.id, errors=tuple(errors))
    final_category = {
        row.id: subtree[single_of[row.id].new].id
        if row.id in single_of
        else destination.get(row.category_id, row.category_id)
        for row in canonicals
    }
    arrived = {single.canonical_id for single in mapping.canonicals if single.arrived}
    changes, collisions = _plan_changes(canonicals, final_category, arrived)
    errors.extend(
        f"canonicals {ids} would share name {name!r} and variant {variant!r} in "
        f"{key_of[category_id]}: merge the twins first"
        for category_id, name, variant, ids in collisions
    )

    family_canonicals = {row.id: row for row in canonicals}
    links, cross_links = _plan_links(session, destination, receiving, final_category, key_of)

    # The values each canonical gets: from its old leaf and from the old leaves it was linked to.
    offered: dict[int, dict[str, set[tuple[str, int]]]] = defaultdict(lambda: defaultdict(set))
    for row in canonicals:
        # A canonical the table sends on its own takes its own values, not its leaf's.
        own = (
            dict(single_of[row.id].implied)
            if row.id in single_of
            else implied_of.get(row.category_id, {})
        )
        for characteristic, value in own.items():
            offered[row.id][characteristic].add((value, row.category_id))
    for link in links:
        if link.accepted and link.canonical_id in family_canonicals:
            for characteristic, value in implied_of.get(link.category_id, {}).items():
                offered[link.canonical_id][characteristic].add((value, link.category_id))

    chosen: dict[int, dict[str, tuple[str, int]]] = defaultdict(dict)
    disagreements: list[tuple[int, str, tuple[str, ...]]] = []
    for canonical_id, by_characteristic in sorted(offered.items()):
        for characteristic, options in sorted(by_characteristic.items()):
            values = sorted({value for value, _ in options})
            if len(values) > 1:
                disagreements.append((canonical_id, characteristic, tuple(values)))
                continue
            # The canonical's own leaf names the value first; a linked leaf only when it is alone.
            via = min(
                (category for _, category in options),
                key=lambda category: (
                    category != family_canonicals[canonical_id].category_id,
                    category,
                ),
            )
            chosen[canonical_id][characteristic] = (values[0], via)

    writes, already, conflicts = _plan_values(
        session, chosen, characteristics, key_of, mapping.resolved
    )
    writes += _plan_fill(session, mapping.family, canonicals, final_category, chosen, key_of)
    alike: dict[tuple[str, tuple[tuple[str, str], ...]], list[str]] = defaultdict(list)
    for entry in mapping.leaves:
        if not entry.kept and subtree[entry.old].holds:
            alike[(entry.new, entry.implied)].append(entry.old)
    same_values = tuple(tuple(sorted(olds)) for olds in alike.values() if len(olds) > 1)
    return ConsolidationPlan(
        mapping=mapping,
        family_category_id=family.id,
        leaves=leaves,
        changes=changes,
        writes=writes,
        already=already,
        conflicts=conflicts,
        disagreements=tuple(disagreements),
        links=links,
        cross_links=cross_links,
        same_values=tuple(sorted(same_values)),
        errors=tuple(errors),
    )


def apply_consolidation(
    session: Session,
    plan: ConsolidationPlan,
    *,
    source: str,
    run_id: UUID | None,
    dry_run: bool,
) -> ConsolidationResult:
    """Move, rename, write values and remove links as planned, recording all of it for undo."""
    if plan.errors:
        raise ValueError(f"the plan has {len(plan.errors)} errors: " + "; ".join(plan.errors[:5]))
    assert plan.family_category_id is not None
    active = session.execute(
        text(
            "select id from category_consolidation "
            "where family_category_id = :family and undone_at is null"
        ),
        {"family": plan.family_category_id},
    ).scalar_one_or_none()
    if active is not None:
        raise ValueError(
            f"family {plan.mapping.family} already has consolidation {active}; undo it first"
        )
    summary = plan.summary()
    if dry_run:
        return ConsolidationResult(None, summary)

    with session.begin_nested():
        consolidation_id = session.execute(
            text(
                "insert into category_consolidation "
                "  (run_id, family_category_id, source, mapping, summary) "
                "values (:run, :family, :source, cast(:mapping as jsonb), cast(:summary as jsonb)) "
                "returning id"
            ),
            {
                "run": run_id,
                "family": plan.family_category_id,
                "source": source,
                "mapping": json.dumps(plan.mapping.as_json(), ensure_ascii=False),
                "summary": json.dumps(summary, ensure_ascii=False),
            },
        ).scalar_one()
        _insert_many(
            session,
            "insert into category_consolidation_leaf "
            "  (consolidation_id, old_category_id, new_category_id, implied_values) "
            "values (:id, :old, :new, cast(:implied as jsonb))",
            [
                {
                    "id": consolidation_id,
                    "old": leaf.old_category_id,
                    "new": leaf.new_category_id,
                    "implied": json.dumps(dict(leaf.implied), ensure_ascii=False),
                }
                for leaf in plan.leaves
            ],
        )
        _apply_changes(session, consolidation_id, plan)
        _apply_values(session, consolidation_id, plan)
        _apply_links(session, consolidation_id, plan)
        judged = {c.canonical_id for c in plan.changes if c.arrived} | set(plan.moved)
        touched = judged | _canonicals_of(session, {w.product_id for w in plan.writes})
        _refresh(session, touched)

    return ConsolidationResult(consolidation_id, summary)


def undo_consolidation(session: Session, consolidation_id: int) -> UndoConsolidationResult:
    """Put back every canonical, product value and link the consolidation changed.

    Refuses when a later merge, split or regroup works on the consolidated canonicals (undo it
    first), when one of them changed leaf or variant since, or when another canonical took the
    name and variant one of them had in its old leaf. A value something else rewrote since is
    left as it is and counted as kept.
    """
    row = session.execute(
        text("select created_at, undone_at from category_consolidation where id = :id"),
        {"id": consolidation_id},
    ).one_or_none()
    if row is None:
        raise ValueError(f"consolidation {consolidation_id} does not exist")
    if row.undone_at is not None:
        return UndoConsolidationResult(consolidation_id, 0, 0, 0, 0)

    records = session.execute(
        text(
            "select r.canonical_id, r.old_category_id, r.new_category_id, r.old_variant_key, "
            "  r.new_variant_key, c.name, c.category_id, c.variant_key "
            "from category_consolidation_canonical r "
            "join canonical_product c on c.id = r.canonical_id "
            "where r.consolidation_id = :id order by r.canonical_id"
        ),
        {"id": consolidation_id},
    ).all()
    touched = [record.canonical_id for record in records]
    _refuse_if_overtaken(session, consolidation_id, row.created_at, touched)
    for record in records:
        if (record.category_id, record.variant_key) != (
            record.new_category_id,
            record.new_variant_key,
        ):
            raise ValueError(
                f"canonical {record.canonical_id} changed leaf or variant after consolidation "
                f"{consolidation_id}; put it back before undoing"
            )
        clash = session.execute(
            text(
                "select id from canonical_product where category_id = :category "
                "and name = :name and variant_key = :variant and id <> all(:touched) limit 1"
            ),
            {
                "category": record.old_category_id,
                "name": record.name,
                "variant": record.old_variant_key,
                "touched": touched,
            },
        ).scalar_one_or_none()
        if clash is not None:
            raise ValueError(
                f"canonical {clash} now holds the name and variant of canonical "
                f"{record.canonical_id} in its old leaf; rename it before undoing "
                f"consolidation {consolidation_id}"
            )

    with session.begin_nested():
        # Two steps, so no canonical ever meets another's name and variant on the way back: a
        # unique constraint is checked row by row.
        session.execute(
            text(
                "update canonical_product set variant_key = 'consolidation-undo:' || id "
                "where id = any(:ids)"
            ),
            {"ids": touched},
        )
        restored = session.execute(
            text(
                "update canonical_product c set category_id = r.old_category_id, "
                "  variant_key = r.old_variant_key "
                "from category_consolidation_canonical r "
                "where r.consolidation_id = :id and c.id = r.canonical_id"
            ),
            {"id": consolidation_id},
        ).rowcount

        recorded = _value_records(session, consolidation_id)
        products = set(recorded)
        written = len(recorded)
        deleted = session.execute(_UNDO_NEW_VALUES, {"id": consolidation_id}).rowcount
        reverted = session.execute(_UNDO_REPLACED_VALUES, {"id": consolidation_id}).rowcount
        links = session.execute(_UNDO_LINKS, {"id": consolidation_id}).rowcount
        session.execute(
            text("update category_consolidation set undone_at = now() where id = :id"),
            {"id": consolidation_id},
        )
        _refresh(session, set(touched) | _canonicals_of(session, products))

    return UndoConsolidationResult(
        consolidation_id=consolidation_id,
        canonicals_restored=restored,
        values_restored=deleted + reverted,
        values_kept=written - deleted - reverted,
        links_restored=links,
    )


# --- planning helpers -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Characteristic:
    id: int
    schema_version: int
    values: frozenset[str]


def _family_characteristics(session: Session, family_id: int) -> dict[str, _Characteristic]:
    rows = session.execute(
        text(
            "select ch.id, ch.key, ch.schema_version, "
            "  coalesce(array_agg(v.key) filter (where v.key is not null), '{}') as value_keys "
            "from characteristic ch "
            "left join characteristic_value v on v.characteristic_id = ch.id "
            "where ch.family_category_id = :family "
            "group by ch.id, ch.key, ch.schema_version"
        ),
        {"family": family_id},
    ).all()
    return {
        row.key: _Characteristic(row.id, row.schema_version, frozenset(row.value_keys))
        for row in rows
    }


def _unknown_values(
    label: str,
    implied: tuple[tuple[str, str], ...],
    characteristics: dict[str, _Characteristic],
) -> list[str]:
    """Errors for implied pairs the family's schema does not have."""
    errors = []
    for characteristic, value in implied:
        known = characteristics.get(characteristic)
        if known is None:
            errors.append(f"{label}: {characteristic} is not a characteristic of the family")
        elif value not in known.values:
            errors.append(f"{label}: {value} is not a value of {characteristic}")
    return errors


def _plan_changes(
    canonicals: list[Any], final_category: dict[int, int], arrived: set[int]
) -> tuple[tuple[CanonicalChange, ...], list[tuple[int, str, str, list[int]]]]:
    """Moves to the new types, and the renames that keep `(leaf, name, variant)` unique there."""
    meeting: dict[tuple[int, str, str], list[Any]] = defaultdict(list)
    for row in canonicals:
        meeting[(final_category[row.id], row.name, row.variant_key)].append(row)

    renamed: set[int] = set()
    collisions: list[tuple[int, str, str, list[int]]] = []
    for (category_id, name, variant), rows in sorted(meeting.items()):
        if len(rows) < 2:
            continue
        live = [row for row in rows if row.merged_into is None]
        if len(live) > 1:
            collisions.append((category_id, name, variant, sorted(row.id for row in live)))
            continue
        # The live canonical keeps its variant; with none live, the lowest id keeps it.
        keeper = live[0] if live else min(rows, key=lambda row: row.id)
        renamed.update(row.id for row in rows if row is not keeper)

    changes = []
    for row in canonicals:
        final = final_category[row.id]
        variant = (
            RENAMED_VARIANT.format(canonical_id=row.id) if row.id in renamed else row.variant_key
        )
        if final != row.category_id or variant != row.variant_key or row.id in arrived:
            changes.append(
                CanonicalChange(
                    row.id,
                    row.category_id,
                    final,
                    row.variant_key,
                    variant,
                    arrived=row.id in arrived,
                )
            )
    return tuple(changes), collisions


def _plan_links(
    session: Session,
    destination: dict[int, int],
    receiving: set[int],
    final_category: dict[int, int],
    key_of: dict[int, str],
) -> tuple[tuple[LinkRow, ...], tuple[tuple[int, str], ...]]:
    """Links into an old leaf (or into the type a canonical ends in) go; links across types stay."""
    rows = session.execute(
        text(
            "select canonical_id, category_id, accepted, source, model, batch, created_at "
            "from canonical_category_link where category_id = any(:ids) "
            "order by canonical_id, category_id"
        ),
        {"ids": sorted(set(destination) | receiving)},
    ).all()
    removed: list[LinkRow] = []
    crossing: list[tuple[int, str]] = []
    for row in rows:
        link = LinkRow(
            row.canonical_id,
            row.category_id,
            row.accepted,
            row.source,
            row.model,
            row.batch,
            row.created_at,
        )
        if (
            row.category_id in destination
            or final_category.get(row.canonical_id) == row.category_id
        ):
            removed.append(link)
        elif row.accepted:
            crossing.append((row.canonical_id, key_of[row.category_id]))
    return tuple(removed), tuple(crossing)


#: Values that state nothing but that the product is of the family («sin especificar»): the
#: leaf's implied value replaces them as it replaces an `unknown`, and the undo puts them back
#: (the author's rule of 2026-12-15). Any other stated value is a conflict.
_UNSPECIFIED = frozenset({"sin_especificar", "no_especificado", "no_especificada"})


def _unspecified(value_key: str | None) -> bool:
    """Whether a stated value only says the product's value was not specified."""
    return value_key is not None and (
        value_key in _UNSPECIFIED or value_key.endswith("_sin_especificar")
    )


def _plan_values(
    session: Session,
    chosen: dict[int, dict[str, tuple[str, int]]],
    characteristics: dict[str, _Characteristic],
    key_of: dict[int, str],
    resolved: frozenset[tuple[int, str]] = frozenset(),
) -> tuple[tuple[ValueWrite, ...], int, tuple[ValueConflict, ...]]:
    """What each product of a canonical with implied values gets, keeps or conflicts on."""
    if not chosen:
        return (), 0, ()
    products = session.execute(
        text(
            "select id, canonical_id from chain_product where canonical_id = any(:ids) order by id"
        ),
        {"ids": sorted(chosen)},
    ).all()
    characteristic_ids = sorted(
        {characteristics[key].id for values in chosen.values() for key in values}
    )
    existing = {
        (row.chain_product_id, row.characteristic_id): row
        for row in session.execute(
            text(
                "select chain_product_id, characteristic_id, status, value_key, source, models, "
                "  schema_version, entry_run_id, created_at "
                "from product_characteristic "
                "where chain_product_id = any(:products) and characteristic_id = any(:ids)"
            ),
            {"products": [product.id for product in products], "ids": characteristic_ids},
        )
    }

    writes: list[ValueWrite] = []
    conflicts: list[ValueConflict] = []
    already = 0
    for product in products:
        for key, (value, via) in sorted(chosen[product.canonical_id].items()):
            characteristic = characteristics[key]
            row = existing.get((product.id, characteristic.id))
            if row is None:
                writes.append(ValueWrite(product.id, characteristic.id, value, via, None))
            elif (
                row.status == "unknown"
                or (row.status == "value" and _unspecified(row.value_key))
                or ((product.id, key) in resolved and row.value_key != value)
            ):
                prior = PriorValue(
                    row.status,
                    row.value_key,
                    row.source,
                    tuple(row.models),
                    row.schema_version,
                    row.entry_run_id,
                    row.created_at,
                )
                writes.append(ValueWrite(product.id, characteristic.id, value, via, prior))
            elif row.status == "value" and row.value_key == value:
                already += 1
            else:
                conflicts.append(
                    ValueConflict(
                        product.id,
                        product.canonical_id,
                        key,
                        value,
                        key_of[via],
                        row.value_key if row.status == "value" else row.status,
                    )
                )
    return tuple(writes), already, tuple(conflicts)


def _plan_fill(
    session: Session,
    family: str,
    canonicals: list[Any],
    final_category: dict[int, int],
    chosen: dict[int, dict[str, tuple[str, int]]],
    key_of: dict[int, str],
) -> tuple[ValueWrite, ...]:
    """Values for the characteristics of a type that a product of it has no row for.

    A type applies the characteristics of every leaf it gathers, so a product from a leaf one of
    them did not list has no row for it, and its canonical's ordinary verdict turns unknown. Its
    name tells what the rules can read; otherwise it is `not_applicable`, which is what its old
    leaf said by not listing the characteristic, so the verdict stays the leaf's. The value a
    silent name gets is not used: `espresso` fits a capsule, not ground coffee.
    """
    schema = schema_from_db(session, [family]).families.get(family)
    if schema is None:
        return ()
    live = [row for row in canonicals if row.merged_into is None]
    products = session.execute(
        text(
            "select id, canonical_id, name from chain_product "
            "where canonical_id = any(:ids) and is_active order by id"
        ),
        {"ids": [row.id for row in live]},
    ).all()
    if not products:
        return ()
    ids = {characteristic.key: characteristic for characteristic in schema.characteristics}
    stated = {
        (row.chain_product_id, row.characteristic_id)
        for row in session.execute(
            text(
                "select pc.chain_product_id, pc.characteristic_id from product_characteristic pc "
                "join characteristic ch on ch.id = pc.characteristic_id "
                "join category f on f.id = ch.family_category_id and f.key = :family "
                "where pc.chain_product_id = any(:products)"
            ),
            {"family": family, "products": [product.id for product in products]},
        )
    }
    db_ids = dict(
        session.execute(
            text(
                "select ch.key, ch.id from characteristic ch "
                "join category f on f.id = ch.family_category_id and f.key = :family"
            ),
            {"family": family},
        ).all()
    )
    leaf_of = {row.id: row.category_id for row in live}
    writes: list[ValueWrite] = []
    for product in products:
        type_key = key_of[final_category[product.canonical_id]]
        implied = chosen.get(product.canonical_id, {})
        read = None
        for characteristic in schema.for_leaf(type_key):
            characteristic_id = db_ids.get(characteristic.key)
            if (
                characteristic_id is None
                or characteristic.key in implied
                or (product.id, characteristic_id) in stated
            ):
                continue
            if read is None:
                read = extract_by_rules(product.name, type_key, schema)
            value = read[characteristic.key].value if characteristic.key in read else None
            if value is not None and ids[characteristic.key].value(value) is None:
                continue
            writes.append(
                ValueWrite(
                    product.id,
                    characteristic_id,
                    value,
                    leaf_of[product.canonical_id],
                    None,
                    filled=True,
                )
            )
    return tuple(writes)


# --- writing helpers --------------------------------------------------------------------------


def _insert_many(session: Session, statement: str, rows: list[dict[str, Any]]) -> None:
    if rows:
        session.execute(text(statement), rows)


def _apply_changes(session: Session, consolidation_id: int, plan: ConsolidationPlan) -> None:
    _insert_many(
        session,
        "insert into category_consolidation_canonical "
        "  (consolidation_id, canonical_id, old_category_id, new_category_id, old_variant_key, "
        "   new_variant_key, arrived) "
        "values (:id, :canonical, :old_category, :new_category, :old_variant, :new_variant, "
        "  :arrived)",
        [
            {
                "id": consolidation_id,
                "canonical": change.canonical_id,
                "old_category": change.old_category_id,
                "new_category": change.new_category_id,
                "old_variant": change.old_variant_key,
                "new_variant": change.new_variant_key,
                "arrived": change.arrived,
            }
            for change in plan.changes
        ],
    )
    # Renames first, in place, then the moves: the new types only ever gain canonicals, and the
    # plan proved the final state unique, so no row meets a twin on the way.
    renamed = session.execute(
        text(
            "update canonical_product c set variant_key = r.new_variant_key "
            "from category_consolidation_canonical r "
            "where r.consolidation_id = :id and c.id = r.canonical_id "
            "  and r.old_variant_key <> r.new_variant_key "
            "  and c.variant_key = r.old_variant_key and c.category_id = r.old_category_id"
        ),
        {"id": consolidation_id},
    ).rowcount
    moved = session.execute(
        text(
            "update canonical_product c set category_id = r.new_category_id "
            "from category_consolidation_canonical r "
            "where r.consolidation_id = :id and c.id = r.canonical_id "
            "  and r.old_category_id <> r.new_category_id and c.category_id = r.old_category_id"
        ),
        {"id": consolidation_id},
    ).rowcount
    if renamed != len(plan.renamed) or moved != len(plan.moved):
        raise ValueError("the catalog changed after the plan was made; plan again")


def _apply_values(session: Session, consolidation_id: int, plan: ConsolidationPlan) -> None:
    _insert_many(
        session,
        "insert into category_consolidation_value "
        "  (consolidation_id, chain_product_id, characteristic_id, value_key, status, "
        "   via_category_id, old_status, old_value_key, old_source, old_models, "
        "   old_schema_version, old_entry_run_id, old_created_at) "
        "values (:id, :product, :characteristic, :value, :new_status, :via, :status, "
        "  :old_value, :source, :models, :version, :entry_run, :created_at)",
        [
            {
                "id": consolidation_id,
                "product": write.product_id,
                "characteristic": write.characteristic_id,
                "value": write.value_key,
                "new_status": "value" if write.value_key is not None else "not_applicable",
                "via": write.via_category_id,
                "status": write.prior.status if write.prior else None,
                "old_value": write.prior.value_key if write.prior else None,
                "source": write.prior.source if write.prior else None,
                "models": list(write.prior.models) if write.prior else None,
                "version": write.prior.schema_version if write.prior else None,
                "entry_run": write.prior.entry_run_id if write.prior else None,
                "created_at": write.prior.created_at if write.prior else None,
            }
            for write in plan.writes
        ],
    )
    written = session.execute(_WRITE_NEW_VALUES, {"id": consolidation_id}).rowcount
    written += session.execute(_REPLACE_VALUES, {"id": consolidation_id}).rowcount
    if written != len(plan.writes):
        raise ValueError("product values changed after the plan was made; plan again")


def _apply_links(session: Session, consolidation_id: int, plan: ConsolidationPlan) -> None:
    _insert_many(
        session,
        "insert into category_consolidation_link "
        "  (consolidation_id, canonical_id, category_id, accepted, source, model, batch, "
        "   created_at) "
        "values (:id, :canonical, :category, :accepted, :source, :model, :batch, :created_at)",
        [
            {
                "id": consolidation_id,
                "canonical": link.canonical_id,
                "category": link.category_id,
                "accepted": link.accepted,
                "source": link.source,
                "model": link.model,
                "batch": link.batch,
                "created_at": link.created_at,
            }
            for link in plan.links
        ],
    )
    session.execute(
        text(
            "delete from canonical_category_link l using category_consolidation_link r "
            "where r.consolidation_id = :id and l.canonical_id = r.canonical_id "
            "  and l.category_id = r.category_id"
        ),
        {"id": consolidation_id},
    )


def _canonicals_of(session: Session, product_ids: set[int]) -> set[int]:
    if not product_ids:
        return set()
    return set(
        session.execute(
            text(
                "select distinct canonical_id from chain_product "
                "where id = any(:ids) and canonical_id is not null"
            ),
            {"ids": sorted(product_ids)},
        ).scalars()
    )


def _value_records(session: Session, consolidation_id: int) -> list[int]:
    return list(
        session.execute(
            text(
                "select chain_product_id from category_consolidation_value "
                "where consolidation_id = :id"
            ),
            {"id": consolidation_id},
        ).scalars()
    )


def _refresh(session: Session, canonical_ids: set[int]) -> None:
    """Facets and the ordinary verdict follow the values and the leaf (decisions 0031, 0035)."""
    if canonical_ids:
        refresh_canonical_facets(session, canonical_ids)
        refresh_canonical_ordinary(session, canonical_ids)


def _refuse_if_overtaken(
    session: Session, consolidation_id: int, created_at: object, touched: list[int]
) -> None:
    """Reject an undo when a later merge, split or regroup works on the consolidated canonicals."""
    if not touched:
        return
    later = session.execute(
        text(
            "select 'merge ' || m.id from canonical_merge m "
            "where m.undone_at is null and m.created_at > :at and ("
            "  m.target_canonical_id = any(:ids) "
            "  or exists (select 1 from jsonb_array_elements(m.sources) source "
            "             where (source ->> 'canonical_id')::bigint = any(:ids))) "
            "union all "
            "select 'split ' || s.id from canonical_split s "
            "where s.undone_at is null and s.created_at > :at "
            "  and s.source_canonical_id = any(:ids) "
            "union all "
            "select 'regroup ' || r.id from canonical_regroup r "
            "where r.undone_at is null and r.created_at > :at and ("
            "  exists (select 1 from canonical_regroup_move m where m.regroup_id = r.id "
            "          and (m.from_canonical_id = any(:ids) or m.to_canonical_id = any(:ids))) "
            "  or exists (select 1 from canonical_regroup_canonical c where c.regroup_id = r.id "
            "             and c.canonical_id = any(:ids))) "
            "limit 1"
        ),
        {"at": created_at, "ids": touched},
    ).scalar_one_or_none()
    if later is not None:
        raise ValueError(
            f"{later} was applied after consolidation {consolidation_id}; undo it first"
        )


#: The categories of a family's subtree: whether each has children and holds canonicals.
_SUBTREE = text(
    """
    with recursive subtree as (
        select id, key from category where id = :family
        union all
        select c.id, c.key from category c join subtree s on c.parent_id = s.id
    )
    select s.id, s.key,
           exists (select 1 from category k where k.parent_id = s.id) as has_children,
           exists (select 1 from canonical_product cp where cp.category_id = s.id) as holds
    from subtree s
    """
)

#: The recorded values go on the products: a new row, or over an `unknown` one only.
_WRITE_NEW_VALUES = text(
    """
    insert into product_characteristic
        (chain_product_id, characteristic_id, value_key, status, source, models, schema_version,
         consolidation_id)
    select v.chain_product_id, v.characteristic_id, v.value_key, v.status, 'leaf_migration',
           '{}', ch.schema_version, v.consolidation_id
    from category_consolidation_value v
    join characteristic ch on ch.id = v.characteristic_id
    where v.consolidation_id = :id and v.old_status is null
    on conflict (chain_product_id, characteristic_id) do nothing
    """
)

#: The rows the plan replaces (unknown, unspecified or resolved by a review), only while they
#: still are what the plan saw, so a value stated since is never lost.
_REPLACE_VALUES = text(
    """
    update product_characteristic pc set
        value_key = v.value_key, status = v.status, source = 'leaf_migration', models = '{}',
        schema_version = ch.schema_version, consolidation_id = v.consolidation_id,
        entry_run_id = null, created_at = now()
    from category_consolidation_value v
    join characteristic ch on ch.id = v.characteristic_id
    where v.consolidation_id = :id and v.old_status is not null
      and pc.chain_product_id = v.chain_product_id and pc.characteristic_id = v.characteristic_id
      and pc.status = v.old_status and pc.value_key is not distinct from v.old_value_key
      and pc.source = v.old_source
    """
)

#: Values the consolidation added where the product had no row, still as it wrote them.
_UNDO_NEW_VALUES = text(
    """
    delete from product_characteristic pc
    using category_consolidation_value v
    where v.consolidation_id = :id and v.old_status is null
      and pc.chain_product_id = v.chain_product_id and pc.characteristic_id = v.characteristic_id
      and pc.source = 'leaf_migration' and pc.consolidation_id = :id
    """
)

#: Values the consolidation wrote over an existing row, back to that row.
_UNDO_REPLACED_VALUES = text(
    """
    update product_characteristic pc set
        status = v.old_status, value_key = v.old_value_key, source = v.old_source,
        models = v.old_models, schema_version = v.old_schema_version,
        entry_run_id = v.old_entry_run_id, created_at = v.old_created_at, consolidation_id = null
    from category_consolidation_value v
    where v.consolidation_id = :id and v.old_status is not null
      and pc.chain_product_id = v.chain_product_id and pc.characteristic_id = v.characteristic_id
      and pc.source = 'leaf_migration' and pc.consolidation_id = :id
    """
)

#: The removed links come back, unless the same pair was judged again since.
_UNDO_LINKS = text(
    """
    insert into canonical_category_link
        (canonical_id, category_id, accepted, source, model, batch, created_at)
    select canonical_id, category_id, accepted, source, model, batch, created_at
    from category_consolidation_link
    where consolidation_id = :id
    on conflict (canonical_id, category_id) do nothing
    """
)
