"""Contracts of the family characteristics schema: parsing, validation and leaf filters."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.characteristics import (
    Plain,
    Role,
    SchemaError,
    parse_schema,
    schema_from_db,
    seed_schema,
)


def _base() -> dict:
    return {
        "version": 1,
        "families": [
            {
                "family": "yogures",
                "characteristics": [
                    {
                        "key": "flavour",
                        "role": "separates",
                        "values": [{"key": "natural", "forms": ["natural"], "ordinary": True}],
                    }
                ],
            }
        ],
    }


def test_valid_schema_parses_forms_and_defaults():
    data = {
        "version": 7,
        "families": [
            {
                "family": "yogures",
                "characteristics": [
                    {
                        "key": "flavour",
                        "name": "Flavour",
                        "role": "separates",
                        "values": [
                            {
                                "key": "natural",
                                "forms": ["Natural", " natural ", ""],
                                "ordinary": True,
                            },
                            {"key": "strawberry", "name": "Fresa", "forms": ["Fresa"]},
                        ],
                    },
                    {
                        "key": "fat",
                        "role": "filter",
                        "plain": "any",
                        "leaves": ["yogur_griego"],
                        "values": [{"key": "whole", "name": "Entero"}],
                    },
                ],
            },
            {
                "family": "agua",
                "characteristics": [
                    {"key": "kind", "role": "price", "values": [{"key": "mineral"}]}
                ],
            },
        ],
    }
    schema = parse_schema(data)

    assert schema.version == 7
    assert set(schema.families) == {"yogures", "agua"}

    family = schema.families["yogures"]
    flavour = family.characteristic("flavour")
    assert flavour is not None
    assert flavour.name == "Flavour"
    assert flavour.role is Role.SEPARATES
    assert flavour.plain is Plain.LISTED
    assert flavour.leaves == ()
    natural = flavour.value("natural")
    assert natural is not None
    assert natural.forms == ("natural",)
    assert natural.ordinary is True
    strawberry = flavour.value("strawberry")
    assert strawberry is not None
    assert strawberry.name == "Fresa"
    assert strawberry.forms == ("fresa",)
    assert flavour.value("missing") is None

    fat = family.characteristic("fat")
    assert fat is not None
    assert fat.name == "fat"  # default from the key
    assert fat.role is Role.FILTER
    assert fat.plain is Plain.ANY
    assert fat.leaves == ("yogur_griego",)

    kind = schema.families["agua"].characteristic("kind")
    assert kind is not None
    assert kind.name == "kind"
    assert kind.role is Role.PRICE
    mineral = kind.value("mineral")
    assert mineral is not None
    assert mineral.name == "mineral"
    assert mineral.forms == ("mineral",)


def test_silent_is_absent_by_default():
    schema = parse_schema(_base())
    flavour = schema.families["yogures"].characteristic("flavour")

    assert flavour is not None
    assert flavour.silent is None


def test_silent_reads_the_key_of_one_of_its_values():
    data = _base()
    data["families"][0]["characteristics"][0]["silent"] = "natural"

    flavour = parse_schema(data).families["yogures"].characteristic("flavour")

    assert flavour is not None
    assert flavour.silent == "natural"


def test_silent_must_name_a_value_of_its_characteristic():
    data = _base()
    data["families"][0]["characteristics"][0]["silent"] = "missing"

    with pytest.raises(SchemaError, match="silent 'missing'"):
        parse_schema(data)


def test_duplicate_value_key_names_the_value():
    data = _base()
    data["families"][0]["characteristics"][0]["values"].append(
        {"key": "natural", "forms": ["otro"]}
    )
    with pytest.raises(SchemaError, match="natural"):
        parse_schema(data)


def test_duplicate_characteristic_key_names_the_characteristic():
    data = _base()
    data["families"][0]["characteristics"].append(
        {"key": "flavour", "role": "filter", "values": [{"key": "light"}]}
    )
    with pytest.raises(SchemaError, match="flavour"):
        parse_schema(data)


def test_duplicate_family_key_names_the_family():
    data = _base()
    data["families"].append({"family": "yogures", "characteristics": []})
    with pytest.raises(SchemaError, match="yogures"):
        parse_schema(data)


def test_bad_key_pattern_names_the_key():
    data = _base()
    data["families"][0]["characteristics"][0]["key"] = "Bad Key"
    with pytest.raises(SchemaError, match="Bad Key"):
        parse_schema(data)


def test_unknown_role_names_the_characteristic():
    data = _base()
    data["families"][0]["characteristics"][0]["role"] = "brand"
    with pytest.raises(SchemaError, match="flavour"):
        parse_schema(data)


def test_separating_listed_characteristic_needs_an_ordinary_value():
    data = _base()
    data["families"][0]["characteristics"][0]["values"][0]["ordinary"] = False
    with pytest.raises(SchemaError, match="flavour"):
        parse_schema(data)


def test_two_values_cannot_share_a_form():
    data = _base()
    data["families"][0]["characteristics"][0]["values"].append(
        {"key": "vanilla", "forms": ["Natural"]}
    )
    with pytest.raises(SchemaError, match="share the form 'natural'"):
        parse_schema(data)


def test_widened_leaves_are_some_of_the_leaves():
    data = _base()
    flavour = data["families"][0]["characteristics"][0]
    flavour.update(leaves=["yogur", "kefir"], widened=["kefir"])
    assert parse_schema(data).families["yogures"].characteristics[0].widened == ("kefir",)

    flavour["widened"] = ["queso"]
    with pytest.raises(SchemaError, match="widened"):
        parse_schema(data)


def test_ordinary_keys_and_for_leaf():
    data = {
        "version": 1,
        "families": [
            {
                "family": "yogures",
                "characteristics": [
                    {
                        "key": "flavour",
                        "role": "separates",
                        "values": [
                            {"key": "natural", "ordinary": True},
                            {"key": "strawberry"},
                        ],
                    },
                    {
                        "key": "fat",
                        "role": "filter",
                        "plain": "any",
                        "leaves": ["yogur_griego"],
                        "values": [{"key": "whole"}, {"key": "semi"}],
                    },
                ],
            }
        ],
    }
    schema = parse_schema(data)
    family = schema.families["yogures"]
    assert family.characteristic("missing") is None

    flavour = family.characteristic("flavour")
    assert flavour is not None
    assert flavour.ordinary_keys == frozenset({"natural"})

    fat = family.characteristic("fat")
    assert fat is not None
    assert fat.ordinary_keys == frozenset({"whole", "semi"})

    assert [characteristic.key for characteristic in family.for_leaf("yogur_griego")] == [
        "flavour",
        "fat",
    ]
    assert [characteristic.key for characteristic in family.for_leaf("yogur_natural")] == [
        "flavour",
    ]


@pytest.mark.db
def test_schema_from_db_rebuilds_the_dataclasses_from_the_tables(engine):
    data = {
        "version": 4,
        "families": [
            {
                "family": "yogures",
                "characteristics": [
                    {
                        "key": "sabor",
                        "name": "Sabor",
                        "role": "separates",
                        "silent": "natural",
                        "values": [
                            {
                                "key": "natural",
                                "name": "Natural",
                                "forms": ["natural"],
                                "ordinary": True,
                            },
                            {"key": "fresa", "name": "Fresa", "forms": ["fresa", "fresas"]},
                        ],
                    },
                    {
                        "key": "grasa",
                        "role": "filter",
                        "plain": "any",
                        "leaves": ["yogur_griego"],
                        "values": [{"key": "entera"}],
                    },
                ],
            }
        ],
    }
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        try:
            session.execute(
                text(
                    "truncate characteristic, characteristic_value, category "
                    "restart identity cascade"
                )
            )
            root = session.execute(
                text(
                    "insert into category (key, name, level) "
                    "values ('frescos', 'Frescos', 1) returning id"
                )
            ).scalar_one()
            session.execute(
                text(
                    "insert into category (key, name, level, parent_id) "
                    "values ('yogures', 'Yogures', 2, :root)"
                ),
                {"root": root},
            )
            seed_schema(session, parse_schema(data))

            schema = schema_from_db(session)

            assert schema.version == 4
            assert set(schema.families) == {"yogures"}
            family = schema.families["yogures"]
            assert [characteristic.key for characteristic in family.characteristics] == [
                "sabor",
                "grasa",
            ]

            sabor = family.characteristic("sabor")
            assert sabor is not None
            assert (sabor.name, sabor.role, sabor.plain, sabor.leaves, sabor.silent) == (
                "Sabor",
                Role.SEPARATES,
                Plain.LISTED,
                (),
                "natural",
            )
            assert [value.key for value in sabor.values] == ["natural", "fresa"]
            natural = sabor.value("natural")
            assert natural is not None
            assert (natural.name, natural.forms, natural.ordinary) == (
                "Natural",
                ("natural",),
                True,
            )
            fresa = sabor.value("fresa")
            assert fresa is not None
            assert (fresa.name, fresa.forms) == ("Fresa", ("fresa", "fresas"))

            grasa = family.characteristic("grasa")
            assert grasa is not None
            assert (grasa.role, grasa.plain, grasa.leaves, grasa.silent) == (
                Role.FILTER,
                Plain.ANY,
                ("yogur_griego",),
                None,
            )
            assert [value.key for value in grasa.values] == ["entera"]

            assert set(schema_from_db(session, ["yogures"]).families) == {"yogures"}
            assert schema_from_db(session, ["agua"]).families == {}
        finally:
            session.close()
            transaction.rollback()
