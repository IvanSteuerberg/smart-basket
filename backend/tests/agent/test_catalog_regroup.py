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
            "price_current, chain_product_zone, chain_product, canonical_product, "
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


def test_a_mixed_units_group_is_rejected_without_moving_products(db: World) -> None:
    only = add_canonical(db, "Canónico A")
    p1 = add_product(db, "p1", "Leche 1", canonical_id=only, base_unit="l")
    p2 = add_product(db, "p2", "Leche 2", canonical_id=only, base_unit="kg")

    plan = plan_regroup(db.session, [RegroupGroup((p1, p2), "Leche")])
    result = apply_regroup(db.session, plan, source="fixture", run_id=None, dry_run=False)

    assert plan.rejected == ((0, "mixed units"),)
    assert result.moved_products == 0
    moved = product_rows(db.session, (p1, p2))
    assert moved[p1].canonical_id == only
    assert moved[p2].canonical_id == only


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
