"""Split broad canonicals that mix incomparable products into narrower children (I20).

A canonical is broad when the products it gathers use several units (`kg`, `l`, `ud`, or none)
or show a wide price-per-unit spread (p90/p10 above `PRICE_SPREAD_RATIO`). Detection reads the
matched products and classifies each canonical as `mixed_units`, `price_spread` or `ok`.
A `SplitPlan` groups the products by unit or by an LLM-proposed segment, `validate_plan` checks
the minimums, and `apply_split` creates the child canonicals, moves the products and records a
row in `canonical_split` so `undo_split`/`undo_run` can put them back.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from statistics import median
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from smart_basket.agent import trace

MIN_PRODUCTS_FOR_SPREAD = 5  # fewer products: never flagged as price_spread
MIN_PRODUCTS_PER_CHILD = 1  # a child canonical needs at least this many products
MIN_PRODUCTS_PER_SEGMENT = 2  # a segment needs at least this many products
PRICE_SPREAD_RATIO = 5.0  # p90/p10 of price per unit above this is "price_spread"

_UNIT_LABEL_WORDS: dict[str, tuple[str, ...]] = {
    "l": ("líquido", "gel", "spray", "bebida"),
    "kg": ("en polvo", "granulado", "en pastillas"),
    "ud": ("en cápsulas", "en comprimidos", "en sobres", "monodosis", "en pastillas"),
}
_UNIT_FALLBACK_SUFFIX = {"kg": "por peso", "l": "por volumen", "ud": "por unidades"}
_UNIT_FORMAT_TOKEN = {"kg": "formato:peso", "l": "formato:volumen", "ud": "formato:unidades"}
_UNITS = ("kg", "l", "ud")


class SplitKind(StrEnum):
    UNIT = "unit"
    SEGMENT = "segment"


class BroadClass(StrEnum):
    MIXED_UNITS = "mixed_units"
    PRICE_SPREAD = "price_spread"
    OK = "ok"


@dataclass(frozen=True, slots=True)
class BroadCanonical:
    canonical_id: int
    name: str
    product_count: int
    units: dict[str, int]  # unit -> products ("kg": 12, "l": 3, "ud": 2, "none": 5)
    price_ratio: Decimal | None  # p90/p10 of price per unit in the main unit
    classification: BroadClass


@dataclass(frozen=True, slots=True)
class SplitGroup:
    label: str  # child canonical name suffix or segment name
    product_ids: tuple[int, ...]
    target_canonical_id: int | None = None  # None: a new canonical is created
    keeps_source: bool = False  # True: the group stays in the source canonical


@dataclass(frozen=True, slots=True)
class SplitPlan:
    source_canonical_id: int
    kind: SplitKind
    groups: tuple[SplitGroup, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class SplitResult:
    split_id: int | None  # canonical_split.id; None in dry-run
    plan: SplitPlan
    created_canonical_ids: tuple[int, ...]
    moved_products: int
    conflicts: tuple[str, ...] = ()  # why something was not moved (protected review, ean...)
    run_id: UUID | None = None  # the agent run that produced the split, when there is one


@dataclass(frozen=True, slots=True)
class UndoResult:
    products_returned: int
    kept_active: tuple[int, ...] = ()  # children that stay active because they kept products


def detect_broad_canonicals(
    session: Session,
    *,
    limit: int | None = None,
    classes: Collection[BroadClass] | None = None,
) -> list[BroadCanonical]:
    """Classify canonicals whose products mix units or span a wide price-per-unit ratio.

    `classes` filters the classifications inside the query, before `limit` cuts the result.
    """
    selected = None if classes is None else {BroadClass(value) for value in classes}
    conditions: list[str] = []
    parameters: dict[str, object] = {
        "min_products": MIN_PRODUCTS_FOR_SPREAD,
        "ratio": PRICE_SPREAD_RATIO,
    }
    if selected is None or BroadClass.MIXED_UNITS in selected:
        conditions.append("a.distinct_units > 1")
    if selected is None or BroadClass.PRICE_SPREAD in selected:
        conditions.append(
            "(a.distinct_units <= 1 and a.product_count >= :min_products "
            "and s.prices >= :min_products and s.p10 is not null and s.p10 <> 0 "
            "and s.p90 / s.p10 > :ratio)"
        )
    if not conditions:
        return []
    query = f"""
            with active as (
                select cp.id, cp.canonical_id, cp.base_unit
                from chain_product cp
                join canonical_product c on c.id = cp.canonical_id
                where cp.is_active and c.merged_into is null
            ),
            per_product as (
                select a.canonical_id, a.base_unit,
                       (select min(pc.price_per_unit)
                        from price_current pc
                        where pc.chain_product_id = a.id
                          and pc.price_per_unit is not null) as ppu
                from active a
            ),
            units as (
                select canonical_id, coalesce(base_unit, 'none') as unit, count(*)::int as n
                from active
                group by 1, 2
            ),
            aggregates as (
                select canonical_id,
                       jsonb_object_agg(unit, n) as units,
                       sum(n)::int as product_count,
                       count(*) filter (where unit <> 'none') as distinct_units
                from units
                group by 1
            ),
            spreads as (
                select p.canonical_id,
                       count(p.ppu)::int as prices,
                       percentile_cont(0.9) within group (order by p.ppu) as p90,
                       percentile_cont(0.1) within group (order by p.ppu) as p10
                from per_product p
                join canonical_product c on c.id = p.canonical_id
                where p.ppu is not null
                  and p.base_unit is not null
                  and p.base_unit = c.base_unit
                group by 1
            )
            select c.id, c.name, a.units, a.product_count, a.distinct_units,
                   s.prices, s.p90, s.p10
            from aggregates a
            join canonical_product c on c.id = a.canonical_id
            left join spreads s on s.canonical_id = a.canonical_id
            where c.merged_into is null and ({" or ".join(conditions)})
            order by a.product_count desc, c.id
            """
    if limit is not None:
        query += " limit :limit"
        parameters["limit"] = limit
    rows = session.execute(text(query), parameters).all()

    detected: list[BroadCanonical] = []
    for row in rows:
        ratio: Decimal | None = None
        if row.prices is not None and row.prices >= MIN_PRODUCTS_FOR_SPREAD and row.p10:
            ratio = Decimal(str(row.p90)) / Decimal(str(row.p10))
        if row.distinct_units > 1:
            classification = BroadClass.MIXED_UNITS
        elif (
            row.product_count >= MIN_PRODUCTS_FOR_SPREAD
            and ratio is not None
            and ratio > Decimal(str(PRICE_SPREAD_RATIO))
        ):
            classification = BroadClass.PRICE_SPREAD
        else:
            classification = BroadClass.OK
        if classification is BroadClass.OK:
            continue
        detected.append(
            BroadCanonical(
                canonical_id=row.id,
                name=row.name,
                product_count=row.product_count,
                units=dict(row.units),
                price_ratio=ratio,
                classification=classification,
            )
        )
    detected.sort(key=lambda canonical: (-canonical.product_count, canonical.canonical_id))
    return detected


def plan_unit_split(session: Session, canonical_id: int) -> SplitPlan | None:
    """Group a canonical's products by unit into a plan, or return None if nothing splits."""
    source = session.execute(
        text(
            "select id, name, base_unit from canonical_product "
            "where id = :id and merged_into is null"
        ),
        {"id": canonical_id},
    ).one_or_none()
    if source is None:
        return None
    products = session.execute(
        text(
            "select id, name, base_unit from chain_product "
            "where canonical_id = :id and is_active order by id"
        ),
        {"id": canonical_id},
    ).all()
    by_unit: dict[str, list[int]] = {}
    unsized: list[int] = []
    names: dict[int, str] = {}
    for product in products:
        names[product.id] = product.name
        if product.base_unit is None:
            unsized.append(product.id)
        else:
            by_unit.setdefault(product.base_unit, []).append(product.id)
    if len(by_unit) < 2:
        return None

    groups: list[SplitGroup] = []
    source_unit = source.base_unit
    if source_unit in by_unit:
        members = sorted(by_unit[source_unit])
        # Unsized products always stay in the source canonical.
        groups.append(
            SplitGroup(
                label=source_unit,
                product_ids=tuple(sorted((*members, *unsized))),
                keeps_source=True,
            )
        )
    for unit in sorted(by_unit):
        if unit == source_unit:
            continue
        members = sorted(by_unit[unit])
        groups.append(
            SplitGroup(label=_unit_suffix(unit, members, names), product_ids=tuple(members))
        )

    counts = ", ".join(f"{unit} {len(by_unit[unit])}" for unit in sorted(by_unit))
    reason = f"mixed units: {counts}"
    return SplitPlan(
        source_canonical_id=canonical_id,
        kind=SplitKind.UNIT,
        groups=tuple(groups),
        reason=reason,
    )


def validate_plan(session: Session, plan: SplitPlan) -> list[str]:
    """Return the reasons the plan cannot be applied; an empty list means it is valid."""
    errors: list[str] = []
    source = session.execute(
        text(
            "select category_id, name, variant_key, base_unit, merged_into "
            "from canonical_product where id = :id"
        ),
        {"id": plan.source_canonical_id},
    ).one_or_none()
    if source is None:
        return [f"source canonical {plan.source_canonical_id} does not exist"]
    if source.merged_into is not None:
        errors.append(f"source canonical {plan.source_canonical_id} is merged")
    if not plan.groups:
        errors.append("the plan has no groups")

    planned_ids = [product_id for group in plan.groups for product_id in group.product_ids]
    products: dict[int, object] = {}
    if planned_ids:
        for row in session.execute(
            text(
                "select id, canonical_id, is_active, base_unit, match_method "
                "from chain_product where id = any(:ids)"
            ),
            {"ids": planned_ids},
        ):
            products[row.id] = row

    seen: set[int] = set()
    for index, group in enumerate(plan.groups):
        if not group.product_ids:
            errors.append(f"group {index} ({group.label!r}) has no products")
        for product_id in group.product_ids:
            if product_id in seen:
                errors.append(f"product {product_id} appears more than once in the plan")
                continue
            seen.add(product_id)
            product = products.get(product_id)
            if product is None:
                errors.append(f"product {product_id} does not exist")
            elif not product.is_active:
                errors.append(f"product {product_id} is not active")
            elif product.canonical_id != plan.source_canonical_id:
                errors.append(
                    f"product {product_id} does not belong to canonical {plan.source_canonical_id}"
                )

    keeps = [group for group in plan.groups if group.keeps_source]
    if plan.kind is SplitKind.SEGMENT:
        if len(keeps) != 1:
            errors.append("a segment plan needs exactly one group that keeps the source canonical")
        active_ids = set(
            session.execute(
                text("select id from chain_product where canonical_id = :id and is_active"),
                {"id": plan.source_canonical_id},
            ).scalars()
        )
        covered = set(planned_ids)
        if covered != active_ids:
            missing = sorted(active_ids - covered)
            extra = sorted(covered - active_ids)
            if missing:
                errors.append(f"segment plan misses active products {missing}")
            if extra:
                errors.append(f"segment plan includes products outside the source {extra}")
        for group in plan.groups:
            if len(group.product_ids) < MIN_PRODUCTS_PER_SEGMENT:
                errors.append(
                    f"segment {group.label!r} needs at least {MIN_PRODUCTS_PER_SEGMENT} products"
                )
        for group in plan.groups:
            if group.keeps_source:
                continue
            for product_id in group.product_ids:
                product = products.get(product_id)
                if product is not None and product.match_method in ("review", "ean"):
                    errors.append(
                        f"protected: product {product_id} is matched by "
                        f"{product.match_method} and cannot leave the source group"
                    )
    elif len(keeps) > 1:
        errors.append("at most one unit group can keep the source canonical")

    for index, group in enumerate(plan.groups):
        group_units = set()
        for product_id in group.product_ids:
            product = products.get(product_id)
            if product is None:
                continue
            if product.base_unit is None:
                if not group.keeps_source:
                    errors.append(
                        f"product {product_id} has no size and cannot leave the source group"
                    )
            else:
                group_units.add(product.base_unit)
        if len(group_units) > 1:
            errors.append(f"group {index} ({group.label!r}) mixes units {sorted(group_units)}")

    errors.extend(_validate_child_identities(session, plan, source))
    return errors


def apply_split(
    session: Session,
    plan: SplitPlan,
    *,
    run_id: UUID | None = None,
    dry_run: bool = False,
) -> SplitResult:
    """Create the child canonicals, move the products and record the reversible split."""
    errors = validate_plan(session, plan)
    if errors:
        raise ValueError("; ".join(errors))

    moves = [group for group in plan.groups if not group.keeps_source]
    moved_products = sum(len(group.product_ids) for group in moves)
    if dry_run:
        return SplitResult(
            split_id=None,
            plan=plan,
            created_canonical_ids=(),
            moved_products=moved_products,
            run_id=run_id,
        )

    source = session.execute(
        text(
            "select category_id, name, variant_key, base_unit from canonical_product where id = :id"
        ),
        {"id": plan.source_canonical_id},
    ).one()
    children: list[dict[str, object]] = []
    created_ids: list[int] = []
    moved_total = 0
    split_id: int | None = None
    with session.begin_nested():
        for group in moves:
            unit = _group_unit(session, group.product_ids)
            name = f"{source.name} — {group.label}"
            variant_key = _child_variant_key(source.variant_key, plan.kind, unit, group.label)
            child_id, prior = _resolve_child(
                session,
                category_id=source.category_id,
                name=name,
                variant_key=variant_key,
                base_unit=unit,
                product_ids=group.product_ids,
                target_canonical_id=group.target_canonical_id,
                source_canonical_id=plan.source_canonical_id,
            )
            # A product may have left the source between the plan and the update; only the
            # products actually returned here are movers and only they belong in `children`.
            moved_ids = (
                session.execute(
                    text(
                        "update chain_product set canonical_id = :child "
                        "where id = any(:ids) and canonical_id = :source returning id"
                    ),
                    {
                        "child": child_id,
                        "ids": list(group.product_ids),
                        "source": plan.source_canonical_id,
                    },
                )
                .scalars()
                .all()
            )
            if not moved_ids:
                if prior == "new":
                    session.execute(
                        text("delete from canonical_product where id = :id"), {"id": child_id}
                    )
                continue
            if prior == "new":
                created_ids.append(child_id)
            elif prior == "merged":
                # Reused after an undone split: unmerge and refresh it like a new child.
                _refresh_child(session, child_id, base_unit=unit, product_ids=tuple(moved_ids))
            moved_total += len(moved_ids)
            children.append(
                {
                    "canonical_id": child_id,
                    "created": prior == "new",
                    "prior": prior,
                    "product_ids": sorted(moved_ids),
                }
            )
        if children:
            split_id = session.execute(
                text(
                    "insert into canonical_split "
                    "  (source_canonical_id, kind, run_id, children, reason) "
                    "values (:source, :kind, :run, cast(:children as jsonb), :reason) "
                    "returning id"
                ),
                {
                    "source": plan.source_canonical_id,
                    "kind": plan.kind.value,
                    "run": run_id,
                    "children": json.dumps(children, ensure_ascii=False),
                    "reason": plan.reason,
                },
            ).scalar_one()

    return SplitResult(
        split_id=split_id,
        plan=plan,
        created_canonical_ids=tuple(created_ids),
        moved_products=moved_total,
        run_id=run_id,
    )


def undo_split(session: Session, split_id: int) -> int:
    """Reverse one split and return how many products went back to the source canonical."""
    return undo_split_detail(session, split_id).products_returned


def undo_split_detail(session: Session, split_id: int) -> UndoResult:
    """Reverse one split, reporting the products returned and the children kept active."""
    row = session.execute(
        text("select source_canonical_id, children, undone_at from canonical_split where id = :id"),
        {"id": split_id},
    ).one_or_none()
    if row is None:
        raise ValueError(f"split {split_id} does not exist")
    if row.undone_at is not None:
        return UndoResult(0)

    source = row.source_canonical_id
    source_state = session.execute(
        text("select merged_into from canonical_product where id = :id"), {"id": source}
    ).one()
    if source_state.merged_into is not None:
        raise ValueError(
            f"source canonical {source} is merged; undo the split that merged it first"
        )
    for child in row.children:
        child_id = child["canonical_id"]
        if child_id == source:
            continue
        nested = session.execute(
            text(
                "select id from canonical_split "
                "where source_canonical_id = :child and undone_at is null and id <> :split"
            ),
            {"child": child_id, "split": split_id},
        ).scalar_one_or_none()
        if nested is not None:
            raise ValueError(f"child canonical {child_id} has active split {nested}; undo it first")

    restored = 0
    kept_active: list[int] = []
    with session.begin_nested():
        for child in row.children:
            child_id = child["canonical_id"]
            prior = child.get("prior") or "new"
            product_ids = child.get("product_ids") or []
            if product_ids:
                restored += len(
                    session.execute(
                        text(
                            "update chain_product set canonical_id = :source "
                            "where id = any(:ids) and canonical_id = :child returning id"
                        ),
                        {"source": source, "ids": product_ids, "child": child_id},
                    )
                    .scalars()
                    .all()
                )
            if child_id == source:
                continue
            has_products = session.execute(
                text("select exists (select 1 from chain_product where canonical_id = :id)"),
                {"id": child_id},
            ).scalar_one()
            if prior == "active":
                # A pre-existing canonical was never merged: it always stays active.
                if has_products:
                    kept_active.append(child_id)
                continue
            if has_products:
                # It gained products the split did not move: keep it active and report it.
                kept_active.append(child_id)
                continue
            # A child that another process already merged elsewhere keeps that merge target.
            merged = session.execute(
                text(
                    "update canonical_product set merged_into = :source "
                    "where id = :id and merged_into is null returning id"
                ),
                {"source": source, "id": child_id},
            ).first()
            if merged is None:
                kept_active.append(child_id)
        session.execute(
            text("update canonical_split set undone_at = now() where id = :id"),
            {"id": split_id},
        )
    return UndoResult(restored, tuple(sorted(kept_active)))


def undo_run(session: Session, run_id: UUID) -> int:
    """Reverse every split of one run and return how many products went back."""
    split_ids = session.execute(
        text(
            "select id from canonical_split "
            "where run_id = :run and undone_at is null order by id desc"
        ),
        {"run": run_id},
    ).scalars()
    return sum(undo_split(session, split_id) for split_id in list(split_ids))


def run_unit_splits(
    session: Session, *, limit: int | None = None, dry_run: bool = False
) -> list[SplitResult]:
    """Detect broad canonicals, plan and apply a unit split for each one."""
    detected = detect_broad_canonicals(session, limit=limit, classes={BroadClass.MIXED_UNITS})
    run_id = (
        None
        if dry_run
        else trace.create_run(session, agent_name="catalog_split", policy_name="unit_rules")
    )
    results: list[SplitResult] = []
    steps = 0
    for broad in detected:
        plan = plan_unit_split(session, broad.canonical_id)
        if plan is None:
            continue
        observation = {
            "canonical_id": broad.canonical_id,
            "name": broad.name,
            "units": broad.units,
        }
        steps += 1
        try:
            result = apply_split(session, plan, run_id=run_id, dry_run=dry_run)
        except (ValueError, DBAPIError) as error:
            if run_id is not None:
                trace.append_step(
                    session,
                    run_id=run_id,
                    step_number=steps,
                    observation_json=observation,
                    candidates_json=[],
                    chosen_action="split_unit",
                    action_args_json={"canonical_id": broad.canonical_id},
                    result_json={},
                    error=str(error),
                )
            continue
        if run_id is not None:
            trace.append_step(
                session,
                run_id=run_id,
                step_number=steps,
                observation_json=observation,
                candidates_json=[],
                chosen_action="split_unit",
                action_args_json={"canonical_id": broad.canonical_id},
                result_json={
                    "split_id": result.split_id,
                    "children": [
                        {"canonical_id": created_id} for created_id in result.created_canonical_ids
                    ],
                    "moved_products": result.moved_products,
                },
            )
        results.append(result)
    if run_id is not None:
        trace.update_run(
            session,
            run_id,
            status="completed",
            steps_count=steps,
            finished_at=datetime.now(UTC),
        )
    return results


def _unit_suffix(unit: str, product_ids: list[int], names: dict[int, str]) -> str:
    """A readable child suffix taken from the group's own product names."""
    folded = [names[product_id].casefold() for product_id in product_ids if product_id in names]
    best: str | None = None
    best_count = 0
    for word in _UNIT_LABEL_WORDS.get(unit, ()):
        count = sum(1 for name in folded if word.casefold() in name)
        if count > best_count:
            best = word
            best_count = count
    if best is not None and best_count * 2 >= len(folded):
        return best
    return _UNIT_FALLBACK_SUFFIX.get(unit, unit)


def _group_unit(session: Session, product_ids: tuple[int, ...]) -> str | None:
    units = (
        session.execute(
            text(
                "select distinct base_unit from chain_product "
                "where id = any(:ids) and base_unit is not null"
            ),
            {"ids": list(product_ids)},
        )
        .scalars()
        .all()
    )
    return units[0] if units else None


def _child_variant_key(
    source_variant_key: str | None, kind: SplitKind, unit: str | None, label: str
) -> str:
    tokens = [token.strip() for token in (source_variant_key or "").split("|") if token.strip()]
    if kind is SplitKind.UNIT:
        if unit is not None:
            tokens.append(_UNIT_FORMAT_TOKEN[unit])
    else:
        tokens.append(re.sub(r"\s+", "_", label.strip().lower()))
    return "|".join(tokens)


def _resolve_child(
    session: Session,
    *,
    category_id: int,
    name: str,
    variant_key: str,
    base_unit: str | None,
    product_ids: tuple[int, ...],
    target_canonical_id: int | None,
    source_canonical_id: int,
) -> tuple[int, str]:
    """Return the child canonical id and how it is reached: `new`, `merged` or `active`.

    `merged` reuses a canonical whose own split was undone (it was merged into the source);
    `active` reuses an active canonical that is the same product. Anything else is an error.
    """
    if target_canonical_id is not None:
        target = session.execute(
            text(
                "select category_id, base_unit, merged_into from canonical_product where id = :id"
            ),
            {"id": target_canonical_id},
        ).one_or_none()
        if target is None:
            raise ValueError(f"target canonical {target_canonical_id} does not exist")
        if target.category_id != category_id:
            raise ValueError(f"target canonical {target_canonical_id} is in another category")
        if target.base_unit != base_unit:
            raise ValueError(f"target canonical {target_canonical_id} has another unit")
        if target.merged_into is None:
            return target_canonical_id, "active"
        if target.merged_into == source_canonical_id:
            return target_canonical_id, "merged"
        raise ValueError(f"target canonical {target_canonical_id} is merged into another canonical")

    existing = session.execute(
        text(
            "select id, base_unit, merged_into from canonical_product "
            "where category_id = :category and name = :name and variant_key = :variant"
        ),
        {"category": category_id, "name": name, "variant": variant_key},
    ).one_or_none()
    if existing is not None:
        if existing.merged_into == source_canonical_id:
            return existing.id, "merged"
        if existing.merged_into is None and existing.base_unit == base_unit:
            return existing.id, "active"
        raise ValueError(f"canonical {existing.id} cannot be reused as a child of the source")
    default_quantity = _default_quantity(session, product_ids)
    embedding, embedding_model = _average_embedding(session, product_ids)
    child_id = session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, default_quantity, embedding, "
            "   embedding_model) "
            "values (:category, :name, :variant, :unit, :quantity, cast(:vec as vector), :model) "
            "returning id"
        ),
        {
            "category": category_id,
            "name": name,
            "variant": variant_key,
            "unit": base_unit,
            "quantity": default_quantity,
            "vec": embedding,
            "model": embedding_model,
        },
    ).scalar_one()
    return child_id, "new"


def _refresh_child(
    session: Session, child_id: int, *, base_unit: str | None, product_ids: tuple[int, ...]
) -> None:
    """Unmerge a reused child and refresh its derived fields from the products it now holds."""
    embedding, embedding_model = _average_embedding(session, product_ids)
    session.execute(
        text(
            "update canonical_product set merged_into = null, base_unit = :unit, "
            "default_quantity = :quantity, embedding = cast(:vec as vector), "
            "embedding_model = :model where id = :id"
        ),
        {
            "id": child_id,
            "unit": base_unit,
            "quantity": _default_quantity(session, product_ids),
            "vec": embedding,
            "model": embedding_model,
        },
    )


def _default_quantity(session: Session, product_ids: tuple[int, ...]) -> Decimal | None:
    quantities = session.execute(
        text(
            "select base_quantity * pack_count from chain_product "
            "where id = any(:ids) and base_quantity is not null"
        ),
        {"ids": list(product_ids)},
    ).scalars()
    values = [Decimal(str(value)) for value in quantities if value is not None]
    if not values:
        return None
    quantized = Decimal(str(median(values))).quantize(Decimal("0.0001"))
    return quantized if quantized > 0 else None


def _average_embedding(
    session: Session, product_ids: tuple[int, ...]
) -> tuple[str | None, str | None]:
    model = session.execute(
        text(
            "select embedding_model from chain_product "
            "where id = any(:ids) and embedding is not null and embedding_model is not null "
            "group by embedding_model order by count(*) desc, embedding_model limit 1"
        ),
        {"ids": list(product_ids)},
    ).scalar_one_or_none()
    if model is None:
        return None, None
    average = session.execute(
        text(
            "select avg(embedding)::text from chain_product "
            "where id = any(:ids) and embedding is not null and embedding_model = :model"
        ),
        {"ids": list(product_ids), "model": model},
    ).scalar_one()
    return average, model


def _validate_child_identities(session: Session, plan: SplitPlan, source: object) -> list[str]:
    errors: list[str] = []
    identities: set[tuple[str, str]] = set()
    targets: set[int] = set()
    source_identity = (source.name, source.variant_key)
    source_id = plan.source_canonical_id
    for group in plan.groups:
        if group.keeps_source:
            continue
        unit = _group_unit(session, group.product_ids)
        if group.target_canonical_id is not None:
            if group.target_canonical_id == source_id:
                errors.append("a child group cannot target the source canonical")
                continue
            if group.target_canonical_id in targets:
                errors.append(f"canonical {group.target_canonical_id} is targeted twice")
                continue
            targets.add(group.target_canonical_id)
            target = session.execute(
                text(
                    "select category_id, name, variant_key, base_unit, merged_into "
                    "from canonical_product where id = :id"
                ),
                {"id": group.target_canonical_id},
            ).one_or_none()
            if target is None:
                errors.append(f"target canonical {group.target_canonical_id} does not exist")
            elif target.category_id != source.category_id:
                errors.append(
                    f"target canonical {group.target_canonical_id} is in another category"
                )
            elif target.merged_into is not None and target.merged_into != source_id:
                errors.append(
                    f"target canonical {group.target_canonical_id} is merged into another canonical"
                )
            elif target.base_unit != unit:
                errors.append(f"target canonical {group.target_canonical_id} has another unit")
            else:
                identity = (target.name, target.variant_key)
                if identity in identities:
                    errors.append(
                        f"two children would share the identity "
                        f"{target.name!r} / {target.variant_key!r}"
                    )
                identities.add(identity)
            continue
        name = f"{source.name} — {group.label}"
        variant_key = _child_variant_key(source.variant_key, plan.kind, unit, group.label)
        identity = (name, variant_key)
        if identity == source_identity:
            errors.append(f"child {name!r} would collide with the source canonical")
        elif identity in identities:
            errors.append(f"two children would share the identity {name!r} / {variant_key!r}")
        identities.add(identity)
        existing = session.execute(
            text(
                "select id, base_unit, merged_into from canonical_product "
                "where category_id = :category and name = :name and variant_key = :variant"
            ),
            {
                "category": source.category_id,
                "name": name,
                "variant": variant_key,
            },
        ).one_or_none()
        if existing is None:
            continue
        if existing.merged_into is not None and existing.merged_into != source_id:
            errors.append(f"canonical {existing.id} ({name!r}) is merged into another canonical")
        elif existing.merged_into is None and existing.base_unit != unit:
            errors.append(f"canonical {existing.id} ({name!r}) has another unit")
    return errors
