"""Broad canonical detector, deterministic unit split and undo (iteration 20 E2).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
pgvector. Names and prices are synthetic.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from smart_basket.agent import catalog_split
from smart_basket.agent.catalog_split import (
    BroadClass,
    SplitGroup,
    SplitKind,
    SplitPlan,
    apply_split,
    detect_broad_canonicals,
    plan_unit_split,
    run_unit_splits,
    undo_run,
    undo_split,
    undo_split_detail,
    validate_plan,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.embeddings import EMBEDDING_DIMENSIONS

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


def vector(*coordinates: float) -> list[float]:
    """A 768-dimension vector with the given leading coordinates and zeros elsewhere."""
    assert len(coordinates) <= EMBEDDING_DIMENSIONS
    return [*coordinates, *([0.0] * (EMBEDDING_DIMENSIONS - len(coordinates)))]


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic catalog."""

    session: Session
    chain_id: int
    zone_id: int
    categories: dict[str, int]
    chain_categories: dict[str, int]


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Iterator[World]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


def add_canonical(
    world: World,
    name: str,
    *,
    category_key: str = "hogar",
    base_unit: str = "kg",
    variant_key: str = "",
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
    merged_into: int | None = None,
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, embedding, embedding_model, "
            "   merged_into) "
            "values (:category, :name, :variant, :unit, cast(:vec as vector), :model, :merged) "
            "returning id"
        ),
        {
            "category": world.categories[category_key],
            "name": name,
            "variant": variant_key,
            "unit": base_unit,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
            "merged": merged_into,
        },
    ).scalar_one()


def add_product(
    world: World,
    sku: str,
    name: str,
    *,
    canonical_id: int | None = None,
    match_method: str | None = None,
    base_quantity: Decimal | None = None,
    base_unit: str | None = None,
    pack_count: int = 1,
    is_active: bool = True,
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
    chain_category: str = "hogar",
) -> int:
    if canonical_id is not None and match_method is None:
        match_method = "rule"
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, chain_category_id, canonical_id, match_method, "
            "   base_quantity, base_unit, pack_count, is_active, embedding, embedding_model) "
            "values (:chain, :sku, :name, :category, :canonical, :method, :quantity, :unit, "
            "        :pack, :active, cast(:vec as vector), :model) returning id"
        ),
        {
            "chain": world.chain_id,
            "sku": sku,
            "name": name,
            "category": world.chain_categories[chain_category],
            "canonical": canonical_id,
            "method": match_method,
            "quantity": base_quantity,
            "unit": base_unit,
            "pack": pack_count,
            "active": is_active,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
        },
    ).scalar_one()


def add_price(world: World, product_id: int, price_per_unit: Decimal) -> None:
    world.session.execute(
        text(
            "insert into price_current "
            "  (chain_product_id, zone_id, price, price_per_unit, valid_from) "
            "values (:product, :zone, :price, :ppu, now())"
        ),
        {
            "product": product_id,
            "zone": world.zone_id,
            "price": price_per_unit,
            "ppu": price_per_unit,
        },
    )


def _mixed_canonical(world: World, name: str = "Detergente") -> tuple[int, list[int]]:
    """A canonical with three kg products, two litre products and one unit product."""
    canonical = add_canonical(world, name, base_unit="kg")
    ids: list[int] = []
    for index in range(3):
        ids.append(
            add_product(
                world,
                f"{name}-kg-{index}",
                f"{name} en polvo {index}",
                canonical_id=canonical,
                base_quantity=Decimal("1"),
                base_unit="kg",
            )
        )
    for index in range(2):
        ids.append(
            add_product(
                world,
                f"{name}-l-{index}",
                f"{name} líquido {index}",
                canonical_id=canonical,
                base_quantity=Decimal("1"),
                base_unit="l",
            )
        )
    ids.append(
        add_product(
            world,
            f"{name}-ud-0",
            f"{name} en cápsulas 0",
            canonical_id=canonical,
            base_quantity=Decimal("1"),
            base_unit="ud",
        )
    )
    return canonical, ids


def _canonical_row(session: Session, canonical_id: int):
    return session.execute(
        text(
            "select id, category_id, name, variant_key, base_unit, default_quantity, "
            "embedding::text as embedding, embedding_model, merged_into "
            "from canonical_product where id = :id"
        ),
        {"id": canonical_id},
    ).one()


def _product_canonicals(session: Session, product_ids: Sequence[int]) -> dict[int, tuple[int, str]]:
    rows = session.execute(
        text("select id, canonical_id, match_method from chain_product where id = any(:ids)"),
        {"ids": list(product_ids)},
    )
    return {row.id: (row.canonical_id, row.match_method) for row in rows}


def _literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate canonical_split, agent_step, agent_run, price_current, "
            "chain_product_zone, chain_product, canonical_product, category_closure, category, "
            "chain_category, zone, chain restart identity cascade"
        )
    )
    chain_id = session.execute(
        text("insert into chain (code, name) values ('mercadona', 'Mercadona') returning id")
    ).scalar_one()
    zone_id = session.execute(
        text(
            "insert into zone (chain_id, kind, code, name) "
            "values (:chain, 'chain', 'z1', 'Zona 1') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    category_id = session.execute(
        text(
            "insert into category (key, name, level, base_unit) "
            "values ('hogar', 'Hogar', 1, null) returning id"
        )
    ).scalar_one()
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) values (:id, :id, 0)"
        ),
        {"id": category_id},
    )
    chain_category_id = session.execute(
        text(
            "insert into chain_category (chain_id, code, name, category_id) "
            "values (:chain, '1', 'Hogar', :category) returning id"
        ),
        {"chain": chain_id, "category": category_id},
    ).scalar_one()
    return World(
        session=session,
        chain_id=chain_id,
        zone_id=zone_id,
        categories={"hogar": category_id},
        chain_categories={"hogar": chain_category_id},
    )


def test_detect_classifies_broad_canonicals(db: World) -> None:
    spread = add_canonical(db, "Harina", base_unit="kg")
    for index, price in enumerate(("1", "1", "1", "10", "10", "10")):
        product = add_product(
            db,
            f"harina-{index}",
            f"Harina {index}",
            canonical_id=spread,
            base_quantity=Decimal("1"),
            base_unit="kg",
        )
        add_price(db, product, Decimal(price))

    ok = add_canonical(db, "Sal", base_unit="kg")
    for index in range(2):
        product = add_product(
            db,
            f"sal-{index}",
            f"Sal {index}",
            canonical_id=ok,
            base_quantity=Decimal("1"),
            base_unit="kg",
        )
        add_price(db, product, Decimal("1"))

    mixed, _ = _mixed_canonical(db, "Detergente")

    target = add_canonical(db, "Base", base_unit="kg")
    merged = add_canonical(db, "Fusionado", base_unit="kg", merged_into=target)
    add_product(
        db,
        "merged-kg",
        "Fusionado en polvo",
        canonical_id=merged,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )
    add_product(
        db,
        "merged-l",
        "Fusionado líquido",
        canonical_id=merged,
        base_quantity=Decimal("1"),
        base_unit="l",
    )

    detected = detect_broad_canonicals(db.session)
    detected_ids = [canonical.canonical_id for canonical in detected]

    assert detected_ids == [spread, mixed]
    assert ok not in detected_ids
    assert merged not in detected_ids
    by_id = {canonical.canonical_id: canonical for canonical in detected}
    assert by_id[spread].classification is BroadClass.PRICE_SPREAD
    assert by_id[spread].product_count == 6
    assert by_id[spread].price_ratio == Decimal("10")
    assert by_id[mixed].classification is BroadClass.MIXED_UNITS
    assert by_id[mixed].units == {"kg": 3, "l": 2, "ud": 1}


def test_detect_respects_limit(db: World) -> None:
    _mixed_canonical(db, "Detergente")
    _mixed_canonical(db, "Limpiador")

    assert len(detect_broad_canonicals(db.session, limit=1)) == 1


def test_plan_groups_by_unit_with_readable_labels(db: World) -> None:
    canonical, _ = _mixed_canonical(db)

    plan = plan_unit_split(db.session, canonical)

    assert plan is not None
    assert plan.kind is SplitKind.UNIT
    by_unit = {}
    for group in plan.groups:
        units = {
            row.base_unit
            for row in db.session.execute(
                text("select distinct base_unit from chain_product where id = any(:ids)"),
                {"ids": list(group.product_ids)},
            )
        }
        by_unit[group.label] = (units, group.keeps_source)
    assert by_unit == {
        "kg": ({"kg"}, True),
        "líquido": ({"l"}, False),
        "en cápsulas": ({"ud"}, False),
    }
    assert "kg 3" in plan.reason
    assert "l 2" in plan.reason
    assert "ud 1" in plan.reason


def test_plan_is_none_for_a_single_unit(db: World) -> None:
    canonical = add_canonical(db, "Papel", base_unit="kg")
    for index in range(3):
        add_product(
            db,
            f"papel-{index}",
            f"Papel {index}",
            canonical_id=canonical,
            base_quantity=Decimal("1"),
            base_unit="kg",
        )
    add_product(db, "papel-none", "Papel sin tamaño", canonical_id=canonical)

    assert plan_unit_split(db.session, canonical) is None


def test_apply_splits_units_and_keeps_source_products(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)

    assert result.split_id is not None
    assert result.moved_products == 3
    assert len(result.created_canonical_ids) == 2
    mapping = _product_canonicals(db.session, product_ids)
    for product_id in product_ids[:3]:
        assert mapping[product_id][0] == canonical
    litre_products = [product_ids[3], product_ids[4]]
    unit_product = product_ids[5]
    litre_child = mapping[litre_products[0]][0]
    unit_child = mapping[unit_product][0]
    assert mapping[litre_products[1]][0] == litre_child
    litre_row = _canonical_row(db.session, litre_child)
    unit_row = _canonical_row(db.session, unit_child)
    assert litre_row.base_unit == "l"
    assert unit_row.base_unit == "ud"
    assert litre_row.name == "Detergente — líquido"
    assert litre_row.variant_key == "formato:volumen"
    assert unit_row.variant_key == "formato:unidades"

    split_row = db.session.execute(
        text("select kind, source_canonical_id, jsonb_array_length(children) from canonical_split")
    ).one()
    assert split_row.kind == "unit"
    assert split_row.source_canonical_id == canonical
    assert split_row.jsonb_array_length == 2


def test_running_twice_does_nothing(db: World) -> None:
    _mixed_canonical(db)
    first = run_unit_splits(db.session)
    canonicals_after_first = db.session.execute(
        text("select count(*) from canonical_product")
    ).scalar_one()
    splits_after_first = db.session.execute(
        text("select count(*) from canonical_split")
    ).scalar_one()

    second = run_unit_splits(db.session)

    assert len(first) == 1
    assert second == []
    assert db.session.execute(text("select count(*) from canonical_product")).scalar_one() == (
        canonicals_after_first
    )
    assert db.session.execute(text("select count(*) from canonical_split")).scalar_one() == (
        splits_after_first
    )


def test_products_without_size_never_move(db: World) -> None:
    canonical = add_canonical(db, "Papel", base_unit="kg")
    add_product(
        db,
        "papel-kg",
        "Papel en polvo",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )
    add_product(
        db,
        "papel-l",
        "Papel gel",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="l",
    )
    unsized = add_product(db, "papel-none", "Papel sin tamaño", canonical_id=canonical)

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    apply_split(db.session, plan)

    assert _product_canonicals(db.session, [unsized])[unsized][0] == canonical


def test_review_and_ean_products_follow_their_unit(db: World) -> None:
    canonical = add_canonical(db, "Detergente", base_unit="kg")
    add_product(
        db,
        "det-kg",
        "Detergente en polvo",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )
    review = add_product(
        db,
        "det-l",
        "Detergente líquido",
        canonical_id=canonical,
        match_method="review",
        base_quantity=Decimal("1"),
        base_unit="l",
    )
    ean = add_product(
        db,
        "det-ud",
        "Detergente en cápsulas",
        canonical_id=canonical,
        match_method="ean",
        base_quantity=Decimal("1"),
        base_unit="ud",
    )

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    apply_split(db.session, plan)

    mapping = _product_canonicals(db.session, [review, ean])
    assert mapping[review][0] != canonical
    assert mapping[review][1] == "review"
    assert mapping[ean][0] != canonical
    assert mapping[ean][1] == "ean"


def test_undo_split_restores_the_exact_assignment(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)
    before = _product_canonicals(db.session, product_ids)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)
    children = [
        row.canonical_id
        for row in db.session.execute(
            text(
                "select (child ->> 'canonical_id')::bigint as canonical_id "
                "from canonical_split, jsonb_array_elements(children) as child "
                "where canonical_split.id = :id"
            ),
            {"id": result.split_id},
        )
    ]

    restored = undo_split(db.session, result.split_id)

    assert restored == 3
    assert _product_canonicals(db.session, product_ids) == before
    for child in children:
        assert _canonical_row(db.session, child).merged_into == canonical
    undone_at = db.session.execute(
        text("select undone_at from canonical_split where id = :id"), {"id": result.split_id}
    ).scalar_one()
    assert undone_at is not None
    assert undo_split(db.session, result.split_id) == 0


def test_undo_run_reverses_every_split_of_the_run(db: World) -> None:
    first, first_products = _mixed_canonical(db, "Detergente")
    second, second_products = _mixed_canonical(db, "Limpiador")
    results = run_unit_splits(db.session)
    assert len(results) == 2
    run_id = db.session.execute(
        text("select id from agent_run where agent_name = 'catalog_split'")
    ).scalar_one()

    restored = undo_run(db.session, run_id)

    assert restored == 6
    assignment = _product_canonicals(db.session, [*first_products, *second_products])
    for product_id in first_products:
        assert assignment[product_id][0] == first
    for product_id in second_products:
        assert assignment[product_id][0] == second
    active_splits = db.session.execute(
        text("select count(*) from canonical_split where undone_at is null")
    ).scalar_one()
    assert active_splits == 0


def test_dry_run_writes_nothing(db: World) -> None:
    _mixed_canonical(db)
    canonicals_before = db.session.execute(
        text("select count(*) from canonical_product")
    ).scalar_one()

    results = run_unit_splits(db.session, dry_run=True)

    assert len(results) == 1
    assert results[0].split_id is None
    assert results[0].created_canonical_ids == ()
    assert results[0].moved_products == 3
    assert db.session.execute(text("select count(*) from canonical_product")).scalar_one() == (
        canonicals_before
    )
    assert db.session.execute(text("select count(*) from canonical_split")).scalar_one() == 0
    assert db.session.execute(text("select count(*) from agent_run")).scalar_one() == 0


def test_validate_plan_reports_structural_errors(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)
    other = add_canonical(db, "Otro", base_unit="kg")
    foreign = add_product(
        db,
        "otro-0",
        "Otro producto",
        canonical_id=other,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )

    duplicates = SplitPlan(
        source_canonical_id=canonical,
        kind=SplitKind.UNIT,
        groups=(SplitGroup(label="a", product_ids=(product_ids[0], product_ids[0])),),
        reason="test",
    )
    assert any("more than once" in error for error in validate_plan(db.session, duplicates))

    foreign_plan = SplitPlan(
        source_canonical_id=canonical,
        kind=SplitKind.UNIT,
        groups=(SplitGroup(label="a", product_ids=(foreign, product_ids[0])),),
        reason="test",
    )
    assert any("does not belong" in error for error in validate_plan(db.session, foreign_plan))

    mixed_units = SplitPlan(
        source_canonical_id=canonical,
        kind=SplitKind.UNIT,
        groups=(
            SplitGroup(
                label="todo",
                product_ids=(product_ids[0], product_ids[3]),
                keeps_source=True,
            ),
        ),
        reason="test",
    )
    assert any("mixes units" in error for error in validate_plan(db.session, mixed_units))


def test_validate_plan_protects_review_products_in_segments(db: World) -> None:
    canonical = add_canonical(db, "Detergente", base_unit="kg")
    products = []
    for index in range(2):
        products.append(
            add_product(
                db,
                f"keep-{index}",
                f"Detergente en polvo {index}",
                canonical_id=canonical,
                base_quantity=Decimal("1"),
                base_unit="kg",
            )
        )
    review = add_product(
        db,
        "review-0",
        "Detergente líquido",
        canonical_id=canonical,
        match_method="review",
        base_quantity=Decimal("1"),
        base_unit="l",
    )
    products.append(review)
    products.append(
        add_product(
            db,
            "other-l",
            "Detergente gel",
            canonical_id=canonical,
            base_quantity=Decimal("1"),
            base_unit="l",
        )
    )
    plan = SplitPlan(
        source_canonical_id=canonical,
        kind=SplitKind.SEGMENT,
        groups=(
            SplitGroup(label="en polvo", product_ids=tuple(products[:2]), keeps_source=True),
            SplitGroup(label="liquidos", product_ids=tuple(products[2:])),
        ),
        reason="test",
    )

    errors = validate_plan(db.session, plan)

    assert any(error.startswith("protected:") for error in errors)


def test_reused_sibling_after_undo_does_not_break_the_unique_key(db: World) -> None:
    canonical, _ = _mixed_canonical(db)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    first = apply_split(db.session, plan)
    children = sorted(first.created_canonical_ids)
    undo_split(db.session, first.split_id)
    canonicals_before = db.session.execute(
        text("select count(*) from canonical_product")
    ).scalar_one()

    plan_again = plan_unit_split(db.session, canonical)
    assert plan_again is not None
    second = apply_split(db.session, plan_again)

    assert second.created_canonical_ids == ()
    assert db.session.execute(text("select count(*) from canonical_product")).scalar_one() == (
        canonicals_before
    )
    reused = sorted(
        row.canonical_id
        for row in db.session.execute(
            text(
                "select (child ->> 'canonical_id')::bigint as canonical_id "
                "from canonical_split, jsonb_array_elements(children) as child "
                "where canonical_split.id = :id"
            ),
            {"id": second.split_id},
        )
    )
    assert reused == children
    for child in children:
        assert _canonical_row(db.session, child).merged_into is None


def test_child_embedding_is_the_mean_and_keeps_the_model(db: World) -> None:
    canonical = add_canonical(db, "Detergente", base_unit="kg")
    add_product(
        db,
        "det-kg",
        "Detergente en polvo",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )
    add_product(
        db,
        "det-l-1",
        "Detergente líquido 1",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="l",
        embedding=vector(1.0),
        embedding_model="fake-embedding",
    )
    add_product(
        db,
        "det-l-2",
        "Detergente líquido 2",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="l",
        embedding=vector(3.0),
        embedding_model="fake-embedding",
    )

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)

    child = _canonical_row(db.session, result.created_canonical_ids[0])
    assert child.embedding_model == "fake-embedding"
    assert child.embedding.startswith("[2,")


def test_child_default_quantity_is_the_median(db: World) -> None:
    canonical = add_canonical(db, "Detergente", base_unit="kg")
    add_product(
        db,
        "det-kg",
        "Detergente en polvo",
        canonical_id=canonical,
        base_quantity=Decimal("1"),
        base_unit="kg",
    )
    for index, quantity in enumerate(("1", "2", "6")):
        add_product(
            db,
            f"det-l-{index}",
            f"Detergente líquido {index}",
            canonical_id=canonical,
            base_quantity=Decimal(quantity),
            base_unit="l",
        )

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)

    child = _canonical_row(db.session, result.created_canonical_ids[0])
    assert child.default_quantity == Decimal("2.0000")


def test_reusing_an_active_child_keeps_its_own_products_on_undo(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)
    child = add_canonical(db, "Detergente — líquido", base_unit="l", variant_key="formato:volumen")
    own = add_product(
        db,
        "det-own",
        "Detergente líquido propio",
        canonical_id=child,
        base_quantity=Decimal("2"),
        base_unit="l",
    )

    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)

    assert child not in result.created_canonical_ids
    mapping = _product_canonicals(db.session, product_ids[3:5])
    assert [mapping[product_id][0] for product_id in product_ids[3:5]] == [child, child]

    detail = undo_split_detail(db.session, result.split_id)

    assert detail.products_returned == 3
    assert child in detail.kept_active
    assert _product_canonicals(db.session, [own])[own][0] == child
    assert _canonical_row(db.session, child).merged_into is None


def test_new_child_with_a_later_product_stays_active_on_undo(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)
    litre_child = _product_canonicals(db.session, (product_ids[3],))[product_ids[3]][0]
    later = add_product(
        db,
        "det-later",
        "Detergente líquido posterior",
        canonical_id=litre_child,
        base_quantity=Decimal("1"),
        base_unit="l",
    )

    detail = undo_split_detail(db.session, result.split_id)

    assert litre_child in detail.kept_active
    assert _canonical_row(db.session, litre_child).merged_into is None
    assert _product_canonicals(db.session, [later])[later][0] == litre_child


def test_cannot_reuse_a_child_merged_into_another_canonical(db: World) -> None:
    canonical, _ = _mixed_canonical(db)
    other = add_canonical(db, "Otro", base_unit="l")
    add_canonical(
        db,
        "Detergente — líquido",
        base_unit="l",
        variant_key="formato:volumen",
        merged_into=other,
    )
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None

    errors = validate_plan(db.session, plan)

    assert any("merged into another canonical" in error for error in errors)
    with pytest.raises(ValueError, match="merged into another canonical"):
        apply_split(db.session, plan)


def test_cannot_reuse_an_active_child_with_another_unit(db: World) -> None:
    canonical, _ = _mixed_canonical(db)
    add_canonical(db, "Detergente — líquido", base_unit="kg", variant_key="formato:volumen")
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None

    errors = validate_plan(db.session, plan)

    assert any("has another unit" in error for error in errors)
    with pytest.raises(ValueError, match="has another unit"):
        apply_split(db.session, plan)


def test_undo_rejects_a_merged_source(db: World) -> None:
    canonical, _ = _mixed_canonical(db)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)
    other = add_canonical(db, "Otro", base_unit="kg")
    db.session.execute(
        text("update canonical_product set merged_into = :other where id = :id"),
        {"other": other, "id": canonical},
    )

    with pytest.raises(ValueError, match="is merged"):
        undo_split_detail(db.session, result.split_id)


def test_undo_rejects_a_parent_whose_child_has_an_active_split(db: World) -> None:
    canonical, product_ids = _mixed_canonical(db)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    result = apply_split(db.session, plan)
    litre_child = _product_canonicals(db.session, (product_ids[3],))[product_ids[3]][0]
    db.session.execute(
        text(
            "insert into canonical_split (source_canonical_id, kind, children, reason) "
            "values (:child, 'unit', '[]'::jsonb, 'nested')"
        ),
        {"child": litre_child},
    )

    with pytest.raises(ValueError, match="undo it first"):
        undo_split_detail(db.session, result.split_id)


def test_product_ids_only_hold_the_products_actually_moved(db: World, monkeypatch) -> None:
    canonical, product_ids = _mixed_canonical(db)
    plan = plan_unit_split(db.session, canonical)
    assert plan is not None
    other = add_canonical(db, "Otro", base_unit="kg")
    moved_away = product_ids[3]
    db.session.execute(
        text("update chain_product set canonical_id = :other where id = :id"),
        {"other": other, "id": moved_away},
    )
    # Simulate the race: the plan was validated before another process moved the product.
    monkeypatch.setattr(catalog_split, "validate_plan", lambda session, plan: [])

    result = apply_split(db.session, plan)

    assert result.moved_products == 2
    stored: set[int] = set()
    for value in db.session.execute(
        text(
            "select child ->> 'product_ids' from canonical_split, "
            "jsonb_array_elements(children) as child where canonical_split.id = :id"
        ),
        {"id": result.split_id},
    ).scalars():
        stored.update(json.loads(value))
    assert stored == {product_ids[4], product_ids[5]}
    assert _product_canonicals(db.session, [moved_away])[moved_away][0] == other


def test_detection_filters_by_class_before_the_limit(db: World) -> None:
    spread = add_canonical(db, "Harina", base_unit="kg")
    for index, price in enumerate(("1", "1", "1", "10", "10", "10", "10", "10")):
        product = add_product(
            db,
            f"harina-{index}",
            f"Harina {index}",
            canonical_id=spread,
            base_quantity=Decimal("1"),
            base_unit="kg",
        )
        add_price(db, product, Decimal(price))
    mixed, _ = _mixed_canonical(db, "Detergente")

    untyped = detect_broad_canonicals(db.session, limit=1)
    assert [canonical.canonical_id for canonical in untyped] == [spread]
    assert [
        canonical.canonical_id
        for canonical in detect_broad_canonicals(
            db.session, limit=1, classes={BroadClass.MIXED_UNITS}
        )
    ] == [mixed]


def test_one_failing_canonical_does_not_stop_the_batch(db: World, monkeypatch) -> None:
    first, _ = _mixed_canonical(db, "Detergente")
    second, _ = _mixed_canonical(db, "Limpiador")
    original = catalog_split.apply_split

    def flaky(session, plan, **kwargs):
        if plan.source_canonical_id == first:
            raise IntegrityError("insert canonical", {}, Exception("duplicate key"))
        return original(session, plan, **kwargs)

    monkeypatch.setattr(catalog_split, "apply_split", flaky)

    results = run_unit_splits(db.session)

    assert [result.plan.source_canonical_id for result in results] == [second]
    assert db.session.execute(text("select count(*) from canonical_split")).scalar_one() == 1
    errors = db.session.execute(
        text("select error from agent_step where error is not null")
    ).scalars()
    assert any("duplicate key" in str(error) for error in errors)


def test_split_result_reports_the_run_id(db: World) -> None:
    _mixed_canonical(db)

    results = run_unit_splits(db.session)

    assert len(results) == 1
    run_id = db.session.execute(
        text("select id from agent_run where agent_name = 'catalog_split'")
    ).scalar_one()
    assert results[0].run_id == run_id


def test_run_traces_one_step_per_canonical(db: World) -> None:
    _mixed_canonical(db, "Detergente")
    _mixed_canonical(db, "Limpiador")

    results = run_unit_splits(db.session)

    assert len(results) == 2
    run = db.session.execute(
        text("select status, steps_count from agent_run where agent_name = 'catalog_split'")
    ).one()
    assert run.status == "completed"
    assert run.steps_count == 2
    steps = (
        db.session.execute(text("select chosen_action from agent_step order by step_number"))
        .scalars()
        .all()
    )
    assert steps == ["split_unit", "split_unit"]
