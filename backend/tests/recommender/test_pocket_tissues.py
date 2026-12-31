"""Pocket packets, individual tissues and retail lots on the same synthetic shelf."""

from decimal import Decimal

import pytest
from sqlalchemy import text

from .conftest import _canonical, _category, _chain_category, _chain_product, _closure
from .test_catalog import entry
from .test_recommendations import item, payload

pytestmark = pytest.mark.db


@pytest.fixture
def files(world):
    db, ids = world.connection, world.ids
    leaf = _category(db, "lima_de_unas", "Limas de uñas", 2, ids["drogueria"], "ud")
    _closure(db, leaf, leaf, 0)
    _closure(db, ids["drogueria"], leaf, 1)
    shelf = _chain_category(db, ids["chain"], "nail-files", "Limas de uñas", leaf)
    card = _canonical(db, leaf, "Lima de uñas", "", "ud")
    return {
        sku: _chain_product(
            db, ids, shelf, sku, name, count, "ud", 1, price, price, canonical_id=card
        )
        for sku, name, count, price in (
            ("lot", "Limas para manicura Alimerka, envase completo", "1", "1.10"),
            ("counted", "Limas para manicura 5 unidades", "5", "1.60"),
        )
    }


def test_an_unmeasured_whole_pack_is_never_used_as_a_single_file(world, files):
    listing = world.client.get(f"/api/products/{files['lot']}").json()
    assert listing["unit_price"] is None
    assert listing["canonical"]["exact_only"]
    assert entry(world, "2 limas", "lima_de_unas", "2", "ud").product_names.keys() == {
        files["counted"]
    }
    assert files["lot"] in entry(world, "Limas", "lima_de_unas", "1", "ud").product_names
    picked = item("Limas", product_id=files["lot"], accept="equivalent")
    line = _only_line(_plan(world, picked))
    assert (line["product_id"], line["packs"], line["cost"]) == (files["lot"], 1, "1.10")
    _keep_only(world, files, "lot")
    assert not _plan(world, item("Limas", product_id=files["counted"]))["stores"]


@pytest.fixture
def tissues(world):
    db, ids = world.connection, world.ids
    leaf = _category(db, "panuelos", "Pañuelos", 2, ids["drogueria"], "ud")
    _closure(db, leaf, leaf, 0)
    _closure(db, ids["drogueria"], leaf, 1)
    shelf = _chain_category(db, ids["chain"], "tissues", "Pañuelos", leaf)
    canonical = _canonical(db, leaf, "Pañuelos de papel 4 capas", "", "ud")
    products = {}
    for sku, name, each, count, price in (
        ("P15", "Pañuelos de bolsillo 4 capas SCOTTEX 15 paquetes", "1", 15, "2.65"),
        ("P12", "Pañuelos de bolsillo Scottex 12 paquetes", "1", 12, "1.59"),
        ("K15", "Pañuelos de bolsillo 15 paquetes de 7 unidades", "7", 15, "2.69"),
        ("BOX", "Pañuelos faciales caja de 90 unidades", "90", 1, "1.95"),
    ):
        products[sku] = _chain_product(
            db, ids, shelf, sku, name, each, "ud", count, price, price, canonical_id=canonical
        )
    return products


def _plan(world, request):
    response = world.client.post("/api/recommendations", json=payload([request]))
    assert response.status_code == 200
    return response.json()


def _only_line(plan):
    assert not plan["missing"]
    (store,) = plan["stores"]
    (line,) = store["lines"]
    return line


def _keep_only(world, tissues, *offered):
    world.connection.execute(
        text("update chain_product set is_active = false where id = any(:ids)"),
        {"ids": [pid for sku, pid in tissues.items() if sku not in offered]},
    )


def test_individual_tissues_require_known_contents(world, tissues):
    candidates = entry(world, "90 pañuelos", "panuelos", "90", "ud")
    assert set(candidates.product_names) == {tissues["K15"], tissues["BOX"]}
    request = item("90 pañuelos", "panuelos", "90")
    line = _only_line(_plan(world, request))
    assert (line["product_id"], line["packs"]) == (tissues["BOX"], 1)
    assert line["quantity_bought"] == "90"


def test_a_shelf_with_only_unmeasured_packets_cannot_fill_a_piece_count(world, tissues):
    _keep_only(world, tissues, "P12", "P15")
    plan = _plan(world, item("90 pañuelos", "panuelos", "90"))
    assert not plan["stores"]
    assert plan["missing"][0]["line_id"] == 0


@pytest.mark.parametrize("offered", [("K15",), ("P12", "K15")])
def test_fifteen_packets_of_seven_cover_ninety_individual_tissues_in_one_lot(
    world, tissues, offered
):
    _keep_only(world, tissues, *offered)
    line = _only_line(_plan(world, item("90 pañuelos", "panuelos", "90")))
    assert (line["product_id"], line["packs"]) == (tissues["K15"], 1)
    assert (line["quantity_requested"], line["quantity_bought"]) == ("90", "105")


@pytest.mark.parametrize(("label", "count"), [("pañuelos", 1), ("2 paquetes de pañuelos", 2)])
def test_unsized_and_retail_requests_keep_all_lots(world, tissues, label, count):
    candidates = entry(world, label, "panuelos", str(count), "ud")
    assert set(candidates.product_names) == set(tissues.values())
    line = _only_line(_plan(world, item(label, "panuelos", str(count))))
    assert (line["product_id"], line["packs"]) == (tissues["P12"], count)
    assert Decimal(line["cost"]) == Decimal("1.59") * count


def test_exact_pocket_product_buys_the_selected_lot_once(world, tissues):
    request = item("Pañuelos de bolsillo", product_id=tissues["P15"], accept="exact")
    line = _only_line(_plan(world, request))
    assert (line["product_id"], line["packs"], line["cost"]) == (tissues["P15"], 1, "2.65")


def test_unmeasured_lot_compares_by_inner_packets_even_if_the_other_count_is_known(world, tissues):
    _keep_only(world, tissues, "K15", "BOX")
    request = item("Pañuelos de bolsillo", product_id=tissues["P15"])
    line = _only_line(_plan(world, request))
    assert (line["product_id"], line["packs"]) == (tissues["K15"], 1)
    assert (line["quantity_requested"], line["quantity_bought"]) == ("15", "15")


@pytest.mark.parametrize(("selected", "offered"), [("P15", "BOX"), ("BOX", "P15")])
def test_an_unmeasured_pocket_lot_and_a_facial_box_cannot_replace_each_other(
    world, tissues, selected, offered
):
    _keep_only(world, tissues, offered)
    plan = _plan(world, item("Pañuelos", product_id=tissues[selected]))
    assert not plan["stores"]
    assert plan["missing"][0]["reason"] == "not_available"


def test_an_individual_count_still_compares_with_a_measured_pocket_lot(world, tissues):
    _keep_only(world, tissues, "K15")
    line = _only_line(_plan(world, item("Pañuelos", product_id=tissues["BOX"])))
    assert (line["product_id"], line["packs"]) == (tissues["K15"], 1)
    assert (line["quantity_requested"], line["quantity_bought"]) == ("90", "105")


def test_a_known_tissue_count_cannot_be_replaced_by_an_unknown_count(world, tissues):
    _keep_only(world, tissues, "P15")
    plan = _plan(world, item("Pañuelos de bolsillo", product_id=tissues["K15"]))
    assert not plan["stores"]
    assert plan["missing"][0]["reason"] == "not_available"


def test_two_facial_boxes_are_not_two_pocket_packets(world, tissues):
    _keep_only(world, tissues, "BOX")
    world.connection.execute(
        text(
            "update chain_product set name = 'Pañuelos faciales 2 cajas de 120 pañuelos', "
            "base_quantity = 120, pack_count = 2 where id = :id"
        ),
        {"id": tissues["BOX"]},
    )
    plan = _plan(world, item("Pañuelos de bolsillo", product_id=tissues["P15"]))
    assert not plan["stores"]
    assert plan["missing"][0]["reason"] == "not_available"


def test_a_dozen_eggs_still_counts_individual_eggs(world, tissues):
    line = _only_line(_plan(world, item("12 huevos", "huevos", "12")))
    assert (line["packs"], line["quantity_bought"]) == (1, "12")


@pytest.mark.parametrize(("sku", "price", "packets"), [("P15", "2.65", 15), ("P12", "1.59", 12)])
def test_detail_keeps_the_lot_price_without_inventing_a_per_tissue_price(
    world, tissues, sku, price, packets
):
    response = world.client.get(f"/api/products/{tissues[sku]}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["id"] == tissues[sku]
    assert detail["price"] == price
    assert f"{packets} paquetes" in detail["name"]
    assert detail["unit_price"] is None


def test_detail_of_a_measured_lot_still_has_a_per_tissue_price(world, tissues):
    response = world.client.get(f"/api/products/{tissues['K15']}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["pack_quantity"] == "105"
    assert detail["unit_price"] == "0.0256"
    for alternative in detail["alternatives"]:
        if alternative["id"] in {tissues["P15"], tissues["P12"]}:
            assert alternative["unit_price"] is None
