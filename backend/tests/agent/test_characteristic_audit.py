"""Audit of mixed and duplicate canonicals and the regroup they imply (decision 0031 E3a).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
pgvector and pg_trgm. Names are synthetic.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import characteristic_audit
from smart_basket.agent.catalog_regroup import load_grouping, plan_regroup
from smart_basket.agent.characteristic_audit import audit, grouping, signatures
from smart_basket.agent.characteristic_review import apply_corrections, undo_corrections
from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic catalog."""

    session: Session
    chain_id: int
    family_id: int
    leaf_id: int
    griego_id: int
    sabor_id: int
    calibre_id: int


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> World:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


def add_canonical(
    world: World,
    name: str,
    *,
    variant_key: str = "",
    leaf_id: int | None = None,
    base_unit: str = "ud",
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:category, :name, :variant, :unit) returning id"
        ),
        {
            "category": leaf_id or world.leaf_id,
            "name": name,
            "variant": variant_key,
            "unit": base_unit,
        },
    ).scalar_one()


def add_product(world: World, sku: str, *, canonical_id: int, is_active: bool = True) -> int:
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, canonical_id, match_method, base_quantity, "
            "   base_unit, is_active) "
            "values (:chain, :sku, :name, :canonical, 'rule', 1, 'ud', :active) returning id"
        ),
        {
            "chain": world.chain_id,
            "sku": sku,
            "name": sku,
            "canonical": canonical_id,
            "active": is_active,
        },
    ).scalar_one()


def set_value(
    world: World,
    product_id: int,
    characteristic_id: int,
    value_key: str | None = None,
    *,
    status: str = "value",
) -> None:
    world.session.execute(
        text(
            "insert into product_characteristic "
            "  (chain_product_id, characteristic_id, value_key, status, source, models, "
            "   schema_version) "
            "values (:product, :characteristic, :value, :status, 'rule', '{}', 1)"
        ),
        {
            "product": product_id,
            "characteristic": characteristic_id,
            "value": value_key,
            "status": status,
        },
    )


def _add_category(
    session: Session,
    key: str,
    name: str,
    *,
    level: int,
    parent_id: int | None,
    base_unit: str | None,
) -> int:
    return session.execute(
        text(
            "insert into category (key, name, level, parent_id, base_unit) "
            "values (:key, :name, :level, :parent, :unit) returning id"
        ),
        {"key": key, "name": name, "level": level, "parent": parent_id, "unit": base_unit},
    ).scalar_one()


def _closure(session: Session, ancestor_id: int, descendant_id: int | None = None) -> None:
    descendant = descendant_id or ancestor_id
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "values (:ancestor, :descendant, :depth)"
        ),
        {
            "ancestor": ancestor_id,
            "descendant": descendant,
            "depth": 0 if ancestor_id == descendant else 1,
        },
    )


def _add_characteristic(
    session: Session,
    family_id: int,
    key: str,
    name: str,
    role: str,
    values: list[tuple[str, str, bool]],
    *,
    position: int,
) -> int:
    characteristic_id = session.execute(
        text(
            "insert into characteristic "
            "  (family_category_id, key, name, role, plain, leaf_keys, position, schema_version) "
            "values (:family, :key, :name, :role, 'listed', '{}', :position, 1) returning id"
        ),
        {"family": family_id, "key": key, "name": name, "role": role, "position": position},
    ).scalar_one()
    for value_position, (value_key, value_name, ordinary) in enumerate(values):
        session.execute(
            text(
                "insert into characteristic_value "
                "  (characteristic_id, key, name, forms, ordinary, position) "
                "values (:characteristic, :key, :name, :forms, :ordinary, :position)"
            ),
            {
                "characteristic": characteristic_id,
                "key": value_key,
                "name": value_name,
                "forms": [value_key],
                "ordinary": ordinary,
                "position": value_position,
            },
        )
    return characteristic_id


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate product_characteristic, characteristic_value, characteristic, "
            "canonical_category_link, canonical_regroup_move, canonical_regroup_canonical, "
            "canonical_regroup, canonical_merge, canonical_split, variant_attribute, agent_step, "
            "agent_run, price_history, price_current, chain_product_zone, chain_product, "
            "canonical_product, category_closure, category, chain_category, zone, chain "
            "restart identity cascade"
        )
    )
    chain_id = session.execute(
        text("insert into chain (code, name) values ('mercadona', 'Mercadona') returning id")
    ).scalar_one()
    family_id = _add_category(
        session, "yogures", "Yogures", level=2, parent_id=None, base_unit=None
    )
    leaf_id = _add_category(
        session, "yogur_natural", "Yogur natural", level=3, parent_id=family_id, base_unit="ud"
    )
    griego_id = _add_category(
        session, "yogur_griego", "Yogur griego", level=3, parent_id=family_id, base_unit="ud"
    )
    _closure(session, family_id)
    _closure(session, leaf_id)
    _closure(session, griego_id)
    _closure(session, family_id, leaf_id)
    _closure(session, family_id, griego_id)
    sabor_id = _add_characteristic(
        session,
        family_id,
        "sabor",
        "Sabor",
        "separates",
        [("natural", "Natural", True), ("fresa", "Fresa", False)],
        position=0,
    )
    calibre_id = _add_characteristic(
        session,
        family_id,
        "calibre",
        "Calibre",
        "filter",
        [("pequeno", "Pequeño", False), ("grande", "Grande", False)],
        position=1,
    )
    return World(
        session=session,
        chain_id=chain_id,
        family_id=family_id,
        leaf_id=leaf_id,
        griego_id=griego_id,
        sabor_id=sabor_id,
        calibre_id=calibre_id,
    )


def test_a_mixed_canonical_splits_by_value_keeping_the_larger_in_the_card(db: World) -> None:
    card = add_canonical(db, "Yogur natural")
    naturals = [add_product(db, f"n{index}", canonical_id=card) for index in range(3)]
    fresa = add_product(db, "f1", canonical_id=card)
    for product in naturals:
        set_value(db, product, db.sabor_id, "natural")
    set_value(db, fresa, db.sabor_id, "fresa")

    [signature] = signatures(db.session)

    assert signature.complete is True
    assert signature.mixed == {"sabor": {"natural": naturals, "fresa": [fresa]}}
    assert signature.values == {}
    assert signature.ordinary is False

    report = audit(db.session)
    assert [item.canonical_id for item in report.mixed] == [card]

    payload = grouping(db.session, report)

    assert len(payload["groups"]) == 2
    kept = next(group for group in payload["groups"] if "keep_canonical_id" in group)
    assert kept["keep_canonical_id"] == card
    assert kept["product_ids"] == naturals
    assert kept["name"] == "Yogur natural"
    other = next(group for group in payload["groups"] if "keep_canonical_id" not in group)
    assert other["product_ids"] == [fresa]
    assert other["name"] == "Yogur natural (Fresa)"
    assert payload["names_to_review"] == ["Yogur natural (Fresa)"]


def test_two_equal_canonicals_are_one_duplicate_group_kept_in_the_larger(db: World) -> None:
    small = add_canonical(db, "Yogur natural", variant_key="small")
    large = add_canonical(db, "Yogur natural", variant_key="large")
    small_product = add_product(db, "s1", canonical_id=small)
    large_products = [add_product(db, f"l{index}", canonical_id=large) for index in range(2)]
    for product in [small_product, *large_products]:
        set_value(db, product, db.sabor_id, "natural")

    report = audit(db.session)

    assert report.mixed == ()
    assert len(report.duplicate_groups) == 1
    group = report.duplicate_groups[0]
    assert group.canonical_ids == (small, large)
    assert group.values == {"sabor": "natural"}

    payload = grouping(db.session, report)

    assert len(payload["groups"]) == 1
    [entry] = payload["groups"]
    assert entry["keep_canonical_id"] == large
    assert entry["product_ids"] == sorted([small_product, *large_products])
    assert entry["name"] == "Yogur natural"


def test_a_filter_never_makes_a_canonical_mixed_or_two_canonicals_different(db: World) -> None:
    first = add_canonical(db, "Yogur natural", variant_key="a")
    second = add_canonical(db, "Yogur natural", variant_key="b")
    first_product = add_product(db, "p1", canonical_id=first)
    second_product = add_product(db, "p2", canonical_id=second)
    set_value(db, first_product, db.sabor_id, "natural")
    set_value(db, second_product, db.sabor_id, "natural")
    set_value(db, first_product, db.calibre_id, "pequeno")
    set_value(db, second_product, db.calibre_id, "grande")

    by_id = {signature.canonical_id: signature for signature in signatures(db.session)}

    assert by_id[first].mixed == {}
    assert by_id[second].mixed == {}
    assert by_id[first].complete is True
    assert by_id[second].complete is True
    assert by_id[first].values == {"sabor": "natural"}

    report = audit(db.session)

    assert report.mixed == ()
    assert len(report.duplicate_groups) == 1
    assert report.duplicate_groups[0].canonical_ids == (first, second)


def test_a_product_without_value_makes_the_canonical_incomplete_and_is_not_fixed(
    db: World,
) -> None:
    incomplete = add_canonical(db, "Yogur natural", variant_key="incomplete")
    first = add_product(db, "p1", canonical_id=incomplete)
    second = add_product(db, "p2", canonical_id=incomplete)
    set_value(db, first, db.sabor_id, "natural")
    set_value(db, second, db.sabor_id, status="unknown")

    clean = add_canonical(db, "Yogur natural", variant_key="clean")
    third = add_product(db, "p3", canonical_id=clean)
    set_value(db, third, db.sabor_id, "natural")

    signature = {item.canonical_id: item for item in signatures(db.session)}[incomplete]

    assert signature.complete is False
    assert signature.unknown == ("sabor",)
    assert signature.ordinary is None
    assert signature.values == {}
    assert signature.mixed == {}

    report = audit(db.session)

    assert [item.canonical_id for item in report.incomplete] == [incomplete]
    assert report.duplicate_groups == ()
    assert grouping(db.session, report)["groups"] == []

    mixed_unknown = add_canonical(db, "Yogur natural", variant_key="mixed")
    q1 = add_product(db, "q1", canonical_id=mixed_unknown)
    q2 = add_product(db, "q2", canonical_id=mixed_unknown)
    q3 = add_product(db, "q3", canonical_id=mixed_unknown)
    set_value(db, q1, db.sabor_id, "natural")
    set_value(db, q2, db.sabor_id, "fresa")
    set_value(db, q3, db.sabor_id, status="unknown")

    report = audit(db.session)

    assert {item.canonical_id for item in report.mixed} == {mixed_unknown}
    assert {item.canonical_id for item in report.incomplete} == {incomplete, mixed_unknown}
    assert grouping(db.session, report)["groups"] == []


def test_ordinary_is_true_only_when_every_separating_value_is_ordinary_or_not_applicable(
    db: World,
) -> None:
    natural = add_canonical(db, "Natural", variant_key="natural")
    fresa = add_canonical(db, "Fresa", variant_key="fresa")
    not_applicable = add_canonical(db, "Sin sabor", variant_key="none")
    natural_product = add_product(db, "pn", canonical_id=natural)
    fresa_product = add_product(db, "pf", canonical_id=fresa)
    none_product = add_product(db, "pna", canonical_id=not_applicable)
    set_value(db, natural_product, db.sabor_id, "natural")
    set_value(db, fresa_product, db.sabor_id, "fresa")
    set_value(db, none_product, db.sabor_id, status="not_applicable")

    by_id = {signature.canonical_id: signature for signature in signatures(db.session)}

    assert by_id[natural].ordinary is True
    assert by_id[fresa].ordinary is False
    assert by_id[not_applicable].ordinary is True
    assert by_id[not_applicable].values == {"sabor": None}
    assert by_id[not_applicable].complete is True


def test_two_all_not_applicable_canonicals_are_not_duplicates(db: World) -> None:
    first = add_canonical(db, "Yogur natural", variant_key="a")
    second = add_canonical(db, "Yogur natural", variant_key="b")
    first_product = add_product(db, "p1", canonical_id=first)
    second_product = add_product(db, "p2", canonical_id=second)
    set_value(db, first_product, db.sabor_id, status="not_applicable")
    set_value(db, second_product, db.sabor_id, status="not_applicable")

    by_id = {signature.canonical_id: signature for signature in signatures(db.session)}

    assert by_id[first].values == {"sabor": None}
    assert by_id[second].values == {"sabor": None}

    report = audit(db.session)

    # Every value being `not_applicable` carries no identity: these are never merged.
    assert report.duplicate_groups == ()
    assert grouping(db.session, report)["groups"] == []


def test_a_mixed_canonical_with_an_accepted_link_is_reported_but_never_split(db: World) -> None:
    card = add_canonical(db, "Yogur natural")
    naturals = [add_product(db, f"n{index}", canonical_id=card) for index in range(2)]
    fresa = add_product(db, "f1", canonical_id=card)
    for product in naturals:
        set_value(db, product, db.sabor_id, "natural")
    set_value(db, fresa, db.sabor_id, "fresa")
    db.session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source) "
            "values (:canonical, :leaf, true, 'author')"
        ),
        {"canonical": card, "leaf": db.griego_id},
    )

    report = audit(db.session)

    assert report.mixed == ()
    assert [(item.canonical_id, item.linked_leaf_id) for item in report.siblings] == [
        (card, db.griego_id)
    ]
    assert grouping(db.session, report)["groups"] == []


def test_a_link_to_another_family_keeps_the_canonical_out_of_merge_and_split(db: World) -> None:
    other_family = _add_category(
        db.session, "quesos", "Quesos", level=2, parent_id=None, base_unit=None
    )
    other_leaf = _add_category(
        db.session, "queso_curado", "Queso curado", level=3, parent_id=other_family, base_unit="ud"
    )
    _closure(db.session, other_family)
    _closure(db.session, other_leaf)
    _closure(db.session, other_family, other_leaf)

    first = add_canonical(db, "Yogur natural", variant_key="a")
    second = add_canonical(db, "Yogur natural", variant_key="b")
    first_product = add_product(db, "p1", canonical_id=first)
    second_product = add_product(db, "p2", canonical_id=second)
    set_value(db, first_product, db.sabor_id, "natural")
    set_value(db, second_product, db.sabor_id, "natural")
    db.session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source) "
            "values (:canonical, :leaf, true, 'author')"
        ),
        {"canonical": first, "leaf": other_leaf},
    )

    report = audit(db.session)

    assert [(item.canonical_id, item.linked_leaf_id) for item in report.linked] == [
        (first, other_leaf)
    ]
    assert report.siblings == ()
    assert report.duplicate_groups == ()
    assert grouping(db.session, report)["groups"] == []

    mixed = add_canonical(db, "Yogur de sabores", variant_key="mixed")
    naturals = [add_product(db, f"m{index}", canonical_id=mixed) for index in range(2)]
    fresa = add_product(db, "mf", canonical_id=mixed)
    for product in naturals:
        set_value(db, product, db.sabor_id, "natural")
    set_value(db, fresa, db.sabor_id, "fresa")
    db.session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source) "
            "values (:canonical, :leaf, true, 'author')"
        ),
        {"canonical": mixed, "leaf": other_leaf},
    )

    report = audit(db.session)

    assert report.mixed == ()
    assert grouping(db.session, report)["groups"] == []


def test_a_split_part_equal_to_an_existing_canonical_is_listed_apart(db: World) -> None:
    mixed = add_canonical(db, "Yogur de sabores", variant_key="mixed")
    naturals = [add_product(db, f"m{index}", canonical_id=mixed) for index in range(2)]
    fresa = add_product(db, "mf", canonical_id=mixed)
    for product in naturals:
        set_value(db, product, db.sabor_id, "natural")
    set_value(db, fresa, db.sabor_id, "fresa")
    existing = add_canonical(db, "Yogur natural", variant_key="natural")
    existing_product = add_product(db, "pn", canonical_id=existing)
    set_value(db, existing_product, db.sabor_id, "natural")

    report = audit(db.session)
    payload = grouping(db.session, report)

    assert [entry["existing_canonical_id"] for entry in payload["split_duplicates"]] == [existing]
    [entry] = payload["split_duplicates"]
    assert entry["canonical_id"] == mixed
    assert entry["values"] == {"sabor": "natural"}
    # The part is still split out here; the next audit pass merges it with the canonical.
    assert len(payload["groups"]) == 2
    assert grouping(db.session, audit(db.session)) == payload


def test_a_canonical_listed_under_a_sibling_leaf_is_reported_apart(db: World) -> None:
    card = add_canonical(db, "Yogur natural")
    first = add_product(db, "p1", canonical_id=card)
    set_value(db, first, db.sabor_id, "natural")
    other = add_canonical(db, "Yogur natural", variant_key="other")
    second = add_product(db, "p2", canonical_id=other)
    set_value(db, second, db.sabor_id, "natural")
    db.session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source) "
            "values (:canonical, :leaf, true, 'author')"
        ),
        {"canonical": card, "leaf": db.griego_id},
    )

    report = audit(db.session)

    assert [(item.canonical_id, item.linked_leaf_id) for item in report.siblings] == [
        (card, db.griego_id)
    ]
    # A sibling-listed canonical is never merged automatically.
    assert report.duplicate_groups == ()


def test_the_grouping_json_passes_load_grouping_and_planning(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = add_canonical(db, "Yogur natural", variant_key="small")
    large = add_canonical(db, "Yogur natural", variant_key="large")
    small_product = add_product(db, "s1", canonical_id=small)
    large_products = [add_product(db, f"l{index}", canonical_id=large) for index in range(2)]
    for product in [small_product, *large_products]:
        set_value(db, product, db.sabor_id, "natural")

    mixed = add_canonical(db, "Yogur de sabores", variant_key="mixed")
    naturals = [add_product(db, f"m{index}", canonical_id=mixed) for index in range(2)]
    fresa = add_product(db, "mf", canonical_id=mixed)
    for product in naturals:
        set_value(db, product, db.sabor_id, "natural")
    set_value(db, fresa, db.sabor_id, "fresa")

    out = tmp_path / "grouping.json"
    monkeypatch.setattr(
        characteristic_audit, "session_scope", lambda: contextlib.nullcontext(db.session)
    )

    assert characteristic_audit.main(["grouping", "--out", str(out)]) == 0

    groups = load_grouping(out)
    assert len(groups) == 3
    plan = plan_regroup(db.session, groups)
    assert plan.rejected == ()
    assert len(plan.groups) == 3
    assert db.session.execute(text("select count(*) from canonical_regroup")).scalar_one() == 0
    rows = db.session.execute(
        text("select id, canonical_id from chain_product where id = any(:ids)"),
        {"ids": [small_product, *large_products, *naturals, fresa]},
    ).all()
    still = {row.id: row.canonical_id for row in rows}
    assert still[small_product] == small
    assert still[naturals[0]] == mixed
    assert still[fresa] == mixed


# --- Corrections of a reviewer (characteristic_review) ------------------------------------------


def _held(db: World, product: int, characteristic: int) -> tuple[str, str | None, str]:
    return tuple(
        db.session.execute(
            text(
                "select status, value_key, source from product_characteristic "
                "where chain_product_id = :product and characteristic_id = :characteristic"
            ),
            {"product": product, "characteristic": characteristic},
        ).one()
    )


def test_a_review_corrects_what_holds_and_can_be_taken_back(db: World) -> None:
    card = add_canonical(db, "Yogur natural")
    strawberry, plain, brush, odd = (
        add_product(db, sku, canonical_id=card) for sku in ("f1", "n1", "b1", "o1")
    )
    db.session.execute(text("update characteristic set silent = 'natural' where key = 'sabor'"))
    set_value(db, strawberry, db.sabor_id, "natural")
    set_value(db, plain, db.sabor_id, "natural")
    set_value(db, brush, db.calibre_id, "grande")
    set_value(db, odd, db.sabor_id, "fresa")

    report = apply_corrections(
        db.session,
        [
            {"id": strawberry, "c": "sabor", "v": "fresa"},
            {"id": plain, "c": "sabor", "v": "natural"},
            {"id": plain, "c": "sabor_raro", "v": "fresa"},
            {"id": brush, "c": "calibre", "v": "no_aplica"},
            {"id": odd, "c": "sabor", "v": "desconocido"},
            {"id": odd, "c": "calibre", "v": "grande"},
        ],
        "reviewer",
    )

    assert (report.corrected, report.unchanged) == (3, 1)
    assert sum(report.refused.values()) == 2
    assert _held(db, strawberry, db.sabor_id) == ("value", "fresa", "tiebreak")
    assert _held(db, brush, db.calibre_id) == ("not_applicable", None, "tiebreak")
    # False, and the true one is not known: what a name that says nothing holds.
    assert _held(db, odd, db.sabor_id) == ("value", "natural", "tiebreak")

    assert undo_corrections(db.session, report.before) == 3
    assert _held(db, strawberry, db.sabor_id) == ("value", "natural", "rule")
    assert _held(db, brush, db.calibre_id) == ("value", "grande", "rule")


def test_a_review_refuses_a_value_out_of_the_list(db: World) -> None:
    product = add_product(db, "f1", canonical_id=add_canonical(db, "Yogur"))
    set_value(db, product, db.sabor_id, "natural")
    set_value(db, product, db.calibre_id, "grande")
    report = apply_corrections(
        db.session,
        [
            {"id": product, "c": "sabor", "v": "limón"},
            {"id": product, "c": "calibre", "v": "desconocido"},
        ],
        "reviewer",
    )
    assert report.refused == {"not a value of its list": 1}
    # Without a silent value the family has nothing to put in its place.
    assert _held(db, product, db.calibre_id) == ("unknown", None, "tiebreak")
