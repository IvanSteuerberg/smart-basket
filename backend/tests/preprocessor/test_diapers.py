"""A plus on the size is part of the product, not a larger weight bracket."""

from decimal import Decimal

import pytest

from smart_basket.preprocessor import GenericTerm, InMemoryLexicon, Preprocessor
from smart_basket.preprocessor.diapers import diaper_size, requested_diaper_size, reviewed_label


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Pañal DODOT Activity extra T4+ 52 unidades", "4+"),
        ("Pañales, talla 5+ (12-17 kg)", "5+"),
        ("Pañal bebé seco T7 +15 kg 60 u", "7"),
        ("Pañales T-7 (+15 kg) 60 Unds", "7"),
        ("Pañales talla 6, 14 + kilos 44 uds Dodot Activity", "6"),
        ("Pañal talla-8 21 unidades + 10 gratis", "8"),
        ("Sensitive pañales prematuro menos de 3 kg talla 0 DODOT", "0"),
        ("Pañal bañador T3/4 Paquete 20 Unds", "3-4"),
        ("Pañal bañador talla 5-6", "5-6"),
        ("Pañales 9-14 kg 60 uds", None),
    ],
)
def test_diaper_labels(name, size):
    assert diaper_size(name) == size
    assert requested_diaper_size("panales", name) == size
    assert requested_diaper_size("camisetas", name) is None


def test_a_reviewed_size_needs_the_same_label_photo_and_count(monkeypatch):
    name = "Pañal DODOT sensitive extra T4 10-15KG 48 unidades"
    key = "9e03d99b1f49ab08bd22209d8c57d3db"
    monkeypatch.setattr("smart_basket.preprocessor.diapers.photo_key", lambda url: url)
    assert reviewed_label(name, key, Decimal(48), "ud", 1) == name.replace("T4", "T4+")
    assert reviewed_label(name, "new", Decimal(48), "ud", 1) == name
    assert reviewed_label(name, key, Decimal(96), "ud", 1) == name
    assert reviewed_label(name, key, Decimal(48), "ud", 2) == name
    assert reviewed_label(name + " nuevo", key, Decimal(48), "ud", 1) == name + " nuevo"


@pytest.mark.parametrize(
    ("name", "key", "count", "size"),
    [
        (
            "Pañales HUGGIES little swimmers talla mediana maxi pack 19 unidades",
            "1e879334cc22029c8ac975fa1973ce86",
            19,
            "5-6",
        ),
        (
            "Pañales hipoalergénicos Extra Care Disney con cuidado de la piel 11-25 kg HUGGIES",
            "af5fdd0120a2df87eae8e1f3a9a2c8da",
            66,
            "5",
        ),
        (
            "Sensitive pañales Extra Absorción de 12 a 17 kg DODOT",
            "2d030a64828929425bd08c486b01ff51",
            88,
            "5+",
        ),
    ],
)
def test_missing_size_comes_from_reviewed_package_only(monkeypatch, name, key, count, size):
    monkeypatch.setattr("smart_basket.preprocessor.diapers.photo_key", lambda url: url)
    assert diaper_size(name) is None
    assert diaper_size(reviewed_label(name, key, Decimal(count), "ud", 1)) == size
    assert reviewed_label(name, key, Decimal(count), "kg", 1) == name
    assert reviewed_label(name, None, Decimal(count), "ud", 1) == name
    other = "Pañal junior braguita noche Deliplus de 27-57 kg"
    assert diaper_size(reviewed_label(other, key, Decimal(13), "ud", 1)) is None


@pytest.mark.parametrize(
    ("phrase", "key"),
    [
        ("pañales talla 0", "panales_talla_0"),
        ("pañales talla 5", "panales_talla_5"),
        ("pañales talla 5+", "panales_talla_5_plus"),
        ("pañales T5+", "panales_talla_5_plus"),
        ("pañales talla 4+", "panales"),
    ],
)
def test_explicit_diaper_sizes_take_precedence_over_legacy_aliases(phrase, key):
    terms = [
        GenericTerm("panales_talla_3", "Pañales talla 3", ("pañales talla 0",)),
        GenericTerm("panales_talla_4", "Pañales talla 4", ("pañales talla 5+",)),
        GenericTerm("panales_talla_5", "Pañales talla 5", ()),
        GenericTerm("panales_talla_5_plus", "Pañales talla 5+", ()),
        GenericTerm("panales_talla_0", "Pañales talla 0", ()),
        GenericTerm("panales", "Pañales", ("pañales",)),
    ]
    reader = Preprocessor(InMemoryLexicon(terms, []))
    line = reader.one_line(phrase)
    assert line.generic_key == key
    assert line.raw == phrase
    assert line.quantity == 1
