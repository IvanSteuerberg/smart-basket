"""Catalog tree, search and the process-wide preprocessor over the real seed."""

import os

import pytest
from sqlalchemy import text

from smart_basket.api.lexicon_cache import LexiconCache, default_cache
from tests.api.conftest import FakeClock, forget_category_caches

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


def node(nodes: list[dict], key: str) -> dict | None:
    for item in nodes:
        if item["key"] == key:
            return item
        found = node(item.get("children", []), key)
        if found is not None:
            return found
    return None


def test_categories_are_sections_groups_and_leaves(client, add_product):
    add_product("pan_molde", sku="pan-0")
    sections = client.get("/api/categories").json()["sections"]
    assert node(sections, "panaderia") is not None
    assert node(sections, "yogures") is not None

    section = node(sections, "panaderia")
    assert set(section) == {"key", "name", "children"}
    group = node(section["children"], "pan")
    assert set(group) == {"key", "name", "vague", "products", "listed", "children"}
    assert group["vague"] is False
    assert node(sections, "yogures")["vague"] is True
    # A leaf that holds nothing is not sent.
    assert len(group["children"]) == 1
    leaf = node(group["children"], "pan_molde")
    assert set(leaf) == {"key", "name", "base_unit", "products", "listed"}
    assert leaf["base_unit"] == "kg"
    assert leaf["products"] == 1


def test_stale_categories_are_left_out(client, session):
    session.execute(
        text(
            "insert into category (key, name, level) values ('vieja', 'Vieja (obsoleta vieja)', 1)"
        )
    )
    session.flush()
    sections = client.get("/api/categories").json()["sections"]
    assert node(sections, "vieja") is None


def test_a_stale_parent_does_not_break_its_children(client, session):
    parent_id = session.execute(
        text(
            "insert into category (key, name, level)"
            " values ('vieja', 'Vieja (obsoleta vieja)', 1) returning id"
        )
    ).scalar_one()
    session.execute(
        text(
            "insert into category (key, name, level, parent_id)"
            " values ('hija', 'Hija de la vieja', 2, :parent)"
        ),
        {"parent": parent_id},
    )
    session.flush()

    response = client.get("/api/categories")
    assert response.status_code == 200
    assert node(response.json()["sections"], "hija") is None

    results = client.get("/api/search", params={"q": "hija"}).json()["results"]
    assert results[0]["key"] == "hija"
    assert results[0]["path"] == ""


def test_products_count_availability_of_the_category_and_its_descendants(client, add_product):
    add_product("pan_molde", sku="pan-1")
    add_product("pan_molde", sku="pan-2")
    add_product("pan_molde", sku="pan-3", available=False)
    add_product("pan_molde", sku="pan-4", active=False)
    add_product("yogur_natural", sku="yogur-1")

    sections = client.get("/api/categories").json()["sections"]
    leaf = node(sections, "pan_molde")
    group = node(sections, "pan")
    assert leaf["products"] == 2
    assert group["products"] == 2
    assert node(sections, "yogur_natural")["products"] == 1


def test_listed_counts_products_under_the_leaf_of_their_canonical(client, session, add_product):
    add_product("pan_molde", sku="pan-1")
    moved = add_product("pan_molde", sku="pan-2")
    add_product("pan_molde", sku="pan-3", active=False)
    canonical = session.execute(
        text(
            "insert into canonical_product (category_id, name, base_unit)"
            " select id, 'Yogur de prueba', 'kg' from category where key = 'yogur_natural'"
            " returning id"
        )
    ).scalar_one()
    session.execute(
        text(
            "update chain_product set canonical_id = :canonical, match_method = 'rule'"
            " where id = :id"
        ),
        {"canonical": canonical, "id": moved},
    )
    session.flush()

    sections = client.get("/api/categories").json()["sections"]
    assert node(sections, "pan_molde")["listed"] == 1
    assert node(sections, "pan")["listed"] == 1
    assert node(sections, "yogur_natural")["listed"] == 1
    assert node(sections, "yogures")["listed"] == 1


def test_search_finds_the_most_specific_category_first(client):
    results = client.get("/api/search", params={"q": "pan de molde"}).json()["results"]
    assert results[0]["key"] == "pan_molde"
    assert results[0]["kind"] == "leaf"
    assert results[0]["path"] == "Panadería y pastelería › Pan"
    assert len(results) <= 10


def test_search_finds_the_yogurt_group(client):
    results = client.get("/api/search", params={"q": "yogurt"}).json()["results"]
    group = next(result for result in results if result["key"] == "yogures")
    assert group["kind"] == "group"
    assert group["path"] == "Lácteos y huevos"


def test_search_ignores_accents_and_typos(client):
    results = client.get("/api/search", params={"q": "platano"}).json()["results"]
    assert results[0]["key"] == "platano"
    results = client.get("/api/search", params={"q": "yogurt natural"}).json()["results"]
    assert results[0]["key"] == "yogur_natural"


def test_search_ranks_exact_and_prefix_matches_first(client):
    results = client.get("/api/search", params={"q": "pan"}).json()["results"]
    keys = [result["key"] for result in results]
    assert keys[0] == "pan"
    # The exact form first, then prefix matches such as "pan" in "barra de pan".
    assert "barra_pan" in keys


def test_search_marks_the_leaves_with_shades(client, session):
    session.execute(text("update category set exact_only = true where key = 'pan_molde'"))
    session.commit()

    results = client.get("/api/search", params={"q": "pan de molde"}).json()["results"]

    flags = {result["key"]: result["exact_only"] for result in results}
    assert flags["pan_molde"] is True
    assert flags["pan"] is False


_CANONICAL = text(
    "insert into canonical_product (category_id, name, variant_key, base_unit) "
    "select id, :name, '', base_unit from category where key = :key returning id"
)


def _merge_grape_into_apple(session) -> None:
    """«Uva» held a canonical that a merge took to «Manzana»: nothing is left under «Uva»."""
    grape = session.execute(_CANONICAL, {"name": "Uva blanca", "key": "uva"}).scalar_one()
    apple = session.execute(_CANONICAL, {"name": "Fruta", "key": "manzana"}).scalar_one()
    session.execute(
        text("update canonical_product set merged_into = :apple where id = :grape"),
        {"apple": apple, "grape": grape},
    )
    session.flush()


def test_search_leaves_out_an_emptied_category(client, session):
    results = client.get("/api/search", params={"q": "uva"}).json()["results"]
    assert "uva" in [result["key"] for result in results]
    default_cache.reset()
    _merge_grape_into_apple(session)

    results = client.get("/api/search", params={"q": "uva"}).json()["results"]
    assert "uva" not in [result["key"] for result in results]
    # «Pera» never held a canonical: the catalog may not be ingested yet, so it stays.
    results = client.get("/api/search", params={"q": "pera"}).json()["results"]
    assert results[0]["key"] == "pera"


def test_search_leaves_out_a_category_with_nothing_on_sale_today(client, session, add_product):
    canonical = session.execute(
        _CANONICAL, {"name": "Pan de molde blanco", "key": "pan_molde"}
    ).scalar_one()
    product = add_product("pan_molde", sku="molde-1")
    session.execute(
        text("update chain_product set canonical_id = :c, match_method = 'rule' where id = :p"),
        {"c": canonical, "p": product},
    )
    session.flush()

    def keys() -> list[str]:
        results = client.get("/api/search", params={"q": "pan de molde"}).json()["results"]
        return [result["key"] for result in results]

    assert keys()[0] == "pan_molde"
    session.execute(
        text("update chain_product set is_active = false where id = :p"), {"p": product}
    )
    session.flush()
    forget_category_caches()
    assert "pan_molde" not in keys()
    # Its products come back, and so does the category.
    session.execute(text("update chain_product set is_active = true where id = :p"), {"p": product})
    session.flush()
    forget_category_caches()
    assert keys()[0] == "pan_molde"


def test_search_leaves_out_a_leaf_that_joined_a_type_and_means_nothing(client, session):
    # «Pan de molde» went to the type of the loaves and nothing it held is on sale (0036).
    session.execute(
        text(
            "with k as (insert into category_consolidation (family_category_id, source, mapping) "
            "  select parent_id, 'test', '{}' from category where key = 'pan_molde' returning id) "
            "insert into category_consolidation_leaf "
            "  (consolidation_id, old_category_id, new_category_id, implied_values) "
            "select k.id, o.id, n.id, '{}' from k, category o, category n "
            "where o.key = 'pan_molde' and n.key = 'molde'"
        )
    )
    session.flush()
    results = client.get("/api/search", params={"q": "pan de molde"}).json()["results"]
    assert "pan_molde" not in [result["key"] for result in results]


def test_search_keeps_a_vague_node_that_lists_nothing_itself(client, session):
    # «Yogures» held a canonical once; what it offers is its options, not products of its own.
    session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "select id, 'Yogur suelto', '', 'ud' from category where key = 'yogures'"
        )
    )
    session.flush()
    results = client.get("/api/search", params={"q": "yogurt"}).json()["results"]
    assert "yogures" in [result["key"] for result in results]


def test_a_merge_refreshes_the_hidden_categories(session):
    clock = FakeClock()
    cache = LexiconCache(check_interval=60.0, clock=clock)
    grape = session.execute(text("select id from category where key = 'uva'")).scalar_one()
    assert grape not in cache.hidden_categories(session)

    _merge_grape_into_apple(session)
    clock.now += 61.0
    assert grape in cache.hidden_categories(session)


def test_search_needs_two_characters_once_stripped(client):
    for query in ("p", "", "   "):
        assert client.get("/api/search", params={"q": query}).status_code == 422


def test_preprocessor_is_reused_and_rebuilt_when_the_seed_changes(session):
    clock = FakeClock()
    cache = LexiconCache(check_interval=60.0, clock=clock)
    first = cache.preprocessor(session)
    assert cache.preprocessor(session) is first

    session.execute(text("insert into brand (name) values ('Marca de prueba')"))
    session.flush()
    clock.now += 30.0
    assert cache.preprocessor(session) is first

    clock.now += 31.0
    assert cache.preprocessor(session) is not first


def test_lexicon_is_rebuilt_when_a_category_is_renamed_or_its_forms_change(session):
    clock = FakeClock()
    cache = LexiconCache(check_interval=60.0, clock=clock)
    first = cache.preprocessor(session)
    forms = cache.search_forms(session)
    category_id = session.execute(
        text("select id from category where key = 'pan_molde'")
    ).scalar_one()
    assert forms[category_id][0] == "pan de molde"

    session.execute(
        text("update category set name = 'Pan de molde integral' where id = :id"),
        {"id": category_id},
    )
    session.flush()
    clock.now += 61.0
    assert cache.preprocessor(session) is not first
    assert cache.search_forms(session)[category_id][0] == "pan de molde integral"

    second = cache.preprocessor(session)
    session.execute(
        text("update category set forms = array['pan sandwich'] where id = :id"),
        {"id": category_id},
    )
    session.flush()
    clock.now += 61.0
    assert cache.preprocessor(session) is not second
    assert cache.search_forms(session)[category_id] == ("pan de molde integral", "pan sandwich")


def test_the_seeded_brands_read_the_chains_spellings_and_no_size_is_a_brand(session):
    from smart_basket.brands import Brands

    brands = Brands(session)
    assert brands.brand_for("Escalopín de lomo adobado ELPOZO bandeja 400 g") == "El Pozo"
    assert brands.brand_for("Tónica Premium Indian FEVER-TREE") == "Fever Tree"
    assert brands.brand_for("Licor LICOR 43 botella 70 cl") == "Licor 43"
    assert brands.brand_for("Gazpacho fresco tradicional 33 cl") is None
    assert brands.brand_for("Jamón de la casa") is None
    # Brands the chains also write in small letters («bombones lindor») are brands all the same.
    assert brands.brand_for("Bombones LINDT LINDOR leche 200 g") == "Lindor"
    assert brands.brand_for("Chocolatina Kit Kat 3x41,5 g Nestlé") == "Kit Kat"
    # Ordinary words are read from the list, never taken from a product name.
    assert brands.brand_for("Ambientador baño frescor de abril") is None
