"""Product selection for one line through canonical products (database tests)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.optimizer import Unit
from smart_basket.recommender.catalog import (
    Item,
    UnknownProduct,
    _category,
    _remnants,
    build_catalog,
    load_categories,
    with_live_canonicals,
)

from .conftest import _chain_product

pytestmark = pytest.mark.db


def entry(
    world,
    text: str,
    category_key: str | None = None,
    quantity: str = "1",
    unit: str = "kg",
    *,
    product: str | None = None,
    accept: str = "equivalent",
    variants: tuple[str, ...] | None = None,
    brand: str | None = None,
    canonical: int | None = None,
):
    with Session(bind=world.connection) as session:
        categories = load_categories(session, {category_key} if category_key else set())
        item = Item(
            text=text,
            category_key=category_key,
            product_id=product_id(world, product) if product else None,
            canonical_id=canonical,
            accept=accept,
            variants=variants,
            quantity=Decimal(quantity),
            unit=Unit(unit),
            brand=brand,
        )
        (catalog_entry,) = build_catalog(
            session, [item], categories, {world.ids["z1"], world.ids["z2"]}
        )
    return catalog_entry


def product_id(world, sku: str) -> int:
    if sku.isdigit():
        return int(sku)
    return world.connection.execute(
        text("select id from chain_product where chain_sku = :sku"), {"sku": sku}
    ).scalar_one()


def names(catalog_entry) -> set[str]:
    return set(catalog_entry.product_names.values())


def mark_ordinary(world, product_sku: str, ordinary: bool | None) -> None:
    """Set the verdict of the canonical of a product, as the refresh of the characteristics does."""
    world.connection.execute(
        text(
            "update canonical_product set ordinary = :ordinary where id = "
            "(select canonical_id from chain_product where chain_sku = :sku)"
        ),
        {"ordinary": ordinary, "sku": product_sku},
    )


def add_egg(world, chain_category: int, sku: str, name: str, price: str, variant_key: str) -> None:
    _chain_product(
        world.connection,
        world.ids,
        chain_category,
        sku,
        name,
        "1",
        "ud",
        12,
        price,
        price,
        canonical_category=world.ids["huevos"],
        variant_key=variant_key,
    )


def test_a_generic_line_takes_the_plain_canonicals(world):
    # "leche" asks for no variant: the plain canonicals remain (none at all, or a plain one),
    # so the semi-skimmed is still a candidate but the lactose-free one is not.
    assert names(entry(world, "leche", "leche", "1", "l")) == {
        "Leche entera Pascual",
        "Leche semidesnatada Hacendado",
    }


def canonical_of(world, name: str) -> int:
    return world.connection.execute(
        text("select canonical_id from chain_product where name = :name limit 1"), {"name": name}
    ).scalar_one()


def test_a_card_line_takes_its_canonical_and_only_it(world):
    # «leche» alone leaves the lactose-free out; its card means precisely that one, whatever
    # the text of the line and the rest of its category say.
    lactose_free = canonical_of(world, "Leche sin lactosa Dia")
    chosen = entry(world, "Leche", "leche", "1", "l", canonical=lactose_free)
    assert "Leche sin lactosa Dia" in names(chosen)
    assert not names(chosen) & {"Leche entera Pascual", "Leche semidesnatada Hacendado"}


def test_a_saved_card_follows_the_merges_of_its_canonical(world):
    kept = canonical_of(world, "Leche entera Pascual")
    category = world.ids["leche"]
    merged, gone = (
        world.connection.execute(
            text(
                "insert into canonical_product (name, category_id, base_unit, merged_into) "
                "values (:name, :category, 'l', :into) returning id"
            ),
            {"name": name, "category": category, "into": into},
        ).scalar_one()
        for name, into in (("Leche entera de antes", kept), ("Leche sin productos", None))
    )
    items = [
        Item(text="Leche", category_key="leche", canonical_id=canonical)
        for canonical in (merged, gone, kept, None)
    ]
    with Session(bind=world.connection) as session:
        live = with_live_canonicals(session, items)
    assert [item.canonical_id for item in live] == [kept, None, kept, None]


def test_a_kept_leaf_that_held_a_remnant_means_the_type_it_names(world):
    # «Café» held a handful of odd products and names the type of every coffee. A fair part of a
    # small shelf is what the leaf means; one product next to twenty more is its drawer.
    category = world.ids["leche"]
    connection = world.connection
    odd = canonical_of(world, "Leche sin lactosa Dia")
    row = {"id": category, "kept_own": [odd]}

    def share(more: int) -> set[int]:
        for number in range(more):
            connection.execute(
                text(
                    "insert into chain_product (chain_id, chain_sku, name, chain_category_id, "
                    "canonical_id, match_method) select chain_id, :sku, name, chain_category_id, "
                    "canonical_id, match_method from chain_product where canonical_id = :id limit 1"
                ),
                {
                    "sku": f"remnant-{more}-{number}",
                    "id": canonical_of(world, "Leche entera Pascual"),
                },
            )
        with Session(bind=connection) as session:
            return _remnants(session, [row, {"id": category, "kept_own": []}])

    assert share(0) == set()
    assert share(20) == {category}


def test_a_vague_leaf_that_held_nothing_means_the_type_it_went_to():
    row = {
        "id": 94,
        "parent_id": 93,
        "name": "Leche sin especificar",
        "default_quantity": None,
        "base_unit": "l",
        "is_vague": True,
        "exact_only": False,
        "translated": True,
        "option_ids": [94, 95],
    }

    question = _category(row)
    assert not question.translated  # no product is left out for not having been in the leaf
    assert question.option_ids == ()  # and the soya drinks its options offer are not milk

    # A vague leaf with products of its own, or not consolidated, keeps reading as before.
    held = _category(row | {"members": [7]})
    assert held.translated
    assert held.option_ids == (94, 95)
    apart = _category(row | {"translated": False})
    assert not apart.translated
    assert apart.option_ids == (94, 95)


def test_a_brand_sold_only_in_a_variant_still_finds_its_products(world):
    # Dia's only milk is lactose-free: the plain milks of other brands must not hide it.
    assert names(entry(world, "leche dia", "leche", "1", "l", brand="Dia")) == {
        "Leche sin lactosa Dia",
    }
    assert names(entry(world, "leche pascual", "leche", "1", "l", brand="Pascual")) == {
        "Leche entera Pascual",
    }


def test_a_content_word_narrows_the_products_of_the_category(world):
    assert names(entry(world, "arroz basmati", "arroz_variedad", "1", "kg")) == {
        "Arroz basmati Hacendado",
    }
    assert names(entry(world, "arroz", "arroz_variedad", "1", "kg")) == {
        "Arroz basmati Hacendado",
        "Arroz redondo Hacendado",
    }


def test_a_content_word_that_no_product_names_does_not_restrict(world):
    assert names(entry(world, "yogur grande", "yogur", "4", "ud")) == {
        "Yogur natural Hacendado",
        "Yogur griego Hacendado",
    }


def test_a_line_without_variants_accepts_the_plain_canonicals(world):
    assert names(entry(world, "atún", "atun", "1", "ud")) == {
        "Atún en tomate Hacendado",
        "Atún al natural Hacendado",
        "Atún en aceite de oliva Hacendado",
    }
    assert names(entry(world, "atún", "atun", "1", "ud", variants=("al_natural",))) == {
        "Atún al natural Hacendado",
    }


def test_a_line_word_picks_the_named_pasta_shape(world):
    assert names(entry(world, "pasta espaguetis", "pasta", "0.5", "kg")) == {
        "Espaguetis Hacendado",
    }


def test_a_canonical_variant_selects_its_canonical(world):
    assert names(entry(world, "leche semidesnatada", "leche", "1", "l")) == {
        "Leche semidesnatada Hacendado"
    }


def test_the_variant_set_is_a_superset_when_no_exact_match_exists(world):
    # No canonical is exactly "sin gluten", but the wholemeal gluten-free pasta carries it.
    assert names(entry(world, "pasta sin gluten", "pasta", "0.5", "kg")) == {
        "Macarrón integral sin gluten Hacendado",
    }


def test_sugar_claims_are_checked_per_product_even_on_a_shared_card(world):
    free = "Yogur sin azúcar"
    no_added = "Yogur sin azúcares añadidos"
    for sku, label in [("Y1", free), ("Y2", no_added)]:
        world.connection.execute(
            text("update chain_product set name=:name where chain_sku=:sku"),
            {"name": label, "sku": sku},
        )
    assert names(entry(world, free, "yogur", unit="ud")) == {free}
    assert names(entry(world, no_added, "yogur", unit="ud")) == {no_added}
    saved = entry(world, "yogur sin azúcar añadido", "yogur", unit="ud", variants=("sin_azucar",))
    assert names(saved) == {no_added}
    assert names(entry(world, "yogur", "yogur", unit="ud", variants=("sin_azucar",))) == {free}
    assert names(entry(world, "yogur", "yogur", unit="ud", accept="any")) == {
        free,
        no_added,
        "Yogur sabor fresa Hacendado",
    }


def test_missing_sugar_claim_does_not_fall_back_to_another_variant(world):
    world.connection.execute(
        text("update chain_product set name='Yogur sin azúcar añadido' where chain_sku='Y1'")
    )
    assert not names(entry(world, "Yogur sin azúcar", "yogur", unit="ud", accept="any"))
    world.connection.execute(
        text("update chain_product set packaging='Sin azúcares' where chain_sku='Y2'")
    )
    result = entry(world, "Yogur sin azúcar", "yogur", unit="ud", accept="any")
    assert names(result) == {"Yogur griego Hacendado"}


def test_natural_exclusions_reach_the_same_products_as_the_label(world):
    world.connection.execute(
        text("update chain_product set name='Yogur sin gluten sin lactosa' where chain_sku='Y1'")
    )
    for line in [
        "yogur (mirar q no lleve lactosa)",
        "yogur que no contenga gluten",
        "yogur sin gluten ni lactosa",
    ]:
        assert names(entry(world, line, "yogur", unit="ud")) == {"Yogur sin gluten sin lactosa"}


def test_a_variant_no_product_carries_leaves_no_candidates(world):
    # "eco" is a canonical variant and nothing in the leaf carries it.
    assert names(entry(world, "huevos eco", "huevos", "12", "ud")) == set()


def test_non_canonical_variants_filter_products_by_name(world):
    assert names(entry(world, "yogur", "yogur", "4", "ud")) == {
        "Yogur natural Hacendado",
        "Yogur griego Hacendado",
    }
    assert names(entry(world, "yogur natural", "yogur", "4", "ud")) == {"Yogur natural Hacendado"}


def test_products_without_a_canonical_are_never_candidates(world):
    # The frying pan shares the chain category but has no canonical product.
    assert names(entry(world, "panaderia", "panaderia")) == {"Pan de pueblo"}


def test_a_concrete_exact_line_keeps_only_that_product(world):
    catalog_entry = entry(world, "leche sin lactosa", product="L4", accept="exact", unit="ud")
    assert names(catalog_entry) == {"Leche sin lactosa Hacendado"}
    assert catalog_entry.exact is True
    assert catalog_entry.line.quantity == Decimal(1)
    assert catalog_entry.line.unit is Unit.L
    assert catalog_entry.line.preferences.pack_quantity == Decimal(1)


def test_a_concrete_exact_line_buys_the_requested_number_of_packs(world):
    catalog_entry = entry(world, "leche", product="L1", accept="exact", quantity="2", unit="ud")
    assert catalog_entry.line.quantity == Decimal(2)
    assert catalog_entry.line.unit is Unit.L
    assert catalog_entry.line.preferences.pack_quantity == Decimal(1)


def test_a_concrete_equivalent_line_accepts_its_whole_canonical(world):
    catalog_entry = entry(world, "leche sin lactosa", product="L4", unit="ud")
    assert names(catalog_entry) == {"Leche sin lactosa Hacendado", "Leche sin lactosa Dia"}
    assert catalog_entry.exact is False


@pytest.mark.parametrize("accept", ["exact", "equivalent"])
def test_a_concrete_product_without_a_canonical_behaves_as_exact(world, accept):
    catalog_entry = entry(world, "sarten", product="S1", unit="ud", accept=accept)
    assert catalog_entry.exact_only
    assert not catalog_entry.exact  # Not eligible for the flexible savings comparison.
    assert names(catalog_entry) == {"Sartén antiadherente"}


def test_an_unknown_product_is_reported(world):
    with pytest.raises(UnknownProduct):
        entry(world, "no existe", product="999999")


def test_a_counted_line_of_a_weighed_leaf_uses_the_median_pack(world):
    # Sizes on sale: 0.46, 0.46, 0.60, 0.63 and 0.63 kg; the lower median of an even count is 0.60.
    catalog_entry = entry(world, "pollo", "pollo", "1", "ud")
    assert catalog_entry.line.default_quantity == Decimal("0.60")


def test_a_product_sold_loose_by_the_kilo_is_no_usual_pack(world):
    # Three loose kilos of chicken would lift the lower median to 0.63 kg; they are left out.
    chain_category, canonical = world.connection.execute(
        text("select chain_category_id, canonical_id from chain_product where chain_sku = 'PO5'")
    ).one()
    for number in (1, 2, 3):
        _chain_product(
            world.connection,
            world.ids,
            chain_category,
            f"PO-loose-{number}",
            "Pechuga de pollo kg",
            "1",
            "kg",
            1,
            "6.95",
            "6.95",
            canonical_id=canonical,
        )
    catalog_entry = entry(world, "pollo", "pollo", "1", "ud")
    assert "Pechuga de pollo kg" in names(catalog_entry)
    assert catalog_entry.line.default_quantity == Decimal("0.60")


def test_a_bare_line_takes_the_ordinary_canonical_not_the_plain_key(world):
    # The characteristics are the written criterion: a regroup key marked ordinary is taken,
    # while an empty key marked not ordinary is left out.
    chain_category = world.connection.execute(
        text("select chain_category_id from chain_product where chain_sku = 'H1'")
    ).scalar_one()
    add_egg(world, chain_category, "H2", "Huevos de corral", "2.00", "regroup:1:0")
    add_egg(world, chain_category, "H3", "Huevos camperos", "1.00", "")
    mark_ordinary(world, "H2", True)
    mark_ordinary(world, "H3", False)

    assert names(entry(world, "huevos", "huevos", "12", "ud")) == {
        # No verdict yet, so its empty key keeps deciding.
        "Huevos frescos Hacendado",
        "Huevos de corral",
    }


def test_a_bare_line_without_a_verdict_keeps_the_variant_key_rule(world):
    # A family with no characteristics yet leaves every verdict null: the variant key decides,
    # so the regrouped canonical is still skipped and the empty one is still taken.
    chain_category = world.connection.execute(
        text("select chain_category_id from chain_product where chain_sku = 'H1'")
    ).scalar_one()
    add_egg(world, chain_category, "H2", "Huevos de corral", "2.00", "regroup:1:0")
    add_egg(world, chain_category, "H3", "Huevos camperos", "1.00", "")

    assert names(entry(world, "huevos", "huevos", "12", "ud")) == {
        "Huevos frescos Hacendado",
        "Huevos camperos",
    }


def test_a_variant_word_of_the_category_name_asks_for_nothing(world):
    # «Dulce de membrillo» is the name of the category, not the sweet kind of it.
    world.connection.execute(
        text("update category set name = 'Dulce de huevo' where key = 'huevos'")
    )
    plain = names(entry(world, "huevos", "huevos", "1", "ud"))
    assert plain
    assert names(entry(world, "dulce de huevo", "huevos", "1", "ud")) == plain


def test_a_product_without_a_size_does_not_stand_for_the_shelf(world):
    # The only plain canonical of the leaf has no size, so nothing of it can be bought: the line
    # takes the ones that can instead of staying empty.
    sold = names(entry(world, "huevos", "huevos", "1", "ud"))
    world.connection.execute(
        text(
            "update canonical_product c set ordinary = false "
            "from category k where k.id = c.category_id and k.key = 'huevos'"
        )
    )
    category = world.connection.execute(
        text("select min(chain_category_id) from chain_product where name = any(:names)"),
        {"names": sorted(sold)},
    ).scalar_one()
    add_egg(world, category, "huevo-sin-talla", "Huevos sin talla", "2.00", "")
    mark_ordinary(world, "huevo-sin-talla", True)
    world.connection.execute(
        text(
            "update chain_product set base_quantity = null, base_unit = null "
            "where chain_sku = 'huevo-sin-talla'"
        )
    )
    assert names(entry(world, "huevos", "huevos", "1", "ud")) >= sold
