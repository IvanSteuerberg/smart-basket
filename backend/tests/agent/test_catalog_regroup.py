"""Reversible canonical regroup from a verified product grouping (iteration 21 E7).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
pgvector and pg_trgm. Names and embeddings are synthetic.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import catalog_cli
from smart_basket.agent.catalog_regroup import (
    RegroupGroup,
    apply_regroup,
    load_grouping,
    plan_regroup,
    undo_regroup,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.catalog import split_routes
from smart_basket.matching.comparable import sync_comparable_sizes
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
def db(engine) -> World:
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
    base_unit: str = "l",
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
    base_quantity: Decimal | None = Decimal("1"),
    base_unit: str | None = "l",
    pack_count: int = 1,
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
) -> int:
    if canonical_id is not None and match_method is None:
        match_method = "rule"
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, chain_category_id, canonical_id, match_method, "
            "   base_quantity, base_unit, pack_count, embedding, embedding_model) "
            "values (:chain, :sku, :name, :category, :canonical, :method, :quantity, :unit, "
            "        :pack, cast(:vec as vector), :model) returning id"
        ),
        {
            "chain": world.chain_id,
            "sku": sku,
            "name": name,
            "category": world.chain_categories["hogar"],
            "canonical": canonical_id,
            "method": match_method,
            "quantity": base_quantity,
            "unit": base_unit,
            "pack": pack_count,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
        },
    ).scalar_one()


def canonical_row(session: Session, canonical_id: int):
    return session.execute(
        text(
            "select id, category_id, name, variant_key, base_unit, embedding_model, merged_into "
            "from canonical_product where id = :id"
        ),
        {"id": canonical_id},
    ).one()


def product_rows(session: Session, product_ids: Sequence[int]) -> dict[int, object]:
    rows = session.execute(
        text("select id, canonical_id from chain_product where id = any(:ids)"),
        {"ids": list(product_ids)},
    ).all()
    return {row.id: row for row in rows}


def grouping_file(tmp_path: Path, groups: Sequence[dict[str, object]]) -> Path:
    path = tmp_path / "grouping.json"
    path.write_text(json.dumps({"groups": list(groups)}), encoding="utf-8")
    return path


def _literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate canonical_regroup_move, canonical_regroup_canonical, canonical_regroup, "
            "canonical_merge, canonical_split, variant_attribute, agent_step, agent_run, "
            "price_history, price_current, chain_product_zone, chain_product, "
            "canonical_product, "
            "category_closure, category, chain_category, zone, chain restart identity cascade"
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
            "values ('hogar', 'Leche', 1, null) returning id"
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
            "values (:chain, '1', 'Leche', :category) returning id"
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


def test_reuses_targets_and_retires_the_emptied_canonical(db: World) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    third = add_canonical(db, "Canónico C")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=first)
    p3 = add_product(db, "p3", "Leche 3", canonical_id=second)
    p4 = add_product(db, "p4", "Leche 4", canonical_id=second)
    p5 = add_product(db, "p5", "Leche 5", canonical_id=third)

    plan = plan_regroup(
        db.session,
        [
            RegroupGroup((p1, p2, p3), "Leche A"),
            RegroupGroup((p4, p5), "Leche B"),
        ],
    )
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert [(group.index, group.target_canonical_id) for group in plan.groups] == [
        (0, first),
        (1, second),
    ]
    moved = product_rows(db.session, (p1, p2, p3, p4, p5))
    assert {p1: moved[p1].canonical_id, p2: moved[p2].canonical_id} == {p1: first, p2: first}
    assert moved[p3].canonical_id == first
    assert moved[p4].canonical_id == second
    assert moved[p5].canonical_id == second
    assert canonical_row(db.session, first).name == "Leche A"
    assert canonical_row(db.session, second).name == "Leche B"
    assert canonical_row(db.session, third).merged_into == second
    assert result.created == ()
    assert set(result.updated) == {first, second}
    assert result.retired == (third,)


def test_creates_a_canonical_when_both_groups_want_the_same(db: World) -> None:
    only = add_canonical(db, "Canónico A")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=only)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=only)
    p3 = add_product(db, "p3", "Leche 3", canonical_id=only)
    p4 = add_product(db, "p4", "Leche 4", canonical_id=only)

    plan = plan_regroup(
        db.session,
        [RegroupGroup((p1, p2), "Leche A"), RegroupGroup((p3, p4), "Leche B")],
    )
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.groups[0].target_canonical_id == only
    assert plan.groups[1].create is True
    assert len(result.created) == 1
    created = result.created[0]
    row = canonical_row(db.session, created)
    assert row.name == "Leche B"
    assert row.variant_key == f"regroup:{result.regroup_id}:1"
    moved = product_rows(db.session, (p3, p4))
    assert moved[p3].canonical_id == created
    assert moved[p4].canonical_id == created


def test_a_created_canonical_of_sizeless_products_inherits_the_source_unit(db: World) -> None:
    only = add_canonical(db, "Canónico A", base_unit="ud")
    sizeless = {"base_quantity": None, "base_unit": None}
    p1 = add_product(db, "p1", "Escoba 1", canonical_id=only, **sizeless)
    p2 = add_product(db, "p2", "Escoba 2", canonical_id=only, **sizeless)
    p3 = add_product(db, "p3", "Recogedor 1", canonical_id=only, **sizeless)
    p4 = add_product(db, "p4", "Recogedor 2", canonical_id=only, **sizeless)

    plan = plan_regroup(
        db.session,
        [RegroupGroup((p1, p2), "Escoba"), RegroupGroup((p3, p4), "Recogedor")],
    )
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.rejected == ()
    assert plan.groups[1].create is True
    assert plan.groups[1].base_unit == "ud"
    assert len(result.created) == 1
    assert canonical_row(db.session, result.created[0]).base_unit == "ud"
    moved = product_rows(db.session, (p3, p4))
    assert moved[p3].canonical_id == result.created[0]
    assert moved[p4].canonical_id == result.created[0]


def test_dry_run_writes_nothing(db: World) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)

    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Leche")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=True)

    assert result.regroup_id is None
    assert result.moved_products == 1
    assert db.session.execute(text("select count(*) from canonical_regroup")).scalar_one() == 0
    assert db.session.execute(text("select count(*) from canonical_regroup_move")).scalar_one() == 0
    assert canonical_row(db.session, first).name == "Canónico A"
    assert product_rows(db.session, (p2,))[p2].canonical_id == second


def test_undo_restores_products_names_categories_variants_and_merge(db: World) -> None:
    first = add_canonical(db, "A original", variant_key="va")
    second = add_canonical(db, "B original", variant_key="vb")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    add_product(db, "p2", "Leche 2", canonical_id=first)
    p3 = add_product(db, "p3", "Leche 3", canonical_id=second)
    before_first = canonical_row(db.session, first)
    canonical_row(db.session, second)

    plan = plan_regroup(db.session, [RegroupGroup((p1, p3), "Nuevo")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)
    assert canonical_row(db.session, first).name == "Nuevo"
    assert canonical_row(db.session, second).merged_into == first

    undo = undo_regroup(db.session, result.regroup_id)

    assert undo.products_returned == 1
    assert set(undo.canonicals_restored) == {first, second}
    after_first = canonical_row(db.session, first)
    after_second = canonical_row(db.session, second)
    assert (after_first.name, after_first.category_id, after_first.variant_key) == (
        "A original",
        before_first.category_id,
        "va",
    )
    assert after_first.merged_into is None
    assert (after_second.name, after_second.variant_key, after_second.merged_into) == (
        "B original",
        "vb",
        None,
    )
    assert product_rows(db.session, (p3,))[p3].canonical_id == second


def test_undo_refuses_a_later_merge_on_a_target(db: World) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)
    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Nuevo")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)
    db.session.execute(
        text(
            "insert into canonical_merge "
            "  (target_canonical_id, kind, sources, created_at) "
            "values (:target, 'key', '[]'::jsonb, now() + interval '1 second')"
        ),
        {"target": first},
    )

    with pytest.raises(ValueError, match="merge"):
        undo_regroup(db.session, result.regroup_id)


def test_routes_follow_the_regroup_and_revert_on_undo(db: World) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)
    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Nuevo")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert split_routes(db.session).follow(second, p2, "l") == first

    undo_regroup(db.session, result.regroup_id)

    assert split_routes(db.session).follow(second, p2, "l") == second


def test_a_canonical_with_an_active_product_outside_the_grouping_is_not_retired(db: World) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)
    add_product(db, "p3", "Leche 3", canonical_id=second)
    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Nuevo")])
    apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert canonical_row(db.session, second).merged_into is None
    assert plan.retire == {}


def test_regroup_cli_dry_run_writes_the_report_and_changes_nothing(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)
    grouping = grouping_file(tmp_path, [{"product_ids": [p1, p2], "name": "Nuevo"}])
    report = tmp_path / "regroup.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    code = catalog_cli.main(
        ["regroup", "--grouping", str(grouping), "--dry-run", "--report", str(report)]
    )

    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["counts"]["moved_products"] == 1
    assert payload["groups"][0] == {
        "index": 0,
        "target": first,
        "create": False,
        "moved": 1,
        "name": "Nuevo",
    }
    assert canonical_row(db.session, first).name == "Canónico A"
    assert product_rows(db.session, (p2,))[p2].canonical_id == second
    assert db.session.execute(text("select count(*) from canonical_regroup")).scalar_one() == 0


def test_undo_regroup_cli_restores_products(db: World, monkeypatch: pytest.MonkeyPatch) -> None:
    first = add_canonical(db, "Canónico A")
    second = add_canonical(db, "Canónico B")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=second)
    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Nuevo")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    args = argparse.Namespace(regroup_id=result.regroup_id, run_id=None)
    code = catalog_cli._undo_regroup(args)

    assert code == 0
    assert product_rows(db.session, (p2,))[p2].canonical_id == second
    assert canonical_row(db.session, first).name == "Canónico A"


def test_load_grouping_rejects_a_repeated_product(tmp_path: Path) -> None:
    grouping = grouping_file(
        tmp_path,
        [
            {"product_ids": [1, 2], "name": "Uno"},
            {"product_ids": [2, 3], "name": "Dos"},
        ],
    )

    with pytest.raises(ValueError, match="appears in groups"):
        load_grouping(grouping)


def test_dry_run_reports_the_same_counts_as_a_real_run(db: World) -> None:
    only = add_canonical(db, "Canónico A")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=only)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=only)
    p3 = add_product(db, "p3", "Leche 3", canonical_id=only)
    groups = [RegroupGroup((p1, p2), "Leche A"), RegroupGroup((p3,), "Leche B")]

    dry = apply_regroup(
        db.session, plan_regroup(db.session, groups), source="f", run_id=None, dry_run=True
    )
    real = apply_regroup(
        db.session, plan_regroup(db.session, groups), source="f", run_id=None, dry_run=False
    )

    assert (dry.moved_products, len(dry.created), len(dry.updated), len(dry.retired)) == (
        real.moved_products,
        len(real.created),
        len(real.updated),
        len(real.retired),
    )
    assert len(real.created) == 1
    assert real.updated == (only,)


def test_undo_refuses_when_a_later_merge_retired_a_source_canonical(db: World) -> None:
    source = add_canonical(db, "Origen")
    target = add_canonical(db, "Destino")
    other = add_canonical(db, "Otro")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=source)
    p2 = add_product(db, "p2", "Leche 2", canonical_id=source)
    p3 = add_product(db, "p3", "Leche 3", canonical_id=target)
    p4 = add_product(db, "p4", "Leche 4", canonical_id=target)
    plan = plan_regroup(db.session, [RegroupGroup((p3, p4, p1), "Destino")])
    result = apply_regroup(db.session, plan, source="f", run_id=None, dry_run=False)
    assert result.retired == ()  # the source keeps p2
    db.session.execute(
        text(
            "insert into canonical_merge (target_canonical_id, kind, sources, created_at) "
            "values (:other, 'key', cast(:sources as jsonb), now() + interval '1 second')"
        ),
        {"other": other, "sources": json.dumps([{"canonical_id": source, "product_ids": [p2]}])},
    )

    with pytest.raises(ValueError, match="canonical merge"):
        undo_regroup(db.session, result.regroup_id)


def test_undo_refuses_when_another_canonical_took_the_old_name(db: World) -> None:
    first = add_canonical(db, "Nombre viejo")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=first)
    plan = plan_regroup(db.session, [RegroupGroup((p1,), "Nombre nuevo")])
    result = apply_regroup(db.session, plan, source="f", run_id=None, dry_run=False)
    add_canonical(db, "Nombre viejo")

    with pytest.raises(ValueError, match="old name"):
        undo_regroup(db.session, result.regroup_id)


def add_leaf(world: World, key: str, name: str) -> int:
    leaf_id = world.session.execute(
        text(
            "insert into category (key, name, level, base_unit) "
            "values (:key, :name, 1, 'l') returning id"
        ),
        {"key": key, "name": name},
    ).scalar_one()
    world.session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) values (:id, :id, 0)"
        ),
        {"id": leaf_id},
    )
    return leaf_id


def size_row(session: Session, product_id: int):
    return session.execute(
        text(
            "select base_quantity, base_unit, pack_count, stated_quantity, stated_unit, "
            "  stated_pack_count, measures "
            "from chain_product where id = :id"
        ),
        {"id": product_id},
    ).one()


def add_price(world: World, product_id: int, price: str, per_unit: str) -> None:
    """A current price and one closed interval of the same price, both per stated unit."""
    world.session.execute(
        text(
            "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
            "  valid_from) values (:product, :zone, :price, :ppu, '2026-03-11T10:00Z')"
        ),
        {"product": product_id, "zone": world.zone_id, "price": price, "ppu": per_unit},
    )
    world.session.execute(
        text(
            "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
            "  valid_from, valid_to) values (:product, :zone, :price, :ppu, "
            "  '2026-03-09T12:00Z', '2026-03-11T10:00Z')"
        ),
        {"product": product_id, "zone": world.zone_id, "price": price, "ppu": per_unit},
    )


def unit_prices(world: World, product_id: int) -> tuple[Decimal, Decimal]:
    current = world.session.execute(
        text("select price_per_unit from price_current where chain_product_id = :id"),
        {"id": product_id},
    ).scalar_one()
    history = world.session.execute(
        text("select price_per_unit from price_history where chain_product_id = :id"),
        {"id": product_id},
    ).scalar_one()
    return current, history


def test_a_group_of_mixed_units_becomes_one_canonical_compared_in_one_unit(db: World) -> None:
    by_weight = add_canonical(db, "Mayonesa", base_unit="kg")
    by_volume = add_canonical(db, "Mayonesa (l)", base_unit="l")
    quantity = Decimal
    p1 = add_product(
        db,
        "p1",
        "Mayonesa 450 g",
        canonical_id=by_weight,
        base_quantity=quantity("0.45"),
        base_unit="kg",
    )
    p2 = add_product(
        db,
        "p2",
        "Mayonesa 225 g",
        canonical_id=by_weight,
        base_quantity=quantity("0.225"),
        base_unit="kg",
    )
    both = add_product(
        db,
        "p3",
        "Mayonesa 430 g (450 ml)",
        canonical_id=by_volume,
        base_quantity=quantity("0.45"),
        base_unit="l",
    )
    volume_only = add_product(
        db,
        "p4",
        "Mayonesa 500 ml",
        canonical_id=by_volume,
        base_quantity=quantity("0.5"),
        base_unit="l",
    )
    add_price(db, both, "2.15", "4.7778")
    add_price(db, volume_only, "2.00", "4.0000")

    plan = plan_regroup(db.session, [RegroupGroup((p1, p2, both, volume_only), "Mayonesa")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.rejected == ()
    assert plan.groups[0].target_canonical_id == by_weight
    assert result.retired == (by_volume,)
    assert canonical_row(db.session, by_weight).base_unit == "kg"
    # The product that states both measures is compared by weight and keeps its stated size.
    row = size_row(db.session, both)
    assert (row.base_quantity, row.base_unit, row.pack_count) == (quantity("0.43"), "kg", 1)
    assert (row.stated_quantity, row.stated_unit, row.stated_pack_count) == (
        quantity("0.45"),
        "l",
        1,
    )
    assert row.measures == {"kg": "0.4300", "l": "0.4500"}
    # Its unit prices follow, the history scaled by the same factor.
    assert unit_prices(db, both) == (quantity("5.0000"), quantity("5.0000"))
    # The one that states only its volume stays as it is sold: nothing is estimated.
    row = size_row(db.session, volume_only)
    assert (row.base_quantity, row.base_unit, row.stated_quantity) == (quantity("0.5"), "l", None)
    assert unit_prices(db, volume_only) == (quantity("4.0000"), quantity("4.0000"))

    undo_regroup(db.session, result.regroup_id)

    assert canonical_row(db.session, by_volume).base_unit == "l"
    row = size_row(db.session, both)
    assert (row.base_quantity, row.base_unit, row.stated_quantity) == (quantity("0.45"), "l", None)
    assert unit_prices(db, both) == (quantity("4.7778"), quantity("4.7778"))


def test_the_unit_of_a_canonical_is_the_one_most_of_its_products_state(db: World) -> None:
    stale = add_canonical(db, "Chocolate con leche", base_unit="ud")
    tied = add_canonical(db, "Tortillas de trigo", base_unit="ud")
    unsized = add_canonical(db, "Escoba", base_unit="ud")
    capsules = add_canonical(db, "Café en cápsulas", base_unit="kg")
    add_product(db, "p1", "Chocolate 100 g", canonical_id=stale, base_unit="kg")
    add_product(db, "p2", "Chocolate", canonical_id=stale, base_quantity=None, base_unit=None)
    add_product(db, "p3", "Tortillas unidad", canonical_id=tied, base_unit="ud")
    add_product(db, "p4", "Tortillas", canonical_id=tied, base_unit="kg")
    add_product(db, "p5", "Escoba", canonical_id=unsized, base_quantity=None, base_unit=None)
    counted = [
        add_product(
            db,
            f"c{index}",
            "Café 10 cápsulas",
            canonical_id=capsules,
            base_quantity=Decimal(10),
            base_unit="ud",
        )
        for index in range(2)
    ]
    weighed = add_product(
        db,
        "c9",
        "Café 10 cápsulas 52 g",
        canonical_id=capsules,
        base_quantity=Decimal("0.052"),
        base_unit="kg",
    )

    first = sync_comparable_sizes(db.session)

    assert canonical_row(db.session, stale).base_unit == "kg"
    # A tie keeps the unit the canonical has; without sized products nothing changes either.
    assert canonical_row(db.session, tied).base_unit == "ud"
    assert canonical_row(db.session, unsized).base_unit == "ud"
    # Every capsule product states its count and one also its weight: compared by count.
    assert canonical_row(db.session, capsules).base_unit == "ud"
    assert first.canonicals == 2
    row = size_row(db.session, weighed)
    assert (row.base_quantity, row.base_unit, row.stated_unit) == (Decimal(10), "ud", "kg")
    assert size_row(db.session, counted[0]).stated_unit is None
    # One tied product does not state the unit of its canonical.
    assert first.off_unit == 1

    second = sync_comparable_sizes(db.session)

    assert (second.measures, second.canonicals, second.products) == (0, 0, 0)
    assert second.off_unit == 1


def test_syncing_one_product_never_moves_the_unit_of_its_canonical(db: World) -> None:
    canonical = add_canonical(db, "Café en cápsulas", base_unit="ud")
    add_product(
        db,
        "p1",
        "Café 10 cápsulas",
        canonical_id=canonical,
        base_quantity=Decimal(10),
        base_unit="ud",
    )
    arrived = [
        add_product(
            db,
            f"n{index}",
            "Café 10 cápsulas 52 g",
            canonical_id=canonical,
            base_quantity=Decimal("0.052"),
            base_unit="kg",
        )
        for index in range(3)
    ]
    db.session.execute(
        text("update canonical_product set base_unit = 'l' where id = :id"), {"id": canonical}
    )

    result = sync_comparable_sizes(db.session, products=arrived[:1])

    # The canonical keeps the unit it had, right or wrong: only the full pass decides it.
    assert canonical_row(db.session, canonical).base_unit == "l"
    assert result.canonicals == 0
    assert size_row(db.session, arrived[0]).base_unit == "kg"

    sync_comparable_sizes(db.session)

    assert canonical_row(db.session, canonical).base_unit == "ud"
    assert [size_row(db.session, product).base_unit for product in arrived] == ["ud"] * 3


def test_a_reused_canonical_takes_the_unit_of_the_products_it_receives(db: World) -> None:
    target = add_canonical(db, "Chocolate con leche", base_unit="ud")
    other = add_canonical(db, "Chocolate con leche en tableta", base_unit="kg")
    sizeless = {"base_quantity": None, "base_unit": None}
    p1 = add_product(db, "p1", "Chocolate", canonical_id=target, **sizeless)
    p2 = add_product(db, "p2", "Chocolate 2", canonical_id=target, **sizeless)
    p3 = add_product(db, "p3", "Chocolate 100 g", canonical_id=other, base_unit="kg")

    plan = plan_regroup(db.session, [RegroupGroup((p1, p2, p3), "Chocolate con leche")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.groups[0].target_canonical_id == target
    assert canonical_row(db.session, target).base_unit == "kg"
    assert result.retired == (other,)


def test_a_group_with_a_leaf_moves_its_canonical_there_and_undo_brings_it_back(db: World) -> None:
    leaf = add_leaf(db, "bebidas", "Bebidas")
    only = add_canonical(db, "Zumo de naranja")
    p1 = add_product(db, "p1", "Zumo 1", canonical_id=only)
    p2 = add_product(db, "p2", "Zumo 2", canonical_id=only)

    plan = plan_regroup(
        db.session, [RegroupGroup((p1, p2), "Zumo de naranja", category_key="bebidas")]
    )
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.rejected == ()
    assert result.updated == (only,)
    assert result.moved_products == 0
    assert canonical_row(db.session, only).category_id == leaf
    assert result.regroup_id is not None
    undo_regroup(db.session, result.regroup_id)
    assert canonical_row(db.session, only).category_id == db.categories["hogar"]


def test_a_group_with_an_unknown_leaf_is_rejected(db: World) -> None:
    only = add_canonical(db, "Zumo de naranja")
    p1 = add_product(db, "p1", "Zumo 1", canonical_id=only)

    plan = plan_regroup(
        db.session, [RegroupGroup((p1,), "Zumo de naranja", category_key="no_such_leaf")]
    )

    assert plan.groups == ()
    assert plan.rejected == ((0, "unknown leaf"),)
    assert canonical_row(db.session, only).category_id == db.categories["hogar"]


def test_a_split_keeps_the_card_even_when_the_part_set_apart_is_larger(db: World) -> None:
    card = add_canonical(db, "Paté de cerdo")
    stays = add_product(db, "p1", "Paté 1", canonical_id=card)
    goes = [add_product(db, f"p{n}", f"Paté suave {n}", canonical_id=card) for n in (2, 3, 4)]

    plan = plan_regroup(
        db.session,
        [
            RegroupGroup((stays,), "Paté de cerdo", keep_canonical_id=card),
            RegroupGroup(tuple(goes), "Paté de cerdo suave"),
        ],
    )
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.groups[0].target_canonical_id == card
    assert plan.groups[1].create is True
    assert canonical_row(db.session, card).name == "Paté de cerdo"
    created = result.created[0]
    assert canonical_row(db.session, created).name == "Paté de cerdo suave"
    moved = product_rows(db.session, (stays, *goes))
    assert moved[stays].canonical_id == card
    assert {moved[product].canonical_id for product in goes} == {created}


def test_a_group_whose_kept_canonical_is_gone_is_rejected_not_renamed_elsewhere(db: World) -> None:
    card = add_canonical(db, "Paté de cerdo")
    other = add_canonical(db, "Paté de hígado")
    p1 = add_product(db, "p1", "Paté 1", canonical_id=other)

    plan = plan_regroup(db.session, [RegroupGroup((p1,), "Paté de cerdo", keep_canonical_id=card)])

    assert plan.groups == ()
    assert plan.rejected == ((0, "kept canonical not available"),)
    assert canonical_row(db.session, other).name == "Paté de hígado"


def test_load_grouping_rejects_a_canonical_kept_twice(tmp_path: Path) -> None:
    grouping = grouping_file(
        tmp_path,
        [
            {"product_ids": [1], "name": "Uno", "keep_canonical_id": 7},
            {"product_ids": [2], "name": "Dos", "keep_canonical_id": 7},
        ],
    )

    with pytest.raises(ValueError, match="is kept by groups"):
        load_grouping(grouping)
