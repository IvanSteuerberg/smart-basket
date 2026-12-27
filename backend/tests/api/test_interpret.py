"""List interpretation through the API, with fake LLM providers (no network)."""

import os
from decimal import Decimal

import pytest
from sqlalchemy import text

from smart_basket.api.catalog import get_llm_provider
from smart_basket.llm import LLMError

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


class FakeProvider:
    name = "fake"

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    def generate_json(self, system, user, schema):
        self.calls.append(user)
        if self.error:
            raise self.error
        return self.answer

    def generate_text(self, prompt):
        return ""


def with_provider(client, provider):
    client.app.dependency_overrides[get_llm_provider] = lambda: provider


def test_rule_lines_are_interpreted_without_the_llm(client):
    provider = FakeProvider()
    with_provider(client, provider)
    response = client.post("/api/interpret", json={"text": "2 l de leche entera"})
    assert response.status_code == 200
    body = response.json()
    assert body["llm_used"] is False
    assert body["degraded"] is False
    assert provider.calls == []

    item = body["items"][0]
    assert set(item) == {
        "line",
        "text",
        "item",
        "quantity",
        "unit",
        "category_key",
        "category_name",
        "brand",
        "alternatives",
        "resolved",
        "needs_llm",
        "exact_only",
        "generic",
        "usual_names",
        "image_url",
        "options",
    }
    assert item["image_url"] is None
    assert item["options"] == []
    assert item["line"] == 0
    assert item["quantity"] == "2"
    assert item["unit"] == "l"
    assert item["category_key"] == "leche"
    assert item["category_name"] == "Leche de vaca"
    assert item["resolved"] is True
    assert item["needs_llm"] is False
    assert item["exact_only"] is False
    assert item["generic"] is False


def test_a_general_word_marks_the_line_as_generic(client):
    provider = FakeProvider()
    with_provider(client, provider)
    body = client.post("/api/interpret", json={"text": "yogur"}).json()

    (item,) = body["items"]
    # The catalog knows what a general word buys: there is nothing to ask the model.
    assert provider.calls == []
    assert body["degraded"] is False
    assert item["category_key"] == "yogures"
    assert item["resolved"] is False
    assert item["generic"] is True


def test_rule_lines_keep_the_category_of_their_own_match(client):
    provider = FakeProvider()
    with_provider(client, provider)
    body = client.post("/api/interpret", json={"text": "colacao, pasta/espaguetis"}).json()
    assert provider.calls == []

    colacao, pasta = body["items"]
    assert colacao["category_key"] == "cacao_soluble"
    assert colacao["category_name"] == "Cacao soluble"
    # "pasta" alone is vague; the specific alternative wins.
    assert pasta["category_key"] == "espaguetis"
    assert pasta["category_name"] == "Espaguetis"


def test_unresolved_lines_go_to_the_llm(client):
    provider = FakeProvider(
        {
            "items": [
                {
                    "item": "tortilla de patatas",
                    "quantity": 0.5,
                    "unit": "kg",
                    "ambiguous": False,
                }
            ]
        }
    )
    with_provider(client, provider)
    text = "leche entera, medio kilo de algo para la cena"
    body = client.post("/api/interpret", json={"text": text}).json()
    assert provider.calls == ["medio kilo de algo para la cena"]
    assert body["llm_used"] is True
    assert body["degraded"] is False

    leche, tortilla = body["items"]
    assert leche["category_key"] == "leche"
    assert leche["resolved"] is True

    assert tortilla["line"] == 1
    assert tortilla["item"] == "tortilla de patatas"
    assert tortilla["quantity"] == "0.5"
    assert tortilla["unit"] == "kg"
    assert tortilla["category_key"] == "tortilla"
    assert tortilla["category_name"] == "Tortilla de patata"
    assert tortilla["resolved"] is True
    assert tortilla["needs_llm"] is False


def test_a_brand_the_llm_answers_is_kept_only_when_the_lexicon_knows_it(client):
    provider = FakeProvider(
        {
            "items": [
                {
                    "item": "yogur",
                    "quantity": 1,
                    "unit": "ud",
                    "brand": "Petisuis",
                    "ambiguous": False,
                },
                {
                    "item": "refresco de cola",
                    "quantity": 1,
                    "unit": "ud",
                    "brand": "coca cola",
                    "ambiguous": False,
                },
            ]
        }
    )
    with_provider(client, provider)
    body = client.post("/api/interpret", json={"text": "algo para la cena"}).json()

    yogur, cola = body["items"]
    assert yogur["brand"] is None
    assert cola["brand"] == "Coca-Cola"


def test_the_nuance_and_the_brand_the_llm_sets_apart_stay_in_the_line(client):
    apart = {"attributes": ["golden", "crujiente"], "brand": "Marlene"}
    answer = {"item": "manzana", "quantity": 1, "unit": "ud", "ambiguous": False, **apart}
    with_provider(client, FakeProvider({"items": [answer]}))
    body = client.post("/api/interpret", json={"text": "cosas golden de Marlene"}).json()

    (apple,) = body["items"]
    assert apple["text"] == "manzana golden Marlene"


def test_a_word_the_shelf_of_the_line_knows_is_not_asked_to_the_llm(client, session):
    add_option_product(
        session,
        "leche",
        sku="LECHE1",
        base_quantity="1",
        base_unit="l",
        price="0.95",
        name="Leche entera Covap",
    )
    session.commit()

    provider = FakeProvider()
    with_provider(client, provider)
    body = client.post("/api/interpret", json={"text": "leche entera covap"}).json()

    assert provider.calls == []
    (item,) = body["items"]
    assert (item["text"], item["category_key"]) == ("leche entera covap", "leche")
    assert item["resolved"] is True


def test_a_quantity_the_llm_invents_for_a_line_without_one_is_not_kept(client):
    provider = FakeProvider(
        {"items": [{"item": "pollo", "quantity": 1, "unit": "kg", "ambiguous": False}]}
    )
    with_provider(client, provider)
    body = client.post("/api/interpret", json={"text": "algo para la cena"}).json()

    (pollo,) = body["items"]
    assert (pollo["quantity"], pollo["unit"]) == ("1", "ud")


def test_llm_items_keep_the_order_of_the_unresolved_lines(client):
    provider = FakeProvider(
        {
            "items": [
                {"item": "servilletas", "quantity": 1, "unit": "ud", "ambiguous": False},
                {"item": "algo para la cena", "quantity": 1, "unit": "ud", "ambiguous": True},
            ]
        }
    )
    with_provider(client, provider)
    body = client.post(
        "/api/interpret", json={"text": "leche entera, algo para la cena, cosas del finde"}
    ).json()
    assert provider.calls == ["algo para la cena\ncosas del finde"]

    items = body["items"]
    assert [item["line"] for item in items] == [0, 1, 2]
    assert [item["text"] for item in items] == [
        "leche entera",
        "servilletas",
        "algo para la cena",
    ]


def test_no_provider_leaves_the_unresolved_line_and_degrades(client):
    with_provider(client, None)
    body = client.post("/api/interpret", json={"text": "leche entera, algo para la cena"}).json()
    assert body["llm_used"] is False
    assert body["degraded"] is True

    leche, missing = body["items"]
    assert leche["resolved"] is True
    assert missing["text"] == "algo para la cena"
    assert missing["resolved"] is False
    assert missing["needs_llm"] is True
    assert missing["category_key"] is None


def test_llm_failure_degrades_instead_of_failing(client):
    with_provider(client, FakeProvider(error=LLMError("timeout")))
    body = client.post("/api/interpret", json={"text": "leche, algo para la cena"}).json()
    assert body["llm_used"] is False
    assert body["degraded"] is True
    assert body["items"][1]["needs_llm"] is True


def test_text_length_is_validated(client):
    with_provider(client, None)
    assert client.post("/api/interpret", json={"text": ""}).status_code == 422
    assert client.post("/api/interpret", json={"text": "x" * 2001}).status_code == 422
    assert client.post("/api/interpret", json={"text": "x" * 2000}).status_code == 200


def add_option_product(
    session,
    category_key: str,
    *,
    sku: str,
    base_quantity: str,
    base_unit: str,
    price: str,
    image_url: str | None = None,
    chain: str = "mercadona",
    pack_count: int = 1,
    name: str | None = None,
) -> None:
    """A priced synthetic product in a seeded leaf, matched to a canonical product."""
    category_id = session.execute(
        text("select id from category where key = :key"), {"key": category_key}
    ).scalar_one()
    canonical_id = session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit)"
            " values (:category, :name, '', :unit) returning id"
        ),
        {"category": category_id, "name": f"Canónico {sku}", "unit": base_unit},
    ).scalar_one()
    product_id = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit,"
            " pack_count, canonical_id, match_method, match_confidence, image_url)"
            " select c.id, :sku, :name, :quantity, :unit, :pack, :canonical, 'rule', 1.0, :image"
            " from chain c where c.code = :chain returning id"
        ),
        {
            "sku": sku,
            "name": name or f"Producto {sku}",
            "quantity": Decimal(base_quantity),
            "unit": base_unit,
            "pack": pack_count,
            "canonical": canonical_id,
            "image": image_url,
            "chain": chain,
        },
    ).scalar_one()
    zone_id = session.execute(
        text(
            "select z.id from zone z join chain c on c.id = z.chain_id"
            " where c.code = :chain order by z.id limit 1"
        ),
        {"chain": chain},
    ).scalar_one()
    session.execute(
        text(
            "insert into chain_product_zone (chain_product_id, zone_id, is_available)"
            " values (:product, :zone, true)"
        ),
        {"product": product_id, "zone": zone_id},
    )
    session.execute(
        text(
            "insert into price_current (chain_product_id, zone_id, price, valid_from, last_seen_at)"
            " values (:product, :zone, :price, '2026-11-13 05:00:00+00',"
            " '2026-11-13 05:07:00+00')"
        ),
        {"product": product_id, "zone": zone_id, "price": Decimal(price)},
    )
    session.flush()


def test_an_interpreted_line_carries_the_photo_of_its_cheapest_matching_product(client, session):
    add_option_product(
        session,
        "leche",
        sku="LECHE1",
        name="Leche entera",
        base_quantity="1",
        base_unit="l",
        price="0.95",
        image_url="https://example.test/leche.jpg",
    )
    session.commit()

    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "leche entera"}).json()

    (item,) = body["items"]
    assert item["category_key"] == "leche"
    assert item["image_url"] == "https://example.test/leche.jpg"


def test_draft_photos_follow_each_line_without_changing_the_shared_category(client, session):
    for sku, name, amount, photo in (
        ("LOW", "Leche desnatada", "0.60", "skim"),
        ("WHOLE", "Leche entera", "0.80", "whole"),
        ("BRAND", "Leche entera Pascual", "0.99", "brand"),
        ("FREE", "Leche sin lactosa", "1.20", "free"),
        ("SEMI", "Leche semidesnatada", "0.90", None),
    ):
        add_option_product(
            session,
            "leche",
            sku=sku,
            name=name,
            base_quantity="1",
            base_unit="l",
            price=amount,
            image_url=f"https://example.test/{photo}.jpg" if photo else None,
        )
    session.commit()
    with_provider(client, None)
    lines = [
        "leche entera",
        "leche entera Pascual",
        "leche sin lactosa",
        "leche semidesnatada",
        "leche desnatada",
    ]
    expected = ["whole", "brand", "free", None, "skim"]
    for order in (slice(None), slice(None, None, -1)):
        body = client.post("/api/interpret", json={"text": "\n".join(lines[order])}).json()
        assert [row["image_url"] for row in body["items"]] == [
            f"https://example.test/{name}.jpg" if name else None for name in expected[order]
        ]


def test_draft_photo_requires_both_the_count_and_size_of_a_requested_pack(client, session):
    for sku, quantity, count, price in (
        ("BOTTLE", "8", 1, "1.00"),
        ("SMALL", "1", 6, "1.50"),
        ("LARGE", "1.5", 6, "3.00"),
    ):
        add_option_product(
            session,
            "leche",
            sku=sku,
            name="Leche entera",
            base_quantity=quantity,
            base_unit="l",
            pack_count=count,
            price=price,
            image_url=f"https://example.test/{sku}.jpg",
        )
    session.commit()
    with_provider(client, None)
    lines = [
        "2 packs de 6 briks de leche entera de 1 l",
        "2 packs de 6 briks de leche entera de 1,5 l",
        "2 packs de 8 briks de leche entera de 1 l",
    ]
    body = client.post("/api/interpret", json={"text": "\n".join(lines)}).json()
    assert [row["image_url"] for row in body["items"]] == [
        "https://example.test/SMALL.jpg",
        "https://example.test/LARGE.jpg",
        None,
    ]


def test_an_option_photo_uses_the_minimum_before_rounding_the_unit_price(client, session):
    # Both round to 0.0038. The 200-piece box is slightly cheaper per piece.
    for sku, quantity, price in (("LARGE", "300", "1.15"), ("SMALL", "200", "0.76")):
        add_option_product(
            session,
            "bastoncillos",
            sku=sku,
            base_quantity=quantity,
            base_unit="ud",
            price=price,
            image_url=f"https://example.test/{sku}.jpg",
        )
    session.commit()
    with_provider(client, None)
    body = client.post("/api/interpret", json={"text": "bastoncillos de algodón"}).json()
    (item,) = body["items"]
    assert item["image_url"] == "https://example.test/SMALL.jpg"


def test_an_option_with_an_equal_price_uses_the_recent_photo(client, session):
    for sku in ("OLD", "RECENT"):
        add_option_product(
            session,
            "bastoncillos",
            sku=sku,
            base_quantity="200",
            base_unit="ud",
            price="0.76",
            image_url=f"https://example.test/{sku}.jpg",
        )
    session.execute(
        text(
            "update price_current pc set last_seen_at = case when cp.chain_sku = 'OLD' "
            "then now() - interval '49 hours' else now() end "
            "from chain_product cp where cp.id = pc.chain_product_id"
        )
    )
    session.commit()
    with_provider(client, None)
    body = client.post("/api/interpret", json={"text": "bastoncillos de algodón"}).json()
    (item,) = body["items"]
    assert item["image_url"] == "https://example.test/RECENT.jpg"


def test_a_vague_category_offers_its_option_leaves_with_the_cheapest_price(client, session):
    for sku, quantity, price, image in (
        ("PECHUGA", "1", "5.00", "https://example.test/pechuga.jpg"),
        ("MUSLO", "0.5", "1.75", "https://example.test/muslo.jpg"),
        ("ALITAS", "1.5", "4.80", "https://example.test/alitas.jpg"),
        ("ENTERO", "2", "6.00", "https://example.test/entero.jpg"),
    ):
        key = {
            "PECHUGA": "pollo_pechuga",
            "MUSLO": "pollo_muslo_contramuslo",
            "ALITAS": "pollo_alitas",
            "ENTERO": "pollo_entero",
        }[sku]
        add_option_product(
            session,
            key,
            sku=sku,
            base_quantity=quantity,
            base_unit="kg",
            price=price,
            image_url=image,
        )
    session.commit()

    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "pollo"}).json()

    (item,) = body["items"]
    assert item["category_key"] == "pollo"
    assert item["resolved"] is False
    assert item["generic"] is True
    assert [
        (option["category_key"], option["name"], option["from_unit_price"], option["base_unit"])
        for option in item["options"]
    ] == [
        ("pollo_pechuga", "Pechuga de pollo", "5", "kg"),
        ("pollo_muslo_contramuslo", "Muslos y contramuslos de pollo", "3.5", "kg"),
        ("pollo_alitas", "Alitas de pollo", "3.2", "kg"),
        ("pollo_entero", "Pollo entero y troceado", "3", "kg"),
    ]
    assert item["options"][0]["image_url"] == "https://example.test/pechuga.jpg"


def test_vague_options_keep_the_choice_without_comparing_unconfirmed_eci_prices(client, session):
    for key, chain, sku, price in (
        ("pollo_pechuga", "elcorteingles", "OLD", "1.00"),
        ("pollo_pechuga", "mercadona", "OTHER", "5.00"),
        ("pollo_alitas", "elcorteingles", "ONLY", "2.00"),
        ("pollo_entero", "elcorteingles", "CHECKED", "4.00"),
    ):
        add_option_product(
            session, key, sku=sku, chain=chain, base_quantity="1", base_unit="kg", price=price
        )
    session.execute(
        text(
            "update price_current set last_seen_at = '2026-12-26 23:00:00+00' "
            "where chain_product_id in (select id from chain_product where chain_sku = 'CHECKED')"
        )
    )
    session.commit()
    with_provider(client, FakeProvider())
    (item,) = client.post("/api/interpret", json={"text": "pollo"}).json()["items"]
    options = {choice["category_key"]: choice for choice in item["options"]}
    assert options["pollo_pechuga"]["from_unit_price"] == "5"
    assert options["pollo_alitas"]["from_unit_price"] is None
    assert options["pollo_alitas"]["price_seen_at"] is None
    assert options["pollo_entero"]["from_unit_price"] == "4"


def test_an_option_price_keeps_to_the_measure_most_chains_sell(client, session):
    # Mayonnaise in jars by the kilo at one chain, in bottles by the litre at two: the price
    # per litre is the one shown, and a two-pack counts both bottles.
    common = {"image_url": "https://example.test/mayonesa.jpg"}
    add_option_product(
        session,
        "mayonesa",
        sku="MAYO1",
        base_quantity="0.45",
        base_unit="kg",
        price="0.90",
        **common,
    )
    add_option_product(
        session,
        "mayonesa",
        sku="MAYO2",
        base_quantity="0.5",
        base_unit="l",
        price="3.00",
        chain="dia",
        pack_count=2,
        **common,
    )
    add_option_product(
        session,
        "mayonesa",
        sku="MAYO3",
        base_quantity="0.5",
        base_unit="l",
        price="2.00",
        chain="carrefour",
        **common,
    )
    session.commit()

    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "salsa"}).json()

    (item,) = body["items"]
    (mayonesa,) = [o for o in item["options"] if o["category_key"] == "mayonesa"]
    assert (mayonesa["from_unit_price"], mayonesa["base_unit"]) == ("3", "l")


def test_a_vague_node_without_an_option_list_offers_its_priced_children(client, session):
    add_option_product(
        session,
        "gamba_langostino",
        sku="GAMBA1",
        base_quantity="1",
        base_unit="kg",
        price="6.00",
        image_url="https://example.test/gamba1.jpg",
    )
    add_option_product(
        session,
        "gamba_langostino",
        sku="GAMBA2",
        base_quantity="1",
        base_unit="kg",
        price="7.00",
        image_url="https://example.test/gamba2.jpg",
    )
    add_option_product(
        session,
        "surimi",
        sku="SURIMI",
        base_quantity="1",
        base_unit="kg",
        price="2.00",
        image_url="https://example.test/surimi.jpg",
    )
    session.commit()

    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "marisco"}).json()

    (item,) = body["items"]
    assert item["category_key"] == "marisco"
    assert item["resolved"] is False
    # Two products first; the child with none is not offered.
    assert [option["category_key"] for option in item["options"]] == [
        "gamba_langostino",
        "surimi",
    ]
    assert [option["from_unit_price"] for option in item["options"]] == ["6", "2"]


def test_an_exact_only_category_is_never_resolved(client):
    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "tinte\nleche entera"}).json()

    tinte, leche = body["items"]
    assert tinte["category_key"] == "tinte"
    assert tinte["exact_only"] is True
    assert tinte["resolved"] is False
    assert leche["exact_only"] is False
    assert leche["resolved"] is True


def test_options_of_a_vague_term_are_marked_when_they_have_shades(client, session):
    session.execute(text("update category set exact_only = true where key = 'pollo_pechuga'"))
    add_option_product(
        session,
        "pollo_pechuga",
        sku="p1",
        base_quantity="1",
        base_unit="kg",
        price="5",
        image_url="https://example.test/pechuga.jpg",
    )
    session.commit()

    with_provider(client, FakeProvider())
    body = client.post("/api/interpret", json={"text": "pollo"}).json()

    (item,) = body["items"]
    flags = {option["category_key"]: option["exact_only"] for option in item["options"]}
    assert flags["pollo_pechuga"] is True
    assert not any(flag for key, flag in flags.items() if key != "pollo_pechuga")


def test_a_brand_beats_the_container_word_and_an_ordinary_word_brand_is_read_after_the_product(
    client,
):
    with_provider(client, FakeProvider())
    body = client.post(
        "/api/interpret", json={"text": "6 latas de coca-cola\nespaguetis gallo"}
    ).json()
    cola, pasta = body["items"]
    assert (cola["brand"], cola["category_key"]) == ("Coca-Cola", "refresco_cola")
    assert pasta["brand"] == "Gallo"
    assert pasta["resolved"] is True


def test_brands_written_in_small_letters_by_the_chains_are_read_from_the_list(client):
    with_provider(client, FakeProvider())
    body = client.post(
        "/api/interpret", json={"text": "kit kat\nhuesitos\nbombones lindor\naceite abril"}
    ).json()
    kitkat, huesitos, lindor, abril = body["items"]
    assert (kitkat["brand"], kitkat["category_key"]) == ("Kit Kat", "chocolatinas")
    assert (huesitos["brand"], huesitos["category_key"]) == ("Huesitos", "chocolatinas")
    assert (lindor["brand"], lindor["category_key"]) == ("Lindor", "bombones")
    assert (abril["brand"], abril["category_key"]) == ("Abril", "aceite_oliva")
