"""Contracts of the navigation service: selection, facet counts and brand counts (0035).

The rows are synthetic: these tests read no database, they only check what the service does
with the listable canonicals of a family once the repository has read them.
"""

from __future__ import annotations

import threading

import pytest

from smart_basket.navigation import service
from smart_basket.navigation.sections import FamilyNav, fold_name, parse_sections
from smart_basket.navigation.service import (
    CanonicalRow,
    brand_counts,
    facet_counts,
    section_counts,
    select,
)


def _nav() -> FamilyNav:
    """A family with three useful sections, an empty one and the filters under test."""
    catalog = parse_sections(
        {
            "version": 1,
            "families": [
                {
                    "family": "yogures",
                    "sections": [
                        {
                            "key": "todos",
                            "name": "Todos",
                            "rule": {
                                "any": [
                                    {"values": {"tipo": ["natural"]}},
                                    {"values": {"tipo": ["griego"]}},
                                ]
                            },
                        },
                        {
                            "key": "naturales",
                            "name": "Naturales",
                            "rule": {"values": {"tipo": ["natural"]}},
                        },
                        {
                            "key": "griegos",
                            "name": "Griegos",
                            "rule": {"values": {"tipo": ["griego"]}},
                        },
                        {
                            "key": "vacia",
                            "name": "Vacía",
                            "rule": {"values": {"tipo": ["ninguno"]}},
                        },
                    ],
                    "facets": [
                        {"characteristic": "tipo", "label": "Tipo", "kind": "pick"},
                        {"characteristic": "grasa", "label": "Grasa", "kind": "pick"},
                        {"characteristic": "sabor", "label": "Sabor", "kind": "pick"},
                        {
                            "characteristic": "sin_lactosa",
                            "label": "Sin lactosa",
                            "kind": "flag",
                            "value": "si",
                        },
                    ],
                }
            ],
        }
    )
    return catalog.families["yogures"]


def _row(
    row_id: int,
    *,
    name: str = "Yogur",
    leaf: str = "yogur_natural",
    facets: dict[str, tuple[str, ...]] | None = None,
    count: int = 1,
    image: str | None = None,
    brands: tuple[str, ...] = (),
) -> CanonicalRow:
    return CanonicalRow(
        id=row_id,
        leaf=leaf,
        leaf_name=leaf.replace("_", " ").capitalize(),
        name=name,
        folded_name=fold_name(name),
        facets=facets or {},
        image_url=image,
        product_count=count,
        brands=frozenset(brands),
    )


def _rows() -> list[CanonicalRow]:
    return [
        _row(
            1,
            name="Yogur natural entero",
            facets={"tipo": ("natural",), "grasa": ("entera",)},
            count=3,
            image="https://cdn.example/yogur-1.jpg",
            brands=("Hacendado", "Pascual"),
        ),
        _row(
            2,
            name="Yogur natural desnatado",
            facets={
                "tipo": ("natural",),
                "grasa": ("desnatado",),
                "sin_lactosa": ("si",),
            },
            image="https://cdn.example/yogur-2.jpg",
            brands=("Hacendado",),
        ),
        _row(
            3,
            name="Yogur griego",
            facets={
                "tipo": ("griego",),
                "grasa": ("entera",),
                "sin_lactosa": ("si",),
            },
            count=2,
            image="https://cdn.example/yogur-3.jpg",
            brands=("Pascual",),
        ),
        _row(
            4,
            name="Yogur natural sin sabor",
            facets={
                "tipo": ("natural",),
                "grasa": ("entera",),
                "sabor": ("sin_especificar",),
            },
        ),
        _row(
            5,
            name="Yogur natural de fresa",
            facets={
                "tipo": ("natural",),
                "grasa": ("entera",),
                "sabor": ("fresa",),
            },
        ),
    ]


def test_select_keeps_only_the_rows_of_the_section():
    rows = _rows()

    assert [row.id for row in select(rows, _nav(), "griegos", {})] == [3]
    assert [row.id for row in select(rows, _nav(), "todos", {})] == [1, 2, 3, 4, 5]


def test_select_or_within_a_characteristic():
    rows = _rows()

    found = select(rows, _nav(), "todos", {"tipo": {"natural", "griego"}})

    assert [row.id for row in found] == [1, 2, 3, 4, 5]


def test_select_and_across_characteristics():
    rows = _rows()

    found = select(rows, _nav(), "todos", {"tipo": {"natural"}, "grasa": {"desnatado"}})

    assert [row.id for row in found] == [2]


def test_select_rejects_an_unknown_section():
    with pytest.raises(ValueError, match="unknown navigation section 'otra'"):
        select(_rows(), _nav(), "otra", {})


def test_a_facet_is_counted_without_its_own_characteristic():
    facets = {
        facet.key: {value.key: value.count for value in facet.values}
        for facet in facet_counts(
            _rows(),
            _nav(),
            None,
            {"tipo": {"natural"}, "grasa": {"entera"}},
            {},
        )
    }

    # `tipo` ignores its own value and counts every `grasa=entera` row: 1, 3, 4 and 5.
    assert facets["tipo"] == {"natural": 3, "griego": 1}
    # `grasa` ignores its own value and counts every `tipo=natural` row: 1, 2, 4 and 5.
    assert facets["grasa"] == {"entera": 3, "desnatado": 1}


def test_silent_values_are_hidden():
    facets = {facet.key: facet for facet in facet_counts(_rows(), _nav(), None, {}, {})}

    assert [(value.key, value.count) for value in facets["sabor"].values] == [("fresa", 1)]


def test_a_flag_offers_its_single_value_and_disappears_without_rows():
    facets = {facet.key: facet for facet in facet_counts(_rows(), _nav(), None, {}, {})}

    assert facets["sin_lactosa"].kind == "flag"
    assert [(value.key, value.count) for value in facets["sin_lactosa"].values] == [("si", 2)]
    # A section with no canonical leaves no filter at all.
    assert facet_counts(_rows(), _nav(), "vacia", {}, {}) == []


def test_a_pick_without_values_is_hidden():
    facets = {facet.key for facet in facet_counts(_rows(), _nav(), "griegos", {}, {})}

    assert "sabor" not in facets


def test_labels_fall_back_to_the_value_key():
    facets = {facet.key: facet for facet in facet_counts(_rows(), _nav(), None, {}, {})}

    assert facets["tipo"].label == "Tipo"
    assert {value.key: value.label for value in facets["tipo"].values} == {
        "griego": "Griego",
        "natural": "Natural",
    }


def test_brand_counts_count_canonicals_most_common_first():
    counts = brand_counts(_rows())

    assert [(count.name, count.count) for count in counts] == [
        ("Hacendado", 2),
        ("Pascual", 2),
    ]


def test_brand_counts_respect_the_limit():
    rows = [_row(row_id, brands=(f"Brand {row_id}",)) for row_id in range(35)]

    counts = brand_counts(rows)

    assert len(counts) == 30
    assert counts[0].name == "Brand 0"


def test_an_empty_section_is_not_listed_and_photos_come_from_the_fullest_card():
    sections = {section.key: section for section in section_counts(_rows(), _nav())}

    assert list(sections) == ["todos", "naturales", "griegos"]
    assert sections["todos"].count == 5
    assert sections["todos"].image_url == "https://cdn.example/yogur-1.jpg"
    assert sections["naturales"].count == 4
    assert sections["griegos"].count == 1
    assert sections["griegos"].image_url == "https://cdn.example/yogur-3.jpg"


def test_a_requested_pick_value_stays_in_its_facet_with_zero_count():
    # No canonical is both Greek and skimmed, so each requested value is left at zero.
    facets = {
        facet.key: {value.key: value.count for value in facet.values}
        for facet in facet_counts(
            _rows(),
            _nav(),
            None,
            {"tipo": {"griego"}, "grasa": {"desnatado"}},
            {},
        )
    }

    assert facets["tipo"]["griego"] == 0
    assert facets["grasa"]["desnatado"] == 0


def test_a_requested_flag_stays_in_its_facet_with_zero_count():
    # Every lactose-free canonical is either skimmed or Greek, so the flag is left at zero.
    facets = {
        facet.key: facet
        for facet in facet_counts(
            _rows(),
            _nav(),
            None,
            {"tipo": {"natural"}, "grasa": {"entera"}, "sin_lactosa": {"si"}},
            {},
        )
    }

    assert [(value.key, value.count) for value in facets["sin_lactosa"].values] == [("si", 0)]


def test_a_slow_family_does_not_block_the_cached_rows_of_another(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def fake_load(session, family_id, brands):
        if family_id == 1:
            started.set()
            assert release.wait(5)
        return []

    monkeypatch.setattr(service, "load_family_rows", fake_load)
    family_rows = service.FamilyRows()
    family_rows.rows(None, 2, None)  # family 2 is cached before family 1 starts loading

    loader = threading.Thread(target=family_rows.rows, args=(None, 1, None))
    loader.start()
    assert started.wait(5)

    read: list[list[CanonicalRow]] = []
    reader = threading.Thread(target=lambda: read.append(family_rows.rows(None, 2, None)))
    reader.start()
    reader.join(2)
    blocked = reader.is_alive()

    release.set()
    loader.join(5)
    reader.join(5)

    assert not blocked
    assert read == [[]]


def test_the_mosaic_of_a_section_is_read_once_until_the_ttl(monkeypatch):
    loads: list[int] = []
    card = service.FamilyCard(key="yogures", name="Yogures", count=3, image_url=None)

    def fake_load(session, section_id):
        loads.append(section_id)
        return [card]

    now = [0.0]
    monkeypatch.setattr(service, "load_section_families", fake_load)
    section_families = service.SectionFamilies(ttl_seconds=600.0, clock=lambda: now[0])

    assert section_families.cards(None, 7) == [card]
    assert section_families.cards(None, 7) == [card]
    assert loads == [7]

    now[0] = 600.0
    section_families.cards(None, 7)
    assert loads == [7, 7]


def test_a_section_rule_reads_the_folded_name_cached_on_the_row():
    catalog = parse_sections(
        {
            "version": 1,
            "families": [
                {
                    "family": "quesos",
                    "sections": [{"key": "anejos", "name": "Añejos", "rule": {"name": "anejo"}}],
                }
            ],
        }
    )
    row = CanonicalRow(
        id=1,
        leaf="queso",
        leaf_name="Queso",
        name="Otro",
        folded_name="queso anejo",
        facets={},
        image_url=None,
        product_count=1,
        brands=frozenset(),
    )

    assert [found.id for found in select([row], catalog.families["quesos"], "anejos", {})] == [1]


def test_the_article_types_on_screen_are_a_filter_of_their_own():
    catalog = parse_sections(
        {
            "version": 1,
            "families": [
                {
                    "family": "menaje",
                    "sections": [
                        {"key": "mesa", "name": "Mesa", "rule": {"leaves": ["plato", "vaso"]}},
                        {"key": "luz", "name": "Luz", "rule": {"leaves": ["bombilla"]}},
                    ],
                    "facets": [],
                }
            ],
        }
    )
    menaje = catalog.families["menaje"]
    rows = [
        _row(1, leaf="plato"),
        _row(2, leaf="vaso"),
        _row(3, leaf="vaso"),
        _row(4, leaf="bombilla"),
    ]

    (articles,) = facet_counts(rows, menaje, None, {}, {})
    assert (articles.key, articles.kind) == ("articulo", "pick")
    assert [(v.key, v.label, v.count) for v in articles.values] == [
        ("vaso", "Vaso", 2),
        ("bombilla", "Bombilla", 1),
        ("plato", "Plato", 1),
    ]
    # A pick keeps offering its siblings, and the listing keeps the chosen type only.
    (articles,) = facet_counts(rows, menaje, "mesa", {"articulo": {"plato"}}, {})
    assert [v.key for v in articles.values] == ["vaso", "plato"]
    assert [row.id for row in select(rows, menaje, "mesa", {"articulo": {"plato"}})] == [1]
    # One type alone is nothing to choose.
    assert facet_counts(rows, menaje, "luz", {}, {}) == []
