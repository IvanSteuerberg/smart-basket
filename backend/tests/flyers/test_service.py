"""The flyer refresh end to end on a disposable database, with a fake RadarSuper and model.

Skipped unless TEST_DATABASE_URL points at a disposable database (CI sets it). Every chain,
store, product and flyer here is made up for the test.
"""

import base64
import json
import os
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from smart_basket.agent.catalog_entry import undo_entry
from smart_basket.config import Settings
from smart_basket.db import session_scope
from smart_basket.db.migrate import alembic_config
from smart_basket.flyers.radarsuper import FlyerPage, FlyerRef
from smart_basket.flyers.regroups import candidates, fingerprint, restore, undo_restore
from smart_basket.flyers.service import (
    FlyerRefresher,
    ShopStore,
    StoredFlyer,
    _align_cover_year,
    _chain_scope,
    _load_products,
    page_validity,
    stores_for,
    sync_flyer_products,
)
from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.store import _replace_offers
from smart_basket.llm.base import LLMError

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

TODAY = date(2026, 12, 11)
PICTURE = b"\xff\xd8\xff\xe0 page "


def reading_offer(**fields: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "product": "",
        "brand": None,
        "own_brand": False,
        "size": None,
        "options": [],
        "price_per": "unit",
        "unit_price": None,
        "covers_range": False,
        "mechanic": "price",
        "buy_n": 0,
        "pay_m": 0,
        "percent": None,
        "unit_index": 0,
        "card_price": None,
        "multi_price": None,
        "requires_card": False,
        "label": None,
    }
    raw.update(fields)
    return raw


PAGES: dict[str, dict[int, dict[str, Any]]] = {
    "super-a": {
        1: {
            "valid_from": "2026-12-01",
            "valid_until": "2026-12-14",
            "scope": None,
            "notes": None,
            "offers": [
                reading_offer(
                    product="Leche PRUEBA entera",
                    brand="PRUEBA",
                    size="1 L",
                    options=[{"variant": "Entera", "price": 1.22, "regular_price": None}],
                ),
                reading_offer(
                    product="Bombones DULCE Variedades",
                    brand="DULCE",
                    size="200 g",
                    covers_range=True,
                    mechanic="nth_unit",
                    unit_index=2,
                    percent=50,
                    label="2ª unidad -50%",
                    options=[{"variant": None, "price": 4.69, "regular_price": 9.39}],
                ),
            ],
        },
        2: {
            "valid_from": None,
            "valid_until": None,
            "scope": None,
            "notes": None,
            "offers": [
                reading_offer(
                    product="Café ACUMULA",
                    brand="ACUMULA",
                    mechanic="card_accumulate",
                    options=[{"variant": None, "price": 5.0, "regular_price": None}],
                ),
                reading_offer(
                    product="Televisor PANTALLA 55",
                    brand="PANTALLA",
                    options=[{"variant": None, "price": 399.0, "regular_price": None}],
                ),
            ],
        },
    },
}


class FakeSource:
    def __init__(self, refs: list[FlyerRef]) -> None:
        self.refs = refs
        self.pictures = 0

    def index(self, chain: str, province: str, today: date) -> list[FlyerRef]:
        return [ref for ref in self.refs if ref.chain == chain]

    def page(self, chain: str, slug: str, number: int, today: date) -> FlyerPage:
        url = f"https://radarsuper.com/img/s/chain-leaflets/{chain}/{slug}/page-{number:03}.jpg"
        return FlyerPage(number, 2, url, None, None)

    def picture(self, url: str) -> bytes:
        self.pictures += 1
        return PICTURE + url.encode()

    def close(self) -> None:
        pass


class FakeClaude:
    """Answers the scope, page and match prompts; counts each kind of request."""

    def __init__(
        self,
        *,
        grocery: bool = True,
        centers: list[str] | None = None,
        accumulates: bool = False,
        pages: dict[str, dict[int, dict[str, Any]]] | None = None,
        entry_leaf: int = 0,
    ) -> None:
        self.grocery = grocery
        self.entry_leaf = entry_leaf
        self.entry_calls = 0
        self.centers = centers or []
        self.accumulates = accumulates
        self.pages = pages or PAGES
        self.calls = {"scope": 0, "read": 0, "match": 0}
        self.twin_calls = 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        system = request["system"]
        if system.startswith("Eres el catalogador"):
            self.entry_calls += 1
            answer: dict[str, Any] = {
                "decision": "nueva",
                "ficha": 0,
                "hoja": self.entry_leaf,
                "nombre": "Detergente líquido",
                "motivo": "ninguna ficha",
            }
        elif system.startswith("Revisas"):
            answer = {"mismo": "si", "motivo": "el mismo"}
        elif system.startswith("Una cadena"):
            self.twin_calls += 1
            prompt = request["messages"][0]["content"]
            answer = {
                "matches": [
                    {"canonical": int(line.split()[1]), "option": 0}
                    for line in prompt.splitlines()
                    if line.startswith("ficha ")
                ],
                "reason": "mismo artículo",
            }
        elif system.startswith("Decides"):
            self.calls["scope"] += 1
            answer = {
                "grocery": self.grocery,
                "formats": ["supermarket"],
                "centers": self.centers,
                "centers_rule": "only" if self.centers else "none",
                "card_accumulates": self.accumulates,
                "region_ok": True,
                "valid_from": None,
                "valid_until": None,
                "reason": "folleto de supermercados",
            }
        elif system.startswith("Lees"):
            self.calls["read"] += 1
            url = request["messages"][0]["content"][0]["source"]["data"]
            picture = base64.b64decode(url)
            slug, page = picture.decode(errors="ignore").rsplit("/", 2)[-2:]
            answer = self.pages[slug][int(page[5:8])]
        else:
            self.calls["match"] += 1
            prompt = request["messages"][0]["content"]
            listing = json.loads(prompt.split("\n", 1)[1].split("\n\nCandidatos:", 1)[0])
            brand = listing["marca"].lower()
            matches = [
                {"id": int(line.split(" | ")[0]), "option": 0}
                for line in prompt.split("Candidatos:\n", 1)[1].splitlines()
                if brand in line.lower()
            ]
            answer = {"matches": matches, "reason": "misma marca"}
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(answer))],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_reason="end_turn",
        )


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def shop(engine: Engine) -> dict[str, int]:
    ids: dict[str, int] = {}
    with engine.begin() as conn:
        conn.execute(text("truncate table chain restart identity cascade"))

        def one(sql: str, **params: Any) -> int:
            return int(conn.execute(text(sql), params).scalar_one())

        ids["chain"] = one(
            "insert into chain (code, name) values ('alcampo', 'Alcampo') returning id"
        )
        ids["zone"] = one(
            "insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24003') "
            "returning id",
            c=ids["chain"],
        )
        for key, name, store_format, town in (
            ("city", "Super uno", "supermarket", "León"),
            ("town", "Super dos", "supermarket", "San Andrés del Rabanedo"),
            ("hiper", "Hiper", "hypermarket", "León"),
        ):
            ids[key] = one(
                "insert into store (chain_id, zone_id, name, format, municipality, geom) values "
                "(:c, :z, :n, :f, :t, st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography) "
                "returning id",
                c=ids["chain"],
                z=ids["zone"],
                n=name,
                f=store_format,
                t=town,
            )
        for key, sku, name, quantity, unit, price in (
            ("milk", "M1", "PRUEBA Leche entera de vaca 1 l.", "1", "l", "1.30"),
            ("sweets", "S1", "DULCE Bombones surtidos 200 g.", "0.2", "kg", "9.39"),
            ("other", "O1", "OTRA Leche entera 1 l.", "1", "l", "1.10"),
        ):
            ids[key] = one(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit) "
                "values (:c, :sku, :name, :q, :u) returning id",
                c=ids["chain"],
                sku=sku,
                name=name,
                q=D(quantity),
                u=unit,
            )
            conn.execute(
                text(
                    "insert into price_current (chain_product_id, zone_id, price, valid_from) "
                    "values (:p, :z, :price, '2026-12-10 05:00:00+00')"
                ),
                {"p": ids[key], "z": ids["zone"], "price": D(price)},
            )
    return ids


def refresher(source: FakeSource, client: FakeClaude, **settings_kw: Any) -> FlyerRefresher:
    settings_kw.setdefault("flyer_card_balance_chains", "")
    settings = Settings(database_url=URL, flyer_workers=2, **settings_kw)
    return FlyerRefresher(lambda: session_scope(URL), settings, client, source, TODAY)


REF = FlyerRef("alcampo", "super-a", "Folleto · Super A", 2, date(2026, 12, 1), date(2026, 12, 14))


def promotions(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "select p.kind, p.promo_price, p.percent, p.buy_n, p.raw_text, p.source, "
                "p.store_ids, lower(p.valid) as v_from, upper(p.valid) as v_to, "
                "pt.chain_product_id, pz.zone_id from promotion p "
                "join promotion_target pt on pt.promotion_id = p.id "
                "join promotion_zone pz on pz.promotion_id = p.id "
                "where p.flyer_id is not null order by p.kind"
            )
        ).all()


def test_a_flyer_becomes_promotions_of_the_matched_products(
    engine: Engine, shop: dict[str, int]
) -> None:
    client = FakeClaude()
    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert summary.errors == []
    assert (summary.applying, summary.pages_read) == (1, 2)
    assert (summary.offers_matched, summary.offers_unmatched, summary.offers_skipped) == (2, 1, 1)
    # The card accumulation is skipped and the television's brand is not sold online:
    # neither asks the model.
    assert client.calls == {"scope": 1, "read": 2, "match": 2}
    found = promotions(engine)
    assert [(p.kind, p.chain_product_id) for p in found] == [
        ("promo_price", shop["milk"]),
        ("second_unit", shop["sweets"]),
    ]
    milk, sweets = found
    assert milk.promo_price == D("1.22")
    assert milk.raw_text == "Precio de folleto"
    assert sweets.percent == D(50)
    assert sweets.buy_n is None
    assert sweets.raw_text == "2ª unidad -50%"
    for promotion in found:
        assert promotion.source == "flyer"
        assert promotion.store_ids == [shop["city"], shop["town"]]
        assert (promotion.v_from, promotion.v_to) == (date(2026, 12, 1), date(2026, 12, 15))
        assert promotion.zone_id == shop["zone"]


def test_a_second_run_reads_and_matches_nothing_again(engine: Engine, shop: dict[str, int]) -> None:
    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])
    client = FakeClaude()

    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert client.calls == {"scope": 0, "read": 0, "match": 0}
    assert (summary.pages_kept, summary.offers_kept) == (2, 4)
    assert len(promotions(engine)) == 2


class RevisedSource(FakeSource):
    def picture(self, url: str) -> bytes:
        return b"revised " + super().picture(url)


def test_reused_slug_cannot_move_a_failed_read_to_the_new_window(engine, shop, monkeypatch):
    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])
    assert len(promotions(engine)) == 2
    new_ref = replace(REF, valid_from=date(2026, 12, 15), valid_until=date(2026, 12, 21))

    def fail(*args, **kwargs):
        raise LLMError("unreadable page")

    monkeypatch.setattr("smart_basket.flyers.service.read_page", fail)
    client = FakeClaude()
    result = refresher(RevisedSource([new_ref]), client).run(["alcampo"])
    assert client.calls["scope"] == 1
    assert len(result.errors) == 2
    assert not promotions(engine)


def test_a_shorter_edition_cannot_publish_a_removed_page(engine, shop):
    pages = deepcopy(PAGES)
    pages["super-a"][1], pages["super-a"][2] = pages["super-a"][2], pages["super-a"][1]
    client = FakeClaude(pages=pages)
    refresher(FakeSource([REF]), client).run(["alcampo"])
    assert len(promotions(engine)) == 2
    result = refresher(FakeSource([replace(REF, pages=1)]), client).run(["alcampo"])
    assert not result.errors
    assert result.pages_kept == 1
    assert not promotions(engine)


def test_a_new_offer_cannot_reuse_a_failed_match_at_the_same_position(engine, shop, monkeypatch):
    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])
    pages = deepcopy(PAGES)
    pages["super-a"][1]["offers"][0]["options"][0]["price"] = 1.15
    revised = RevisedSource([REF])
    client = FakeClaude(pages=pages)

    def fail(*args, **kwargs):
        raise LLMError("matcher failed")

    with monkeypatch.context() as patch:
        patch.setattr("smart_basket.flyers.service.choose", fail)
        result = refresher(revised, client).run(["alcampo"])
    assert len(result.errors) == 1
    assert [row.chain_product_id for row in promotions(engine)] == [shop["sweets"]]
    recovered = refresher(revised, client).run(["alcampo"])
    assert not recovered.errors
    assert recovered.pages_kept == 2
    assert promotions(engine)[0].promo_price == D("1.15")


def test_offers_on_a_page_whose_dates_are_over_are_not_matched(
    engine: Engine, shop: dict[str, int]
) -> None:
    pages = {"super-a": {**PAGES["super-a"]}}
    pages["super-a"][1] = {**pages["super-a"][1], "valid_until": "2026-12-07"}
    client = FakeClaude(pages=pages)

    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    # Page 1 ended on the 7th: only page 2's offers are matched, and page 1 makes nothing.
    assert client.calls["match"] == 0
    assert summary.offers_kept == 2
    assert promotions(engine) == []


def test_a_shelf_price_below_the_flyers_ends_its_promo_price(
    engine: Engine, shop: dict[str, int]
) -> None:
    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])
    with engine.begin() as conn:
        conn.execute(
            text("update price_current set price = 1.20 where chain_product_id = :p"),
            {"p": shop["milk"]},
        )

    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])

    assert [p.kind for p in promotions(engine)] == ["second_unit"]


def test_a_flyer_listing_towns_covers_only_the_stores_there(
    engine: Engine, shop: dict[str, int]
) -> None:
    client = FakeClaude(centers=["Astorga", "San Andrés de Rabanedo*", "Burgos (C/ Lorca, 7)"])

    refresher(FakeSource([REF]), client).run(["alcampo"])

    assert {tuple(p.store_ids) for p in promotions(engine)} == {(shop["town"],)}


def test_a_flyer_listing_no_town_of_ours_is_not_read(engine: Engine, shop: dict[str, int]) -> None:
    client = FakeClaude(centers=["Astorga", "Burgos"])

    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert summary.applying == 0
    assert client.calls == {"scope": 1, "read": 0, "match": 0}
    assert promotions(engine) == []


def test_a_flyer_for_no_store_here_is_not_read(engine: Engine, shop: dict[str, int]) -> None:
    client = FakeClaude(grocery=False)
    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert summary.applying == 0
    assert client.calls == {"scope": 1, "read": 0, "match": 0}
    with engine.connect() as conn:
        assert conn.execute(text("select applies from flyer")).scalar_one() is False


def test_flyers_long_ended_are_removed_with_their_promotions(
    engine: Engine, shop: dict[str, int]
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "insert into flyer (chain_id, source, slug, title, valid, pages, applies) values "
                "(:c, 'radarsuper', 'old', 'Old', daterange('2026-10-01', '2026-10-15', '[]'), "
                "4, true)"
            ),
            {"c": shop["chain"]},
        )

    summary = refresher(FakeSource([]), FakeClaude()).run(["alcampo"])

    assert summary.removed == 1


def test_the_crawl_leaves_flyer_promotions_alone(engine: Engine, shop: dict[str, int]) -> None:
    refresher(FakeSource([REF]), FakeClaude()).run(["alcampo"])
    with session_scope(URL) as session:
        _replace_offers(
            session,
            chain_id=shop["chain"],
            zone_id=shop["zone"],
            product_id=shop["milk"],
            product=ProductObservation(
                sku="M1",
                name="PRUEBA Leche entera de vaca 1 l.",
                packaging=None,
                url=None,
                category_code="1",
                base_quantity=D(1),
                base_unit="l",
                pack_count=1,
                price=D("1.30"),
                price_per_unit=None,
            ),
            run_id=1,
            observation_time=datetime(2026, 12, 11, 5, tzinfo=UTC),
        )

    assert len(promotions(engine)) == 2


def test_page_dates_are_clipped_to_the_flyers() -> None:
    flyer = StoredFlyer(1, True, ("supermarket",), (), None, date(2026, 12, 1), date(2026, 12, 14))

    assert page_validity({"valid_from": "2026-12-01", "valid_until": "2026-12-07"}, flyer) == (
        date(2026, 12, 1),
        date(2026, 12, 7),
    )
    assert page_validity({"valid_from": "2026-11-20", "valid_until": "2027-01-30"}, flyer) == (
        date(2026, 12, 1),
        date(2026, 12, 14),
    )
    assert page_validity({"valid_from": "2027-02-01", "valid_until": "2027-02-07"}, flyer) is None
    assert page_validity({"valid_until": "2026-11-30"}, flyer) is None
    assert page_validity({"valid_from": "no", "valid_until": None}, flyer) == (
        date(2026, 12, 1),
        date(2026, 12, 14),
    )


def test_new_year_cover_requires_confirmation_of_both_bounds_from_the_back_page():
    flyer = StoredFlyer(1, True, (), (), None, date(2026, 12, 1), date(2027, 1, 6))
    front = {"valid_from": "2025-12-01", "valid_until": "2026-01-06"}
    pages = {1: front, 2: {"valid_from": "2026-12-01", "valid_until": "2027-01-07"}}
    _align_cover_year(pages, flyer, 2)
    assert page_validity(pages[1], flyer) is None
    pages[2]["valid_until"] = "2027-01-06"
    _align_cover_year(pages, flyer, 2)
    assert page_validity(pages[1], flyer) == (flyer.valid_from, flyer.valid_until)
    assert front["valid_from"] == "2025-12-01"


def test_a_coupon_redemption_period_after_the_flyer_is_not_the_purchase_period():
    flyer = StoredFlyer(1, True, (), (), None, date(2026, 12, 1), date(2027, 1, 6))
    page = {"valid_from": "2027-01-07", "valid_until": "2027-01-21"}
    assert page_validity(page, flyer) is None
    page["offers"] = [{"label": "Cupón de 1,29 € para tu próxima compra"}, {"label": "3x2"}]
    assert page_validity(page, flyer) == (flyer.valid_from, flyer.valid_until)
    assert page_validity({**page, "valid_from": "2027-01-14"}, flyer) is None
    assert page_validity({**page, "valid_from": "2026-12-31"}, flyer) == (
        date(2026, 12, 31),
        flyer.valid_until,
    )


def test_a_flyer_covers_stores_by_format_and_town() -> None:
    stores = (
        ShopStore(1, 10, "supermarket", "León"),
        ShopStore(2, 10, "supermarket", "San Andrés del Rabanedo"),
        ShopStore(3, 10, "hypermarket", "León"),
        ShopStore(4, 10, "supermarket", None),
    )

    def flyer(formats: tuple[str, ...], centers: tuple[str, ...], rule: str | None) -> StoredFlyer:
        return StoredFlyer(1, True, formats, centers, rule, date(2026, 12, 1), date(2026, 12, 14))

    assert stores_for(flyer(("supermarket",), (), None), stores) == (1, 2, 4)
    assert stores_for(flyer(("hypermarket",), (), None), stores) == (3,)
    assert stores_for(flyer(("supermarket",), ("León", "Astorga"), "only"), stores) == (1,)
    assert stores_for(flyer(("supermarket",), ("León",), "except"), stores) == (2,)


CARD_PAGES: dict[str, dict[int, dict[str, Any]]] = {
    "super-a": {
        1: {
            "valid_from": None,
            "valid_until": None,
            "scope": None,
            "notes": None,
            "card_accumulates": False,
            "offers": [
                reading_offer(
                    product="Leche PRUEBA entera",
                    brand="PRUEBA",
                    size="1 L",
                    mechanic="card_percent",
                    percent=15,
                    requires_card=True,
                    label="Club 15%",
                    options=[{"variant": "Entera", "price": 1.30, "regular_price": None}],
                )
            ],
        },
        2: {
            "valid_from": None,
            "valid_until": None,
            "scope": None,
            "notes": "Promoción Club: acumula en tu tarjeta el descuento",
            "card_accumulates": False,
            "offers": [],
        },
    }
}


def test_an_unread_page_cannot_make_a_card_offer_an_immediate_discount(engine, shop):
    class PartialSource(FakeSource):
        def page(self, chain, slug, number, today):
            page = super().page(chain, slug, number, today)
            return replace(page, image_url=None) if number == 2 else page

    client = FakeClaude(pages=CARD_PAGES)
    summary = refresher(PartialSource([REF]), client).run(["alcampo"])
    assert summary.errors
    assert not promotions(engine)
    refresher(FakeSource([REF]), client).run(["alcampo"])
    assert [p.kind for p in promotions(engine)] == ["percent_off"]


def test_unread_conditions_keep_only_the_public_price_beside_a_card_price(engine, shop):
    class PartialSource(FakeSource):
        def page(self, chain, slug, number, today):
            page = super().page(chain, slug, number, today)
            return replace(page, image_url=None) if number == 2 else page

    pages = deepcopy(CARD_PAGES)
    pages["super-a"][1]["offers"][0].update(
        mechanic="price",
        requires_card=False,
        label=None,
        percent=None,
        options=[{"price": 1.20}],
        card_price=0.99,
    )
    client = FakeClaude(pages=pages)
    summary = refresher(PartialSource([REF]), client).run(["alcampo"])
    assert summary.errors
    assert [(p.kind, p.promo_price) for p in promotions(engine)] == [("promo_price", D("1.20"))]
    refresher(FakeSource([REF]), client).run(["alcampo"])
    assert [(p.kind, p.promo_price) for p in promotions(engine)] == [
        ("loyalty_price", D("0.99")),
        ("promo_price", D("1.20")),
    ]


@pytest.mark.parametrize(
    ("scope_says", "kinds"), [(False, ["percent_off"]), (True, [])], ids=["till", "balance"]
)
def test_card_discounts_the_flyer_saves_as_balance_make_no_promotion(
    engine: Engine, shop: dict[str, int], scope_says: bool, kinds: list[str]
) -> None:
    client = FakeClaude(accumulates=scope_says, pages=CARD_PAGES)

    refresher(FakeSource([REF]), client).run(["alcampo"])

    assert [p.kind for p in promotions(engine)] == kinds


def test_a_chain_whose_card_offers_are_all_balance_makes_no_card_promotion(
    engine: Engine, shop: dict[str, int]
) -> None:
    # Alcampo's Pasamanos flyer prints «Promoción Club Alcampo 20 %» without the note.
    client = FakeClaude(accumulates=False, pages=CARD_PAGES)

    refresher(FakeSource([REF]), client, flyer_card_balance_chains="alcampo").run(["alcampo"])

    assert promotions(engine) == []


def test_a_page_saying_card_discounts_are_balance_covers_the_whole_flyer(
    engine: Engine, shop: dict[str, int]
) -> None:
    pages = {"super-a": {n: dict(page) for n, page in CARD_PAGES["super-a"].items()}}
    pages["super-a"][2]["card_accumulates"] = True

    refresher(FakeSource([REF]), FakeClaude(pages=pages)).run(["alcampo"])

    assert promotions(engine) == []


TWIN_PAGES: dict[str, dict[int, dict[str, Any]]] = {
    "super-a": {
        1: {
            "valid_from": "2026-12-01",
            "valid_until": "2026-12-14",
            "scope": None,
            "notes": None,
            "offers": [
                reading_offer(
                    product="Detergente líquido LIMPIO",
                    brand="LIMPIO",
                    size="40 lavados",
                    options=[{"variant": None, "price": 4.99, "regular_price": None}],
                ),
            ],
        },
        2: {"valid_from": None, "valid_until": None, "scope": None, "notes": None, "offers": []},
    }
}


def other_chain_twin(engine: Engine) -> int:
    """Another chain selling the flyer's detergent, in a canonical of the catalog."""
    with engine.begin() as conn:

        def one(sql: str, **params: Any) -> int:
            return int(conn.execute(text(sql), params).scalar_one())

        chain = one("insert into chain (code, name) values ('otra', 'Otra') returning id")
        zone = one(
            "insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24001') "
            "returning id",
            c=chain,
        )
        category = one(
            "insert into category (key, name, level, base_unit) "
            "values ('detergente_prueba', 'Detergente', 1, 'ud') "
            "on conflict (key) do update set name = excluded.name returning id"
        )
        canonical = one(
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:c, 'Detergente LIMPIO 40 lavados', '', 'ud') "
            "on conflict (category_id, name, variant_key) do update set base_unit = 'ud' "
            "returning id",
            c=category,
        )
        product = one(
            "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
            "canonical_id, match_method) values (:c, 'T1', 'Detergente LIMPIO gel 40 lavados', "
            "40, 'ud', :k, 'review') returning id",
            c=chain,
            k=canonical,
        )
        conn.execute(
            text("insert into chain_product_zone (chain_product_id, zone_id) values (:p, :z)"),
            {"p": product, "z": zone},
        )
        conn.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, valid_from) "
                "values (:p, :z, 9.50, '2026-12-10 05:00:00+00')"
            ),
            {"p": product, "z": zone},
        )
    return canonical


def flyer_products(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "select p.id, p.chain_sku, p.name, p.canonical_id, p.match_method, p.is_active, "
                "p.base_quantity, p.base_unit, pc.price, z.is_available, fp.store_ids, "
                "lower(fp.valid) as v_from, upper(fp.valid) as v_to from chain_product p "
                "join flyer_product fp on fp.chain_product_id = p.id "
                "join chain_product_zone z on z.chain_product_id = p.id "
                "join price_current pc on pc.chain_product_id = p.id and pc.zone_id = z.zone_id "
                "order by p.id"
            )
        ).all()


def test_an_offer_only_other_chains_sell_adds_the_product_to_the_flyers_stores(
    engine: Engine, shop: dict[str, int]
) -> None:
    canonical = other_chain_twin(engine)
    client = FakeClaude(pages=TWIN_PAGES)

    summary = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert summary.errors == []
    assert (summary.offers_matched, summary.flyer_products, client.twin_calls) == (1, 1, 1)
    (made,) = flyer_products(engine)
    assert made.chain_sku.startswith("flyer:")
    assert made.name == "Detergente líquido LIMPIO 40 lavados"
    assert (made.canonical_id, made.match_method, made.is_active) == (canonical, "flyer", True)
    assert (made.base_quantity, made.base_unit, made.price) == (D(40), "ud", D("4.99"))
    assert made.is_available
    assert sorted(made.store_ids) == sorted([shop["city"], shop["town"]])
    assert (made.v_from, made.v_to) == (date(2026, 12, 1), date(2026, 12, 15))

    again = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert (again.flyer_products, client.twin_calls) == (1, 1)
    assert [p.id for p in flyer_products(engine)] == [made.id]


def test_cached_card_badge_cannot_create_a_second_cheaper_product(engine, shop):
    other_chain_twin(engine)
    pages = deepcopy(TWIN_PAGES)
    first = pages["super-a"][1]["offers"][0]
    first["card_price"] = 4.49
    second = deepcopy(first)
    second["options"][0]["price"] = 4.49
    second["card_price"] = None
    pages["super-a"][1]["offers"].append(second)
    client = FakeClaude(pages=pages)
    source = FakeSource([REF])
    refresher(source, client, flyer_card_balance_chains="alcampo").run(["alcampo"])
    public, duplicate = flyer_products(engine)
    assert [public.price, duplicate.price] == [D("4.99"), D("4.49")]
    # Simulate the already matched Club badge. Both stored copies refer to the same reading.
    second.update(mechanic="card_percent", requires_card=True, percent=10, card_price=4.49)
    with engine.begin() as conn:
        conn.execute(
            text("update flyer_offer set offer = cast(:badge as jsonb) where position = 1"),
            {"badge": json.dumps(second)},
        )
        conn.execute(
            text(
                "update flyer_page set reading = "
                "jsonb_set(reading, '{offers,1}', cast(:badge as jsonb)) where page = 1"
            ),
            {"badge": json.dumps(second)},
        )
    for _ in range(2):
        result = refresher(source, client, flyer_card_balance_chains="alcampo").run(["alcampo"])
        assert not result.errors
        assert result.offers_kept == 2
        assert flyer_products(engine) == [public]
        assert not promotions(engine)
    with engine.connect() as conn:
        assert not conn.scalar(
            text("select is_active from chain_product where id = :id"), {"id": duplicate.id}
        )


def test_cached_nxm_cannot_publish_the_effective_price_as_the_single(
    engine: Engine, shop: dict[str, int]
) -> None:
    other_chain_twin(engine)
    pages = deepcopy(TWIN_PAGES)
    pages["super-a"][1]["offers"][0].update(mechanic="nxm", buy_n=3, pay_m=2, multi_price=3.33)
    client = FakeClaude(pages=pages)
    refresher(FakeSource([REF]), client).run(["alcampo"])
    (made,) = flyer_products(engine)
    assert made.price == D("4.99")
    assert [promo.kind for promo in promotions(engine)] == ["nxm"]

    # Simulate a legacy reading with the same amount in both fields and a stored match.
    with engine.begin() as conn:
        conn.execute(
            text("update flyer_offer set offer = jsonb_set(offer, '{multi_price}', '4.99')")
        )
        conn.execute(
            text(
                "update flyer_page set reading = "
                "jsonb_set(reading, '{offers,0,multi_price}', '4.99') where page = 1"
            )
        )
    again = refresher(FakeSource([REF]), client).run(["alcampo"])
    assert again.errors == []
    assert (again.offers_kept, client.twin_calls) == (1, 1)
    assert promotions(engine) == []
    assert flyer_products(engine) == []
    with engine.connect() as conn:
        assert not conn.scalar(
            text("select is_active from chain_product where id = :id"), {"id": made.id}
        )


@pytest.mark.parametrize("deferred", [False, True])
def test_only_deferred_credit_can_keep_a_duplicated_flyer_price(
    engine: Engine, shop: dict[str, int], deferred: bool
) -> None:
    other_chain_twin(engine)
    pages = deepcopy(TWIN_PAGES)
    pages["super-a"][1]["offers"][0].update(
        mechanic="nxm",
        buy_n=2,
        pay_m=1,
        multi_price=4.99,
        label="2x1 Acumulación" if deferred else "2x1",
    )
    summary = refresher(FakeSource([REF]), FakeClaude(pages=pages)).run(["alcampo"])
    assert summary.errors == []
    assert promotions(engine) == []
    assert [p.price for p in flyer_products(engine)] == ([D("4.99")] if deferred else [])


@pytest.fixture
def regrouped(engine, shop):
    source = other_chain_twin(engine)
    refresher(FakeSource([REF]), FakeClaude(pages=TWIN_PAGES)).run(["alcampo"])
    (made,) = flyer_products(engine)
    with engine.begin() as conn:
        target = conn.scalar(
            text(
                "insert into canonical_product (category_id, name, base_unit) "
                "select category_id, 'Detergente líquido revisado', base_unit "
                "from canonical_product where id = :source "
                "on conflict (category_id, name, variant_key) do update set merged_into = null "
                "returning id"
            ),
            {"source": source},
        )
        conn.execute(
            text(
                "with live as (insert into canonical_regroup (source) "
                "values ('test') returning id) "
                "insert into canonical_regroup_move "
                "(regroup_id, chain_product_id, from_canonical_id, to_canonical_id) "
                "select id, :product, :source, :target from live"
            ),
            {"product": made.id, "source": source, "target": target},
        )
        conn.execute(
            text("update chain_product set canonical_id = :target where id = :id"),
            {"target": target, "id": made.id},
        )
    return made, target


def test_refresh_preserves_the_regrouped_assignment_and_same_printed_sku(engine, regrouped):
    made, target = regrouped
    result = refresher(FakeSource([REF]), FakeClaude(pages=TWIN_PAGES)).run(["alcampo"])
    assert not result.errors
    (again,) = flyer_products(engine)
    assert (again.id, again.chain_sku, again.price) == (made.id, made.chain_sku, made.price)
    assert again.canonical_id == target
    with engine.connect() as conn:
        assert conn.scalars(
            text("select canonical_id from product_match where chain_product_id = :id"),
            {"id": made.id},
        ).all() == [made.canonical_id]


def test_refresh_replaces_the_previous_printed_size_after_a_conversion(engine, regrouped):
    made, target = regrouped
    with engine.begin() as conn:
        conn.execute(
            text(
                "update chain_product set stated_quantity = 1, stated_unit = 'l', "
                "stated_pack_count = 2 where id = :id"
            ),
            {"id": made.id},
        )
    result = refresher(FakeSource([REF]), FakeClaude(pages=TWIN_PAGES)).run(["alcampo"])
    assert not result.errors
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "select canonical_id, base_quantity, base_unit, pack_count, stated_quantity, "
                "stated_unit, stated_pack_count from chain_product where id = :id"
            ),
            {"id": made.id},
        ).one()
    assert tuple(row) == (target, D(40), "ud", 1, None, None, None)


@pytest.fixture
def overwritten(engine, regrouped):
    made, target = regrouped
    # Simulate the old upsert replaying the source after the verified regroup.
    with engine.begin() as conn:
        conn.execute(
            text("update chain_product set canonical_id = :source where id = :id"),
            {"source": made.canonical_id, "id": made.id},
        )
        conn.execute(
            text(
                "update flyer_product set decided_at = now(), "
                "valid = daterange(current_date, null) "
                "where chain_product_id = :id"
            ),
            {"id": made.id},
        )
    return made, target


def test_refresh_never_overwrites_a_human_assignment(engine, regrouped):
    made, target = regrouped
    with engine.begin() as conn:
        conn.execute(
            text("update chain_product set match_method = 'review' where id = :id"),
            {"id": made.id},
        )
    result = refresher(FakeSource([REF]), FakeClaude(pages=TWIN_PAGES)).run(["alcampo"])
    assert not result.errors
    (again,) = flyer_products(engine)
    assert (again.id, again.canonical_id, again.match_method) == (made.id, target, "review")


def test_restore_only_the_selected_flyer_assignment_and_undo(engine, overwritten, tmp_path):
    made, target = overwritten
    journal = tmp_path / "undo.json"
    ids = [made.id]
    with session_scope(URL) as session:
        rows = candidates(session)
        assert [(r.product, r.original, r.target) for r in rows] == [
            (made.id, made.canonical_id, target)
        ]
    with session_scope(URL) as session:
        assert restore(session, ids, fingerprint(rows), journal) == 1
    (fixed,) = flyer_products(engine)
    assert (fixed.id, fixed.chain_sku, fixed.price) == (made.id, made.chain_sku, made.price)
    assert fixed.canonical_id == target
    with session_scope(URL) as session:
        assert not candidates(session)
        assert undo_restore(session, journal) == 1
    assert flyer_products(engine)[0].canonical_id == made.canonical_id


def test_repair_requires_a_new_journal_and_undo_refuses_later_refreshes(overwritten, tmp_path):
    made, target = overwritten
    journal = tmp_path / "existing.json"
    journal.write_text("existing")
    with session_scope(URL) as session:
        expected = fingerprint(candidates(session))
        with pytest.raises(FileExistsError):
            restore(session, [made.id], expected, journal)
        assert fingerprint(candidates(session)) == expected
        assert journal.read_text() == "existing"
        journal = tmp_path / "new.json"
        restore(session, [made.id], expected, journal)
    with session_scope(URL) as session:
        session.execute(
            text("update chain_product set last_seen = now() where id = :id"), {"id": made.id}
        )
        with pytest.raises(ValueError, match="Selection or evidence changed"):
            undo_restore(session, journal)
        assert (
            session.scalar(
                text("select canonical_id from chain_product where id = :id"), {"id": made.id}
            )
            == target
        )


@pytest.mark.parametrize(
    "change",
    [
        "update chain_product set name = 'Different' where id = :id",
        "update flyer_offer set decided_at = now()",
        "insert into product_match (chain_product_id, canonical_id, method) "
        "select id, canonical_id, 'review' from chain_product where id = :id",
        "insert into catalog_entry "
        "(run_id, chain_product_id, item_name, canonical_id, created, model) "
        "select gen_random_uuid(), id, name, canonical_id, false, 'test' "
        "from chain_product where id = :id",
        "update flyer_offer set choices = choices || choices",
    ],
)
def test_flyer_repair_refuses_later_decisions_and_ambiguous_offers(overwritten, tmp_path, change):
    made, _ = overwritten
    with session_scope(URL) as session:
        rows = candidates(session)
        assert len(rows) == 1
        session.execute(text(change), {"id": made.id})
        assert not candidates(session)
        with pytest.raises(ValueError, match="Selection or evidence changed"):
            restore(session, [made.id], fingerprint(rows), tmp_path / "never.json")


def test_an_offer_no_chain_sells_gets_a_canonical_from_the_entry_agent(
    engine: Engine, shop: dict[str, int]
) -> None:
    with engine.begin() as conn:
        leaf = int(
            conn.execute(
                text(
                    "insert into category (key, name, level, base_unit) "
                    "values ('detergente_prueba', 'Detergente', 1, 'ud') "
                    "on conflict (key) do update set name = excluded.name returning id"
                )
            ).scalar_one()
        )
        # The canonical an earlier test run created (the chains are truncated, not it).
        conn.execute(text("delete from canonical_product where category_id = :c"), {"c": leaf})
    client = FakeClaude(pages=TWIN_PAGES, entry_leaf=leaf)

    summary = refresher(FakeSource([REF]), client, catalog_entry_enabled=True).run(["alcampo"])

    assert summary.errors == []
    assert (summary.offers_entered, summary.flyer_products) == (1, 1)
    # The first model and the stronger one both found no canonical of the item.
    assert client.entry_calls == 2
    (made,) = flyer_products(engine)
    assert made.match_method == "flyer"
    with engine.connect() as conn:
        canonical = conn.execute(
            text("select name, category_id from canonical_product where id = :id"),
            {"id": made.canonical_id},
        ).one()
        entry = conn.execute(
            text("select flyer_ref, created from catalog_entry where canonical_id = :id"),
            {"id": made.canonical_id},
        ).one()
    assert (canonical.name, canonical.category_id) == ("Detergente líquido", leaf)
    assert entry.created
    assert entry.flyer_ref.endswith(":1:0:0")

    again = refresher(FakeSource([REF]), client, catalog_entry_enabled=True).run(["alcampo"])

    assert again.errors == []
    assert client.entry_calls == 2
    assert [p.id for p in flyer_products(engine)] == [made.id]

    # Undoing the entry run unmatches the offer, and the next refresh retires its product.
    with engine.connect() as conn:
        run_id = conn.execute(
            text("select run_id from catalog_entry where flyer_ref is not null")
        ).scalar_one()
    with session_scope(URL) as session:
        undo_entry(session, run_id)
    refresher(FakeSource([REF]), client, catalog_entry_enabled=True).run(["alcampo"])

    assert flyer_products(engine) == []
    with engine.connect() as conn:
        retired = conn.execute(
            text(
                "select p.is_active, bool_or(z.is_available) as available from chain_product p "
                "join chain_product_zone z on z.chain_product_id = p.id where p.id = :id "
                "group by p.id"
            ),
            {"id": made.id},
        ).one()
    assert (retired.is_active, retired.available) == (False, False)


def _point_choices_at(engine: Engine, canonical: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "update flyer_offer set choices = jsonb_set(choices, '{0,canonical_id}', "
                "to_jsonb(cast(:id as bigint))) where status = 'matched'"
            ),
            {"id": canonical},
        )


def test_a_kept_decision_follows_the_merge_of_its_canonical(
    engine: Engine, shop: dict[str, int]
) -> None:
    canonical = other_chain_twin(engine)
    client = FakeClaude(pages=TWIN_PAGES)
    refresher(FakeSource([REF]), client).run(["alcampo"])
    with engine.begin() as conn:
        merged = int(
            conn.execute(
                text(
                    "insert into canonical_product (category_id, name, variant_key, base_unit, "
                    "merged_into) select category_id, 'Detergente unido', '', base_unit, id "
                    "from canonical_product where id = :id on conflict (category_id, name, "
                    "variant_key) do update set merged_into = excluded.merged_into returning id"
                ),
                {"id": canonical},
            ).scalar_one()
        )
    _point_choices_at(engine, merged)

    again = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert (again.errors, client.twin_calls) == ([], 1)
    assert [p.canonical_id for p in flyer_products(engine) if p.is_active] == [canonical]


def test_an_offer_whose_canonical_was_deleted_is_placed_again(
    engine: Engine, shop: dict[str, int]
) -> None:
    other_chain_twin(engine)
    client = FakeClaude(pages=TWIN_PAGES)
    refresher(FakeSource([REF]), client).run(["alcampo"])
    _point_choices_at(engine, 2_000_000_000)
    with engine.begin() as conn:
        conn.execute(text("update flyer_offer set note = 'x || entry v1: o0 nueva'"))

    # The flyer is not lost: the offer waits for the entry agent, off here.
    again = refresher(FakeSource([REF]), client).run(["alcampo"])

    assert again.errors == []
    with engine.connect() as conn:
        (offer,) = conn.execute(text("select status, choices, note from flyer_offer")).all()
    assert (offer.status, offer.choices) == ("unmatched", [])
    assert "entry v" not in offer.note


def test_an_item_printed_on_two_pages_is_one_product_on_sale_over_both(
    engine: Engine, shop: dict[str, int]
) -> None:
    canonical = other_chain_twin(engine)
    detergent = TWIN_PAGES["super-a"][1]["offers"][0]
    pages = {
        "super-a": {
            1: {**TWIN_PAGES["super-a"][1], "valid_until": "2026-12-12"},
            2: {**TWIN_PAGES["super-a"][2], "valid_from": "2026-12-10", "offers": [detergent]},
        }
    }

    summary = refresher(FakeSource([REF]), FakeClaude(pages=pages)).run(["alcampo"])

    assert summary.flyer_products == 1
    (made,) = flyer_products(engine)
    assert made.canonical_id == canonical
    assert (made.v_from, made.v_to) == (date(2026, 12, 1), date(2026, 12, 15))


def test_a_flyer_product_goes_off_sale_after_its_page_and_the_crawl_leaves_it(
    engine: Engine, shop: dict[str, int]
) -> None:
    other_chain_twin(engine)
    refresher(FakeSource([REF]), FakeClaude(pages=TWIN_PAGES)).run(["alcampo"])

    with session_scope(URL) as session:
        assert sync_flyer_products(session, date(2026, 12, 14)) == (0, 0)
        assert sync_flyer_products(session, date(2026, 12, 15)) == (0, 1)
    (made,) = flyer_products(engine)
    assert not made.is_available
    # The matcher never offers it as one of the chain's own products.
    with session_scope(URL) as session:
        assert all(
            not p.name.startswith("Detergente líquido")
            for p in _load_products(session, _chain_scope(session, "alcampo"))
        )
