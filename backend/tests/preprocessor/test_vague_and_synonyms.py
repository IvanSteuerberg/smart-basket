"""Vague "leche" and "detergente", and the chicken fillet synonyms, on the packaged taxonomy.

The lexicon is built from `taxonomy_es.json` and `variants_es.json` as the vocabulary builder
does, without a database.
"""

import json

import pytest

from smart_basket.preprocessor import BrandTerm, GenericTerm, InMemoryLexicon, Preprocessor
from smart_basket.seed import DEFAULT_DATA_DIR
from smart_basket.seed.models import TaxonomyFile
from smart_basket.vocabulary.build import _load_variants


@pytest.fixture(scope="module")
def taxonomy() -> TaxonomyFile:
    raw = json.loads((DEFAULT_DATA_DIR / "taxonomy_es.json").read_text(encoding="utf-8"))
    return TaxonomyFile.model_validate(raw)


@pytest.fixture(scope="module")
def seed_pp(taxonomy) -> Preprocessor:
    generic = [
        GenericTerm(
            key=row.key,
            name=row.name,
            forms=tuple(row.forms),
            base_unit=row.base_unit,
            default_quantity=row.default_quantity,
            vague=row.is_vague,
        )
        for row in taxonomy.rows()
        if row.forms
    ]
    return Preprocessor(InMemoryLexicon(generic, (), _load_variants()))


def _one(pp: Preprocessor, text: str):
    items = pp.preprocess(text).items
    assert len(items) == 1
    return items[0]


@pytest.mark.parametrize(
    ("text", "key"),
    [("leche", "leche_sin_especificar"), ("detergente", "detergente_sin_especificar")],
)
def test_a_bare_term_is_vague(seed_pp, text, key):
    item = _one(seed_pp, text)

    assert item.generic_key == key
    assert not item.resolved
    assert "vague_item" in item.reasons


@pytest.mark.parametrize("kind", ["entera", "semidesnatada", "semi", "desnatada", "sin lactosa"])
def test_asturiana_does_not_hide_a_specified_milk_type(seed_pp, kind):
    line = _one(seed_pp, f"2 l de leche Asturiana {kind}")
    other = _one(seed_pp, f"2 l de leche {kind} Asturiana")
    assert line.generic_key == other.generic_key == "leche"
    assert line.quantity == other.quantity == 2
    assert line.brand is other.brand is None
    assert "asturiana" in line.said
    assert line.reasons == other.reasons
    assert "vague_item" not in line.reasons


def test_a_region_alone_does_not_choose_a_milk_type_or_a_brand(seed_pp):
    assert _one(seed_pp, "leche Asturiana").generic_key == "leche_sin_especificar"
    assert _one(seed_pp, "fabada asturiana").brand is None
    assert _one(seed_pp, "leche de cabra entera").generic_key == "leche_cabra"


@pytest.mark.parametrize(
    "label", ["plátano para freír", "plátano de freír", "plátanos para cocinar", "plátano macho"]
)
def test_cooking_plantains_have_their_own_leaf(seed_pp, label):
    line = _one(seed_pp, "2 kg de " + label)
    assert line.generic_key == "platano_macho"
    assert line.quantity == 2
    assert line.unit == "kg"
    assert line.raw.endswith(label)


def test_the_canary_islands_are_an_origin_on_fruit_only():
    terms = [
        GenericTerm("platano", "Plátano", ("plátano", "banana")),
        GenericTerm("yerba", "Yerba mate", ("yerba mate",)),
    ]
    reader = Preprocessor(InMemoryLexicon(terms, [BrandTerm("Canarias", ("canarias",))]))
    for label in ("plátano canario", "plátanos canarios", "plátanos de Canarias"):
        fruit = _one(reader, label)
        assert fruit.resolved
        assert fruit.generic_key == "platano"
        assert fruit.brand is None
    assert _one(reader, "yerba mate Canarias").brand == "Canarias"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("leche entera", "leche"),
        ("leche semidesnatada", "leche"),
        ("leche desnatada", "leche"),
        ("detergente lavadora", "detergente_liquido"),
        ("detergente líquido", "detergente_liquido"),
        ("detergente en cápsulas", "capsulas_detergente_ropa"),
    ],
)
def test_a_specific_term_resolves_without_asking(seed_pp, text, key):
    item = _one(seed_pp, text)

    assert item.generic_key == key
    assert "vague_item" not in item.reasons


@pytest.mark.parametrize(
    "text",
    [
        "filete de pollo",
        "filetes de pollo",
        "filetes de pechuga de pollo",
        "filete de pechuga de pollo",
        "pechuga de pollo",
    ],
)
def test_chicken_fillets_are_chicken_breast(seed_pp, text):
    assert _one(seed_pp, text).generic_key == "pollo_pechuga"


@pytest.mark.parametrize("key", ["leche_sin_especificar", "detergente_sin_especificar"])
def test_the_vague_terms_offer_real_leaf_options(taxonomy, key):
    rows = {row.key: row for row in taxonomy.rows()}

    assert len(rows[key].options) >= 3
    assert all(rows[option].forms and not rows[option].is_vague for option in rows[key].options)
