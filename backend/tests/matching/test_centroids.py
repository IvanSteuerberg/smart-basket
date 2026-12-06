"""Canonical centroids and hybrid vector-plus-trigram search (I21 E3), against PostgreSQL."""

from __future__ import annotations

import math
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.matching.embeddings import (
    EMBEDDING_DIMENSIONS,
    build_canonical_text,
    embed_missing_canonicals,
    nearest_canonicals_hybrid,
    reembed,
    refresh_centroids,
)

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

MODEL = "fake-embedding"


def vector(*coordinates: float) -> list[float]:
    return [*coordinates, *([0.0] * (EMBEDDING_DIMENSIONS - len(coordinates)))]


class FakeEmbeddingProvider:
    model = MODEL
    dimensions = EMBEDDING_DIMENSIONS

    def __init__(self, table: dict[str, Sequence[float]], model: str | None = None) -> None:
        self._table = {key: list(value) for key, value in table.items()}
        if model is not None:
            self.model = model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [list(self._table[text]) for text in texts]


@dataclass
class World:
    session: Session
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
        # `reembed` commits per batch; a savepoint keeps those commits inside the outer
        # transaction so the teardown rollback still leaves the database clean.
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
    base_unit: str = "kg",
    merged_into: int | None = None,
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, embedding, embedding_model, "
            "   name_embedding, merged_into) "
            "values (:category, :name, '', :unit, cast(:vec as vector), :model, "
            "        cast(:name_vec as vector), :merged) returning id"
        ),
        {
            "category": world.categories[category_key],
            "name": name,
            "unit": base_unit,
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
) -> int:
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, chain_category_id, canonical_id, match_method, "
            "   embedding, embedding_model, is_active) "
            "values ((select id from chain where code = 'mercadona'), :sku, :name, :category, "
            "        :canonical, :method, cast(:vec as vector), :model, :active) returning id"
        ),
        {
            "sku": sku,
            "name": name,
            "category": world.chain_categories["fruta"],
            "canonical": canonical_id,
            "method": None if canonical_id is None else "embedding",
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
            "active": is_active,
        },
    ).scalar_one()


def canonical_row(world: World, canonical_id: int) -> dict[str, object]:
    row = (
        world.session.execute(
            text(
                "select embedding::real[] as embedding, embedding_model, "
                "  name_embedding::real[] as name_embedding "
                "from canonical_product where id = :id"
            ),
            {"id": canonical_id},
        )
        .mappings()
        .one()
    )
    return dict(row)


def test_refresh_centroids_stores_the_normalized_mean_of_active_products(db):
    world = db
    canonical = add_canonical(
        world, "platano", "Plátano", embedding=vector(0, 0, 1), embedding_model="old"
    )
    add_product(
        world,
        "P1",
        "Plátano uno",
        canonical_id=canonical,
        embedding=vector(3, 4, 0),
        embedding_model=MODEL,
    )
    add_product(
        world,
        "P2",
        "Plátano dos",
        canonical_id=canonical,
        embedding=vector(0, 1, 0),
        embedding_model=MODEL,
    )
    add_product(
        world,
        "P3",
        "Plátano tres",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
        is_active=False,
    )
    add_product(
        world,
        "P4",
        "Plátano cuatro",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model="other",
    )
    add_product(world, "P5", "Plátano cinco", canonical_id=canonical, embedding_model=MODEL)

    assert refresh_centroids(world.session, model=MODEL) == 1

    row = canonical_row(world, canonical)
    assert row["embedding_model"] == MODEL
    expected = [3 / math.sqrt(34), 5 / math.sqrt(34), 0.0]
    assert row["embedding"][:3] == pytest.approx(expected)
    assert math.sqrt(sum(value * value for value in row["embedding"])) == pytest.approx(1, abs=1e-5)


def test_refresh_centroids_falls_back_to_the_name_embedding(db):
    world = db
    with_name = add_canonical(
        world,
        "platano",
        "Plátano",
        embedding=vector(1, 0, 0),
        embedding_model="old",
        name_embedding=vector(0, 1, 0),
    )
    without_name = add_canonical(
        world, "platano", "Plátano canario", embedding=vector(1, 0, 0), embedding_model="old"
    )

    assert refresh_centroids(world.session, model=MODEL) == 1

    row = canonical_row(world, with_name)
    assert row["embedding"][:3] == pytest.approx([0.0, 1.0, 0.0])
    assert row["embedding_model"] == MODEL
    assert canonical_row(world, without_name)["embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])


def test_refresh_centroids_ignores_merged_canonicals(db):
    world = db
    target = add_canonical(world, "platano", "Plátano", embedding=vector(0, 1, 0))
    merged = add_canonical(
        world, "platano", "Plátano viejo", embedding=vector(1, 0, 0), merged_into=target
    )
    add_product(
        world,
        "P1",
        "Plátano viejo",
        canonical_id=merged,
        embedding=vector(0, 0, 1),
        embedding_model=MODEL,
    )

    assert refresh_centroids(world.session, model=MODEL) == 0
    assert canonical_row(world, merged)["embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])


def test_refresh_centroids_only_touches_the_given_ids(db):
    world = db
    first = add_canonical(world, "platano", "Plátano")
    second = add_canonical(world, "platano", "Plátano canario")
    add_product(
        world,
        "P1",
        "Plátano",
        canonical_id=first,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    add_product(
        world,
        "P2",
        "Plátano canario",
        canonical_id=second,
        embedding=vector(0, 1, 0),
        embedding_model=MODEL,
    )

    assert refresh_centroids(world.session, [first], model=MODEL) == 1
    assert canonical_row(world, first)["embedding_model"] == MODEL
    assert canonical_row(world, second)["embedding"] is None

    assert refresh_centroids(world.session, model=MODEL) == 1
    assert canonical_row(world, second)["embedding_model"] == MODEL


def test_refresh_centroids_is_idempotent(db):
    world = db
    canonical = add_canonical(world, "platano", "Plátano")
    add_product(
        world,
        "P1",
        "Plátano",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )

    assert refresh_centroids(world.session, model=MODEL) == 1
    assert refresh_centroids(world.session, model=MODEL) == 0


def test_refresh_centroids_relabels_a_matching_vector_of_another_model(db):
    world = db
    canonical = add_canonical(
        world, "platano", "Plátano", embedding=vector(1, 0, 0), embedding_model="old-model"
    )
    add_product(
        world,
        "P1",
        "Plátano",
        canonical_id=canonical,
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )

    assert refresh_centroids(world.session, model=MODEL) == 1
    assert canonical_row(world, canonical)["embedding_model"] == MODEL
    assert refresh_centroids(world.session, model=MODEL) == 0


def test_embed_missing_canonicals_writes_the_name_embedding(db):
    world = db
    canonical = add_canonical(world, "platano", "Alfa")
    provider = FakeEmbeddingProvider({build_canonical_text("Alfa", "Plátano", ""): vector(1, 0, 0)})

    assert embed_missing_canonicals(world.session, provider) == 1

    row = canonical_row(world, canonical)
    assert row["embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])
    assert row["name_embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])


def test_reembed_writes_the_name_embedding(db):
    world = db
    canonical = add_canonical(
        world, "platano", "Alfa", embedding=vector(0, 1, 0), embedding_model="old"
    )
    provider = FakeEmbeddingProvider(
        {build_canonical_text("Alfa", "Plátano", ""): vector(1, 0, 0)}, model="new-model"
    )

    assert reembed(world.session, provider, model="new-model") == (1, 0)

    row = canonical_row(world, canonical)
    assert row["embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])
    assert row["name_embedding"][:3] == pytest.approx([1.0, 0.0, 0.0])


def test_hybrid_rescues_a_canonical_that_only_the_trigram_list_finds(db):
    world = db
    target = add_canonical(
        world, "leche", "Leche entera", embedding=vector(0, 1, 0), embedding_model=MODEL
    )
    add_canonical(world, "leche", "Pan integral", embedding=vector(1, 0, 0), embedding_model=MODEL)

    matches = nearest_canonicals_hybrid(
        world.session, vector(1, 0, 0), "leche entera", model=MODEL, top_k=2, pool=1
    )

    assert target in [match.canonical_id for match in matches]


def test_hybrid_filters_by_base_unit(db):
    world = db
    kilo = add_canonical(
        world,
        "leche",
        "Leche entera",
        base_unit="kg",
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )
    litre = add_canonical(
        world,
        "leche",
        "Leche entera clásica",
        base_unit="l",
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
    )

    matches = nearest_canonicals_hybrid(
        world.session, vector(1, 0, 0), "leche entera", model=MODEL, base_unit="kg"
    )

    assert [match.canonical_id for match in matches] == [kilo]
    assert litre not in [match.canonical_id for match in matches]


def test_hybrid_excludes_merged_and_other_model_canonicals(db):
    world = db
    target = add_canonical(
        world, "leche", "Leche desnatada", embedding=vector(1, 0, 0), embedding_model=MODEL
    )
    add_canonical(
        world,
        "leche",
        "Leche entera",
        embedding=vector(1, 0, 0),
        embedding_model=MODEL,
        merged_into=target,
    )
    add_canonical(
        world, "leche", "Pan integral", embedding=vector(1, 0, 0), embedding_model="other"
    )
    add_canonical(
        world, "leche", "Zapato de agua", embedding=vector(1, 0, 0), embedding_model="other"
    )

    matches = nearest_canonicals_hybrid(
        world.session, vector(1, 0, 0), "leche", model=MODEL, top_k=10
    )

    assert [match.canonical_id for match in matches] == [target]


def test_hybrid_orders_by_the_sum_of_reciprocal_ranks(db):
    world = db
    in_both = add_canonical(
        world, "leche", "Leche entera", embedding=vector(0.6, 0.8), embedding_model=MODEL
    )
    add_canonical(
        world, "leche", "Zapato de agua", embedding=vector(1, 0, 0), embedding_model=MODEL
    )

    matches = nearest_canonicals_hybrid(
        world.session, vector(1, 0, 0), "leche entera", model=MODEL, top_k=2, pool=2
    )

    assert matches[0].canonical_id == in_both
    assert matches[0].similarity == pytest.approx(0.6)
    assert len(matches) == 2


def test_hybrid_top_k_and_similarity_of_a_trigram_only_candidate(db):
    world = db
    target = add_canonical(
        world, "leche", "Leche entera", embedding=vector(0, 1, 0), embedding_model="other"
    )
    add_canonical(world, "leche", "Pan integral", embedding=vector(1, 0, 0), embedding_model=MODEL)

    matches = nearest_canonicals_hybrid(
        world.session, vector(1, 0, 0), "leche entera", model=MODEL, top_k=5, pool=1
    )

    by_id = {match.canonical_id: match for match in matches}
    assert target in by_id
    assert by_id[target].similarity == 0.0
    assert (
        len(
            nearest_canonicals_hybrid(
                world.session, vector(1, 0, 0), "leche entera", model=MODEL, top_k=1, pool=1
            )
        )
        == 1
    )
    assert (
        nearest_canonicals_hybrid(
            world.session, vector(1, 0, 0), "leche entera", model=MODEL, top_k=0
        )
        == []
    )


def _literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate catalog_leaf_proposal, agent_step, agent_run, product_match, "
            "match_review, chain_product, canonical_product, category_closure, category, "
            "chain_category, brand, chain restart identity cascade"
        )
    )
    session.execute(text("insert into chain (code, name) values ('mercadona', 'Mercadona')"))
    specs = (
        ("frescos", "Frescos", 1, None),
        ("fruta", "Fruta", 2, "frescos"),
        ("platano", "Plátano", 3, "fruta"),
        ("lacteos", "Lácteos", 2, "frescos"),
        ("leche", "Leche", 3, "lacteos"),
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
    chain_categories = {}
    for code, name, key in (("2", "Fruta", "fruta"), ("3", "Lácteos", "lacteos")):
        chain_categories[key] = session.execute(
            text(
                "insert into chain_category (chain_id, code, name, category_id) "
                "values ((select id from chain where code = 'mercadona'), :code, :name, :category) "
                "returning id"
            ),
            {"code": code, "name": name, "category": categories[key]},
        ).scalar_one()
    return World(session, categories, chain_categories)
