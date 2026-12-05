"""Per-model vectors and resumable `reembed` (I20 E5), against a disposable PostgreSQL.

Each test opens a savepoint so `reembed`'s per-batch `commit()` stays inside the fixture's outer
transaction, which is rolled back afterwards.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.llm.base import LLMError
from smart_basket.matching.embeddings import (
    EMBEDDING_DIMENSIONS,
    build_canonical_text,
    build_product_text,
    embed_missing_canonicals,
    embed_missing_products,
    nearest_canonicals,
    reembed,
)

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


def vector(*coordinates: float) -> list[float]:
    return [*coordinates, *([0.0] * (EMBEDDING_DIMENSIONS - len(coordinates)))]


class FakeEmbeddingProvider:
    model = "fake-embedding"
    dimensions = EMBEDDING_DIMENSIONS

    def __init__(self, table: dict[str, Sequence[float]], model: str | None = None) -> None:
        self._table = {key: list(value) for key, value in table.items()}
        if model is not None:
            self.model = model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [list(self._table[text]) for text in texts]


class FailingSecondBatchProvider:
    """Fails on its second call, after the first batch was already committed."""

    model = "new-model"
    dimensions = EMBEDDING_DIMENSIONS

    def __init__(self, table: dict[str, Sequence[float]]) -> None:
        self._table = {key: list(value) for key, value in table.items()}
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        if self.calls == 2:
            raise LLMError("boom on the second batch")
        return [list(self._table[text]) for text in texts]


class RecordingProvider:
    model = "new-model"
    dimensions = EMBEDDING_DIMENSIONS

    def __init__(self, table: dict[str, Sequence[float]]) -> None:
        self._table = {key: list(value) for key, value in table.items()}
        self.seen: list[str] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.seen.extend(texts)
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
    variant_key: str = "",
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, embedding, embedding_model) "
            "values (:category, :name, :variant, 'kg', cast(:vec as vector), :model) "
            "returning id"
        ),
        {
            "category": world.categories[category_key],
            "name": name,
            "variant": variant_key,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
        },
    ).scalar_one()


def add_product(
    world: World,
    sku: str,
    name: str,
    *,
    chain_category: str = "fruta",
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
) -> int:
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, chain_category_id, embedding, embedding_model) "
            "values ((select id from chain where code = 'mercadona'), :sku, :name, :category, "
            "        cast(:vec as vector), :model) returning id"
        ),
        {
            "sku": sku,
            "name": name,
            "category": world.chain_categories[chain_category],
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
        },
    ).scalar_one()


def test_nearest_canonicals_never_compares_vectors_of_different_models(db):
    world = db
    left = add_canonical(world, "platano", "Alfa", embedding=vector(1, 0, 0), embedding_model="A")
    add_canonical(world, "platano", "Beta", embedding=vector(1, 0, 0), embedding_model="B")

    matches = nearest_canonicals(world.session, vector(1, 0, 0), model="A", top_k=5)

    assert [match.canonical_id for match in matches] == [left]


def test_embed_missing_stores_the_provider_model(db):
    world = db
    add_canonical(world, "platano", "Alfa")
    add_product(world, "M1", "Leche", chain_category="lacteos")
    provider = FakeEmbeddingProvider(
        {
            build_canonical_text("Alfa", "Plátano", ""): vector(1, 0, 0),
            build_product_text("Leche", "Lácteos"): vector(0, 1, 0),
        }
    )

    assert embed_missing_canonicals(world.session, provider) == 1
    assert embed_missing_products(world.session, provider) == 1

    models = world.session.execute(
        text(
            "select 'canonical' as kind, embedding_model from canonical_product "
            "union all select 'product', embedding_model from chain_product"
        )
    ).all()
    assert {row.embedding_model for row in models} == {"fake-embedding"}
    assert len(models) == 2


def test_reembed_is_resumable_after_a_midway_failure(db):
    world = db
    texts = {}
    for name in ("Alfa", "Beta", "Gamma", "Delta"):
        add_canonical(world, "platano", name, embedding=vector(1, 0, 0), embedding_model="old")
        texts[build_canonical_text(name, "Plátano", "")] = vector(1, 0, 0)

    failing = FailingSecondBatchProvider(texts)

    with pytest.raises(LLMError, match="second batch"):
        reembed(world.session, failing, model="new-model", batch_size=2)

    done = world.session.execute(
        text("select count(*) from canonical_product where embedding_model = 'new-model'")
    ).scalar_one()
    assert done == 2

    recording = RecordingProvider(texts)
    canonicals, products = reembed(world.session, recording, model="new-model", batch_size=2)

    assert (canonicals, products) == (2, 0)
    assert sorted(recording.seen) == sorted(
        build_canonical_text(name, "Plátano", "") for name in ("Gamma", "Delta")
    )
    remaining = world.session.execute(
        text(
            "select count(*) from canonical_product "
            "where embedding_model is distinct from 'new-model'"
        )
    ).scalar_one()
    assert remaining == 0


def test_reembed_rejects_a_provider_for_another_model(db):
    provider = FakeEmbeddingProvider({}, model="other-model")

    with pytest.raises(ValueError, match="does not match"):
        reembed(db.session, provider, model="new-model")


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
