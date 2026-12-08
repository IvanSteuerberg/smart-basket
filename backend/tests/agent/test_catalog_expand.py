"""Taxonomy expansion keys new canonicals by their identity attributes (iteration 21 E1b).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
pgvector and pg_trgm. Names and attribute classes are synthetic.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_expand import expand_catalog_taxonomy
from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic catalog."""

    session: Session
    group_id: int
    leaf_id: int
    product_id: int


class _FakeProvider:
    """A provider that answers with the items a test seeds, without any network call."""

    name = "fake"

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        return self.answer

    def generate_text(self, prompt: str) -> str:
        return ""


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


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate catalog_leaf_proposal, canonical_merge, canonical_split, variant_attribute, "
            "agent_step, agent_run, price_current, chain_product_zone, product_match, "
            "chain_product, canonical_product, category_closure, category, chain_category, "
            "zone, chain restart identity cascade"
        )
    )
    chain_id = session.execute(
        text("insert into chain (code, name) values ('mercadona', 'Mercadona') returning id")
    ).scalar_one()
    section_id = session.execute(
        text(
            "insert into category (key, name, level) values ('frescos', 'Frescos', 1) returning id"
        )
    ).scalar_one()
    group_id = session.execute(
        text(
            "insert into category (key, name, level, parent_id) "
            "values ('lacteos', 'Lácteos', 2, :parent) returning id"
        ),
        {"parent": section_id},
    ).scalar_one()
    leaf_id = session.execute(
        text(
            "insert into category (key, name, level, parent_id, base_unit) "
            "values ('leche', 'Leche', 3, :parent, 'l') returning id"
        ),
        {"parent": group_id},
    ).scalar_one()
    for category_id, parent_id in (
        (section_id, None),
        (group_id, section_id),
        (leaf_id, group_id),
    ):
        session.execute(
            text(
                "insert into category_closure (ancestor_id, descendant_id, depth) "
                "values (:id, :id, 0)"
            ),
            {"id": category_id},
        )
        if parent_id is not None:
            session.execute(
                text(
                    "insert into category_closure (ancestor_id, descendant_id, depth) "
                    "select ancestor_id, :child, depth + 1 "
                    "from category_closure where descendant_id = :parent"
                ),
                {"child": category_id, "parent": parent_id},
            )
    chain_category_id = session.execute(
        text(
            "insert into chain_category (chain_id, code, name, category_id) "
            "values (:chain, '1', 'Lácteos', :category) returning id"
        ),
        {"chain": chain_id, "category": group_id},
    ).scalar_one()
    product_id = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, chain_category_id) "
            "values (:chain, 'L1', 'Leche entera gama oro mini 1 l', :category) returning id"
        ),
        {"chain": chain_id, "category": chain_category_id},
    ).scalar_one()
    return World(session=session, group_id=group_id, leaf_id=leaf_id, product_id=product_id)


def test_a_new_canonical_drops_preference_and_size_tokens(db: World) -> None:
    world = db
    world.session.execute(
        text(
            "insert into variant_attribute (token, class, source) "
            "values ('gama_oro', 'preference', 'rule'), ('mini', 'size', 'rule')"
        )
    )
    answer = {
        "items": [
            {
                "product_id": world.product_id,
                "mode": "existing_category_variant",
                "existing_category_id": world.leaf_id,
                "leaf_name": "",
                "parent_group_id": world.group_id,
                "variant_key": "gama_oro|integral|mini",
            }
        ]
    }

    summary = expand_catalog_taxonomy(
        world.session,
        lambda: _FakeProvider(answer),
        max_workers=1,
        retry_delays=(),
    )

    assert summary == {"assigned": 1, "new_leaves": 0, "new_variants": 1}
    canonical = world.session.execute(
        text(
            "select c.name, c.variant_key, cp.preference_tags "
            "from chain_product cp join canonical_product c on c.id = cp.canonical_id "
            "where cp.id = :product"
        ),
        {"product": world.product_id},
    ).one()
    assert canonical.variant_key == "integral"
    assert canonical.name == "Leche — integral"
    assert canonical.preference_tags == ["gama_oro"]
