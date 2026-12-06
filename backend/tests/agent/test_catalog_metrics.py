"""Catalog comparability and matching-autonomy metrics (I21 E4b), against PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_metrics import Ratio, catalog_metrics
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.embeddings import EMBEDDING_DIMENSIONS

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

MODEL = "fake-embedding"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def vector(*coordinates: float) -> list[float]:
    return [*coordinates, *([0.0] * (EMBEDDING_DIMENSIONS - len(coordinates)))]


class World:
    def __init__(self, session: Session, categories: dict[str, int]) -> None:
        self.session = session
        self.categories = categories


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
        session = Session(bind=connection, join_transaction_mode="create_savepoint")
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


def add_canonical(
    world: World,
    category_key: str,
    name: str,
    *,
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
    name_embedding: Sequence[float] | None = None,
    merged_into: int | None = None,
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, embedding, embedding_model, "
            "   name_embedding, merged_into) "
            "values (:category, :name, '', 'kg', cast(:vec as vector), :model, "
            "        cast(:name_vec as vector), :merged) returning id"
        ),
        {
            "category": world.categories[category_key],
            "name": name,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
            "name_vec": None if name_embedding is None else _literal(name_embedding),
            "merged": merged_into,
        },
    ).scalar_one()


def add_product(
    world: World,
    sku: str,
    name: str,
    *,
    canonical_id: int | None = None,
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
    is_active: bool = True,
    chain: str = "mercadona",
    first_seen: datetime | None = None,
    match_method: str | None = None,
    pending_review: bool = False,
) -> int:
    method = match_method
    if method is None and canonical_id is not None:
        method = "embedding"
    product_id = world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, canonical_id, match_method, embedding, "
            "   embedding_model, is_active, first_seen) "
            "values ((select id from chain where code = :chain), :sku, :name, :canonical, "
            "        :method, cast(:vec as vector), :model, :active, "
            "        coalesce(:first_seen, now())) returning id"
        ),
        {
            "chain": chain,
            "sku": sku,
            "name": name,
            "canonical": canonical_id,
            "method": method,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
            "active": is_active,
            "first_seen": first_seen,
        },
    ).scalar_one()
    if pending_review:
        world.session.execute(
            text("insert into match_review (chain_product_id) values (:id)"),
            {"id": product_id},
        )
    return product_id


def gold(items: Sequence[dict[str, object]]) -> dict[str, object]:
    return {"frozen_at": NOW.isoformat(), "seed": 1, "rule": "test", "items": list(items)}


def gold_item(product_id: int, canonical_id: int) -> dict[str, object]:
    return {"product_id": product_id, "canonical_id": canonical_id, "chain": "mercadona"}


def canonical_embedding(world: World, canonical_id: int) -> list[float]:
    return world.session.execute(
        text("select embedding::real[] as embedding from canonical_product where id = :id"),
        {"id": canonical_id},
    ).scalar_one()


def test_r1_counts_products_whose_canonical_bridges_two_chains(db):
    world = db
    shared = add_canonical(world, "platano", "Plátano")
    lonely = add_canonical(world, "platano", "Plátano solo")
    add_product(world, "M1", "Plátano Mercadona", canonical_id=shared)
    add_product(world, "C1", "Plátano Carrefour", canonical_id=shared, chain="carrefour")
    add_product(world, "M2", "Plátano solo", canonical_id=lonely)
    add_product(world, "M3", "Plátano inactivo", canonical_id=lonely, is_active=False)

    metrics = catalog_metrics(world.session, now=NOW)

    assert metrics.r1 == Ratio(2 / 3, 2, 3)


def test_r2_ignores_merged_and_productless_canonicals(db):
    world = db
    crowded = add_canonical(world, "platano", "Plátano")
    single = add_canonical(world, "platano", "Plátano canario")
    merged = add_canonical(world, "platano", "Plátano viejo", merged_into=crowded)
    empty = add_canonical(world, "platano", "Plátano vacío")
    add_product(world, "M1", "Plátano uno", canonical_id=crowded)
    add_product(world, "M2", "Plátano dos", canonical_id=crowded)
    add_product(world, "M3", "Plátano canario", canonical_id=single)
    add_product(world, "M4", "Plátano viejo", canonical_id=merged)
    add_product(world, "M5", "Plátano vacío", canonical_id=empty, is_active=False)

    metrics = catalog_metrics(world.session, now=NOW)

    assert metrics.r2 == Ratio(0.5, 1, 2)


def test_r4_leave_one_out_centroid_wins_and_is_rolled_back(db):
    world = db
    expected = add_canonical(
        world, "platano", "Plátano", embedding=vector(0, 0, 1), embedding_model=MODEL
    )
    add_canonical(
        world, "platano", "Zanahoria", embedding=vector(0.9, 0.435, 0), embedding_model=MODEL
    )
    for index in range(8):
        add_canonical(
            world,
            "platano",
            f"Distractor {index}",
            embedding=vector(0.9, 0.435, 0),
            embedding_model=MODEL,
        )
    add_product(
        world,
        "P2",
        "Plátano dos",
        canonical_id=expected,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    item = add_product(
        world,
        "P1",
        "Kxyz",
        canonical_id=expected,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    before = canonical_embedding(world, expected)

    metrics = catalog_metrics(world.session, gold=gold([gold_item(item, expected)]), now=NOW)

    assert metrics.r4_top8 == Ratio(1.0, 1, 1)
    assert metrics.r4_top1 == Ratio(1.0, 1, 1)
    assert metrics.r4_skipped == 0
    assert canonical_embedding(world, expected) == before


def test_r4_follows_a_canonical_merged_after_the_gold_was_frozen(db):
    world = db
    live = add_canonical(
        world, "platano", "Plátano", embedding=vector(1, 0, 0), embedding_model=MODEL
    )
    merged = add_canonical(
        world, "platano", "Plátano antiguo", embedding=vector(0, 0, 1), merged_into=live
    )
    item = add_product(
        world,
        "P1",
        "Kxyz",
        canonical_id=merged,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )

    metrics = catalog_metrics(world.session, gold=gold([gold_item(item, merged)]), now=NOW)

    assert metrics.r4_top1 == Ratio(1.0, 1, 1)


def test_r4_skips_gold_items_without_a_usable_product(db):
    world = db
    canonical = add_canonical(world, "platano", "Plátano")
    without_vector = add_product(world, "P1", "Plátano sin vector", canonical_id=canonical)

    metrics = catalog_metrics(
        world.session,
        gold=gold([gold_item(999_999, canonical), gold_item(without_vector, canonical)]),
        now=NOW,
    )

    assert metrics.r4_top8 == Ratio(None, 0, 0)
    assert metrics.r4_top1 == Ratio(None, 0, 0)
    assert metrics.r4_skipped == 2


def test_r5_is_none_without_audit_rows_and_uses_the_last_week(db):
    world = db
    assert catalog_metrics(world.session, now=NOW).r5 is None

    world.session.execute(
        text(
            "insert into catalog_auto_audit (day, sample_size, correct, tau, judge_model) "
            "values (:day, :sample, :correct, 0.9, 'judge')"
        ),
        {"day": NOW.date() - timedelta(days=1), "sample": 10, "correct": 7},
    )
    world.session.execute(
        text(
            "insert into catalog_auto_audit (day, sample_size, correct, tau, judge_model) "
            "values (:day, :sample, :correct, 0.9, 'judge')"
        ),
        {"day": NOW.date() - timedelta(days=10), "sample": 100, "correct": 0},
    )

    assert catalog_metrics(world.session, now=NOW).r5 == Ratio(0.7, 7, 10)


def test_r6_separates_fresh_automatic_assignments_and_pending_reviews(db):
    world = db
    canonical = add_canonical(world, "platano", "Plátano")
    recent = NOW - timedelta(days=2)
    old = NOW - timedelta(days=60)
    add_product(
        world, "A1", "Auto uno", canonical_id=canonical, first_seen=recent, match_method="rule"
    )
    add_product(
        world, "A2", "Auto dos", canonical_id=canonical, first_seen=recent, match_method="ean"
    )
    add_product(
        world,
        "R1",
        "Revisión",
        canonical_id=canonical,
        first_seen=recent,
        match_method="review",
        pending_review=True,
    )
    add_product(world, "N1", "Sin asignar", first_seen=recent)
    add_product(world, "O1", "Antiguo", canonical_id=canonical, first_seen=old, match_method="rule")

    metrics = catalog_metrics(world.session, now=NOW)

    assert metrics.new_products == 4
    assert metrics.r6_auto == Ratio(0.5, 2, 4)
    assert metrics.r6_review == Ratio(0.25, 1, 4)


def test_measuring_writes_nothing(db):
    world = db
    canonical = add_canonical(
        world, "platano", "Plátano", embedding=vector(0, 0, 1), embedding_model=MODEL
    )
    add_product(
        world,
        "P2",
        "Plátano dos",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    item = add_product(
        world,
        "P1",
        "Kxyz",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    tables = (
        "chain",
        "chain_product",
        "canonical_product",
        "match_review",
        "catalog_auto_audit",
    )
    before = {table: _count(world.session, table) for table in tables}
    expected = canonical_embedding(world, canonical)

    catalog_metrics(world.session, gold=gold([gold_item(item, canonical)]), now=NOW)

    assert {table: _count(world.session, table) for table in tables} == before
    assert canonical_embedding(world, canonical) == expected


def _count(session: Session, table: str) -> int:
    return int(session.execute(text(f"select count(*) from {table}")).scalar_one())


def _literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate catalog_auto_audit, catalog_leaf_proposal, agent_step, agent_run, "
            "product_match, match_review, chain_product, canonical_product, "
            "category_closure, category, chain_category, brand, chain restart identity cascade"
        )
    )
    for code, name in (("mercadona", "Mercadona"), ("carrefour", "Carrefour")):
        session.execute(
            text("insert into chain (code, name) values (:code, :name)"),
            {"code": code, "name": name},
        )
    specs = (
        ("frescos", "Frescos", 1, None),
        ("fruta", "Fruta", 2, "frescos"),
        ("platano", "Plátano", 3, "fruta"),
    )
    categories: dict[str, int] = {}
    for key, name, level, parent in specs:
        categories[key] = session.execute(
            text(
                "insert into category (key, name, level, parent_id) "
                "values (:key, :name, :level, :parent) returning id"
            ),
            {
                "key": key,
                "name": name,
                "level": level,
                "parent": categories.get(parent) if parent else None,
            },
        ).scalar_one()
    parents = {key: parent for key, _name, _level, parent in specs}
    for key in categories:
        depth = 0
        node: str | None = key
        while node is not None:
            session.execute(
                text(
                    "insert into category_closure (ancestor_id, descendant_id, depth) "
                    "values (:ancestor, :descendant, :depth)"
                ),
                {"ancestor": categories[node], "descendant": categories[key], "depth": depth},
            )
            node = parents[node]
            depth += 1
    return World(session, categories)
