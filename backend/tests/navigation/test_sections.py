"""Contracts of the navigation sections: format, validation and rule matching (decision 0031)."""

from __future__ import annotations

import pytest

from smart_basket.matching.characteristics import Schema, load_schema, parse_schema
from smart_basket.navigation.sections import (
    FacetSpec,
    NavCanonical,
    Rule,
    SectionsError,
    default_sections_path,
    load_sections,
    matches,
    parse_sections,
    parse_view_values,
    section_members,
)

#: The packaged data folder: the real schema and the pilot sections sit together.
DATA_DIR = default_sections_path().parent


def _schema() -> Schema:
    """A tiny family with two characteristics, enough to check the schema validation."""
    return parse_schema(
        {
            "version": 1,
            "families": [
                {
                    "family": "quesos",
                    "characteristics": [
                        {
                            "key": "maduracion",
                            "name": "Maduración",
                            "role": "filter",
                            "values": [
                                {"key": "curado", "name": "Curado"},
                                {"key": "fresco", "name": "Fresco"},
                            ],
                        },
                        {
                            "key": "leche",
                            "name": "Tipo de leche",
                            "role": "filter",
                            "values": [
                                {"key": "cabra", "name": "De cabra"},
                                {"key": "oveja", "name": "De oveja"},
                            ],
                        },
                    ],
                }
            ],
        }
    )


def _base() -> dict:
    """One family with one section and one facet, all valid without a schema."""
    return {
        "version": 1,
        "families": [
            {
                "family": "quesos",
                "sections": [
                    {
                        "key": "curados",
                        "name": "Curados",
                        "rule": {"values": {"maduracion": ["curado"]}},
                    }
                ],
                "facets": [{"characteristic": "leche", "label": "Tipo de leche", "kind": "pick"}],
            }
        ],
    }


def _section(data: dict) -> dict:
    return data["families"][0]["sections"][0]


def _facet(data: dict) -> dict:
    return data["families"][0]["facets"][0]


def _rule(data: dict) -> Rule:
    """Parse a single rule through the public file format."""
    catalog = parse_sections(
        {
            "version": 1,
            "families": [
                {
                    "family": "quesos",
                    "sections": [{"key": "one", "name": "One", "rule": data}],
                }
            ],
        }
    )
    return catalog.families["quesos"].sections[0].rule


def test_valid_file_parses_sections_and_facets():
    catalog = parse_sections(_base(), _schema())

    family = catalog.families["quesos"]
    assert [section.key for section in family.sections] == ["curados"]
    assert family.sections[0].name == "Curados"
    assert family.facets == (FacetSpec(characteristic="leche", label="Tipo de leche", kind="pick"),)


def test_duplicate_family_names_the_family():
    data = _base()
    data["families"].append(_base()["families"][0])

    with pytest.raises(SectionsError, match="duplicate family 'quesos'"):
        parse_sections(data)


def test_duplicate_section_names_the_section():
    data = _base()
    data["families"][0]["sections"].append(dict(_section(data)))

    with pytest.raises(SectionsError, match="section 'curados'"):
        parse_sections(data)


def test_empty_rule_names_the_family_and_the_section():
    data = _base()
    _section(data)["rule"] = {}

    with pytest.raises(SectionsError, match="family 'quesos', section 'curados'"):
        parse_sections(data)


def test_unknown_rule_operator_names_the_operator():
    data = _base()
    _section(data)["rule"] = {"leaf": ["queso_curado"]}

    with pytest.raises(SectionsError, match="unknown rule 'leaf'"):
        parse_sections(data)


def test_expression_that_does_not_compile_names_the_section():
    data = _base()
    _section(data)["rule"] = {"name": "("}

    with pytest.raises(SectionsError, match="does not compile"):
        parse_sections(data)


def test_unknown_facet_kind_names_the_facet():
    data = _base()
    _facet(data)["kind"] = "toggle"

    with pytest.raises(SectionsError, match="unknown kind 'toggle'"):
        parse_sections(data)


def test_flag_facet_without_a_value_names_the_facet():
    data = _base()
    _facet(data)["kind"] = "flag"

    with pytest.raises(SectionsError, match="flag facet needs the value"):
        parse_sections(data)


def test_unknown_characteristic_in_a_rule_names_the_characteristic():
    data = _base()
    _section(data)["rule"] = {"values": {"grasa": ["light_desnatado"]}}

    with pytest.raises(SectionsError, match="no characteristic 'grasa'"):
        parse_sections(data, _schema())


def test_unknown_value_in_a_rule_names_the_value():
    data = _base()
    _section(data)["rule"] = {"values": {"maduracion": ["azul"]}}

    with pytest.raises(SectionsError, match="no value 'azul'"):
        parse_sections(data, _schema())


def test_unknown_characteristic_in_a_facet_names_the_facet():
    data = _base()
    _facet(data)["characteristic"] = "grasa"

    with pytest.raises(SectionsError, match="facet 'grasa'"):
        parse_sections(data, _schema())


def test_unknown_value_in_a_flag_facet_names_the_value():
    data = _base()
    _facet(data)["kind"] = "flag"
    _facet(data)["value"] = "azul"

    with pytest.raises(SectionsError, match="no value 'azul'"):
        parse_sections(data, _schema())


def test_leaf_outside_the_family_names_the_leaf():
    data = _base()
    _section(data)["rule"] = {"leaves": ["queso_curado", "yogur_natural"]}

    with pytest.raises(SectionsError, match="'yogur_natural' is not a leaf"):
        parse_sections(data, leaves={"quesos": ["queso_curado"]})


def test_matches_reads_the_leaf():
    rule = _rule({"leaves": ["queso_curado"]})

    assert matches(rule, leaf="queso_curado", name="Queso de oveja", facets={})
    assert not matches(rule, leaf="queso_rallado", name="Queso rallado", facets={})


def test_matches_accepts_any_of_the_values():
    rule = _rule({"values": {"maduracion": ["curado", "fresco"]}})

    assert matches(rule, leaf="queso_curado", name="Queso", facets={"maduracion": ["fresco"]})
    assert not matches(rule, leaf="queso_curado", name="Queso", facets={"maduracion": ["tierno"]})
    assert not matches(rule, leaf="queso_curado", name="Queso", facets={})


def test_values_needs_every_named_characteristic():
    rule = _rule({"values": {"maduracion": ["curado"], "leche": ["cabra"]}})

    assert matches(
        rule,
        leaf="queso_curado",
        name="Queso",
        facets={"maduracion": ["curado"], "leche": ["cabra"]},
    )
    assert not matches(
        rule,
        leaf="queso_curado",
        name="Queso",
        facets={"maduracion": ["curado"]},
    )


def test_all_and_any_combine_rules():
    every = _rule(
        {"all": [{"values": {"maduracion": ["curado"]}}, {"values": {"leche": ["cabra"]}}]}
    )
    some = _rule(
        {"any": [{"values": {"maduracion": ["fresco"]}}, {"values": {"leche": ["cabra"]}}]}
    )
    both = {"maduracion": ["curado"], "leche": ["cabra"]}

    assert matches(every, leaf="queso_curado", name="Queso", facets=both)
    assert not matches(every, leaf="queso_curado", name="Queso", facets={"leche": ["cabra"]})
    assert matches(some, leaf="queso_curado", name="Queso", facets=both)
    assert not matches(some, leaf="queso_curado", name="Queso", facets={"maduracion": ["curado"]})


def test_not_inverts_its_rule():
    rule = _rule({"not": {"values": {"leche": ["cabra"]}}})

    assert matches(rule, leaf="queso_curado", name="Queso", facets={"leche": ["oveja"]})
    assert matches(rule, leaf="queso_curado", name="Queso", facets={})
    assert not matches(rule, leaf="queso_curado", name="Queso", facets={"leche": ["cabra"]})


def test_name_ignores_accents_and_case():
    rule = _rule({"name": "\\bqueso anejo\\b"})

    assert matches(rule, leaf="queso_viejo_anejo", name="Queso Añejo", facets={})
    assert not matches(rule, leaf="queso_curado", name="Queso curado", facets={})


def test_a_given_folded_name_is_used_instead_of_folding_again():
    rule = _rule({"name": "\\bqueso anejo\\b"})

    assert matches(
        rule, leaf="queso_viejo_anejo", name="otro", facets={}, folded_name="queso anejo"
    )


def _with_rest(**rest) -> dict:
    return {
        "version": 1,
        "families": [
            {
                "family": "quesos",
                "sections": [
                    {"key": "curados", "name": "Curados", "rule": {"name": "curado"}},
                    {"key": "otros", "name": "Otros", "rule": {"leaves": ["requeson"]}},
                ],
                "rest": rest,
            }
        ],
    }


def test_the_rest_of_a_leaf_falls_in_the_section_that_takes_it():
    family = parse_sections(_with_rest(otros=["queso"])).families["quesos"]
    plain = NavCanonical(id=1, leaf="queso", name="Queso ahumado", facets={})
    cured = NavCanonical(id=2, leaf="queso", name="Queso curado", facets={})
    foreign = NavCanonical(id=3, leaf="membrillo", name="Membrillo", facets={})
    canonicals = (plain, cured, foreign)
    taken = {
        section.key: [
            matches(section.rule, leaf=c.leaf, name=c.name, facets=c.facets) for c in canonicals
        ]
        for section in family.sections
    }
    # What another section takes is not left over, and neither is what is not of the leaf.
    assert taken == {"curados": [False, True, False], "otros": [True, False, False]}


def test_a_trait_of_the_family_does_not_take_an_article_from_its_place():
    data = _with_rest(otros=["queso"])
    trait = {"key": "ahumados", "name": "Ahumados", "rule": {"name": "ahumado"}, "across": True}
    data["families"][0]["sections"].append(trait)
    family = parse_sections(data).families["quesos"]
    smoked = {"leaf": "queso", "name": "Queso ahumado", "facets": {}}
    taken = [section.key for section in family.sections if matches(section.rule, **smoked)]
    assert taken == ["otros", "ahumados"]


@pytest.mark.parametrize(
    ("rest", "message"),
    [
        ({"no_hay": ["queso"]}, "no such section"),
        ({"otros": ["queso"], "curados": ["queso"]}, "already the rest"),
        ({"otros": []}, "otros"),
    ],
)
def test_a_rest_that_does_not_fit_its_family_is_refused(rest, message):
    with pytest.raises(SectionsError, match=message):
        parse_sections(_with_rest(**rest))


def test_view_values_are_grouped_and_stripped():
    assert parse_view_values([" leche : vaca ", "leche:oveja", "grasa:entera"]) == {
        "leche": {"vaca", "oveja"},
        "grasa": {"entera"},
    }


@pytest.mark.parametrize("raw", [["leche"], [":vaca"], ["leche:"], ["leche:   "]])
def test_a_malformed_view_value_names_the_expected_shape(raw):
    with pytest.raises(ValueError, match="expected 'characteristic:value'"):
        parse_view_values(raw)


def test_section_members_lists_a_canonical_in_every_section_it_falls_in():
    catalog = parse_sections(
        {
            "version": 1,
            "families": [
                {
                    "family": "quesos",
                    "sections": [
                        {
                            "key": "curados",
                            "name": "Curados",
                            "rule": {"values": {"maduracion": ["curado"]}},
                        },
                        {
                            "key": "de_cabra",
                            "name": "De cabra",
                            "rule": {"values": {"leche": ["cabra"]}},
                        },
                        {
                            "key": "untables",
                            "name": "Untables",
                            "rule": {"values": {"presentacion": ["crema"]}},
                        },
                    ],
                }
            ],
        }
    )
    canonicals = [
        NavCanonical(
            id=1,
            leaf="queso_curado",
            name="Queso curado de cabra",
            facets={"maduracion": ["curado"], "leche": ["cabra"]},
        ),
        NavCanonical(
            id=2,
            leaf="queso_curado",
            name="Queso curado de oveja",
            facets={"maduracion": ["curado"], "leche": ["oveja"]},
        ),
        NavCanonical(
            id=3,
            leaf="queso_untable",
            name="Queso de untar",
            facets={"presentacion": ["crema"]},
        ),
    ]

    members = section_members(catalog.families["quesos"], canonicals)

    assert members == {"curados": [1, 2], "de_cabra": [1], "untables": [3]}


def test_the_sections_file_covers_every_family_and_fits_the_real_schema():
    schema = load_schema(DATA_DIR / "characteristics_es.json")

    catalog = load_sections(default_sections_path(), schema)

    assert set(catalog.families) == set(schema.families)
    for family in catalog.families.values():
        assert family.sections
        assert family.facets


def test_every_family_has_between_five_and_fifteen_sections():
    catalog = load_sections(default_sections_path())

    for family in catalog.families.values():
        assert 5 <= len(family.sections) <= 15, family.family
