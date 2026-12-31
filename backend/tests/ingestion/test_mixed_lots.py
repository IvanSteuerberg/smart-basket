"""A mixed gift box is not a jar or a bottle at the price of the whole box."""

from dataclasses import replace
from decimal import Decimal
from importlib.resources import files

import pytest

from smart_basket.ingestion.alimerka import parse_alimerka_grid
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import measures_for_sku, observed_measures, verified_size
from smart_basket.seed.models import TaxonomyFile


@pytest.mark.parametrize(
    ("sku", "title", "brand", "price", "unit", "quantity"),
    [
        (
            "10033431",
            "BONITO LA REDERA 400 G. + ALBARIÑO 75 CL 1 UD.",
            "LOTE BONITO DEL NORTE CON ALBARIÑO",
            "12.95",
            "ud",
            "1",
        ),
        (
            "10033392",
            "SIDRA 75 CL., 2 TURRONES Y 1 NEULAS 1 UD.",
            "SIDRA NORNIELLA CON POSTRES",
            "12.95",
            "ud",
            "1",
        ),
        (
            "10033394",
            "BANDEJA IBÉRICOS 450 G. + 2 PACKS PICOS. 1 UD.",
            "LOTE EMBUTIDOS Y PICOS RÚSTICOS",
            "16.95",
            "ud",
            "1",
        ),
        (
            "10029952",
            "QUESOS 500 G. + MEMBRILLO + NUECES. 1 UD.",
            "LOTE QUESOS, MEMBRILLO Y NUECES",
            "11.95",
            "ud",
            "1",
        ),
        (
            "10033391",
            "IBÉRICOS 450 G. Y QUESOS 500 G. 1 UD.",
            "LOTE BANDEJAS IBÉRICOS Y QUESOS",
            "26.90",
            "kg",
            "0.95",
        ),
    ],
)
def test_complete_alimerka_lots_keep_only_whole_pack_measures(
    sku, title, brand, price, unit, quantity
):
    html = f"""
    <div data-pid="{sku}">
      <div class="card__body-title"><a class="link" href="#">{brand}</a></div>
      <div class="pdp-link"><a class="link" href="/product">{title}</a></div>
      <span class="value" content="{price}">{price} &euro;</span>
    </div>
    """
    (raw,) = parse_alimerka_grid(html, category_code="10116")
    item = _quality_checked(raw, chain_code="alimerka")
    assert item.price == Decimal(price)
    assert (item.base_unit, item.base_quantity, item.pack_count) == (unit, Decimal(quantity), 1)
    assert item.price_per_unit == (Decimal("28.3158") if unit == "kg" else Decimal(price))
    measures = {"ud": Decimal(1)}
    if unit == "kg":
        measures["kg"] = Decimal("0.95")
    assert observed_measures("alimerka", item) == measures
    assert (
        measures_for_sku("alimerka", sku, item.name, None, item.base_quantity, unit, 1) == measures
    )
    assert verified_size("alimerka", replace(raw, name=raw.name + " nuevo")) is None
    assert verified_size("alimerka", replace(raw, sku=raw.sku + "0")) is None
    assert verified_size("alimerka", replace(raw, pack_count=2)) is None
    assert verified_size("dia", raw) is None


def test_mixed_food_lots_are_selected_individually():
    file = files("smart_basket.seed").joinpath("data/taxonomy_es.json")
    taxonomy = TaxonomyFile.model_validate_json(file.read_bytes())
    rows = {r.key: r for r in taxonomy.rows()}
    leaf = rows["lotes_mixtos"]
    assert leaf.exact_only
    assert leaf.base_unit == "ud"
    assert leaf.parent_key == "lotes_alimentacion"
    assert rows[leaf.parent_key].parent_key == "despensa"
