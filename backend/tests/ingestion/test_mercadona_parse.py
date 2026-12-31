"""Parsing and size normalization of the Mercadona API shapes, with synthetic fixtures."""

from decimal import Decimal as D

import pytest

from smart_basket.ingestion.base import CategoryObservation, ProductObservation
from smart_basket.ingestion.mercadona import (
    iter_product_images,
    normalize_size,
    parse_product,
    parse_section,
    parse_tree,
)


def make_product(
    *,
    sku: str = "1",
    display_name: str = "Producto",
    unit_price: str | None = "1.00",
    bulk_price: str | None = "1.00",
    unit_size: object = 1.0,
    size_format: str | None = "l",
    is_pack: bool = False,
    total_units: object = None,
    published: bool = True,
    thumbnail: object = None,
    price_decreased: object = None,
    previous_unit_price: object = None,
) -> dict[str, object]:
    return {
        "id": sku,
        "display_name": display_name,
        "packaging": "Botella",
        "share_url": f"https://example.test/product/{sku}",
        "published": published,
        "thumbnail": thumbnail,
        "price_instructions": {
            "unit_price": unit_price,
            "bulk_price": bulk_price,
            "reference_format": "L",
            "unit_size": unit_size,
            "size_format": size_format,
            "is_pack": is_pack,
            "pack_size": total_units,
            "total_units": total_units,
            "price_decreased": price_decreased,
            "previous_unit_price": previous_unit_price,
        },
    }


@pytest.mark.parametrize(
    ("size", "size_format", "quantity", "unit"),
    [
        (1000, "g", D("1"), "kg"),
        (2.5, "kg", D("2.5"), "kg"),
        (750, "ml", D("0.75"), "l"),
        (75, "cl", D("0.75"), "l"),
        (1.5, "l", D("1.5"), "l"),
        (6, "ud", D("6"), "ud"),
        (250, "ML", D("0.25"), "l"),
    ],
)
def test_normalize_size_converts_to_base_units(size, size_format, quantity, unit):
    assert normalize_size(size, size_format) == (quantity, unit)


@pytest.mark.parametrize(
    ("size", "size_format"),
    [(12, "oz"), (None, "l"), (0, "kg"), (-1, "kg"), (1, None)],
)
def test_normalize_size_leaves_unknown_or_missing_sizes_empty(size, size_format):
    assert normalize_size(size, size_format) == (None, None)


def test_padded_price_strings_are_parsed():
    observation = parse_product(
        make_product(unit_price="       5.10 ", bulk_price=" 3.35  "), "420"
    )
    assert observation is not None
    assert observation.price == D("5.10")
    assert observation.price_per_unit == D("3.35")


@pytest.mark.parametrize(
    ("unit_size", "size_format", "total_units", "quantity", "unit"),
    [
        # `unit_size` is the whole pack: 6 yogurts of 125 g arrive as 0.75 kg.
        (0.75, "kg", 6, D("0.125"), "kg"),
        (1000, "ml", 4, D("0.25"), "l"),
        # Canned fish: 6 cans weigh 0.48 kg, whatever the drained `pack_size` says.
        (0.48, "kg", 6, D("0.08"), "kg"),
        (1, "kg", 3, D("0.3333"), "kg"),
    ],
)
def test_pack_sets_pack_count_and_per_item_size(
    unit_size, size_format, total_units, quantity, unit
):
    observation = parse_product(
        make_product(
            unit_size=unit_size, size_format=size_format, is_pack=True, total_units=total_units
        ),
        "420",
    )
    assert observation is not None
    assert observation.base_quantity == quantity
    assert observation.base_unit == unit
    assert observation.pack_count == total_units


def test_a_pack_size_per_item_is_kept_when_the_price_per_litre_says_so():
    # 4 x 250 ml at 9.00 € and 9.00 €/l: the 250 ml are one item, the pack is one litre.
    observation = parse_product(
        make_product(
            unit_size=250,
            size_format="ml",
            is_pack=True,
            total_units=4,
            unit_price="9.00",
            bulk_price="9.00",
        ),
        "420",
    )
    assert observation is not None
    assert (observation.base_quantity, observation.pack_count) == (D("0.25"), 4)


def test_product_without_pack_is_one_unit():
    observation = parse_product(make_product(), "420")
    assert observation is not None
    assert observation.pack_count == 1


def test_a_box_sold_as_one_unit_holds_its_total_units():
    bags = make_product(unit_price="1.80", bulk_price="0.05", size_format="ud", total_units=40)
    observation = parse_product(bags, "420")
    assert observation is not None
    assert (observation.base_quantity, observation.base_unit) == (D("40"), "ud")
    assert observation.pack_count == 1

    roll = make_product(unit_price="2.95", bulk_price="2.95", size_format="ud", total_units=375)
    observation = parse_product(roll, "420")
    assert observation is not None
    assert observation.base_quantity == 1


@pytest.mark.parametrize(
    ("price", "count", "reference", "expected"),
    [("1.15", 300, "0.004", "0.0038"), ("1.25", 500, "0.003", "0.0025")],
)
def test_cent_rounded_zero_uses_the_confirmed_price_per_piece(price, count, reference, expected):
    raw = make_product(unit_price=price, bulk_price="0.00", unit_size=count, size_format="ud")
    raw["price_instructions"].update(reference_format="ud", reference_price=reference)
    observation = parse_product(raw, "420")
    assert observation is not None
    assert (observation.base_quantity, observation.pack_count) == (count, 1)
    assert observation.price_per_unit == D(expected)


@pytest.mark.parametrize(
    "override",
    [
        {"reference_format": "kg"},
        {"reference_price": None},
        {"reference_price": "0.002"},
        {"unit_price": "2.50", "reference_price": "0.005"},
        {"is_pack": True, "total_units": 2},
        {"unit_size": 1, "total_units": 500},
    ],
)
def test_zero_bulk_price_cannot_confirm_other_sizes_or_counts(override):
    raw = make_product(unit_price="1.25", bulk_price="0.00", unit_size=500, size_format="ud")
    raw["price_instructions"].update(reference_format="ud", reference_price="0.003")
    raw["price_instructions"].update(override)
    observation = parse_product(raw, "420")
    assert observation is not None
    assert observation.price_per_unit is None
    if override.get("unit_size") == 1:
        assert observation.base_quantity == 1


def test_unknown_size_format_keeps_both_size_columns_empty():
    observation = parse_product(make_product(unit_size=12, size_format="oz"), "420")
    assert observation is not None
    assert (observation.base_quantity, observation.base_unit) == (None, None)


def test_unpublished_product_is_skipped():
    assert parse_product(make_product(published=False), "420") is None


def test_product_without_a_price_is_skipped():
    assert parse_product(make_product(unit_price=" "), "420") is None


def test_https_thumbnail_becomes_the_product_photo():
    observation = parse_product(
        make_product(thumbnail="https://prod-mercadona.imgix.net/images/abc.jpg?w=300"), "420"
    )
    assert observation is not None
    assert observation.image_url == "https://prod-mercadona.imgix.net/images/abc.jpg?w=300"


@pytest.mark.parametrize("thumbnail", [None, "", "http://cdn.test/photo.jpg", 12, {"url": "x"}])
def test_missing_or_non_https_thumbnail_stores_no_photo(thumbnail):
    observation = parse_product(make_product(thumbnail=thumbnail), "420")
    assert observation is not None
    assert observation.image_url is None


def test_iter_product_images_keeps_only_https_thumbnails():
    payload = {
        "categories": [
            {
                "id": 420,
                "name": "Aceite de oliva",
                "products": [
                    make_product(sku="1", thumbnail="https://cdn.test/1.jpg?w=300"),
                    make_product(sku="2"),
                    make_product(sku="3", thumbnail="http://cdn.test/3.jpg"),
                ],
            }
        ]
    }
    assert list(iter_product_images(payload)) == [("1", "https://cdn.test/1.jpg?w=300")]


def test_parse_tree_emits_both_levels(load_fixture):
    categories = list(parse_tree(load_fixture("tree.json")))
    assert CategoryObservation("12", "Aceite, especias y salsas", None) in categories
    assert CategoryObservation("112", "Aceite, vinagre y sal", "12") in categories
    assert CategoryObservation("130", "Agua y refrescos", "13") in categories
    parents = {category.code: category.parent_code for category in categories}
    assert parents == {
        "12": None,
        "112": "12",
        "113": "12",
        "13": None,
        "130": "13",
    }


def test_parse_section_emits_level_three_and_products(load_fixture):
    observations = list(parse_section(load_fixture("category-112.json"), "112"))
    categories = [o for o in observations if isinstance(o, CategoryObservation)]
    products = [o for o in observations if isinstance(o, ProductObservation)]
    assert categories == [
        CategoryObservation("420", "Aceite de oliva", "112"),
        CategoryObservation("421", "Vinagre", "112"),
    ]
    assert [product.sku for product in products] == ["4241", "4242", "4241", "4243"]
    assert products[0].category_code == "420"
    assert products[1].category_code == "420"
    assert products[2].category_code == "421"


def test_parse_section_reads_the_first_section_price(load_fixture):
    products = [
        o
        for o in parse_section(load_fixture("category-112.json"), "112")
        if isinstance(o, ProductObservation) and o.sku == "4241"
    ]
    assert [product.price for product in products] == [D("5.10"), D("5.50")]


def test_a_price_decrease_carries_the_announced_previous_price():
    observation = parse_product(
        make_product(
            unit_price="4.50",
            price_decreased=True,
            previous_unit_price="5.00",
        ),
        "420",
    )
    assert observation is not None
    assert observation.announced_previous_price == D("5.00")


def test_a_previous_price_without_the_decrease_flag_is_ignored():
    observation = parse_product(
        make_product(
            unit_price="4.50",
            price_decreased=False,
            previous_unit_price="5.00",
        ),
        "420",
    )
    assert observation is not None
    assert observation.announced_previous_price is None


@pytest.mark.parametrize("previous", ["4.50", "4.00"])
def test_a_previous_price_that_is_not_above_the_price_is_ignored(previous):
    observation = parse_product(
        make_product(
            unit_price="4.50",
            price_decreased=True,
            previous_unit_price=previous,
        ),
        "420",
    )
    assert observation is not None
    assert observation.announced_previous_price is None
