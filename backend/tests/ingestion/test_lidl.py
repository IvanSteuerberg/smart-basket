"""Unit tests for the Lidl folletos adapter (synthetic payloads and PDFs only, NFR-07)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import httpx

from smart_basket.ingestion import lidl_pdf
from smart_basket.ingestion.base import collect
from smart_basket.ingestion.http import Fetcher
from smart_basket.ingestion.lidl import (
    FOLLETOS_INDEX_URL,
    LidlAdapter,
    flyer_dates,
    parse_lidl_flyer,
    parse_lidl_flyer_slugs,
)
from smart_basket.ingestion.lidl_pdf import read_lidl_pdf

INDEX_HTML = """
<main>
  <a href="https://www.lidl.es/l/folletos/folleto-alimentacion">Alimentación</a>
  <a href="https://www.lidl.es/l/folletos/folleto-alimentacion">Alimentación ( repetida )</a>
  <a href="https://www.lidl.es/l/folletos/folleto-perfumeria">Otro</a>
  <a href="https://www.lidl.es/l/folletos/folleto-perfumeria">Otro ( repetido )</a>
  <a href="https://www.lidl.es/l/otra-cosa">No es un folleto</a>
</main>
"""

PDF_URL = "https://assets.leaflets.example/folleto-alimentacion.pdf"

# Blocks laid out as Lidl Spain prints them: name (10 pt), description and size (8 pt), the unit
# price regular / offer, and the two pack prices to the right (the offer in large figures).
GAMBA = [
    (14, 300, 10, "Gamba cocida"),
    (14, 290, 8, "25/35 piezas."),
    (14, 280, 8, "250 g"),
    (14, 270, 8, "21,96 €/kg / 15,16 €/kg"),
    (120, 300, 10, "5.49"),
    (120, 280, 30, "3.79"),
]
# The unit price wraps over two lines and the offer is printed as the second amount.
BURGER = [
    (250, 300, 10, "Burger de merluza"),
    (250, 290, 10, "y camarones"),
    (250, 280, 8, "200 g"),
    (250, 270, 8, "13,95 €/kg /"),
    (250, 262, 8, "11,45 €/kg"),
    (350, 300, 10, "2.79"),
    (350, 285, 10, "2.29"),
]
# Only the regular pack price stands apart: the offer follows from its unit price.
BACALAO = [
    (14, 600, 10, "Burger de bacalao"),
    (14, 590, 8, "200 g"),
    (14, 580, 8, "12,45 €/kg / 10,45 €/kg"),
    (120, 600, 10, "2.49"),
]
# The printed amounts do not give the printed unit price: the block is dropped.
MISREAD = [
    (250, 600, 10, "Oreo"),
    (250, 590, 8, "220 g"),
    (250, 580, 8, "16,30 €/kg"),
    (350, 600, 30, "1.99"),
]
# A tasting note wraps into the block where the name should be.
WINE_NOTE = [
    (14, 450, 10, "torrefactos. En boca es suave"),
    (14, 440, 8, "75 cl"),
    (14, 430, 8, "9,32 €/l"),
    (120, 440, 30, "6.99"),
]
# «Con Lidl Plus» over the price box: the offer needs the app.
SALCHICHAS = [
    (14, 450, 10, "Salchichas tipo Viena"),
    (14, 440, 8, "400 g"),
    (14, 430, 8, "9,98 €/kg / 7,98 €/kg"),
    (170, 450, 10, "3.99"),
    (170, 430, 30, "3.19"),
    (170, 490, 6, "Con Lidl Plus"),
]
# Loose fruit: «A granel», the regular price small beside «Oferta», the offer large with «kg».
APPLE = [
    (250, 470, 10, "Manzana golden"),
    (250, 460, 8, "Categoría: I."),
    (250, 450, 8, "A granel"),
    (330, 462, 8, "1.85"),
    (310, 440, 40, "1.79"),
    (305, 440, 6, "kg"),
]


def flyer_pdf(*pages: list[tuple[float, float, float, str]]) -> bytes:
    """A minimal PDF whose pages carry the given (x, y, size, text) lines in Helvetica."""
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # the page tree, filled in below
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    kids = []
    for lines in pages:
        stream = b"".join(
            b"BT /F1 %g Tf %g %g Td (%s) Tj ET\n"
            % (
                size,
                x,
                y,
                text.encode("cp1252")
                .replace(b"\\", b"\\\\")
                .replace(b"(", b"\\(")
                .replace(b")", b"\\)"),
            )
            for x, y, size, text in lines
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        content_number = len(objects)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 468 794] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % content_number
        )
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(kids), len(kids))
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def test_parse_lidl_flyer_slugs_prioritizes_food_flyers_and_deduplicates():
    slugs = parse_lidl_flyer_slugs(INDEX_HTML)
    assert slugs == ["folleto-alimentacion"]


def test_parse_lidl_flyer_slugs_falls_back_to_every_slug_without_food_flyers():
    html = '<a href="https://www.lidl.es/l/folletos/folleto-perfumeria">Perfumería</a>'
    assert parse_lidl_flyer_slugs(html) == ["folleto-perfumeria"]
    assert parse_lidl_flyer_slugs("<p>sin enlaces</p>") == []


def test_parse_lidl_flyer_reads_structured_products_and_dates():
    payload = {
        "flyer": {
            "id": 1001,
            "name": "Folleto Alimentación",
            "offerStartDate": "2026-11-16T00:00:00",
            "offerEndDate": "2026-11-22T23:59:59",
            "products": {
                "70001": {
                    "productId": 70001,
                    "title": "Milbona Café Molido 500 g",
                    "brand": "Milbona",
                    "price": 7.56,
                    "strokePrice": 9.56,
                    "url": "/c/cafe-molido/p70001",
                    "image": "https://img.lidl.example/70001.jpg",
                }
            },
        }
    }
    categories, products = parse_lidl_flyer(payload)

    assert [(category.code, category.name, category.parent_code) for category in categories] == [
        ("folletos", "Folletos Lidl", None),
        ("folletos/folleto-alimentacion", "Folleto Alimentación", "folletos"),
    ]
    assert len(products) == 1
    product = products[0]
    assert product.sku == "lidl-70001"
    assert product.name == "Milbona Café Molido 500 g"
    assert product.price == D("7.56")
    assert product.regular_price == D("9.56")
    assert product.is_temporary is False
    assert product.valid_from == "2026-11-16"
    assert product.valid_until == "2026-11-22"
    assert product.base_quantity == D("0.5000")
    assert product.base_unit == "kg"
    assert product.price_per_unit == D("15.1200")
    assert product.url == "https://www.lidl.es/c/cafe-molido/p70001"
    assert product.image_url == "https://img.lidl.example/70001.jpg"
    assert product.category_code == "folletos/folleto-alimentacion"


def test_a_pdf_block_is_kept_when_its_prices_give_the_printed_unit_price():
    items = read_lidl_pdf(flyer_pdf(GAMBA + BURGER))

    by_name = {item.name: item for item in items}
    gamba = by_name["Gamba cocida"]
    assert (gamba.base_quantity, gamba.base_unit, gamba.pack_count) == (D("0.250"), "kg", 1)
    assert (gamba.price, gamba.regular_price, gamba.size_text) == (D("3.79"), D("5.49"), "250 g")
    burger = by_name["Burger de merluza y camarones"]
    assert (burger.price, burger.regular_price) == (D("2.29"), D("2.79"))


def test_long_wine_note_uses_the_heading_without_changing_the_existing_sku():
    heading = [(14, 220, 10, "BODEGA"), (14, 208, 10, "Cava brut")]
    grapes = [(14, 197, 8, "Uva: Macabeo")]
    note = [
        (14, 187, 8, "Notas de pera"),
        (14, 167, 8, "y manzana."),
        (14, 147, 8, "De cuerpo medio"),
        (14, 127, 8, "y final largo."),
        (14, 107, 8, "Con aromas"),
        (14, 87, 8, "de fruta."),
        (14, 77, 8, "75 cl"),
        (14, 67, 8, "9,32 €/l"),
        (120, 80, 30, "6.99"),
    ]
    (item,) = read_lidl_pdf(flyer_pdf(heading + grapes + note))
    assert item.name == "BODEGA Cava brut"
    assert item.original_name == "De cuerpo medio y final largo. Con aromas de fruta."
    _, (product,) = parse_lidl_flyer({}, pdf_items=[item])
    assert product.name == "BODEGA Cava brut 75 cl"
    assert product.sku == "lidl-de-cuerpo-medio-y-final-largo-con-aromas-de-fruta-75-cl"
    assert not read_lidl_pdf(flyer_pdf(heading + note))
    assert not read_lidl_pdf(flyer_pdf(heading + grapes + [(14, 175, 8, "3,99 €/l")] + note))


def test_large_duplicate_weight_badge_does_not_replace_the_product_name():
    badge = [(14, 320, 12, "250 g")]
    (item,) = read_lidl_pdf(flyer_pdf(GAMBA + badge))
    assert item.name == "Gamba cocida"
    assert item.size_text == "250 g"
    assert read_lidl_pdf(flyer_pdf(GAMBA[2:] + badge)) == []


def test_adjacent_sugar_badge_does_not_change_tortilla_weight_or_sku():
    tortilla = [
        (14, 352, 10, "TASTINO"),
        (14, 341, 10, "Tortilla de trigo"),
        (112, 342, 12.5, "2 kg"),
        (14, 329, 10, "integral"),
        (14, 318, 8, "740 g"),
        (14, 308, 8, "4,03 €/kg / 2,69 €/kg"),
        (65, 280, 10, "2.98"),
        (14, 234, 50, "1.99"),
    ]
    sugar = [
        (243, 336, 10, "BELBAKE"),
        (243, 325, 10, "Azúcar blanco"),
        (243, 314, 8, "2 kg"),
        (243, 304, 8, "0,83 €/kg / 0,75 €/kg"),
        (293, 280, 10, "1.66"),
        (243, 234, 50, "1.49"),
    ]
    items = read_lidl_pdf(flyer_pdf(tortilla + sugar))
    _, (wraps, other) = parse_lidl_flyer({}, pdf_items=items)
    assert wraps.name == "TASTINO Tortilla de trigo integral 740 g"
    assert wraps.sku == "lidl-tastino-tortilla-de-trigo-2-kg-integral-740-g"
    assert (wraps.base_quantity, wraps.pack_count) == (D("0.740"), 1)
    assert (wraps.price, wraps.regular_price) == (D("1.99"), D("2.98"))
    assert other.name == "BELBAKE Azúcar blanco 2 kg"
    assert (other.price, other.regular_price) == (D("1.49"), D("1.66"))
    # Neither a lone quantity nor one set in the title itself is a detached badge.
    (alone,) = read_lidl_pdf(flyer_pdf(tortilla))
    assert alone.name == "TASTINO Tortilla de trigo 2 kg integral"
    tortilla[2] = (105, 341, 10, "2 kg")
    assert read_lidl_pdf(flyer_pdf(tortilla + sugar))[0].name == alone.name


def test_price_drop_sticker_keeps_the_papaya_pack_prices_and_existing_sku():
    rows = [
        (14, 477, 10, "MILBONA"),
        (14, 466, 10, "Rulo queso"),
        (70, 465, 7.2, "Bajada permanente"),
        (14, 455, 10, "fresco con"),
        (14, 443, 10, "papaya"),
        (14, 432, 8, "150 g"),
        (14, 422, 8, "15,27 €/kg /"),
        (14, 412, 8, "9,93 €/kg"),
        (110, 434, 8, "2.29"),
        (105, 407, 30, "1.49"),
    ]
    (item,) = read_lidl_pdf(flyer_pdf(rows))
    _, (product,) = parse_lidl_flyer({}, pdf_items=[item])
    assert product.name == "MILBONA Rulo queso fresco con papaya 150 g"
    assert product.sku == "lidl-milbona-rulo-queso-bajada-permanente-fresco-con-papaya-150-g"
    assert (product.base_quantity, product.pack_count) == (D("0.150"), 1)
    assert (product.price, product.regular_price) == (D("1.49"), D("2.29"))
    assert product.price_per_unit == D("9.9333")


def test_reviewed_activia_box_overrides_only_the_inferred_price_in_its_issue(monkeypatch):
    rows = [
        (16, 765, 10, "Desde el sábado 2/1 hasta el 3/1"),
        (14, 268, 10, "DANONE"),
        (14, 256, 10, "Activia natural"),
        (14, 245, 8, "8 x 120 g"),
        (14, 235, 8, "4,16 €/kg / 3,23 €/kg"),
        (155, 277, 10, "-17%"),
        (200, 280, 10, "3.99"),
        (152, 234, 40, "3.29"),
    ]
    pdf = flyer_pdf(*([[]] * 42), rows)
    monkeypatch.setattr(lidl_pdf, "_DECEMBER_28_PDF", hashlib.sha256(pdf).hexdigest())
    (other,) = read_lidl_pdf(pdf + b"\n", around=date(2026, 12, 28))
    assert other.name == "DANONE Activia natural"
    assert other.price == D("3.10")
    (item,) = read_lidl_pdf(pdf, around=date(2026, 12, 28))
    assert item.name == "DANONE Activia natural desnatado"
    assert item.original_name == other.name
    assert item.price == D("3.29")
    assert item.regular_price == D("3.99")
    _, (before,) = parse_lidl_flyer({}, pdf_items=[item], today=date(2027, 1, 1))
    assert before.sku == "lidl-danone-activia-natural-8-x-120-g"
    assert before.price == D("3.99")
    (offer,) = before.offers
    assert (offer.promo_price, offer.requires_loyalty) == (D("3.29"), False)
    assert (offer.valid_from, offer.valid_until) == ("2027-01-02", "2027-01-03")
    _, (during,) = parse_lidl_flyer({}, pdf_items=[item], today=date(2027, 1, 2))
    assert (during.price, during.price_per_unit, during.flyer_price_text) == (
        D("3.29"),
        D("3.4271"),
        "3.29",
    )
    assert parse_lidl_flyer({}, pdf_items=[item], today=date(2027, 1, 4))[1] == []


def test_reviewed_roast_names_both_meats_only_for_the_identified_pack(monkeypatch):
    rows = [
        (14, 270, 10, "Redondo de cerdo relleno pasas,"),
        (14, 258, 10, "orejones, piñones y ciruelas"),
        (14, 246, 8, "900 g"),
        (14, 236, 8, "9,99 €/kg"),
        (155, 234, 40, "8.99"),
    ]
    pdf = flyer_pdf(*([[]] * 24), rows)
    monkeypatch.setattr(lidl_pdf, "_CHRISTMAS_2026_PDF", hashlib.sha256(pdf).hexdigest())
    _, (original,) = parse_lidl_flyer({}, pdf_items=read_lidl_pdf(pdf + b"\n"))
    _, (product,) = parse_lidl_flyer({}, pdf_items=read_lidl_pdf(pdf))
    assert product.name == (
        "Redondo de cerdo y vacuno relleno pasas, orejones, piñones y ciruelas 900 g"
    )
    assert product == replace(original, name=product.name)


def test_a_pdf_block_without_its_offer_amount_takes_it_from_the_unit_price():
    (item,) = read_lidl_pdf(flyer_pdf(BACALAO))
    assert item.printed_price is None

    assert (item.name, item.price, item.regular_price) == (
        "Burger de bacalao",
        D("2.09"),
        D("2.49"),
    )


def test_a_pdf_block_whose_amounts_do_not_give_the_unit_price_is_dropped():
    assert read_lidl_pdf(flyer_pdf(MISREAD + WINE_NOTE)) == []


def test_loose_fruit_is_read_per_kilo():
    (item,) = read_lidl_pdf(flyer_pdf(APPLE))

    assert (item.name, item.base_quantity, item.base_unit, item.size_text) == (
        "Manzana golden",
        D(1),
        "kg",
        "kg",
    )
    assert (item.price, item.regular_price) == (D("1.79"), D("1.85"))


def test_an_offer_that_needs_lidl_plus_is_flagged_and_sold_at_the_regular_price():
    items = read_lidl_pdf(flyer_pdf(GAMBA + SALCHICHAS))

    by_name = {item.name: item for item in items}
    assert by_name["Gamba cocida"].loyalty is False
    salchichas = by_name["Salchichas tipo Viena"]
    assert (salchichas.price, salchichas.regular_price, salchichas.loyalty) == (
        D("3.19"),
        D("3.99"),
        True,
    )

    _, products = parse_lidl_flyer(_flyer_payload(), pdf_items=[salchichas])
    (product,) = products
    # The shelf price is the one everyone pays; the app price travels apart.
    assert product.flyer_price_text is None
    assert (product.price, product.regular_price, product.price_per_unit) == (
        D("3.99"),
        None,
        D("9.9750"),
    )
    (offer,) = product.offers
    assert (offer.kind, offer.promo_price, offer.requires_loyalty, offer.label) == (
        "loyalty_price",
        D("3.19"),
        True,
        "Lidl Plus",
    )
    assert (offer.valid_from, offer.valid_until) == ("2026-11-16", "2026-11-22")


def test_a_product_on_the_cover_and_inside_is_read_once():
    items = read_lidl_pdf(flyer_pdf(GAMBA, GAMBA))

    assert [(item.name, item.page) for item in items] == [("Gamba cocida", 1)]


def test_each_block_takes_the_dates_its_page_prints():
    weekend = [(14, 700, 8, "Desde el viernes 4/12 hasta el 6/12")]
    week = [(14, 700, 8, "Desde el lunes 30/11")]
    # The cover mixes both weeks: the product keeps the dates of the inner page.
    cover = [*GAMBA, (14, 700, 8, "Desde el lunes 30/11 hasta el 6/12"), (250, 700, 8, "Del 1/12")]
    items = read_lidl_pdf(
        flyer_pdf(cover, GAMBA + weekend, BURGER + week), around=date(2026, 11, 30)
    )

    by_name = {item.name: item for item in items}
    gamba = by_name["Gamba cocida"]
    assert (gamba.page, gamba.valid_from, gamba.valid_until) == (
        1,
        date(2026, 12, 4),
        date(2026, 12, 6),
    )
    burger = by_name["Burger de merluza y camarones"]
    assert (burger.valid_from, burger.valid_until) == (date(2026, 11, 30), None)


def test_a_flyer_ends_on_its_end_date_not_on_its_offer_end_date():
    payload = {"flyer": {"offerStartDate": "2026-11-30", "endDate": "2026-12-06T23:59:59"}}
    payload["flyer"]["offerEndDate"] = "2026-12-13"

    assert flyer_dates(payload) == ("2026-11-30", "2026-12-06")


def test_an_offer_is_judged_against_the_day_of_the_run():
    (gamba,) = read_lidl_pdf(flyer_pdf(GAMBA))
    (pizza,) = read_lidl_pdf(flyer_pdf(BACALAO))
    weekend = replace(gamba, valid_from=date(2026, 11, 20), valid_until=date(2026, 11, 22))
    no_regular = replace(pizza, regular_price=None, valid_from=date(2026, 11, 20))

    def run(day: date) -> dict:
        _, products = parse_lidl_flyer(_flyer_payload(), pdf_items=[weekend, no_regular], today=day)
        return {product.name: product for product in products}

    # Before the offer: the regular price, the offer kept for its first day.
    before = run(date(2026, 11, 18))
    assert list(before) == ["Gamba cocida 250 g"]
    gamba_before = before["Gamba cocida 250 g"]
    assert (gamba_before.price, gamba_before.regular_price) == (D("5.49"), None)
    assert gamba_before.flyer_price_text is None
    (offer,) = gamba_before.offers
    assert (offer.kind, offer.promo_price, offer.requires_loyalty, offer.valid_from) == (
        "promo_price",
        D("3.79"),
        False,
        "2026-11-20",
    )
    # During it: the offer price, with the regular one for the retention.
    during = run(date(2026, 11, 21))
    assert during["Gamba cocida 250 g"].price == D("3.79")
    assert during["Gamba cocida 250 g"].flyer_price_text == "3.79"
    assert during["Gamba cocida 250 g"].offers == ()
    assert during["Burger de bacalao 200 g"].price == D("2.09")
    assert during["Burger de bacalao 200 g"].flyer_price_text is None
    # After it: nothing from this flyer.
    assert run(date(2026, 11, 23)) == {}


def _flyer_payload() -> dict:
    return {
        "flyer": {
            "name": "Folleto Alimentación",
            "offerStartDate": "2026-11-16",
            "offerEndDate": "2026-11-22",
            "pdfUrl": PDF_URL,
            "products": [],
            "pages": [{"image": "https://img.lidl.example/p1.jpg", "keyWords": "Gamba 2196 1516"}],
        }
    }


def test_lidl_links_only_a_confirmed_viewer_page():
    url = "https://www.lidl.es/l/folletos/alimentacion"
    items = read_lidl_pdf(flyer_pdf(GAMBA, APPLE))
    for number, expected in [(2, f"{url}/view/flyer/page/2"), (1, url), ("2", url)]:
        payload = {"flyer": {"pages": [{"number": 1}, {"number": number}]}}
        _, products = parse_lidl_flyer(payload, flyer_url=url, pdf_items=items)
        by_sku = {product.sku: product for product in products}
        apple = by_sku["lidl-manzana-golden-kg"]
        assert apple.url == expected
        assert apple.image_url is None


def test_lidl_adapter_reads_the_products_from_the_flyer_pdf():
    flyer_api = (
        "https://endpoints.leaflets.schwarz/v4/flyer"
        "?flyer_identifier=folleto-alimentacion&region_id=0&region_code=0"
    )
    unfetched = (
        "https://endpoints.leaflets.schwarz/v4/flyer"
        "?flyer_identifier=folleto-perfumeria&region_id=0&region_code=0"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_INDEX_URL:
            return httpx.Response(200, text=INDEX_HTML)
        if url == flyer_api:
            return httpx.Response(200, json=_flyer_payload())
        if url == PDF_URL:
            return httpx.Response(200, content=flyer_pdf(GAMBA + APPLE))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = LidlAdapter(fetcher=Fetcher(client, delay=0.0, backoff=0.0), today=date(2026, 11, 18))
    result = collect(adapter, "es")

    assert result.status == "succeeded"
    assert result.errors == ()
    # The non-food flyer is never fetched because a food flyer was available.
    assert unfetched not in {raw.url for raw in result.raw}
    (source,) = [raw for raw in result.raw if raw.url == PDF_URL]
    assert source.status_code == 200
    assert source.body.startswith(b"%PDF")
    assert {category.code for category in result.categories} == {
        "folletos",
        "folletos/folleto-alimentacion",
    }
    by_sku = {product.sku: product for product in result.products}
    assert set(by_sku) == {"lidl-gamba-cocida-250-g", "lidl-manzana-golden-kg"}
    gamba = by_sku["lidl-gamba-cocida-250-g"]
    assert gamba.name == "Gamba cocida 250 g"
    assert (gamba.price, gamba.regular_price, gamba.price_per_unit) == (
        D("3.79"),
        D("5.49"),
        D("15.1600"),
    )
    assert gamba.image_url is None
    assert gamba.url == "https://www.lidl.es/l/folletos/folleto-alimentacion"
    assert (gamba.valid_from, gamba.valid_until) == ("2026-11-16", "2026-11-22")
    # A loose product is named «… kg» so the recommender weighs it to the amount a line asks.
    assert by_sku["lidl-manzana-golden-kg"].name == "Manzana golden kg"


def test_lidl_adapter_reports_a_flyer_pdf_it_cannot_read_without_stopping_the_run():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_INDEX_URL:
            return httpx.Response(200, text=INDEX_HTML)
        if "flyer_identifier=folleto-alimentacion" in url:
            return httpx.Response(200, json=_flyer_payload())
        if url == PDF_URL:
            return httpx.Response(200, content=b"not a pdf")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = LidlAdapter(
        fetcher=Fetcher(client, delay=0.0, backoff=0.0, retries=0), today=date(2026, 11, 18)
    )
    result = collect(adapter, "es")

    assert [error.url for error in result.errors] == [PDF_URL]
    assert result.products == ()


def test_lidl_adapter_reports_a_failing_flyer_without_stopping_the_run():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_INDEX_URL:
            return httpx.Response(200, text=INDEX_HTML)
        if "flyer_identifier=folleto-alimentacion" in url:
            return httpx.Response(500)
        return httpx.Response(200, json={"flyer": {"name": "Otros", "products": []}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = LidlAdapter(
        fetcher=Fetcher(client, delay=0.0, backoff=0.0, retries=0), today=date(2026, 11, 18)
    )
    result = collect(adapter, "es")

    assert result.status == "failed"
    assert result.complete is False
    assert [error.url for error in result.errors] == [
        "https://endpoints.leaflets.schwarz/v4/flyer?flyer_identifier=folleto-alimentacion&region_id=0&region_code=0"
    ]
    assert result.products == ()
