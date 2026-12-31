"""Unit tests for the E.Leclerc León folletos adapter (synthetic payloads only, NFR-07)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import httpx
import pytest

from smart_basket.ingestion.base import collect
from smart_basket.ingestion.eleclerc import (
    FOLLETOS_LEON_URL,
    ELeclercAdapter,
    flyer_identity,
    flyer_span,
    index_expiries,
    parse_eleclerc_flyer_urls,
    parse_eleclerc_ipaper_html,
    parse_eleclerc_page_text,
)
from smart_basket.ingestion.http import Fetcher

LEON_HTML = """
<div class="folletos">
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/">H.O. 20</a>
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/">H.O. 20</a>
  <a href="https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/">Perfumería</a>
  <a href="https://www.e-leclerc.es/leon/ofertas">No es un folleto</a>
</div>
"""

# OCR lines shaped after the real E.Leclerc León `pageTexts` (`ho20`): a split euro price with
# the kilo reference in parentheses, a two-alternative line whose price belongs to the last
# one, a scrambled ANTES/AHORA pair, and a price-only banner with no product name.
PAGE_TEXTS = [
    "2 € PAN DE MOLDE NATURAL 100% SIN CORTEZA “BIMBO”. Original o integral. 450 g. "
    "(El kg a 6,64 € ). ,99 LA UNIDAD",
    "CHAPATA RÚSTICA Original, 180 g (1) O PAN DE HOGAZA “RECONDO”. "
    "100% integral pipas o cereales, 240 g (2) . (1)(El kg a 13,28 € ). 2 € (2)(El kg a 9,96 € ). "
    ",39 LA UNIDAD",
    "14 11 € ANTES: EL PACK AHORA: € ,95 ,95 EL PACK PACK DE 12 VASOS MOD TOKIO PASABAHCE",
    "5 € ANTES: ,95 LA UNIDAD 5 € AHORA: ,80 LA UNIDAD",
]


def ipaper_html(name: str, page_texts: list[str]) -> str:
    settings = json.dumps({"name": name, "pageTexts": page_texts}, ensure_ascii=False)
    return f"<script>window.staticSettings = {settings};</script>"


INDEX_URL = "https://folletos.e-leclerc.es/eleclerc-spain/2026/ejemplo/"


def _index_card(title: str, end: str, url: str = INDEX_URL) -> str:
    return (
        f'<a href="{url}"><img src="cover.jpg"></a>'
        f"<p>Catálogo Nacional</p><h3>{title}</h3>"
        f"<p>Valido hasta: {end}</p>"
        f'<a class="button" href="{url}">Ver catálogo</a>'
    )


def _document(**fields) -> str:
    settings = {"name": "Invierno León", "paperId": 11, "pageTexts": ["A", "B"], **fields}
    return f"<script>window.staticSettings = {json.dumps(settings)};</script>"


def test_complete_viewer_replaces_cover_query_and_never_uses_a_signed_page_as_a_photo():
    document = _document(
        pages=[1, 2],
        pageTexts=["Cover", PAGE_TEXTS[0]],
        aws={"url": "https://cdn.ipaper.io/example", "policy": "temporary"},
    )
    _, (item,) = parse_eleclerc_ipaper_html(document, flyer_url=INDEX_URL + "?page=1")
    assert item.url == INDEX_URL + "?page=2"
    assert item.image_url is None


def test_omitted_ocr_page_only_shifts_the_suffix_proven_by_printed_footers():
    document = _document(
        pages=list(range(1, 9)),
        pageTexts=[
            PAGE_TEXTS[0],
            "Frutería. 3",
            PAGE_TEXTS[1],
            "Pescadería. 5",
            "Sin número",
            "Charcutería. 7",
            "Final",
        ],
    )
    _, (first, later) = parse_eleclerc_ipaper_html(document, flyer_url=INDEX_URL)
    assert first.url == INDEX_URL
    assert later.url == INDEX_URL + "?page=4"


@pytest.mark.parametrize(
    ("pages", "other_texts"),
    [
        (None, ["Portada"]),
        ([1, 2, 3], ["Sin número"]),
        ([1, 2, 3, 4], ["Oferta. 2", "Otra. 3"]),
        ([1, 2, 3, 4, 5, 6], ["A. 2", "B. 3", "C. 4", "D. 4"]),
        ([1, 2, 3, 4, 5, 6], ["A. 2", "B. 3", "C. 4", "D. 6"]),
        ([1, 2, 3, 4, 5, 6], ["A. 2", "B. 3", "C. 4"]),
        ([1, 3], ["Portada"]),
        ([True, 2], ["Portada"]),
    ],
)
def test_unproven_alignment_preserves_the_original_link(pages, other_texts):
    document = _document(pages=pages, pageTexts=[*other_texts, PAGE_TEXTS[0]])
    _, (item,) = parse_eleclerc_ipaper_html(document, flyer_url=INDEX_URL)
    assert item.url == INDEX_URL


def test_index_binds_local_deadlines_to_the_title_and_exact_url_before_deduplication():
    cards = _index_card("INVIERNO&nbsp;LE&Oacute;N", "14-12-26 23:00") + _index_card(
        "Otro", "03-01-27 00:30"
    )
    identity = flyer_identity(_document())
    assert identity is not None
    title, _ = identity
    assert index_expiries(cards) == {
        (INDEX_URL, title): date(2026, 12, 14),
        (INDEX_URL, "otro"): date(2027, 1, 3),
    }


def test_index_rejects_conflicting_dates_for_the_same_edition_only():
    first = _index_card("Invierno León", "14-12-26 23:00")
    conflict = _index_card("invierno_leon", "15-12-26 23:00")
    other_url = INDEX_URL + "?page=1"
    other = _index_card("Invierno León", "16-12-26 23:00", other_url)
    assert index_expiries(first + conflict + first + other) == {
        (other_url, "invierno-leon"): date(2026, 12, 16)
    }


@pytest.mark.parametrize(
    "card",
    [
        _index_card("Invierno", "31-02-26 23:00"),
        _index_card("Invierno", "01-12-26 25:00"),
        _index_card("Invierno", "01-12-26 23:00", INDEX_URL + "?ref=x"),
        _index_card("Invierno", "01-12-26 23:00", INDEX_URL.replace(".es/", ".es.example/")),
        _index_card("Invierno", "01-12-26 23:00").replace(INDEX_URL, INDEX_URL + "otro/", 1),
        _index_card("Invierno", "01-12-26 23:00").split('<a class="button"')[0],
    ],
)
def test_index_ignores_invalid_or_unpaired_cards(card):
    assert index_expiries(card) == {}


def test_flyer_identity_requires_the_same_paper_and_ordered_ocr_but_not_volatile_settings():
    identity = flyer_identity(_document())
    assert identity is not None
    assert identity == flyer_identity(_document(name="invierno_leon", paperId="11", styles={}))
    assert identity != flyer_identity(_document(paperId=12))
    assert identity != flyer_identity(_document(pageTexts=["B", "A"]))
    assert identity != flyer_identity(_document(pageTexts=["A", "C"]))


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "---"},
        {"paperId": None},
        {"paperId": True},
        {"pageTexts": []},
        {"pageTexts": [" ", ""]},
        {"pageTexts": ["A", None]},
        {"pageTexts": "Missing pages"},
    ],
)
def test_incomplete_documents_have_no_identity(fields):
    assert flyer_identity(_document(**fields)) is None


def test_parse_eleclerc_flyer_urls_deduplicates_preserving_order():
    urls = parse_eleclerc_flyer_urls(LEON_HTML)
    assert urls == [
        "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/",
        "https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/",
    ]
    assert parse_eleclerc_flyer_urls("<p>sin folletos</p>") == []


def _read_issue(index, document, history=(), *, other_pages=None):
    pages = {FOLLETOS_LEON_URL: index, INDEX_URL: document, **(other_pages or {})}

    def handler(request):
        return httpx.Response(200, text=pages[str(request.url)])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = ELeclercAdapter(fetcher=Fetcher(client, delay=0), today=date(2026, 12, 14))
        adapter.read_archive(history)
        return collect(adapter, "es")


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "<html>Unavailable</html>",
        _document(pageTexts=[]),
        _document(pageTexts=[" ", ""]),
        _document(pageTexts=[PAGE_TEXTS[1], None]),
    ],
)
def test_an_unreadable_viewer_prevents_rotation_but_keeps_other_flyers(broken):
    other = INDEX_URL + "other/"
    index = _index_card("Invierno León", "16-12-26 23:00") + _index_card(
        "Other", "16-12-26 23:00", other
    )
    result = _read_issue(index, _document(pageTexts=[PAGE_TEXTS[0]]), other_pages={other: broken})
    assert result.status == "partial"
    assert not result.complete
    assert len(result.products) == 1
    assert len(result.raw) == 3
    assert [error.url for error in result.errors] == [other]


@pytest.mark.parametrize(("old", "new"), [("13", "16"), ("16", "13"), ("10", "13")])
def test_only_the_latest_confirmed_deadline_of_the_same_revision_applies(old, new):
    document = _document(pageTexts=[PAGE_TEXTS[0]])
    history = [
        {FOLLETOS_LEON_URL: _index_card("Invierno León", f"{day}-12-26 23:00"), INDEX_URL: document}
        for day in (old, new)
    ]
    history.append({FOLLETOS_LEON_URL: _index_card("Invierno León", "30-12-26 23:00")})
    result = _read_issue(_index_card("Other", "31-12-26 23:00"), document, history)
    if new == "16":
        assert [p.valid_until for p in result.products] == ["2026-12-16"]
    else:
        assert not result.products
    assert not result.errors


def test_a_conflicting_current_index_does_not_revive_or_retire_the_undated_issue():
    index = _index_card("Invierno León", "13-12-26 23:00") + _index_card(
        "Invierno León", "16-12-26 23:00"
    )
    result = _read_issue(index, _document(pageTexts=[PAGE_TEXTS[0]]))
    assert not result.complete
    assert not result.products
    assert [error.url for error in result.errors] == [INDEX_URL]
    printed = _document(pageTexts=[PAGE_TEXTS[0], "Del 10 al 20 de diciembre de 2026"])
    assert _read_issue(index, printed).complete


def test_a_different_ad_cannot_extend_the_life_of_the_same_flyer():
    current = _index_card("Otra campaña", "31-12-26 23:00")
    old = _index_card("Invierno León", "13-12-26 23:00")
    document = _document(pageTexts=[PAGE_TEXTS[0]])
    history = [{FOLLETOS_LEON_URL: old + current, INDEX_URL: document}]
    result = _read_issue(current, document, history)
    assert not result.products
    assert len(result.raw) == 2
    # Neither a different revision nor a disconnected index is proof of expiry.
    for changed in (
        _document(pageTexts=[PAGE_TEXTS[0]], paperId=22),
        _document(pageTexts=[PAGE_TEXTS[0], "Nueva edición"]),
    ):
        (item,) = _read_issue(current, changed, history).products
        assert item.valid_until is None
    split = [{FOLLETOS_LEON_URL: old}, {INDEX_URL: document}]
    assert len(_read_issue(current, document, split).products) == 1
    # The same title is explicitly extended by today's index.
    renewed = _index_card("Invierno León", "14-12-26 23:00")
    (item,) = _read_issue(renewed, document, history).products
    assert item.valid_from is None
    assert item.valid_until == "2026-12-14"


def test_leon_index_can_omit_the_local_suffix_when_the_viewer_and_path_agree():
    url = INDEX_URL + "felices_precios_leon/"
    card = _index_card("Felices Precios", "05-01-27 23:00", url)
    document = _document(name="Felices Precios Le&#243;n", pageTexts=[PAGE_TEXTS[0]])
    result = _read_issue(card, document, other_pages={url: document})
    (item,) = result.products
    assert item.valid_from is None
    assert item.valid_until == "2027-01-05"
    assert result.categories[-1].name == "Felices Precios León"
    assert flyer_identity(document) == flyer_identity(
        _document(name="Felices Precios León", pageTexts=[PAGE_TEXTS[0]])
    )
    history = [{FOLLETOS_LEON_URL: card, url: document}]
    unrelated = _index_card("Otra campaña", "25-01-27 23:00", url)
    replay = _read_issue(unrelated, document, history, other_pages={url: document})
    assert replay.products[0].valid_until == item.valid_until
    conflict = card + _index_card("Felices Precios León", "06-01-27 23:00", url)
    ambiguous = _read_issue(conflict, document, other_pages={url: document})
    assert not ambiguous.complete
    assert not ambiguous.products
    # A different document path or city is not evidence that the campaign matches.
    (other,) = _read_issue(card.replace(url, INDEX_URL), document).products
    assert other.valid_until is None
    elsewhere = _document(name="Felices Precios Lugo", pageTexts=[PAGE_TEXTS[0]])
    assert _read_issue(card, document, other_pages={url: elsewhere}).products[0].valid_until is None


def test_index_expiry_bounds_the_shelf_price_but_printed_dates_have_priority():
    offer = (
        "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
        ",22 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
    )
    index = _index_card("Invierno León", "19-12-26 23:00")
    (item,) = _read_issue(index, _document(pageTexts=[offer])).products
    assert item.valid_from is None
    assert item.valid_until == "2026-12-19"
    assert not item.offers
    full = _document(pageTexts=[offer, "Del 10 al 20 de diciembre de 2026"])
    (dated,) = _read_issue(index, full).products
    assert dated.valid_from == "2026-12-10"
    assert dated.valid_until == "2026-12-20"


def test_parse_eleclerc_page_text_rebuilds_the_split_unit_price():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[0],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == (
        "PAN DE MOLDE NATURAL 100% SIN CORTEZA “BIMBO”. Original o integral. 450 g"
    )
    assert product.price == D("2.99")
    assert product.regular_price is None
    assert product.base_quantity == D("0.4500")
    assert product.base_unit == "kg"
    assert product.pack_count == 1
    assert product.price_per_unit == D("6.6400")
    assert product.sku == (
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g"
    )
    assert product.url == "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"
    assert product.category_code == "folletos/h-o-20"


def test_parse_eleclerc_page_text_keeps_the_alternative_the_price_belongs_to():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[1],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == "PAN DE HOGAZA “RECONDO”. 100% integral pipas o cereales, 240 g"
    assert product.price == D("2.39")
    assert product.base_quantity == D("0.2400")
    assert product.base_unit == "kg"
    assert product.price_per_unit == D("9.9600")


FELICES = "https://folletos.e-leclerc.es/eleclerc-spain/2026/nacional/multiofertas/felices_precios_leon/?page="
FROZEN = (
    "CROQUETAS CASERAS “MAHESO” Pollo, bacalao o jamón, 500 g (1) "
    "O TENDERS “FRIPOZO”. Barbacoa y miel o cajún, 250 g (2) . "
    "(1)(El kg a 6,38 € ). 3 € (2)(El kg a 12,76 € ). ,19 LA UNIDAD"
)


def test_frozen_panel_keeps_both_products_at_their_own_numbered_prices():
    items = parse_eleclerc_page_text(FROZEN, category_code="frozen", flyer_url=FELICES + "9")
    assert [(p.sku, p.base_quantity, p.price, p.price_per_unit) for p in items] == [
        (
            "eleclerc-croquetas-caseras-maheso-pollo-bacalao-o-jamon-500-g",
            D(".5"),
            D("3.19"),
            D("6.38"),
        ),
        (
            "eleclerc-tenders-fripozo-barbacoa-y-miel-o-cajun-250-g",
            D(".25"),
            D("3.19"),
            D("12.76"),
        ),
    ]


@pytest.mark.parametrize(
    "text",
    [
        FROZEN.replace("(2)(El", "(1)(El"),
        FROZEN.replace("6,38", "12,76").replace("12,76 € ). ,19", "6,38 € ). ,19"),
    ],
)
def test_frozen_panel_cannot_borrow_the_other_reference(text):
    assert not parse_eleclerc_page_text(text, category_code="frozen", flyer_url=FELICES + "9")


def test_canelones_and_lasagna_share_one_size_and_keep_the_existing_sku():
    text = (
        "Congelados 2 € CANELONES O LASAÑA “LA COCINERA”. Distintas variedades.** 280 g. "
        "(El kg a 10,68 € ). ,99 LA UNIDAD"
    )
    (item,) = parse_eleclerc_page_text(text, category_code="frozen", flyer_url=FELICES + "9")
    assert item.sku == "eleclerc-lasana-la-cocinera-distintas-variedades-280-g"
    assert item.name == "CANELONES O LASAÑA “LA COCINERA”. Distintas variedades.** 280 g"
    assert item.price == D("2.99")
    assert item.base_quantity == D("0.28")
    (single,) = parse_eleclerc_page_text(
        text.replace("CANELONES O ", ""), category_code="frozen", flyer_url=FELICES + "9"
    )
    assert single.name.startswith("LASAÑA ")


def test_organic_badge_in_the_raimat_column_does_not_describe_pata_negra():
    text = (
        "PRODUCTO ECOLÓGICO 4 € VINO BLANCO “PATA NEGRA”. Verdejo, Sauvignon blanc o "
        "Sauvignon blanc-verdejo. 75 cl. (El litro a 6,65 € ). ,99 LA UNIDAD "
        "11 € CAVA “RAIMAT”. Brut nature. 75 cl. (El litro a 15,93 € ). LA UNIDAD ,95"
    )
    (wine,) = parse_eleclerc_page_text(text, category_code="wine", flyer_url=FELICES + "24")
    (other,) = parse_eleclerc_page_text(text, category_code="wine", flyer_url=INDEX_URL)
    assert wine.sku == other.sku
    assert other.name == "PRODUCTO ECOLÓGICO " + wine.name
    assert wine.name.startswith("VINO BLANCO “PATA NEGRA”")
    assert wine.price == D("4.99")


FILLED = (
    "Panadería y pastelería ROSCÓN DE REYES RELLENO DE CREMA 1200 g aprox. (1) "
    "O SABOR NATA.* 850 g aprox. (2) (1)(El kg a 10,79 € ). 12 € "
    "(2)(El kg a 15,24 € ). ,95 LA UNIDAD"
)


def test_numbered_fillings_keep_the_product_and_their_own_weight_and_unit_price():
    products = parse_eleclerc_page_text(FILLED, category_code="pan", flyer_url=INDEX_URL)
    assert [(p.name, p.base_quantity, p.price, p.price_per_unit) for p in products] == [
        ("ROSCÓN DE REYES RELLENO DE CREMA 1200 g aprox", D("1.2"), D("12.95"), D("10.79")),
        ("ROSCÓN DE REYES RELLENO SABOR NATA 850 g aprox", D("0.85"), D("12.95"), D("15.24")),
    ]
    assert len({p.sku for p in products}) == 2


@pytest.mark.parametrize(
    "page",
    [
        FILLED.replace("10,79", "15,24").replace("15,24 € ). ,95", "10,79 € ). ,95"),
        FILLED.replace("(2)(El kg", "(1)(El kg"),
        FILLED.replace("RELLENO DE", "CON"),
        "12 € SABOR NATA.* 850 g aprox. (El kg a 15,24 € ). ,95 LA UNIDAD",
    ],
)
def test_a_flavour_is_not_a_standalone_product_or_proof_of_a_different_price(page):
    assert not parse_eleclerc_page_text(page, category_code="pan", flyer_url=INDEX_URL)


def test_counter_price_ends_before_the_next_pack_and_never_joins_the_names():
    text = (
        "13 PEZ ESPADA. € ,90 El kg 12 € “LA GULA DEL NORTE”. "
        "Pack ahorro 3 x 200 g. (El kg a 21,25 € ). ,75 EL PACK"
    )
    (product,) = parse_eleclerc_page_text(text, category_code="fresco", flyer_url=INDEX_URL)
    assert product.name == "“LA GULA DEL NORTE”. Pack ahorro 3 x 200 g"
    assert (product.base_quantity, product.pack_count) == (D("0.2"), 3)
    assert (product.price, product.price_per_unit) == (D("12.75"), D("21.25"))


def test_parse_eleclerc_page_text_reads_the_scrambled_antes_ahora_pair():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[2],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert len(products) == 1
    product = products[0]
    assert product.name == "PACK DE 12 VASOS MOD TOKIO PASABAHCE"
    assert product.regular_price == D("14.95")
    assert product.price == D("11.95")
    assert product.sku == "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce"


def test_parse_eleclerc_page_text_skips_a_price_only_banner():
    products = parse_eleclerc_page_text(
        PAGE_TEXTS[3],
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert products == []


def page(text: str) -> list:
    return parse_eleclerc_page_text(
        text,
        category_code="folletos/h-o-20",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )


def test_parse_eleclerc_page_text_keeps_the_product_after_a_card_refund():
    # The refund of the product before runs into this one, with its own euro integer.
    products = page(
        "Comprando 2 unidades 2 € ACUMULA ,10 En tu tarjeta E.Leclerc 70 % La 2 nda "
        "REEMBOLSADA* Alimentación 1 € NAPOLITANAS “CUÉTARA”. 150 g. (El kg a 10,67 € ). "
        ",60 LA UNIDAD"
    )
    assert [(product.name, product.price) for product in products] == [
        ("NAPOLITANAS “CUÉTARA”. 150 g", D("1.60"))
    ]
    assert products[0].price_per_unit == D("10.6700")


def test_parse_eleclerc_page_text_reads_a_litre_price():
    (product,) = page("4 € VINO TINTO CRIANZA “BIANAI”. 75 cl. (El litro a 6,65 € ). ,99 LA UNIDAD")
    assert product.name == "VINO TINTO CRIANZA “BIANAI”. 75 cl"
    assert (product.base_quantity, product.base_unit) == (D("0.7500"), "l")
    assert product.price_per_unit == D("6.6500")


def test_parse_eleclerc_page_text_drops_a_price_its_unit_price_does_not_confirm():
    # 3.99 € for 400 g is 9.98 €/kg: a printed 5.00 €/kg belongs to another product.
    assert page("3 € GALLETAS “CUÉTARA”. 400 g. (El kg a 5,00 € ). ,99 LA UNIDAD") == []
    # Without a printed unit price nothing ties the price to the name.
    assert page("3 € GALLETAS “CUÉTARA”. 400 g. ,99 LA UNIDAD") == []


def test_parse_eleclerc_page_text_confirms_a_kilo_pack_by_its_second_unit_refund():
    # A 1 kg pack prints no unit price: the refund, 20 % of 1,09 €, ties the price to it.
    (product,) = page(
        "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
        ",22 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
    )
    assert (product.name, product.price) == ("ARROZ LARGO “ELIGES”. 1 kg", D("1.09"))
    assert (product.base_quantity, product.base_unit) == (D("1.0000"), "kg")
    assert product.price_per_unit == D("1.09")
    assert product.offers == ()  # Credit cannot reduce today's bill.


def test_parse_eleclerc_page_text_confirms_a_litre_pack_by_its_label():
    (product,) = page("3 € ACEITE DE OLIVA “CARBONELL”. Original o sabor. 1 litro. ,69 EL LITRO")
    assert (product.price, product.base_unit, product.price_per_unit) == (
        D("3.69"),
        "l",
        D("3.69"),
    )


def test_parse_eleclerc_page_text_leaves_out_an_unconfirmed_kilo_pack():
    # No refund, and a refund that is not 20 % of the price.
    assert page("1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD") == []
    assert (
        page(
            "1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades 0 € ACUMULA "
            ",50 En tu tarjeta E.Leclerc 20 % La 2 nda REEMBOLSADA*"
        )
        == []
    )
    # Another product's name before the price: the layout is not the leaflet's own.
    assert page("PEPSI 1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 EL KILO") == []


def test_parse_eleclerc_page_text_leaves_out_toys_priced_beside_their_neighbours():
    assert (
        page(
            "+4 años 14 € LECTRON LÁPIZ BLUEY. ,98 LA UNIDAD +3 años BLUEY JUEGO DEL "
            "ESCONDITE. 29 , € 95 LA UNIDAD +3 años 39 € ORDENADOR DE ACTIVIDADES. "
            "LA UNIDAD ,98 6 € ACUMULA ,00 En tu tarjeta E.Leclerc 15 % REEMBOLSADA*"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_a_block_holding_two_products():
    # The price of «HUESITOS» came before its name, so its name falls in the next block.
    assert (
        page(
            "1 € ,99 LA UNIDAD “HUESITOS”. 200 g. (El kg a 9,95 € ). 0 € GALLETAS MINI "
            "RELLENAS “ELIGES”. Pack 5 x 44 g. (El kg a 4,27 € ). ,94 EL PACK"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_variants_of_different_size():
    assert (
        page(
            "“DONUTS”. Bombón, 220 g (1) o glacé, 208 g (2) . (1)(El kg a 13,14 € ). 2 € "
            "(2)(El kg a 13,89 € ). ,89 LA UNIDAD"
        )
        == []
    )


def test_parse_eleclerc_page_text_leaves_out_a_page_of_several_before_and_now_pairs():
    assert (
        page(
            "79 ANTES: € ,95 EL SET 59 € AHORA: ,95 EL SET SET DE 2 OLLAS RÁPIDAS "
            "469 ANTES: € ,00 LA UNIDAD 389 AHORA: € ,00 LA UNIDAD LAVADORA BALAY"
        )
        == []
    )


def test_parse_eleclerc_ipaper_html_reads_static_settings_and_page_texts():
    html = ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
    categories, products = parse_eleclerc_ipaper_html(
        html, flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"
    )

    assert [(category.code, category.name, category.parent_code) for category in categories] == [
        ("folletos", "Folletos E.Leclerc", None),
        (
            "folletos/h-o-20-del-9-al-21-de-nov-de-2026",
            "H.O. 20 Del 9 al 21 de nov. de 2026",
            "folletos",
        ),
    ]
    assert [product.sku for product in products] == [
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g",
        "eleclerc-pan-de-hogaza-recondo-100-integral-pipas-o-cereales-240-g",
        "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce",
    ]


def test_parse_eleclerc_ipaper_html_survives_a_page_without_settings():
    categories, products = parse_eleclerc_ipaper_html(
        "<html><body>folleto roto</body></html>",
        flyer_url="https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/",
    )
    assert categories == []
    assert products == []


def test_eleclerc_adapter_crawls_the_leon_flyers_of_the_chain_wide_zone():
    flyer_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/"
    index_html = f'<a href="{flyer_url}">H.O. 20</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_LEON_URL:
            return httpx.Response(200, text=index_html)
        if url == flyer_url:
            return httpx.Response(
                200, text=ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = ELeclercAdapter(
        fetcher=Fetcher(client, delay=0.0, backoff=0.0), today=date(2026, 11, 15)
    )
    result = collect(adapter, "es")

    assert result.status == "succeeded"
    assert result.complete is True
    assert result.errors == ()
    requested = {raw.url for raw in result.raw}
    assert requested == {FOLLETOS_LEON_URL, flyer_url}
    assert {category.code for category in result.categories} == {
        "folletos",
        "folletos/h-o-20-del-9-al-21-de-nov-de-2026",
    }
    assert [product.sku for product in result.products] == [
        "eleclerc-pan-de-molde-natural-100-sin-corteza-bimbo-original-o-integral-450-g",
        "eleclerc-pan-de-hogaza-recondo-100-integral-pipas-o-cereales-240-g",
        "eleclerc-pack-de-12-vasos-mod-tokio-pasabahce",
    ]


def test_eleclerc_adapter_reports_a_failing_flyer_without_stopping_the_run():
    flyer_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/del-9-a-21-de-nov/"
    other_url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-perfumeria/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == FOLLETOS_LEON_URL:
            return httpx.Response(200, text=LEON_HTML)
        if url == flyer_url:
            return httpx.Response(500)
        if url == other_url:
            return httpx.Response(200, text=ipaper_html("Perfumería", []))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = ELeclercAdapter(fetcher=Fetcher(client, delay=0.0, backoff=0.0, retries=0))
    result = collect(adapter, "es")

    assert result.status == "failed"
    assert result.complete is False
    assert [error.url for error in result.errors] == [flyer_url, other_url]
    assert result.products == ()


@pytest.mark.parametrize(("amount", "percent"), [("0 € ACUMULA ,00", 0), ("2 € ACUMULA ,18", 200)])
def test_impossible_card_credit_cannot_confirm_a_pack_price(amount, percent):
    assert not page(
        f"1 € ARROZ LARGO “ELIGES”. 1 kg. ,09 LA UNIDAD Comprando 2 unidades {amount} "
        f"En tu tarjeta E.Leclerc {percent} % La 2 nda REEMBOLSADA*"
    )


@pytest.mark.parametrize(
    ("texts", "url", "span"),
    [
        (["ESPECIAL CERDO DEL 25 DE NOV AL 8 DE DIC DE 2026"], "", ("2026-11-25", "2026-12-08")),
        (["H.O. 20 Del 9 al 21 de nov. de 2026"], "", ("2026-11-09", "2026-11-21")),
        (
            [
                "Especial_Juguetes",
                "válido desde el 12 de noviembre hasta el 24 de diciembre de 2026",
            ],
            "",
            ("2026-11-12", "2026-12-24"),
        ),
        (
            ["Del 28 de dic al 6 de ene"],
            "https://x/eleclerc-spain/2027/a/",
            ("2026-12-28", "2027-01-06"),
        ),
        (
            ["PUBLICIDAD DEL 1 DE DICIEMBRE DE 2026 AL 6 DE ENERO 2027 PARA CONECTAR"],
            "",
            ("2026-12-01", "2027-01-06"),
        ),
        (["PUBLICIDAD DEL 09 AL 31 DE DICIEMBRE DE 2026"], "", ("2026-12-09", "2026-12-31")),
        (["Del 9 al 21 de noviembre del 2026"], "", ("2026-11-09", "2026-11-21")),
        (["Solo en pescadería los días 02, 03, 04 y 05 de diciembre de 2026"], "", None),
        (["Adelantate a la Navidad"], "https://x/eleclerc-spain/2026/a/", None),
    ],
)
def test_flyer_span_reads_the_printed_dates(texts, url, span):
    read = flyer_span(texts, flyer_url=url)

    assert (None if read is None else (read[0].isoformat(), read[1].isoformat())) == span


def test_parse_eleclerc_ipaper_html_dates_the_flyer_and_drops_an_ended_one():
    html = ipaper_html("H.O. 20 Del 9 al 21 de nov. de 2026", PAGE_TEXTS)
    url = "https://folletos.e-leclerc.es/eleclerc-spain/leon-ho20/"

    _, current = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2026, 11, 21))
    _, ended = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2026, 11, 22))

    assert {(p.valid_from, p.valid_until) for p in current} == {("2026-11-09", "2026-11-21")}
    assert ended == []


def test_flyer_uses_the_full_footer_range_across_years_instead_of_a_cover_deadline():
    html = ipaper_html(
        "Especial de invierno",
        [
            "HASTA EL 07 DE ENERO DE 2026",
            PAGE_TEXTS[0],
            "Ofertas vigentes desde el 12 de diciembre del 2026 al 07 de enero de 2027.",
        ],
    )
    url = "https://folletos.e-leclerc.es/eleclerc-spain/2026/especial/"
    _, current = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2027, 1, 7))
    _, expired = parse_eleclerc_ipaper_html(html, flyer_url=url, today=date(2027, 1, 8))

    (product,) = current
    assert (product.valid_from, product.valid_until) == ("2026-12-12", "2027-01-07")
    assert expired == []
