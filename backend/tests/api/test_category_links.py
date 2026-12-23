"""A canonical listed under a sibling leaf as well as its own (decision 0030).

«Atún en aceite de oliva» lives in «Atún»; a link lists it under «Bonito» too. The listings,
their counts, a search naming the leaf and a generic line of the leaf all see it there; a link
that was turned down changes nothing.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.links import Verdict, coverage, store_verdicts, undo_batch
from smart_basket.recommender.catalog import _product_rows, _RowIndex
from tests.api.conftest import forget_category_caches
from tests.api.test_catalog import node
from tests.api.test_catalog_filters import ATUN, FilterCatalog, seed_filter_catalog
from tests.api.test_products import _scalar

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture
def catalog(session: Session) -> FilterCatalog:
    return seed_filter_catalog(session)


def _link(session: Session, canonical_id: int, key: str, *, accepted: bool = True) -> int:
    category_id = _scalar(session, "select id from category where key = :key", key=key)
    session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source)"
            " values (:canonical, :category, :accepted, 'llm')"
        ),
        {"canonical": canonical_id, "category": category_id, "accepted": accepted},
    )
    session.flush()
    forget_category_caches()
    return category_id


def _names(client, path: str, **params) -> list[str]:
    response = client.get(path, params={"size": 60, **params})
    assert response.status_code == 200, response.text
    return [item["name"] for item in response.json()["items"]]


def test_a_linked_canonical_is_listed_under_the_other_leaf(client, session, catalog):
    assert _names(client, "/api/products", category="bonito") == []
    _link(session, catalog.canonicals["atun"], "bonito")

    # A plain listing slices the cached catalog order; a filter reads the database.
    assert _names(client, "/api/products", category="bonito") == [ATUN]
    assert _names(client, "/api/products", category="bonito", chains="mercadona") == [ATUN]
    assert _names(client, "/api/canonicals", category="bonito") == [ATUN]
    assert _names(client, "/api/canonicals", category="bonito", chains="mercadona") == [ATUN]
    # Its own leaf keeps it.
    assert _names(client, "/api/products", category="atun") == [ATUN]
    assert _names(client, "/api/canonicals", category="atun", chains="mercadona") == [ATUN]


def test_a_search_naming_the_leaf_finds_the_linked_canonical(client, session, catalog):
    _link(session, catalog.canonicals["atun"], "bonito")
    assert ATUN in _names(client, "/api/products", q="bonito")
    assert ATUN in _names(client, "/api/canonicals", q="bonito")


def test_a_link_turned_down_lists_nothing(client, session, catalog):
    _link(session, catalog.canonicals["atun"], "bonito", accepted=False)
    assert _names(client, "/api/products", category="bonito") == []
    assert _names(client, "/api/canonicals", category="bonito", chains="mercadona") == []


def test_the_counts_include_a_linked_product_once(client, session, catalog):
    before = client.get("/api/categories").json()["sections"]
    assert node(before, "bonito") is None
    _link(session, catalog.canonicals["atun"], "bonito")
    sections = client.get("/api/categories").json()["sections"]

    assert node(sections, "bonito")["listed"] == 1
    assert node(sections, "atun")["listed"] == node(before, "atun")["listed"]
    # Under the group of both leaves the product counts once.
    assert node(sections, "conservas")["listed"] == node(before, "conservas")["listed"]


def _consolidate(session: Session, canonical_id: int, old: str, new: str) -> int:
    """Move a canonical from its leaf to an article type, as a consolidation leaves it."""
    ids = {
        key: _scalar(session, "select id from category where key = :key", key=key)
        for key in (old, new)
    }
    consolidation_id = _scalar(
        session,
        "insert into category_consolidation (family_category_id, source, mapping) "
        "select parent_id, 'test', '{}' from category where key = :key returning id",
        key=old,
    )
    params = {"id": consolidation_id, "old": ids[old], "new": ids[new], "canonical": canonical_id}
    session.execute(
        text(
            "insert into category_consolidation_leaf "
            "  (consolidation_id, old_category_id, new_category_id, implied_values) "
            "values (:id, :old, :new, '{}')"
        ),
        params,
    )
    session.execute(
        text(
            "insert into category_consolidation_canonical (consolidation_id, canonical_id, "
            "  old_category_id, new_category_id, old_variant_key, new_variant_key) "
            "select :id, c.id, :old, :new, c.variant_key, c.variant_key "
            "from canonical_product c where c.id = :canonical"
        ),
        params,
    )
    session.execute(
        text("update canonical_product set category_id = :new where id = :canonical"), params
    )
    session.flush()
    forget_category_caches()
    return consolidation_id


def test_a_leaf_that_went_to_a_type_still_answers_with_what_it_held(client, session, catalog):
    consolidation = _consolidate(session, catalog.canonicals["atun"], "atun", "bonito")

    # An old address and a search with the old name find it; the type lists it as its own.
    assert _names(client, "/api/canonicals", category="atun") == [ATUN]
    assert _names(client, "/api/products", category="atun", chains="mercadona") == [ATUN]
    assert ATUN in _names(client, "/api/products", q="atun")
    assert _names(client, "/api/canonicals", category="bonito") == [ATUN]
    # The filters offer the type only.
    sections = client.get("/api/categories").json()["sections"]
    assert node(sections, "atun")["listed"] == 0
    assert node(sections, "bonito")["listed"] >= 1

    # A type stands for what it holds: the link of another leaf adds nothing to it.
    other = next(id_ for key, id_ in catalog.canonicals.items() if key != "atun")
    _link(session, other, "bonito")
    assert _names(client, "/api/canonicals", category="bonito", chains="mercadona") == [ATUN]

    session.execute(
        text("update category_consolidation set undone_at = now() where id = :id"),
        {"id": consolidation},
    )
    forget_category_caches()
    assert _names(client, "/api/canonicals", category="atun", chains="mercadona") == []


def test_a_generic_line_of_the_leaf_takes_the_linked_canonical(session, catalog):
    zone = _scalar(
        session,
        "select zone_id from price_current where chain_product_id = :p limit 1",
        p=catalog.products["atun"],
    )
    bonito = _link(session, catalog.canonicals["atun"], "bonito")

    rows = _product_rows(session, {zone}, {bonito}, set(), set())
    assert [row["product_id"] for row in rows] == [catalog.products["atun"]]
    # A promotion on «Bonito» does not reach it: only the generic lines are widened.
    assert bonito not in rows[0]["ancestor_ids"]
    assert bonito in rows[0]["link_ancestor_ids"]
    index = _RowIndex(rows)
    assert [row["product_id"] for row in index.by_ancestor[bonito]] == [catalog.products["atun"]]
    conservas = _scalar(session, "select id from category where key = 'conservas'")
    assert len(index.by_ancestor[conservas]) == 1


def test_verdicts_are_stored_counted_and_undone(session):
    # «Bonito en aceite» names two words; a canonical of «Atún» that says both is a candidate.
    session.execute(text("update category set name = 'Bonito en aceite' where key = 'bonito'"))
    insert = text(
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "select id, :name, '', base_unit from category where key = :key returning id"
    )
    tuna = session.execute(
        insert, {"name": "Bonito del norte en aceite", "key": "atun"}
    ).scalar_one()
    session.execute(
        text(
            "insert into chain_product"
            " (chain_id, chain_sku, name, canonical_id, match_method, is_active) "
            "select id, 'links-1', 'Bonito del norte en aceite', :canonical, 'rule', true "
            "from chain where code = 'mercadona'"
        ),
        {"canonical": tuna},
    )
    bonito = session.execute(insert, {"name": "Bonito en escabeche", "key": "bonito"}).scalar_one()
    session.execute(
        text(
            "insert into chain_product"
            " (chain_id, chain_sku, name, canonical_id, match_method, is_active) "
            "select id, 'links-2', 'Bonito en escabeche', :canonical, 'rule', true "
            "from chain where code = 'mercadona'"
        ),
        {"canonical": bonito},
    )
    session.flush()

    before = coverage(session)
    assert any(c.canonical_id == tuna and c.to_key == "bonito" for c in before.unreviewed)

    written = store_verdicts(
        session,
        [Verdict(tuna, "bonito", True), Verdict(tuna, "atun", True)],
        batch="test-links",
    )
    # Its own leaf is never a link.
    assert written == 1
    after = coverage(session)
    assert after.linked == before.linked + 1
    assert len(after.unreviewed) == len(before.unreviewed) - 1
    # A second batch does not overwrite the verdict.
    assert store_verdicts(session, [Verdict(tuna, "bonito", False)], batch="other") == 0

    assert undo_batch(session, "test-links") == 1
    assert len(coverage(session).unreviewed) == len(before.unreviewed)
