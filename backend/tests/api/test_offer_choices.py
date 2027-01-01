"""A reviewed flavour is scoped to the offer, pack, date, and requested shopping line."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from smart_basket import offer_choices
from smart_basket.agent.catalog_entry import load_products
from smart_basket.agent.executors import item_from_dict, item_to_dict
from smart_basket.api.agent import _item
from smart_basket.api.recommendations import ItemRequest, RecommendationRequest, get_today
from smart_basket.matching.reviews import review_report
from smart_basket.offer_choices import ReviewedOffer, active_choices
from smart_basket.recommender.catalog import Item, build_catalog, load_product_headers
from tests.api.test_products import _canonical, _flyer_product, _product, _scalar

DAY = date(2027, 1, 5)


def test_reviewed_aldi_photos_are_bound_to_listing_and_sku(monkeypatch, session):
    cover = "https://prd.an-pcm.com/dam/products/1234.png"
    asset = "https://prd.an-pcm.com/dam/products/1234_model-1.png"
    data = {
        "chain": "aldi",
        "sku": "123400",
        "zone": "all",
        "title": "Juego",
        "unit": "ud",
        "quantity": "1",
        "count": 1,
        "price": "6.95",
        "start": "2027-01-02",
        "end": "2027-01-08",
        "source": "web",
        "cover": cover,
        "options": [
            {"label": "Rojo", "name": "Juego rojo", "aldi_asset": asset},
            {"label": "Azul", "name": "Juego azul"},
        ],
    }
    spec = ReviewedOffer.model_validate(data)
    row = {"id": 42, "zone_id": 1, "image_url": cover}
    monkeypatch.setattr(offer_choices, "_matched", lambda *_: [(row, spec)])
    red, blue = active_choices(session, [42], DAY)[42, 1]
    assert red.image_url == asset
    assert blue.image_url is None
    assert red.model_dump(mode="json")["image_url"].startswith(asset + "?quality=")
    row["image_url"] = "https://prd.an-pcm.com/dam/products/1234_other.png"
    updated = active_choices(session, [42], DAY)[42, 1]
    assert all(o.image_url is None for o in updated)
    assert [o.key for o in updated] == [red.key, blue.key]

    for wrong in (
        {"chain": "eleclerc"},
        {"sku": "234500"},
        {"cover": None},
        {"cover": cover.replace("1234", "4321")},
        {"options": [data["options"][0], {**data["options"][1], "aldi_asset": asset}]},
    ):
        with pytest.raises(ValidationError):
            ReviewedOffer.model_validate({**data, **wrong})
    for link in (
        asset + "?size=200",
        asset + "#other",
        asset.replace("prd.", "other."),
        asset.replace("/dam/", "/dam/../"),
        asset.replace("1234", "12345"),
        asset.replace("https:", "http:"),
        asset.replace("prd.", "name@prd."),
    ):
        options = [{**data["options"][0], "aldi_asset": link}, data["options"][1]]
        with pytest.raises(ValidationError):
            ReviewedOffer.model_validate({**data, "options": options})


def test_published_options_have_distinct_keys_and_a_single_price():
    groups = offer_choices.reviews()
    offer = next(
        v
        for values in groups.values()
        for v in values
        if v.chain == "eleclerc" and v.title.startswith("“FANTA”") and v.start <= DAY < v.end
    )
    assert offer.quantity * offer.count == Decimal("2.97")
    assert offer.price == Decimal("7.38")
    assert {o.label for o in offer.options} == {"Limón", "Naranja"}
    assert len({o.card for o in offer.options}) == 2
    for group in groups.values():
        for entry in group:
            assert len({entry.key(option) for option in entry.options}) == len(entry.options)


def test_the_same_flyer_keeps_its_choice_when_the_announced_price_takes_effect():
    groups = offer_choices.reviews()
    announced = [g for values in groups.values() for g in values if g.advertised_price]
    assert announced
    for offer in announced:
        row = {
            "chain_code": offer.chain,
            "chain_sku": offer.sku,
            "url": offer.url,
            "name": offer.title,
            "packaging": offer.packaging,
            "base_unit": offer.unit,
            "base_quantity": offer.quantity,
            "pack_count": offer.count,
            "zone": offer.zone,
            "start": offer.start,
            "end": offer.end,
            "source": "flyer",
            "price": offer.price,
        }
        assert offer.matches(row)
        row["price"] = offer.advertised_price
        assert offer.matches(row)
        assert not offer.matches({**row, "price": row["price"] - Decimal("0.01")})
        assert not offer.matches({**row, "url": offer.url + "?different=1"})
        assert not offer.matches({**row, "source": "web"})
        assert not offer.matches({**row, "end": offer.start})
        assert not offer.matches({**row, "pack_count": offer.count + 1})
        for wrong in ({"source": "web"}, {"url": None}, {"advertised_price": offer.price}):
            with pytest.raises(ValidationError):
                ReviewedOffer.model_validate({**offer.model_dump(), **wrong})


@pytest.fixture
def selection(client, session, monkeypatch):
    pid, chain_id, zone = _flyer_product(session, "eleclerc")
    # Use the small test taxonomy. The peer is a different pack of the same kind.
    card = _canonical(session, "platano", "Plátano de Canarias")
    category = _scalar(session, "select chain_category_id from chain_product where id=:p", p=pid)
    peer = _product(
        session,
        chain_id=chain_id,
        chain_category_id=category,
        zone_id=zone,
        sku="peer",
        name="Plátano de Canarias 500 g",
        price="0.80",
        quantity="0.5",
        canonical_id=card,
    )
    session.execute(
        text("update chain_product set base_quantity=0.25, pack_count=4 where id=:p"), {"p": pid}
    )
    promo = _scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, valid, source, source_ref, "
        "applied_in_price) values (:chain, 'promo_price', 1.50, "
        "'[2026-12-31,2027-01-06)', 'flyer', 'brochure', true) returning id",
        chain=chain_id,
    )
    session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)"),
        {"promo": promo, "zone": zone},
    )
    session.execute(
        text("insert into promotion_target (promotion_id, chain_product_id) values (:promo, :pid)"),
        {"promo": promo, "pid": pid},
    )
    spec = ReviewedOffer(
        chain="eleclerc",
        sku="test-flyer",
        zone="all",
        title="Plátano de prueba",
        unit="kg",
        quantity="0.25",
        count=4,
        price="1.50",
        start="2026-12-31",
        end="2027-01-06",
        source="flyer",
        options=[
            {
                "label": "Canarias",
                "name": "Plátano de Canarias 4 x 250 g",
                "card": ["Plátano de Canarias", "platano", ""],
            },
            {"label": "Rojo", "name": "Plátano rojo 4 x 250 g"},
        ],
    )
    monkeypatch.setattr(offer_choices, "reviews", lambda: {(spec.chain, spec.sku): [spec]})
    client.app.dependency_overrides[get_today] = lambda: DAY
    detail = client.get(f"/api/products/{pid}")
    assert detail.status_code == 200
    assert detail.json()["canonical"] is None
    choices = detail.json()["variety_choices"]
    assert [c["label"] for c in choices] == ["Canarias", "Rojo"]
    assert choices[0]["canonical"]["id"] == card
    assert choices[1]["canonical"] is None
    one, two = [
        Item(c["name"], product_id=pid, accept="exact", variety_key=c["key"], quantity=Decimal(2))
        for c in choices
    ]
    return one, two, zone, peer, card, promo


def _entry(session, item, zone, day=DAY, **kwargs):
    headers = load_product_headers(session, [item.product_id], items=[item], day=day)
    return build_catalog(session, [item], {}, {zone}, prefetched_headers=headers, **kwargs)[0]


def test_exact_and_flexible_share_one_pack_without_assigning_parent(session, selection):
    one, two, zone, peer, card, _ = selection
    assert item_from_dict(item_to_dict(one)) == one
    exact = _entry(session, one, zone)
    assert exact.exact
    assert not exact.exact_only
    assert exact.line.quantity == Decimal("2")
    assert exact.product_names == {one.product_id: one.text}
    assert exact.product_canonicals == {one.product_id: card}
    assert len(exact.products_by_zone[zone]) == 1
    assert exact.products_by_zone[zone][0].price == Decimal("1.50")
    equivalent = _entry(session, replace(one, accept="equivalent"), zone)
    assert set(equivalent.product_names) == {peer, one.product_id}
    other = _entry(session, replace(two, accept="equivalent"), zone)
    assert other.exact_only
    assert other.product_names == {two.product_id: two.text}
    assert other.product_canonicals == {two.product_id: None}
    assert not _entry(session, one, zone, dietary_rules=("sin_gluten",)).products_by_zone
    generic = _entry(session, replace(one, variety_key=None), zone)
    assert generic.product_names == {one.product_id: "Plátano de prueba"}
    assert generic.product_canonicals == {one.product_id: None}


def test_an_exact_mixed_box_counts_the_selected_contents_only(session, selection, monkeypatch):
    one, _, zone, _, _, _ = selection
    spec = next(iter(offer_choices.reviews().values()))[0].model_dump()
    options = [
        {"label": "A 90 ud", "name": "Variedad A 90 ud", "pack_count": 90},
        {"label": "B 180 ud", "name": "Variedad B 180 ud", "pack_count": 180},
    ]
    spec.update(unit="ud", quantity=1, count=1, options=options)
    reviewed = ReviewedOffer.model_validate(spec)
    monkeypatch.setattr(
        offer_choices, "reviews", lambda: {(reviewed.chain, reviewed.sku): [reviewed]}
    )
    session.execute(
        text("update chain_product set base_quantity=1,base_unit='ud',pack_count=1 where id=:p"),
        {"p": one.product_id},
    )
    choices = active_choices(session, [one.product_id], DAY)[one.product_id, zone]
    assert [c.pack_count for c in choices] == [90, 180]
    for choice in choices:
        line = replace(one, text=choice.name, variety_key=choice.key, accept="equivalent")
        entry = _entry(session, line, zone)
        assert entry.exact_only
        assert entry.line.quantity == 2 * choice.pack_count
        (selected,) = entry.products_by_zone[zone]
        assert selected.net_quantity == choice.pack_count
        assert selected.price == Decimal("1.50")
    assert _entry(session, replace(one, variety_key=None), zone).line.quantity == 2
    new_choice = reviewed.options[0].model_copy(update={"pack_count": 120})
    assert reviewed.key(new_choice) != choices[0].key
    for changes in [
        {"unit": "kg"},
        {"count": 90},
        {"quantity": 90},
        {"options": [options[0], {**options[1], "pack_count": None}]},
        {"options": [options[0], {**options[1], "pack_count": 90}]},
        {"options": [options[0], {**options[1], "card": ["C", "c", ""]}]},
    ]:
        with pytest.raises(ValidationError):
            ReviewedOffer.model_validate({**spec, **changes})


def test_ordinary_choice_has_its_own_shelf_window_and_no_discount(session, selection, monkeypatch):
    item, _, zone, _, _, promo = selection
    pid = item.product_id
    url = "https://example.test/pack"
    cover = "https://example.test/cover.png"
    values = next(iter(offer_choices.reviews().values()))[0].model_dump()
    values.update(source="catalog", url=url, cover=cover)
    with pytest.raises(ValidationError):
        ReviewedOffer.model_validate(values)  # A plain listing is always exact.
    for option in values["options"]:
        option["card"] = None
    reviewed = ReviewedOffer.model_validate(values)
    monkeypatch.setattr(
        offer_choices, "reviews", lambda: {(reviewed.chain, reviewed.sku): [reviewed]}
    )
    session.execute(
        text("update chain_product set url=:url,image_url=:cover where id=:p"),
        {"url": url, "cover": cover, "p": pid},
    )
    session.execute(
        text(
            "update price_current set last_seen_at='2027-01-03T14:00:00Z' where chain_product_id=:p"
        ),
        {"p": pid},
    )
    assert not active_choices(session, [pid], DAY)  # Another promotion cannot reuse this review.
    session.execute(
        text("delete from promotion_target where promotion_id=:promo"), {"promo": promo}
    )
    first, second = active_choices(session, [pid], DAY)[pid, zone]
    assert first.canonical is None
    assert second.canonical is None
    assert _entry(session, replace(item, variety_key=first.key), zone).exact_only
    assert pid in offer_choices.grouped_offers(session)
    assert not active_choices(session, [pid], reviewed.end)
    assert not active_choices(session, [pid], date(2026, 12, 30))
    session.execute(text("update chain_product set image_url='new' where id=:p"), {"p": pid})
    assert not active_choices(session, [pid], DAY)
    session.execute(
        text("update chain_product set image_url=:cover where id=:p"), {"p": pid, "cover": cover}
    )
    # UTC 23:00 is the next midnight in Spain in winter.
    session.execute(
        text(
            "update price_current set last_seen_at='2027-01-05T23:00:00Z' where chain_product_id=:p"
        ),
        {"p": pid},
    )
    assert not active_choices(session, [pid], DAY)
    assert pid not in offer_choices.grouped_offers(session)


def test_single_reviewed_cover_only_matches_the_selected_picture(session, selection, monkeypatch):
    item, _, zone, *_ = selection
    url = "/api/photos/ab/ab" + "f" * 30 + ".webp"
    values = next(iter(offer_choices.reviews().values()))[0].model_dump()
    values["options"][0]["photo"] = url
    reviewed = ReviewedOffer.model_validate(values)
    monkeypatch.setattr(
        offer_choices, "reviews", lambda: {(reviewed.chain, reviewed.sku): [reviewed]}
    )
    session.execute(
        text("update chain_product set image_url=:url where id=:p"),
        {"p": item.product_id, "url": url},
    )
    photos = active_choices(session, [item.product_id], DAY)[item.product_id, zone]
    assert [o.image_url for o in photos] == [url, None]
    session.execute(
        text("update chain_product set image_url=null where id=:p"), {"p": item.product_id}
    )
    assert all(
        o.image_url is None
        for o in active_choices(session, [item.product_id], DAY)[item.product_id, zone]
    )


def test_choices_cannot_survive_a_changed_offer_or_be_forged(session, selection):
    one, _, zone, peer, _, promo = selection
    assert _entry(session, one, zone, date(2027, 1, 6)).line is None
    assert _entry(session, one, zone, date(2026, 12, 30)).line is None
    assert _entry(session, replace(one, product_id=peer), zone).line is None
    assert _entry(session, replace(one, variety_key="a" * 32), zone).line is None
    session.execute(text("update promotion set requires_loyalty=true where id=:p"), {"p": promo})
    assert not active_choices(session, [one.product_id], DAY)
    session.execute(text("update promotion set requires_loyalty=false where id=:p"), {"p": promo})
    session.execute(
        text("update chain_product set pack_count=1 where id=:p"), {"p": one.product_id}
    )
    assert _entry(session, one, zone).line is None


@pytest.mark.parametrize("card_unit", ["l", "ud"])
def test_reviewed_weight_requires_a_peer_with_mass(session, selection, monkeypatch, card_unit):
    one, _, zone, peer, card, _ = selection
    spec = next(iter(offer_choices.reviews().values()))[0].model_dump()
    session.execute(
        text("update canonical_product set base_unit=:u where id=:p"), {"u": card_unit, "p": card}
    )
    flex = replace(one, accept="equivalent")
    # A primary unit change alone must not silently enable this substitution.
    assert _entry(session, flex, zone).exact_only
    spec["options"][0]["card_unit"] = card_unit
    with pytest.raises(ValidationError):
        ReviewedOffer.model_validate(spec)  # No issue URL.
    url = "https://example.org/reviewed-issue"
    session.execute(
        text("update chain_product set url=:url where id=:p"), {"url": url, "p": one.product_id}
    )
    spec["url"] = url
    updated = ReviewedOffer.model_validate(spec)
    monkeypatch.setattr(offer_choices, "reviews", lambda: {(updated.chain, updated.sku): [updated]})
    assert _entry(session, one, zone).product_names == {one.product_id: one.text}
    assert peer in _entry(session, flex, zone).product_names
    session.execute(
        text("update chain_product set base_unit=:u, base_quantity=1, measures='{}' where id=:p"),
        {"u": card_unit, "p": peer},
    )
    assert _entry(session, flex, zone).exact_only
    session.execute(
        text("update chain_product set measures=jsonb_build_object('kg',0.5) where id=:p"),
        {"p": peer},
    )
    entry = _entry(session, flex, zone)
    assert entry.line.unit.value == "kg"
    assert entry.line.quantity == Decimal(2)
    assert peer in entry.product_names
    assert all(p.base_unit.value == "kg" for p in entry.products_by_zone[zone])


def test_renamed_card_only_loses_substitution(session, selection):
    one, _, zone, _, card, _ = selection
    session.execute(text("update canonical_product set name='Otra' where id=:id"), {"id": card})
    result = _entry(session, replace(one, accept="equivalent"), zone)
    assert result.exact_only
    assert result.product_names == {one.product_id: one.text}


def test_reviewed_group_stays_out_of_single_product_entry(session, selection):
    one, _, zone, _, _, promo = selection
    assert one.product_id not in {p.product_id for p in load_products(session)}
    report = review_report(session)
    row = next(x for x in report.unassigned if x["product_id"] == one.product_id)
    assert row["reviewed_options"] == ["Canarias", "Rojo"]
    assert row["entry_status"] == "reviewed options"
    session.execute(
        text("update promotion set valid='[2027-01-03,2027-01-06)' where id=:p"), {"p": promo}
    )
    # Without a verified issue URL a changed date is not the same review.
    assert _entry(session, one, zone).line is None
    assert one.product_id in {p.product_id for p in load_products(session)}


def test_only_same_issue_can_roll_forward(session, selection, monkeypatch):
    one, _, zone, _, _, promo = selection
    sku = ("eleclerc", "test-flyer")
    url = "https://example.org/issue?page=3"
    review = offer_choices.reviews()[sku][0].model_copy(update={"url": url})
    monkeypatch.setattr(offer_choices, "reviews", lambda: {sku: [review]})
    session.execute(
        text("update chain_product set url=:url where id=:p"), {"url": url, "p": one.product_id}
    )
    session.execute(
        text("update promotion set valid='[2027-01-03,2027-01-06)' where id=:p"), {"p": promo}
    )
    assert _entry(session, one, zone).line is not None
    session.execute(
        text("update chain_product set url=:url where id=:p"),
        {"url": url + "1", "p": one.product_id},
    )
    assert _entry(session, one, zone).line is None


def test_recommendation_request_rejects_split_packs_and_unbound_varieties():
    row = {
        "text": "Fanta limón",
        "quantity": 1,
        "unit": "ud",
        "product_id": 20,
        "variety_key": "f" * 32,
    }
    assert _item(ItemRequest(**row)).variety_key == row["variety_key"]
    with pytest.raises(ValidationError, match="concrete product"):
        ItemRequest(**{**row, "category_key": "platano", "product_id": None})
    with pytest.raises(ValidationError):
        ItemRequest(**{**row, "variety_key": "unknown"})
    for key in (None, "e" * 32, row["variety_key"]):
        with pytest.raises(ValidationError, match="una sola línea"):
            RecommendationRequest.model_validate(
                {
                    "origin": {"lat": 42.60, "lon": -5.57},
                    "mode": "walk",
                    "max_stores": 1,
                    "items": [row, {**row, "variety_key": key}],
                }
            )
