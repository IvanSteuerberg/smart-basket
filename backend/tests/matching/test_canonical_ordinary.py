"""Whether a canonical carries only the ordinary values of its family (decision 0031)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from alembic import command
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.matching.canonical_ordinary import OrdinaryReport, refresh_canonical_ordinary
from smart_basket.matching.characteristics import parse_schema, seed_schema

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

#: key, name, level, parent key.
CATEGORIES = (
    ("lacteos", "Lácteos", 1, None),
    ("yogures", "Yogures", 2, "lacteos"),
    ("yogur", "Yogur", 3, "yogures"),
    ("queso", "Queso", 3, "yogures"),
    ("despensa", "Despensa", 1, None),
    ("bebidas", "Bebidas", 2, "despensa"),
    ("agua", "Agua", 3, "bebidas"),
)

#: A tiny schema: `sabor` separates in every leaf, `calibre` is a filter, and `grasa` (listed)
#: and `curacion` (any value) only apply to the cheese leaf.
SCHEMA = {
    "version": 1,
    "families": [
        {
            "family": "yogures",
            "characteristics": [
                {
                    "key": "sabor",
                    "role": "separates",
                    "values": [
                        {"key": "natural", "forms": ["natural"], "ordinary": True},
                        {"key": "fresa", "forms": ["fresa"]},
                        {"key": "chocolate", "forms": ["chocolate"]},
                        {"key": "griego", "forms": ["griego"], "ordinary": True},
                    ],
                },
                {
                    "key": "calibre",
                    "role": "filter",
                    "values": [{"key": "pequeno"}, {"key": "grande"}],
                },
                {
                    "key": "grasa",
                    "role": "separates",
                    "leaves": ["queso"],
                    "values": [{"key": "entera", "ordinary": True}, {"key": "desnatada"}],
                },
                {
                    "key": "curacion",
                    "role": "separates",
                    "plain": "any",
                    "leaves": ["queso"],
                    "values": [{"key": "tierno"}, {"key": "curado"}],
                },
                {
                    "key": "especie",
                    "role": "separates",
                    "plain": "any",
                    "leaves": ["queso"],
                    "values": [{"key": "vaca", "ordinary": True}, {"key": "bufala"}],
                },
            ],
        }
    ],
}


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic taxonomy and schema."""

    session: Session
    chain_id: int
    categories: dict[str, int]
    characteristics: dict[str, int]


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Iterator[World]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        yield _seed(session)
        session.close()
        transaction.rollback()


def _scalar(connection: Connection, sql: str, **params):
    return connection.execute(text(sql), params).scalar_one()


def _seed(session: Session) -> World:
    connection = session.connection()
    connection.execute(
        text(
            "truncate chain, category, canonical_product, chain_product, characteristic, "
            "characteristic_value, product_characteristic restart identity cascade"
        )
    )
    chain_id = _scalar(
        connection, "insert into chain (code, name) values ('mercadona', 'Mercadona') returning id"
    )
    categories: dict[str, int] = {}
    for key, name, level, parent in CATEGORIES:
        categories[key] = _scalar(
            connection,
            "insert into category (key, name, level, parent_id) "
            "values (:key, :name, :level, :parent) returning id",
            key=key,
            name=name,
            level=level,
            parent=categories.get(parent) if parent else None,
        )
    parents = {key: parent for key, _, _, parent in CATEGORIES}
    for key in categories:
        depth = 0
        node: str | None = key
        while node is not None:
            connection.execute(
                text(
                    "insert into category_closure (ancestor_id, descendant_id, depth) "
                    "values (:ancestor, :descendant, :depth)"
                ),
                {"ancestor": categories[node], "descendant": categories[key], "depth": depth},
            )
            node = parents[node]
            depth += 1
    seed_schema(session, parse_schema(SCHEMA))
    characteristics = {
        key: _scalar(
            connection,
            "select id from characteristic where key = :key",
            key=key,
        )
        for key in ("sabor", "calibre", "grasa", "curacion", "especie")
    }
    return World(session, chain_id, categories, characteristics)


def add_canonical(db: World, leaf: str, name: str, variant_key: str = "") -> int:
    return _scalar(
        db.session.connection(),
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "values (:category, :name, :variant, 'ud') returning id",
        category=db.categories[leaf],
        name=name,
        variant=variant_key,
    )


def add_product(db: World, sku: str, canonical_id: int) -> int:
    return _scalar(
        db.session.connection(),
        "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
        "canonical_id, match_method) "
        "values (:chain, :sku, :name, 1, 'ud', :canonical, 'rule') returning id",
        chain=db.chain_id,
        sku=sku,
        name=f"Producto {sku}",
        canonical=canonical_id,
    )


def state(
    db: World,
    product_id: int,
    characteristic: str,
    value: str | None = None,
    status: str = "value",
) -> None:
    """Give a product a characteristic: a value, `not_applicable` or `unknown`."""
    db.session.connection().execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, :value, :status, 'rule', 1)"
        ),
        {
            "product": product_id,
            "characteristic": db.characteristics[characteristic],
            "value": value,
            "status": status,
        },
    )


def natural(db: World, canonical_id: int, sku: str) -> int:
    """A product of the canonical whose flavour is the ordinary one."""
    product_id = add_product(db, sku, canonical_id)
    state(db, product_id, "sabor", "natural")
    return product_id


def verdicts(db: World) -> dict[int, bool | None]:
    return dict(
        db.session.connection()
        .execute(text("select id, ordinary from canonical_product order by id"))
        .all()
    )


def unusual_values(db: World) -> dict[int, list[int] | None]:
    return dict(
        db.session.connection()
        .execute(text("select id, unusual from canonical_product order by id"))
        .all()
    )


def value_id(db: World, characteristic: str, key: str) -> int:
    """The id of one value of the schema, which is what `unusual` stores."""
    return _scalar(
        db.session.connection(),
        "select id from characteristic_value "
        "where characteristic_id = :characteristic and key = :key",
        characteristic=db.characteristics[characteristic],
        key=key,
    )


def test_a_canonical_of_natural_products_is_ordinary(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    natural(db, canonical, "p1")
    natural(db, canonical, "p2")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {canonical: True}


def test_a_canonical_of_a_flavour_is_not_ordinary(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur de fresa", variant_key="sabor:fresa")
    for sku in ("p1", "p2"):
        state(db, add_product(db, sku, canonical), "sabor", "fresa")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(not_ordinary=1)
    assert verdicts(db) == {canonical: False}


def test_a_name_that_says_nothing_of_a_value_is_what_a_bare_line_asks_for(db: World) -> None:
    # A soap whose name gives no scent is the ordinary soap; read, it is not the same as unread.
    silent = add_canonical(db, "yogur", "Yogur sin decir")
    natural(db, silent, "p3")
    state(db, add_product(db, "p4", silent), "sabor", status="unknown")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {silent: True}


def test_one_misread_product_in_five_does_not_change_the_verdict(db: World) -> None:
    plain = add_canonical(db, "yogur", "Yogur natural")
    flavoured = add_canonical(db, "yogur", "Yogur de fresa")
    for n in range(4):
        natural(db, plain, f"n{n}")
        state(db, add_product(db, f"f{n}", flavoured), "sabor", "fresa")
    state(db, add_product(db, "n4", plain), "sabor", "fresa")
    natural(db, flavoured, "f4")
    halved = add_canonical(db, "yogur", "Yogur a medias")
    natural(db, halved, "h1")
    state(db, add_product(db, "h2", halved), "sabor", "fresa")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(ordinary=1, not_ordinary=1, unknown=1)
    assert verdicts(db) == {plain: True, flavoured: False, halved: None}


def test_a_product_nobody_has_read_does_not_change_the_verdict(db: World) -> None:
    # Back on sale after months away, or new tonight: without values it says nothing.
    plain = add_canonical(db, "yogur", "Yogur natural")
    natural(db, plain, "p1")
    add_product(db, "p2", plain)
    flavoured = add_canonical(db, "yogur", "Yogur de fresa")
    state(db, add_product(db, "p3", flavoured), "sabor", "fresa")
    add_product(db, "p4", flavoured)
    unread = add_canonical(db, "yogur", "Yogur sin leer")
    add_product(db, "p5", unread)

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(ordinary=1, not_ordinary=1, unknown=1)
    assert verdicts(db) == {plain: True, flavoured: False, unread: None}


def test_a_product_that_lacks_one_of_its_many_values_leaves_it_unknown(db: World) -> None:
    cheese = add_canonical(db, "queso", "Queso")
    for sku, grasa in (("p1", "entera"), ("p2", None)):
        product = natural(db, cheese, sku)
        state(db, product, "curacion", "tierno")
        if grasa:
            state(db, product, "grasa", grasa)

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(unknown=1)


def test_products_that_disagree_leave_it_unknown(db: World) -> None:
    mixed = add_canonical(db, "yogur", "Yogur mezclado")
    natural(db, mixed, "p1")
    state(db, add_product(db, "p2", mixed), "sabor", "fresa")
    # Natural and `not_applicable` are both ordinary: the verdict is known.
    partly = add_canonical(db, "yogur", "Yogur a medias")
    natural(db, partly, "p3")
    state(db, add_product(db, "p4", partly), "sabor", status="not_applicable")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(ordinary=1, unknown=1)
    assert verdicts(db) == {mixed: None, partly: True}


def test_products_that_carry_only_ordinary_values_agree_on_an_ordinary_canonical(
    db: World,
) -> None:
    # Natural or griego, both are what a bare line means: the mix does not hide the verdict.
    both = add_canonical(db, "yogur", "Yogur natural o griego")
    natural(db, both, "p1")
    state(db, add_product(db, "p2", both), "sabor", "griego")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {both: True}
    assert unusual_values(db) == {both: []}


def test_products_that_all_carry_unusual_values_make_it_not_ordinary(db: World) -> None:
    # Fresa or chocolate, neither is the plain yogurt: mixed, the canonical is still not ordinary.
    flavours = add_canonical(db, "yogur", "Yogur de sabores")
    state(db, add_product(db, "p1", flavours), "sabor", "fresa")
    state(db, add_product(db, "p2", flavours), "sabor", "chocolate")
    # An agreed unusual value settles it even when another characteristic is mixed.
    skimmed_or_not = add_canonical(db, "queso", "Queso de fresa")
    for sku, fat in (("p3", "entera"), ("p4", "desnatada")):
        product = add_product(db, sku, skimmed_or_not)
        state(db, product, "sabor", "fresa")
        state(db, product, "grasa", fat)
    # A product whose value could not be read could be the plain one: that stays unknown.
    incomplete = add_canonical(db, "yogur", "Yogur a medias")
    state(db, add_product(db, "p5", incomplete), "sabor", "fresa")
    state(db, add_product(db, "p6", incomplete), "sabor", status="unknown")

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(not_ordinary=2, unknown=1)
    assert verdicts(db) == {flavours: False, skimmed_or_not: False, incomplete: None}
    # What every product states is still what a line can ask for; two flavours are not one value.
    assert unusual_values(db) == {
        flavours: None,
        skimmed_or_not: [value_id(db, "sabor", "fresa")],
        incomplete: None,
    }


def test_not_applicable_counts_as_ordinary(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur sin sabor")
    for sku in ("p1", "p2"):
        state(db, add_product(db, sku, canonical), "sabor", status="not_applicable")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {canonical: True}


def test_a_filter_value_does_not_change_the_verdict(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    state(db, natural(db, canonical, "p1"), "calibre", "pequeno")
    state(db, natural(db, canonical, "p2"), "calibre", "grande")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {canonical: True}


def test_a_characteristic_of_another_leaf_is_ignored(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    natural(db, canonical, "p1")

    # `grasa` and `curacion` are restricted to the cheese leaf, so their missing rows say nothing.
    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {canonical: True}


def test_a_characteristic_restricted_to_its_leaf_holds_any_value_when_plain_is_any(
    db: World,
) -> None:
    any_value = add_canonical(db, "queso", "Queso tierno")
    product = add_product(db, "q1", any_value)
    state(db, product, "sabor", "natural")
    state(db, product, "grasa", "entera")
    state(db, product, "curacion", "tierno")
    skimmed = add_canonical(db, "queso", "Queso desnatado")
    product = add_product(db, "q2", skimmed)
    state(db, product, "sabor", "natural")
    state(db, product, "grasa", "desnatada")
    state(db, product, "curacion", "tierno")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1, not_ordinary=1)
    assert verdicts(db) == {any_value: True, skimmed: False}


def test_a_characteristic_that_only_reached_the_leaf_by_consolidation_is_ignored(
    db: World,
) -> None:
    # `grasa` came to the cheese leaf with leaves that joined it (decision 0036): what the leaf
    # already held keeps its verdict.
    canonical = add_canonical(db, "queso", "Queso desnatado")
    product = add_product(db, "q1", canonical)
    state(db, product, "sabor", "natural")
    state(db, product, "grasa", "desnatada")
    state(db, product, "curacion", "tierno")
    refresh_canonical_ordinary(db.session)
    assert verdicts(db) == {canonical: False}

    db.session.connection().execute(
        text("update characteristic set widened_keys = '{queso}' where key = 'grasa'")
    )
    refresh_canonical_ordinary(db.session)

    assert verdicts(db) == {canonical: True}
    assert unusual_values(db) == {canonical: []}


def test_a_canonical_of_a_family_without_schema_is_unknown(db: World) -> None:
    canonical = add_canonical(db, "agua", "Agua mineral")
    add_product(db, "a1", canonical)

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(unknown=1)
    assert verdicts(db) == {canonical: None}


def test_canonical_ids_limit_what_is_written(db: World) -> None:
    ordinary = add_canonical(db, "yogur", "Yogur natural")
    natural(db, ordinary, "p1")
    flavoured = add_canonical(db, "yogur", "Yogur de fresa")
    state(db, add_product(db, "p2", flavoured), "sabor", "fresa")

    report = refresh_canonical_ordinary(db.session, [ordinary])

    assert report == OrdinaryReport(ordinary=1)
    assert verdicts(db) == {ordinary: True, flavoured: None}


def test_an_inactive_product_does_not_count(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    natural(db, canonical, "p1")
    gone = add_product(db, "p2", canonical)
    state(db, gone, "sabor", "fresa")
    db.session.connection().execute(
        text("update chain_product set is_active = false where id = :id"), {"id": gone}
    )

    refresh_canonical_ordinary(db.session)

    assert verdicts(db) == {canonical: True}


def test_a_full_run_clears_the_verdict_of_a_canonical_without_active_products(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    product = natural(db, canonical, "p1")
    refresh_canonical_ordinary(db.session)
    db.session.connection().execute(
        text("update chain_product set is_active = false where id = :id"), {"id": product}
    )

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(unknown=1)
    assert verdicts(db) == {canonical: None}


def test_a_non_ordinary_agreed_value_is_written_as_unusual(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur de fresa", variant_key="sabor:fresa")
    for sku in ("p1", "p2"):
        state(db, add_product(db, sku, canonical), "sabor", "fresa")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(not_ordinary=1)
    assert verdicts(db) == {canonical: False}
    assert unusual_values(db) == {canonical: [value_id(db, "sabor", "fresa")]}


def test_an_ordinary_canonical_has_no_unusual_value(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur natural")
    natural(db, canonical, "p1")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1)
    assert unusual_values(db) == {canonical: []}


def test_a_mixed_or_incomplete_canonical_has_no_unusual_value(db: World) -> None:
    mixed = add_canonical(db, "yogur", "Yogur mezclado")
    natural(db, mixed, "p1")
    state(db, add_product(db, "p2", mixed), "sabor", "fresa")
    without_row = add_canonical(db, "yogur", "Yogur sin dato")
    add_product(db, "p4", without_row)

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(unknown=2)
    assert verdicts(db) == {mixed: None, without_row: None}
    assert unusual_values(db) == {mixed: None, without_row: None}


def test_a_characteristic_that_accepts_any_does_not_block_the_agreement(db: World) -> None:
    # Tierno and curado under one canonical: a bare line takes either, the flavour decides.
    both = add_canonical(db, "queso", "Queso de fresa")
    for sku, ripening in (("q1", "tierno"), ("q2", "curado")):
        product = add_product(db, sku, both)
        state(db, product, "sabor", "fresa")
        state(db, product, "grasa", "entera")
        state(db, product, "curacion", ripening)

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(not_ordinary=1)
    assert unusual_values(db) == {both: [value_id(db, "sabor", "fresa")]}


def test_a_value_of_a_characteristic_that_accepts_any_is_never_unusual(db: World) -> None:
    # `curacion` reads every value a bare line accepts, so none of them singles out a canonical.
    tierno = add_canonical(db, "queso", "Queso tierno")
    product = add_product(db, "q1", tierno)
    state(db, product, "sabor", "natural")
    state(db, product, "grasa", "entera")
    state(db, product, "curacion", "tierno")
    skimmed = add_canonical(db, "queso", "Queso desnatado")
    product = add_product(db, "q2", skimmed)
    state(db, product, "sabor", "natural")
    state(db, product, "grasa", "desnatada")
    state(db, product, "curacion", "tierno")

    assert refresh_canonical_ordinary(db.session) == OrdinaryReport(ordinary=1, not_ordinary=1)
    assert unusual_values(db) == {tierno: [], skimmed: [value_id(db, "grasa", "desnatada")]}


def test_a_full_run_clears_the_unusual_values_of_a_canonical_out_of_scope(db: World) -> None:
    canonical = add_canonical(db, "yogur", "Yogur de fresa")
    product = add_product(db, "p1", canonical)
    state(db, product, "sabor", "fresa")
    refresh_canonical_ordinary(db.session)
    db.session.connection().execute(
        text("update chain_product set is_active = false where id = :id"), {"id": product}
    )

    report = refresh_canonical_ordinary(db.session)

    assert report == OrdinaryReport(unknown=1)
    assert unusual_values(db) == {canonical: None}


def test_another_value_than_the_common_one_makes_it_particular_but_not_unusual(db: World) -> None:
    # A bare line takes any species, and cow is the common one; no curing is.
    marks = {}
    for species, curing in (("vaca", "curado"), ("bufala", "tierno")):
        cheese = add_canonical(db, "queso", f"Queso de {species}")
        product = add_product(db, f"queso-{species}", cheese)
        for key, value in (
            ("sabor", "natural"),
            ("grasa", "entera"),
            ("curacion", curing),
            ("especie", species),
        ):
            state(db, product, key, value)
        marks[cheese] = species == "bufala"

    refresh_canonical_ordinary(db.session)

    assert set(verdicts(db).values()) == {True}
    rows = db.session.execute(text("select id, particular from canonical_product")).all()
    assert {row.id: row.particular for row in rows} == marks
