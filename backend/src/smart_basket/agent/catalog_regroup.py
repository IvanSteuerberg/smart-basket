"""Apply a verified product grouping as a reversible canonical regroup (I21 E7).

A batch process outside the app groups the products of the chains into groups of "same product"
and a person or a model verifies them. `plan_regroup` decides, without writing, which canonical
each group reuses (or creates), which group products change canonical and which canonicals are
left empty; `apply_regroup` records the moves and the canonical changes so `undo_regroup` can put
everything back exactly as it was. It is the mirror of `catalog_merge`: it moves loose products
instead of whole source canonicals, and it remembers every move.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.comparable import sync_comparable_sizes


@dataclass(frozen=True, slots=True)
class RegroupGroup:
    """One generic product of the grouping file: the products that are the same product."""

    product_ids: tuple[int, ...]
    name: str
    fiche: str = ""
    #: Key of the leaf the group belongs in; empty keeps the leaf of most of its products.
    category_key: str = ""
    #: Canonical this group keeps whatever its size: when a card is split, the part that stays
    #: keeps the card shopping lists point at even if the part set apart is larger.
    keep_canonical_id: int | None = None


@dataclass(frozen=True, slots=True)
class PlannedGroup:
    index: int  # position in the grouping file, kept for the report
    product_ids: tuple[int, ...]
    name: str
    target_canonical_id: int | None  # None when the canonical is created
    create: bool
    category_id: int
    base_unit: str
    #: `(product_id, from_canonical_id)` of the products that change canonical.
    moves: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class RegroupPlan:
    groups: tuple[PlannedGroup, ...]
    #: Canonical left without active products -> canonical its `merged_into` will point at.
    retire: dict[int, int]
    #: `(group index, reason)` of the groups that are not applied.
    rejected: tuple[tuple[int, str], ...]
    #: Canonical left without active products whose products went mostly to a canonical the
    #: plan creates -> index of that group; `apply_regroup` resolves it once it exists.
    retire_to_created: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RegroupResult:
    regroup_id: int | None  # None on dry run
    moved_products: int
    created: tuple[int, ...]
    updated: tuple[int, ...]
    retired: tuple[int, ...]
    rejected: tuple[tuple[int, str], ...]


@dataclass(frozen=True, slots=True)
class UndoRegroupResult:
    regroup_id: int
    products_returned: int
    canonicals_restored: tuple[int, ...]


def load_grouping(path: Path) -> list[RegroupGroup]:
    """Read and validate a grouping file (`{"groups": [{"product_ids", "name", "fiche"}]}`).

    A group may carry `category_key`, the leaf it belongs in when that is not the leaf of most
    of its products, and `keep_canonical_id`, the canonical it keeps whatever its size.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ValueError(f"{path}: expected an object with a `groups` list")
    seen: dict[int, int] = {}
    kept: dict[int, int] = {}
    groups: list[RegroupGroup] = []
    for index, entry in enumerate(data["groups"]):
        if not isinstance(entry, dict):
            raise ValueError(f"group {index} is not an object")
        raw_ids = entry.get("product_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError(f"group {index} is empty")
        product_ids: list[int] = []
        for value in raw_ids:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"group {index} has an invalid product id: {value!r}")
            if value in seen:
                raise ValueError(f"product {value} appears in groups {seen[value]} and {index}")
            seen[value] = index
            product_ids.append(value)
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"group {index} has no name")
        fiche = entry.get("fiche", "")
        if not isinstance(fiche, str):
            raise ValueError(f"group {index} has an invalid fiche")
        category_key = entry.get("category_key", "")
        if not isinstance(category_key, str):
            raise ValueError(f"group {index} has an invalid category_key")
        keep = entry.get("keep_canonical_id")
        if keep is not None and (isinstance(keep, bool) or not isinstance(keep, int) or keep <= 0):
            raise ValueError(f"group {index} has an invalid keep_canonical_id: {keep!r}")
        if keep is not None and keep in kept:
            raise ValueError(f"canonical {keep} is kept by groups {kept[keep]} and {index}")
        if keep is not None:
            kept[keep] = index
        groups.append(RegroupGroup(tuple(product_ids), name, fiche, category_key.strip(), keep))
    return groups


def plan_regroup(session: Session, groups: list[RegroupGroup]) -> RegroupPlan:
    """Decide the target, category, unit and moves of every group; read only."""
    if not groups:
        return RegroupPlan(groups=(), retire={}, rejected=())

    product_ids = sorted({product_id for group in groups for product_id in group.product_ids})
    products = {
        row.id: row
        for row in session.execute(
            text(
                "select id, canonical_id, coalesce(stated_unit, base_unit) as base_unit, is_active "
                "from chain_product where id = any(:ids)"
            ),
            {"ids": product_ids},
        ).all()
    }

    wanted_keys = sorted({group.category_key for group in groups if group.category_key})
    leaves: dict[str, int] = {}
    if wanted_keys:
        leaves = {
            row.key: row.id
            for row in session.execute(
                text(
                    "select c.key, c.id from category c where c.key = any(:keys) "
                    "and c.base_unit is not null "
                    "and not exists (select 1 from category child where child.parent_id = c.id)"
                ),
                {"keys": wanted_keys},
            ).all()
        }

    rejected: list[tuple[int, str]] = []
    #: Index, usable `(product_id, canonical_id)` pairs and the group's unit.
    usable_groups: list[tuple[int, RegroupGroup, list[tuple[int, int]], str | None]] = []
    for index, group in enumerate(groups):
        if group.category_key and group.category_key not in leaves:
            rejected.append((index, "unknown leaf"))
            continue
        usable: list[tuple[int, int]] = []
        units: Counter[str] = Counter()
        for product_id in group.product_ids:
            product = products.get(product_id)
            if product is None or not product.is_active or product.canonical_id is None:
                continue  # a product gone, inactive or unmatched is not moved
            if product.base_unit is not None:
                units[product.base_unit] += 1
            usable.append((product_id, product.canonical_id))
        if not usable:
            rejected.append((index, "no active products"))
            continue
        # Chains state the same product by weight, volume or count (decision 0029): the unit
        # never keeps a group apart. The size synchronization settles the unit after the moves.
        unit = min(units, key=lambda value: (-units[value], value)) if units else None
        usable_groups.append((index, group, usable, unit))

    canonical_ids = sorted(
        {canonical_id for _, _, usable, _ in usable_groups for _, canonical_id in usable}
    )
    canonicals = {
        row.id: row
        for row in session.execute(
            text(
                "select id, category_id, base_unit, merged_into "
                "from canonical_product where id = any(:ids)"
            ),
            {"ids": canonical_ids},
        ).all()
    }

    # Groups that keep a named canonical choose first, then the largest; ties by their position
    # in the file.
    taken: set[int] = set()
    planned: list[PlannedGroup] = []
    for index, group, usable, unit in sorted(
        usable_groups,
        key=lambda item: (item[1].keep_canonical_id is None, -len(item[2]), item[0]),
    ):
        counts = Counter(canonical_id for _, canonical_id in usable)
        free = {
            canonical_id: count
            for canonical_id, count in counts.items()
            if canonical_id not in taken and canonicals[canonical_id].merged_into is None
        }
        keep = group.keep_canonical_id
        if keep is not None and keep not in free:
            # Never fall back to another canonical: that is the rename the pin is there to avoid.
            rejected.append((index, "kept canonical not available"))
            continue
        category_source = min(
            counts, key=lambda canonical_id: (-counts[canonical_id], canonical_id)
        )
        category_id = leaves.get(group.category_key) or canonicals[category_source].category_id
        if keep is not None:
            target = keep
            taken.add(target)
            create = False
            moves = tuple(
                (product_id, from_canonical_id)
                for product_id, from_canonical_id in sorted(usable)
                if from_canonical_id != target
            )
        elif free:
            target = min(free, key=lambda canonical_id: (-free[canonical_id], canonical_id))
            taken.add(target)
            create = False
            moves = tuple(
                (product_id, from_canonical_id)
                for product_id, from_canonical_id in sorted(usable)
                if from_canonical_id != target
            )
        else:
            target = None
            create = True
            moves = tuple(sorted(usable))
        planned.append(
            PlannedGroup(
                index=index,
                product_ids=group.product_ids,
                name=group.name,
                target_canonical_id=target,
                create=create,
                category_id=category_id,
                base_unit=unit or canonicals[category_source].base_unit,
                moves=moves,
            )
        )

    planned.sort(key=lambda group: group.index)
    retire, retire_to_created = _plan_retire(session, planned, canonicals, taken)
    return RegroupPlan(
        groups=tuple(planned),
        retire=retire,
        rejected=tuple(sorted(rejected)),
        retire_to_created=retire_to_created,
    )


def apply_regroup(
    session: Session,
    plan: RegroupPlan,
    *,
    source: str,
    run_id: UUID | None,
    dry_run: bool,
) -> RegroupResult:
    """Create, rename, move and retire as the plan says, recording everything for undo."""
    moved_products = sum(len(group.moves) for group in plan.groups)
    if dry_run:
        # Placeholders for the canonicals a real run would create, so both report the same counts.
        would_create = tuple(-(group.index + 1) for group in plan.groups if group.create)
        return RegroupResult(
            regroup_id=None,
            moved_products=moved_products,
            created=would_create,
            updated=_would_update(session, plan),
            retired=tuple(sorted(set(plan.retire) | set(plan.retire_to_created))),
            rejected=plan.rejected,
        )

    created: list[int] = []
    group_targets: dict[int, int] = {}
    updated: list[int] = []
    retired: list[int] = []
    moved = 0
    with session.begin_nested():
        regroup_id = session.execute(
            text(
                "insert into canonical_regroup (run_id, source) values (:run, :source) returning id"
            ),
            {"run": run_id, "source": source},
        ).scalar_one()

        for group in plan.groups:
            target = _apply_group(session, regroup_id, group, created, updated)
            group_targets[group.index] = target
            for product_id, from_canonical_id in group.moves:
                changed = session.execute(
                    text(
                        "update chain_product set canonical_id = :to "
                        "where id = :id and canonical_id = :from returning id"
                    ),
                    {"to": target, "id": product_id, "from": from_canonical_id},
                ).scalar_one_or_none()
                if changed is None:
                    continue
                moved += 1
                session.execute(
                    text(
                        "insert into canonical_regroup_move "
                        "  (regroup_id, chain_product_id, from_canonical_id, to_canonical_id) "
                        "values (:regroup, :product, :from, :to)"
                    ),
                    {
                        "regroup": regroup_id,
                        "product": product_id,
                        "from": from_canonical_id,
                        "to": target,
                    },
                )

        retirements = dict(plan.retire)
        retirements.update(
            (canonical_id, group_targets[index])
            for canonical_id, index in plan.retire_to_created.items()
            if index in group_targets
        )
        for canonical_id, destination in sorted(retirements.items()):
            previous = session.execute(
                text(
                    "select name, category_id, variant_key, merged_into "
                    "from canonical_product where id = :id"
                ),
                {"id": canonical_id},
            ).one()
            closed = session.execute(
                text(
                    "update canonical_product set merged_into = :destination "
                    "where id = :id and merged_into is null returning id"
                ),
                {"destination": destination, "id": canonical_id},
            ).scalar_one_or_none()
            if closed is None:
                continue
            session.execute(
                text(
                    "insert into canonical_regroup_canonical "
                    "  (regroup_id, canonical_id, action, old_name, old_category_id, "
                    "   old_variant_key, old_merged_into) "
                    "values (:regroup, :canonical, 'retired', :name, :category, :variant, :merged)"
                ),
                {
                    "regroup": regroup_id,
                    "canonical": canonical_id,
                    "name": previous.name,
                    "category": previous.category_id,
                    "variant": previous.variant_key,
                    "merged": previous.merged_into,
                },
            )
            retired.append(canonical_id)

        summary = {
            "moved_products": moved,
            "created": sorted(created),
            "updated": sorted(updated),
            "retired": sorted(retired),
            "rejected": [list(item) for item in plan.rejected],
        }
        session.execute(
            text("update canonical_regroup set summary = cast(:summary as jsonb) where id = :id"),
            {"summary": json.dumps(summary, ensure_ascii=False), "id": regroup_id},
        )
        # The unit of a canonical follows its products, which have just moved, and each
        # product is compared in the unit of the canonical it is in now.
        sync_comparable_sizes(session)

    return RegroupResult(
        regroup_id=regroup_id,
        moved_products=moved,
        created=tuple(sorted(created)),
        updated=tuple(sorted(updated)),
        retired=tuple(sorted(retired)),
        rejected=plan.rejected,
    )


def undo_regroup(session: Session, regroup_id: int) -> UndoRegroupResult:
    """Return every moved product to its canonical and restore the regrouped canonicals."""
    row = session.execute(
        text("select created_at, undone_at from canonical_regroup where id = :id"),
        {"id": regroup_id},
    ).one_or_none()
    if row is None:
        raise ValueError(f"regroup {regroup_id} does not exist")
    if row.undone_at is not None:
        return UndoRegroupResult(regroup_id, 0, ())

    records = session.execute(
        text(
            "select canonical_id, action, old_name, old_category_id, old_variant_key, "
            "  old_merged_into "
            "from canonical_regroup_canonical where regroup_id = :id"
        ),
        {"id": regroup_id},
    ).all()
    targets = session.execute(
        text("select distinct to_canonical_id from canonical_regroup_move where regroup_id = :id"),
        {"id": regroup_id},
    ).scalars()
    sources = session.execute(
        text(
            "select distinct from_canonical_id from canonical_regroup_move where regroup_id = :id"
        ),
        {"id": regroup_id},
    ).scalars()
    touched = sorted({record.canonical_id for record in records} | set(targets) | set(sources))
    _refuse_if_overtaken(session, regroup_id, row.created_at, touched)

    returned = 0
    restored: list[int] = []
    with session.begin_nested():
        for move in session.execute(
            text(
                "select chain_product_id, from_canonical_id, to_canonical_id "
                "from canonical_regroup_move where regroup_id = :id order by chain_product_id"
            ),
            {"id": regroup_id},
        ).all():
            returned += len(
                session.execute(
                    text(
                        "update chain_product set canonical_id = :from "
                        "where id = :id and canonical_id = :to returning id"
                    ),
                    {
                        "from": move.from_canonical_id,
                        "id": move.chain_product_id,
                        "to": move.to_canonical_id,
                    },
                )
                .scalars()
                .all()
            )

        for record in records:
            if record.action not in ("updated", "retired"):
                continue
            clash = session.execute(
                text(
                    "select id from canonical_product where category_id = :category "
                    "and name = :name and variant_key = :variant and id <> :id limit 1"
                ),
                {
                    "category": record.old_category_id,
                    "name": record.old_name,
                    "variant": record.old_variant_key,
                    "id": record.canonical_id,
                },
            ).scalar_one_or_none()
            if clash is not None:
                raise ValueError(
                    f"canonical {clash} now holds the old name of canonical "
                    f"{record.canonical_id}; rename it before undoing regroup {regroup_id}"
                )
            session.execute(
                text(
                    "update canonical_product set name = :name, category_id = :category, "
                    "  variant_key = :variant, merged_into = :merged where id = :id"
                ),
                {
                    "name": record.old_name,
                    "category": record.old_category_id,
                    "variant": record.old_variant_key,
                    "merged": record.old_merged_into,
                    "id": record.canonical_id,
                },
            )
            restored.append(record.canonical_id)

        for record in records:
            if record.action != "created":
                continue
            has_products = session.execute(
                text("select exists (select 1 from chain_product where canonical_id = :id)"),
                {"id": record.canonical_id},
            ).scalar_one()
            if has_products:
                continue
            destination = session.execute(
                text(
                    "select from_canonical_id from canonical_regroup_move "
                    "where regroup_id = :regroup and to_canonical_id = :canonical "
                    "group by from_canonical_id order by count(*) desc, from_canonical_id limit 1"
                ),
                {"regroup": regroup_id, "canonical": record.canonical_id},
            ).scalar_one_or_none()
            if destination is None:
                continue
            session.execute(
                text(
                    "update canonical_product set merged_into = :from "
                    "where id = :id and merged_into is null"
                ),
                {"from": destination, "id": record.canonical_id},
            )

        session.execute(
            text("update canonical_regroup set undone_at = now() where id = :id"),
            {"id": regroup_id},
        )
        sync_comparable_sizes(session)

    return UndoRegroupResult(
        regroup_id=regroup_id,
        products_returned=returned,
        canonicals_restored=tuple(sorted(restored)),
    )


def undo_regroup_run(session: Session, run_id: UUID) -> list[UndoRegroupResult]:
    """Undo every regroup of one run, newest first."""
    ids = session.execute(
        text(
            "select id from canonical_regroup "
            "where run_id = :run and undone_at is null order by id desc"
        ),
        {"run": run_id},
    ).scalars()
    return [undo_regroup(session, regroup_id) for regroup_id in list(ids)]


def _plan_retire(
    session: Session,
    planned: list[PlannedGroup],
    canonicals: dict[int, object],
    targets: set[int],
) -> tuple[dict[int, int], dict[int, int]]:
    """Canonicals that lose all their active products, and the group that receives most of them.

    Returns the retirements towards reused canonicals and, apart, those towards a canonical the
    plan creates (by group index), so no emptied canonical stays live to attract new products.
    """
    moved_out: dict[int, list[int]] = defaultdict(list)
    destinations: dict[int, Counter[int]] = defaultdict(Counter)
    by_index = {group.index: group for group in planned}
    for group in planned:
        for product_id, from_canonical_id in group.moves:
            moved_out[from_canonical_id].append(product_id)
            destinations[from_canonical_id][group.index] += 1

    retire: dict[int, int] = {}
    retire_to_created: dict[int, int] = {}
    for canonical_id, product_ids in moved_out.items():
        if canonical_id in targets or canonicals[canonical_id].merged_into is not None:
            continue
        remaining = session.execute(
            text(
                "select count(*) from chain_product "
                "where canonical_id = :id and is_active and id <> all(:moved)"
            ),
            {"id": canonical_id, "moved": product_ids},
        ).scalar_one()
        if remaining:
            continue
        counts = destinations[canonical_id]
        # Ties go to the reused canonical with the lowest id, then to the first created group.
        index = min(
            counts,
            key=lambda index: (
                -counts[index],
                by_index[index].target_canonical_id is None,
                by_index[index].target_canonical_id or 0,
                index,
            ),
        )
        target = by_index[index].target_canonical_id
        if target is None:
            retire_to_created[canonical_id] = index
        else:
            retire[canonical_id] = target
    return retire, retire_to_created


def _apply_group(
    session: Session,
    regroup_id: int,
    group: PlannedGroup,
    created: list[int],
    updated: list[int],
) -> int:
    """Create or reuse the group's canonical (renaming and recategorising it) and return its id."""
    if group.create:
        canonical_id = session.execute(
            text(
                "insert into canonical_product "
                "  (category_id, name, variant_key, base_unit) "
                "values (:category, :name, :variant, :unit) returning id"
            ),
            {
                "category": group.category_id,
                "name": group.name,
                "variant": f"regroup:{regroup_id}:{group.index}",
                "unit": group.base_unit or None,
            },
        ).scalar_one()
        session.execute(
            text(
                "insert into canonical_regroup_canonical (regroup_id, canonical_id, action) "
                "values (:regroup, :canonical, 'created')"
            ),
            {"regroup": regroup_id, "canonical": canonical_id},
        )
        created.append(canonical_id)
        return canonical_id

    assert group.target_canonical_id is not None
    target = group.target_canonical_id
    current = session.execute(
        text("select name, category_id, variant_key from canonical_product where id = :id"),
        {"id": target},
    ).one()
    if current.name == group.name and current.category_id == group.category_id:
        return target

    variant_key = current.variant_key
    collides = session.execute(
        text(
            "select 1 from canonical_product "
            "where category_id = :category and name = :name "
            "  and variant_key is not distinct from :variant and id <> :id"
        ),
        {"category": group.category_id, "name": group.name, "variant": variant_key, "id": target},
    ).first()
    if collides is not None:
        variant_key = f"regroup:{regroup_id}:{group.index}"
    session.execute(
        text(
            "insert into canonical_regroup_canonical "
            "  (regroup_id, canonical_id, action, old_name, old_category_id, old_variant_key) "
            "values (:regroup, :canonical, 'updated', :name, :category, :variant)"
        ),
        {
            "regroup": regroup_id,
            "canonical": target,
            "name": current.name,
            "category": current.category_id,
            "variant": current.variant_key,
        },
    )
    session.execute(
        text(
            "update canonical_product set name = :name, category_id = :category, "
            "  variant_key = :variant where id = :id"
        ),
        {
            "name": group.name,
            "category": group.category_id,
            "variant": variant_key,
            "id": target,
        },
    )
    updated.append(target)
    return target


def _would_update(session: Session, plan: RegroupPlan) -> tuple[int, ...]:
    """Reused targets whose name or category a real run would change."""
    reused = {g.target_canonical_id: g for g in plan.groups if g.target_canonical_id is not None}
    if not reused:
        return ()
    rows = session.execute(
        text("select id, name, category_id from canonical_product where id = any(:ids)"),
        {"ids": sorted(reused)},
    ).all()
    return tuple(
        sorted(
            row.id
            for row in rows
            if row.name != reused[row.id].name or row.category_id != reused[row.id].category_id
        )
    )


def _refuse_if_overtaken(
    session: Session, regroup_id: int, created_at: object, touched: list[int]
) -> None:
    """Reject an undo when a later merge, split or regroup works on this regroup's canonicals."""
    merge = session.execute(
        text(
            "select m.id from canonical_merge m "
            "where m.undone_at is null and m.created_at > :at and ("
            "  m.target_canonical_id = any(:ids) "
            "  or exists (select 1 from jsonb_array_elements(m.sources) source "
            "             where (source ->> 'canonical_id')::bigint = any(:ids))) "
            "order by m.id limit 1"
        ),
        {"at": created_at, "ids": touched},
    ).scalar_one_or_none()
    if merge is not None:
        raise ValueError(
            f"canonical merge {merge} was applied after regroup {regroup_id}; undo it first"
        )
    split = session.execute(
        text(
            "select id from canonical_split where source_canonical_id = any(:ids) "
            "and undone_at is null and created_at > :at order by id limit 1"
        ),
        {"at": created_at, "ids": touched},
    ).scalar_one_or_none()
    if split is not None:
        raise ValueError(
            f"canonical split {split} was applied after regroup {regroup_id}; undo it first"
        )
    later = session.execute(
        text(
            "select r.id from canonical_regroup r "
            "where r.id <> :id and r.undone_at is null and r.created_at > :at and ("
            "  exists (select 1 from canonical_regroup_move m where m.regroup_id = r.id "
            "          and (m.from_canonical_id = any(:ids) or m.to_canonical_id = any(:ids))) "
            "  or exists (select 1 from canonical_regroup_canonical c where c.regroup_id = r.id "
            "             and c.canonical_id = any(:ids))) "
            "order by r.id limit 1"
        ),
        {"id": regroup_id, "at": created_at, "ids": touched},
    ).scalar_one_or_none()
    if later is not None:
        raise ValueError(f"regroup {later} was applied after regroup {regroup_id}; undo it first")
