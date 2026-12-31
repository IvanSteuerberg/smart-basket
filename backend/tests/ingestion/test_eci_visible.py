"""Synthetic, local-only ECI listing fragments."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest

from smart_basket.config import Settings
from smart_basket.ingestion import __main__ as cli
from smart_basket.ingestion.base import collect
from smart_basket.ingestion.eci_visible import EciVisibleAdapter, _product
from smart_basket.ingestion.elcorteingles import DEFAULT_SECTIONS

ROOT = "https://www.elcorteingles.es/supermercado/"
PHOTO = "https://cdn.grupoelcorteingles.es/SGFM/dctm/MEDIA03/123____4__325x325.jpg"


def _card(number: int) -> list:
    return [
        f"{ROOT}B{number}-leche/",
        "leche entera",
        "Pack 6 x 1 L",
        "6,30 €\n7,20 €",
        "1,05 € / Litro",
        ["Comprando 2, la 2ª unidad sale a 3,15 €"],
        "",
    ]


@pytest.mark.parametrize(
    ("name", "pack", "measure", "quantity", "unit", "count"),
    [
        ("Vino tinto reserva caja 6 IMPERIAL", "Botellas | 75 Cl", "", "0.75", "l", 6),
        ("Vino tinto estuche 3 PAGO", "Botellas | 75 Cl", "", "0.75", "l", 3),
        ("Vino tinto estuche 3 PAGO", "Botella | 75 Cl", "", "0.75", "l", 1),
        ("Vino tinto estuche 3 + copa", "Botellas | 75 Cl", "", "0.75", "l", 1),
        ("Vaso decorativo oro 25 cl", "Paquete | 8 Unidades", "", "8", "ud", 1),
        ("Vasos reutilizables caña 300 cl", "Paquete | 10 Unidades", "", "10", "ud", 1),
        ("Vitamina B12", "Bote | 60 Comprimidos", "580 € / Kg", "60", "ud", 1),
        ("Crema de día pack 2 reduce arrugas", "Tarros | 50 Ml", "", "0.05", "l", 2),
        ("Neceser con crema 75 ml + jabón 50 ml + gel 100 ml", "", "", "1", "ud", 1),
        (
            "Kit de depilación con crema gel depilatoria masculina + bálsamo post-depilación 50 ml",
            "Tubo | 150 Ml",
            "5,37 € / 100 ml.",
            "0.15",
            "l",
            1,
        ),
        (
            "Estuche con eau de toilette femenina natural "
            "+ eau de toilette femenina natural spray 30 ml",
            "Spray | 200 Ml",
            "",
            "0.23",
            "l",
            1,
        ),
    ],
)
def test_guest_card_keeps_the_selling_measure(name, pack, measure, quantity, unit, count):
    row = _card(123)
    row[1:5] = [name, pack, "8,70 €", measure]
    product = _product(row, "general")
    assert product.base_quantity == Decimal(quantity)
    assert (product.base_unit, product.pack_count) == (unit, count)


@pytest.mark.parametrize(
    ("slug", "name", "count"),
    [
        ("aceite-envase-120-perlas", "Aceite en perlas", 120),
        ("suplemento-caja-30-sobres", "Suplemento caja 30", 30),
        ("suplemento-caja-30-sobres", "Suplemento caja 20", None),
        ("extracto-envase-120-perlas", "Extracto", None),
    ],
)
def test_guest_card_checks_url_count_against_product(slug, name, count):
    row = _card(123)
    row[:5] = [f"{ROOT}B123-{slug}/", name, "", "17,45 €", ""]
    product = _product(row, "general")
    assert product.base_quantity == count


@pytest.mark.parametrize(
    ("name", "pack", "quantity"),
    [
        ("Velita y números de cumpleaños", "Blister | 12 Unidades", 1),
        ("Velitas diseño de cumpleaños", "Blister | 10 Unidades", 10),
    ],
)
def test_candles_are_not_sold_by_weight(name, pack, quantity):
    row = _card(123)
    row[1:5] = [name, pack, "3,30 € / Kg", ""]
    item = _product(row, "general")
    assert (item.base_quantity, item.base_unit) == (quantity, "ud")


def test_a_valid_weight_quote_for_supplements_still_applies():
    row = _card(123)
    row[1:5] = ["Complemento", "Bote | 60 Comprimidos", "8,40 €", "100 € / Kg"]
    item = _product(row, "general")
    assert (item.base_quantity, item.base_unit) == (Decimal("0.084"), "kg")


def test_verified_weight_does_not_override_a_changed_package():
    row = _card(1)
    row[:5] = [
        f"{ROOT}B001018009301062-snack/",
        "Snack",
        "Bolsa | 113 G",
        "2,36 €",
        "12,76 € / Kg",
    ]
    assert _product(row, "general").base_quantity == Decimal("0.113")
    row[2] = "Bolsa | 150 G"
    assert _product(row, "general").base_quantity == Decimal("0.185")


def _save(folder: Path, tag: str, rows: list, slug: str = "frescos", **changes: object) -> None:
    data = {
        "zone": "24001",
        "section": dict(DEFAULT_SECTIONS)[slug].upper(),
        "url": f"{ROOT}{slug}/",
        "at": "2025-07-02T00:30:00Z",
        "rows": rows,
        "count": len(rows),
        "total": len(rows),
        **changes,
    }
    (folder / f"{tag}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def capture_folder(tmp_path: Path, monkeypatch):
    folder = tmp_path / "source"
    folder.mkdir()
    for slug, _ in DEFAULT_SECTIONS:
        _save(folder, slug, [[*_card(1), True]], slug)
    clock = Mock()
    clock.now.side_effect = lambda tz: datetime(2025, 7, 2, 1, tzinfo=UTC).astimezone(tz)
    monkeypatch.setattr(cli, "datetime", clock)
    settings = Settings(_env_file=None, data_dir=tmp_path / "worker")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "ADAPTERS", {"elcorteingles": Mock(side_effect=AssertionError)})
    monkeypatch.setattr(cli, "ingest_catalog", Mock(side_effect=AssertionError))
    return folder, settings.data_dir


@pytest.mark.parametrize("sold_out", ["frescos", "mascotas"])
def test_sold_out_in_any_section_counts_but_is_not_for_sale(tmp_path, sold_out):
    for slug, _ in DEFAULT_SECTIONS:
        row = [*_card(1), slug != sold_out]
        if slug == "mascotas":
            row[6] = PHOTO
        _save(tmp_path, slug, [row, _card(2), [*_card(3), False]], slug)
    adapter = EciVisibleAdapter(tmp_path)
    assert all(section.distinct == section.total == 3 for section in adapter.sections)
    result = collect(adapter, "24001")
    assert result.complete
    shared, legacy, unavailable = result.products
    assert shared.category_code == "frescos/general"
    assert shared.image_url == PHOTO
    assert shared.price == Decimal("6.30")
    assert not shared.price_is_current
    assert legacy.price_is_current
    assert not unavailable.price_is_current


@pytest.mark.parametrize("extra", [[0], [1], [None], ["false"], [[]], [True, False]])
def test_invalid_stock_flag_blocks_import(tmp_path, extra):
    _save(tmp_path, "first", [_card(1) + extra])
    with pytest.raises(ValueError, match="row 1"):
        EciVisibleAdapter(tmp_path)


def test_conflicting_prices_still_block_sold_out_cards(tmp_path):
    row = [*_card(1), False]
    row[3] = "5,00 €"
    _save(tmp_path, "first", [_card(1), row], total=1)
    with pytest.raises(ValueError, match="Conflicting prices"):
        EciVisibleAdapter(tmp_path)


def test_live_import_requires_stock_even_when_a_legacy_archive_would_be_complete(capture_folder):
    source, data = capture_folder
    _save(source, "frescos", [_card(1)])
    assert EciVisibleAdapter(source).complete
    with pytest.raises(ValueError, match="must state availability"):
        cli.stage_eci_captures(source, data)
    assert not list((data / "eci-visible" / "24001").iterdir())
    cli.ingest_catalog.assert_not_called()


def test_stage_for_worker_validates_copy_and_refuses_to_replace_it(capture_folder):
    source, data = capture_folder
    args = ["elcorteingles", "--zone", "24001", "--stage-captures", str(source)]
    assert cli.main(args) == 0
    target = data / "eci-visible" / "24001" / "2025-07-02"
    assert list(target.parent.iterdir()) == [target]
    assert len(list(target.glob("*.json"))) == 11
    _save(source, "frescos", [_card(2)])
    assert cli.main(args) == 1
    reader = cli.visible_catalog(data, "24001")
    assert reader is not None
    assert [item.sku for item in collect(reader, "24001").products] == ["B1"]
    cli.ingest_catalog.assert_not_called()


@pytest.mark.parametrize("error", ["foreign", "empty", "partial", "wrong_day", "conflict"])
def test_failed_staging_publishes_neither_partial_nor_stale_data(capture_folder, error):
    source, data = capture_folder
    if error == "foreign":
        (source / "notes.txt").touch()
    elif error == "empty":
        source = source.parent / "empty"
        source.mkdir()
    elif error == "partial":
        (source / "frescos.json").unlink()
    elif error == "wrong_day":
        for slug, _ in DEFAULT_SECTIONS:
            _save(source, slug, [[*_card(1), True]], slug, at="2025-07-01T21:59:59Z")
    else:
        conflicting = [*_card(1), True]
        conflicting[3] = "9,99 €"
        _save(source, "frescos", [conflicting])
    assert cli.main(["elcorteingles", "--stage-captures", str(source)]) == 1
    assert not list((data / "eci-visible" / "24001").iterdir())
    cli.ingest_catalog.assert_not_called()


@pytest.mark.parametrize(
    "extra",
    [["--zone", "28224"], ["--require-captures"], ["--dry-run"], ["--max-categories", "1"]],
)
def test_stage_is_exclusive_and_limited_to_leon(capture_folder, extra):
    source, data = capture_folder
    with pytest.raises(SystemExit) as exc:
        cli.main(["elcorteingles", "--stage-captures", str(source), *extra])
    assert exc.value.code == 2
    assert not data.exists()


def test_side_dishes_and_gross_price_do_not_change_the_meat_weight():
    name = "Steak tartar + 25 ml salsa clásica + 40 g pan"
    row = [
        f"{ROOT}B1-tartar-pack-170-g--25-ml-salsa-clasica/",
        name,
        "",
        "26,95 €",
        "103,65 € / Kg",
        [],
        "",
    ]
    meat = _product(row, "frescos")
    assert (meat.base_quantity, meat.base_unit) == (Decimal("0.17"), "kg")
    row[0] = f"{ROOT}B1-tartar/"
    assert _product(row, "frescos").base_quantity is None
    row[2] = "Bandeja | 160 G"
    assert _product(row, "frescos").base_quantity == Decimal("0.16")


def test_a_drink_uses_the_bottle_volume_without_the_protein_weight():
    name = "Chocolate 35g proteínas 26 vitaminas"
    row = [f"{ROOT}B1-bebida/", name, "Botella | 500 Ml", "4,15 €", "7,87 € / Litro", [], ""]
    drink = _product(row, "bebidas")
    assert (drink.base_quantity, drink.base_unit) == (Decimal("0.5"), "l")
    assert drink.price_per_unit == Decimal("8.30")


def test_confirmed_panettone_weight_wins_over_the_conflicting_shelf_price():
    link = f"{ROOT}B001020677002873-panettone-de-chocolate-estuche-1-kg/"
    row = [
        link,
        "Panettone de chocolate LINDT",
        "Estuche | 1 Kg",
        "29,99 €",
        "39,99 € / Kg",
        [],
        "",
    ]
    product = _product(row, "desayunos-dulces-y-pan")
    assert product.base_quantity == 1
    assert product.price_per_unit == Decimal("29.99")


def test_single_feeder_ignores_the_litre_price_derived_from_its_capacity():
    name = "Comedero para perros y gatos 550 ml"
    row = [f"{ROOT}B1-comedero-1-unidad/", name, "", "6,95 €", "12,64 € / Litro", [], ""]
    feeder = _product(row, "mascotas")
    assert (feeder.base_quantity, feeder.base_unit, feeder.pack_count) == (1, "ud", 1)
    assert feeder.price_per_unit == feeder.price == Decimal("6.95")
    assert feeder.name == name


def test_mango_jar_requires_the_product_and_confirming_unit_price():
    name = "Tarrito de multifrutas con mango ecológico HERO SOLO"
    row = [f"{ROOT}B1-tarrito/", name, "Unidad | 20 G", "1,59 €", "13,25 € / Kg", [], ""]
    assert _product(row, "bebes").base_quantity == Decimal("0.12")
    row[4] = "79,50 € / Kg"
    assert _product(row, "bebes").base_quantity == Decimal("0.02")


def test_complete_overlapping_fragments_keep_earliest_time_and_html_rules(tmp_path: Path):
    seen = _card(1)
    seen[6] = PHOTO
    loose = [f"{ROOT}B2-manzanas/", "Manzanas", "", "2,29 € / Kg", "", [], ""]
    _save(tmp_path, "first", [_card(1), _card(1)], total=2, at="2025-07-01T22:15:00Z")
    _save(tmp_path, "resume", [seen, loose, _card(3)], url=f"{ROOT}frescos/2/", total=2)
    for slug, _ in DEFAULT_SECTIONS[1:]:
        _save(tmp_path, slug, [seen], slug)

    adapter = EciVisibleAdapter(tmp_path)
    assert adapter.captured_at == datetime(2025, 7, 1, 22, 15, tzinfo=UTC)
    assert adapter.complete
    report = adapter.sections[0]
    assert (report.fragments, report.distinct, report.total) == (2, 3, 2)
    result = collect(adapter, "24001")
    assert result.complete
    assert not result.raw
    assert not result.errors
    assert len(result.categories) == 22
    milk, apples, other = result.products
    assert milk.sku == "B1"
    assert milk.category_code == "frescos/general"
    assert milk.image_url == PHOTO
    assert other.image_url is None
    assert (milk.price, milk.regular_price) == (Decimal("6.30"), Decimal("7.20"))
    assert (milk.base_unit, milk.pack_count, milk.price_per_unit) == ("l", 6, Decimal("1.05"))
    assert milk.offers[0].kind == "second_unit"
    assert milk.offers[0].percent == 50
    assert (apples.packaging, apples.base_unit, apples.price) == ("al peso", "kg", Decimal("2.29"))
    assert not collect(adapter, "28224").products
    assert not collect(adapter, "24001", max_categories=1).products


def test_other_display_units_do_not_turn_closed_packages_into_loose_items(tmp_path: Path):
    section = "desayunos-dulces-y-pan"
    candles = [f"{ROOT}B1-velas/", "Velas", "Blister | 16 Unidades", "4,50 € / Unidad", "", [], ""]
    pate = [f"{ROOT}B2-pate/", "Paté", "Envase | 80 G", "5,59 €", "6,99 € / 100 gr.", [], ""]
    cans = [f"{ROOT}B3-cola/", "Refresco pack 9", "Latas | 33 Cl", "8,65 € / Litro", "", [], ""]
    for slug, _ in DEFAULT_SECTIONS:
        if slug == section:
            _save(tmp_path, slug, [candles, pate, cans], slug, section="DESAYUNOS DULCES Y PAN")
        else:
            _save(tmp_path, slug, [candles], slug)
    result = collect(EciVisibleAdapter(tmp_path), "24001")
    assert result.complete
    assert result.products[0].packaging == "Blister | 16 Unidades"
    assert result.products[0].price == Decimal("4.50")
    assert result.products[1].price == Decimal("5.59")
    assert result.products[2].price == Decimal("8.65")
    assert result.products[2].pack_count == 9
    assert result.products[2].base_unit == "l"


def test_pet_accessories_are_not_sold_by_weight(tmp_path: Path):
    toy = [f"{ROOT}B1-raton/", "Juguete para gatos", "", "8,75 € / Kg", "", [], ""]
    for slug, _ in DEFAULT_SECTIONS:
        _save(tmp_path, slug, [toy if slug == "mascotas" else _card(2)], slug)
    item = collect(EciVisibleAdapter(tmp_path), "24001").products[-1]
    assert item.sku == "B1"
    assert item.base_unit != "kg"
    assert item.packaging is None


def test_duplicates_cannot_fill_a_section_or_replace_a_missing_one(tmp_path: Path):
    _save(tmp_path, "first", [_card(1), _card(1)])
    _save(tmp_path, "again", [_card(1)], total=2)
    for slug, _ in DEFAULT_SECTIONS[2:]:
        _save(tmp_path, slug, [_card(2), _card(3)], slug)
    adapter = EciVisibleAdapter(tmp_path)
    assert not adapter.complete
    assert len(adapter.sections) == 11
    assert adapter.sections[0].distinct == 1
    assert adapter.sections[1].total is None
    result = collect(adapter, "24001")
    assert len(result.errors) == 2
    assert result.status == "failed"
    assert not result.categories
    assert not result.products


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"zone": "28224"}, "Mixed"),
        ({"zone": "28001"}, "24001"),
        ({"url": f"{ROOT}frescos/?id=123"}, "listing URL"),
        ({"url": f"{ROOT}bebes/"}, "Section heading"),
        ({"count": 2}, "card count"),
        ({"total": True}, "section total"),
        ({"total": 3}, "Inconsistent section totals"),
        ({"at": "2025-07-02T01:00:00"}, "Invalid capture time"),
        ({"at": "2025-07-01T21:59:59Z"}, "Madrid dates"),
        ({"at": "2999-01-01T00:00:00Z"}, "Future capture time"),
    ],
)
def test_reject_inconsistent_listing(tmp_path: Path, changes: dict, error: str):
    _save(tmp_path, "first", [_card(1)])
    _save(tmp_path, "next", [_card(1)], **changes)
    with pytest.raises(ValueError, match=error):
        EciVisibleAdapter(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (0, f"{ROOT}B1-leche/?tracking"),
        (0, f"{ROOT}frescos/"),
        (0, "https://elsewhere.example/supermercado/B1-leche/"),
        (1, " "),
        (3, "0 €"),
        (3, "1,123 €"),
        (3, "2,00 €\n1,00 €"),
        (3, "desde 1 €"),
        (3, "1 €\n2 €\n3 €"),
        (3, "1 €"),
        (4, "1,00 € / Kg extra 10 €"),
        (5, "discount"),
        (6, PHOTO + "?tracking"),
        (6, "https://cdn.grupoelcorteingles.es.example/SGFM/image.jpg"),
    ],
)
def test_invalid_or_conflicting_card_blocks_surplus(tmp_path: Path, field: int, value: object):
    row = _card(1)
    row[field] = value
    _save(tmp_path, "first", [_card(1), row], total=1)
    with pytest.raises(ValueError, match=r"row 2|Conflicting prices"):
        EciVisibleAdapter(tmp_path)


def test_live_capture_rejects_surplus_distinct_products_but_allows_overlap(tmp_path):
    first = [*_card(1), True]
    for slug, _ in DEFAULT_SECTIONS:
        _save(tmp_path, slug, [first, first], slug, total=1)
    assert EciVisibleAdapter(tmp_path, require_stock=True).complete
    _save(tmp_path, "extra", [[*_card(2), True]], total=1)
    with pytest.raises(ValueError, match="Too many distinct products in frescos"):
        EciVisibleAdapter(tmp_path, require_stock=True)
    assert EciVisibleAdapter(tmp_path).complete


def test_complete_online_capture_keeps_source_label(tmp_path):
    for slug, _ in DEFAULT_SECTIONS:
        _save(tmp_path, slug, [[*_card(1), True]], slug, zone="28224")
    adapter = EciVisibleAdapter(tmp_path, require_stock=True)
    assert adapter.source_zone == "28224"
    result = collect(adapter, "24001")
    assert result.complete
    assert len(result.products) == 1


def test_stock_bottle_label_correction_only_for_the_misprinted_size():
    row = _card(1)
    row[:5] = [
        f"{ROOT}B001018002004325-caldo/",
        "Caldo vegano a la leña EL PAELLER",
        "Botella | 950 Cl",
        "4,35 €",
        "4,58 € / L",
    ]
    item = _product(row, "general")
    assert item.packaging == "Botella | 950 Ml"
    assert item.base_quantity == Decimal("0.95")
    row[2] = "Botella | 50 Cl"
    assert _product(row, "general").packaging == "Botella | 50 Cl"


def test_bag_count_requires_the_same_roll_pack():
    row = _card(1)
    row[:5] = [
        f"{ROOT}B001049511603737-bolsas-8-rollos/",
        "Bolsas higiénicas biodegradables",
        "",
        "6,95 €",
        "",
    ]
    item = _product(row, "general")
    assert (item.base_quantity, item.base_unit, item.pack_count) == (Decimal(15), "ud", 8)
    row[0] = f"{ROOT}B001049511603737-bolsas-4-rollos/"
    assert _product(row, "general").pack_count != 8
