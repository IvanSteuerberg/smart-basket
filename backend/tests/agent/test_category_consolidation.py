"""Reversible consolidation of a family's leaves into disjoint article types (decision 0036).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL. The
family, its leaves, characteristics, canonicals and products are synthetic, under keys no seed
uses, so the tests leave the rest of the database alone.

The synthetic family «cons_quesos» has a type that receives the cheeses (`cons_queso`), two leaves
that cross axes (`cons_queso_gouda`, `cons_queso_lonchas`), a leaf kept as a type (`cons_tabla`)
and an empty leaf the table needs not name (`cons_vacia`).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import catalog_cli
from smart_basket.agent.catalog_entry import load_index
from smart_basket.agent.category_consolidation import (
    ConsolidationMapping,
    apply_consolidation,
    parse_mapping,
    plan_consolidation,
    undo_consolidation,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.canonical_ordinary import refresh_canonical_ordinary
from smart_basket.recommender.catalog import (
    CategoryInfo,
    _carries,
    _implied,
    _meant,
    _with_own_values,
    load_categories,
)
from smart_basket.vocabulary.build import _WEIGHT_SQL

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

ENTRY_RUN = UUID("01900000-0000-7000-8000-000000000001")

TABLE: dict[str, Any] = {
    "family": "cons_quesos",
    "leaves": [
        {"old": "cons_queso_gouda", "new": "cons_queso", "implied": {"variedad": "gouda"}},
        {"old": "cons_queso_lonchas", "new": "cons_queso", "implied": {"presentacion": "lonchas"}},
        {"old": "cons_tabla", "new": "cons_tabla"},
    ],
}


@dataclass
class World:
    session: Session
    categories: dict[str, int]
    characteristics: dict[str, int]
    canonicals: dict[str, int]
    products: dict[str, int]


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
        yield _seed(session)
        session.close()
        transaction.rollback()


def mapping(**changes: Any) -> ConsolidationMapping:
    return parse_mapping({**TABLE, **changes})


def apply(world: World, table: ConsolidationMapping | None = None) -> int:
    plan = plan_consolidation(world.session, table or mapping())
    result = apply_consolidation(world.session, plan, source="fixture", run_id=None, dry_run=False)
    assert result.consolidation_id is not None
    return result.consolidation_id


def canonical(world: World, name: str) -> Any:
    return world.session.execute(
        text(
            "select id, category_id, name, variant_key, merged_into, facets "
            "from canonical_product where id = :id"
        ),
        {"id": world.canonicals[name]},
    ).one()


def value(world: World, product: str, characteristic: str) -> Any:
    return world.session.execute(
        text(
            "select status, value_key, source, models, schema_version, entry_run_id, "
            "  consolidation_id "
            "from product_characteristic "
            "where chain_product_id = :product and characteristic_id = :characteristic"
        ),
        {
            "product": world.products[product],
            "characteristic": world.characteristics[characteristic],
        },
    ).one_or_none()


def snapshot(world: World) -> dict[str, list[tuple[Any, ...]]]:
    """Everything a consolidation may change, apart from the derived facets and verdicts."""
    canonical_ids = sorted(world.canonicals.values())
    product_ids = sorted(world.products.values())
    session = world.session
    return {
        "canonicals": [
            tuple(row)
            for row in session.execute(
                text(
                    "select id, category_id, name, variant_key, merged_into "
                    "from canonical_product where id = any(:ids) order by id"
                ),
                {"ids": canonical_ids},
            )
        ],
        "values": [
            tuple(row)
            for row in session.execute(
                text(
                    "select chain_product_id, characteristic_id, status, value_key, source, "
                    "  models, schema_version, entry_run_id, created_at, consolidation_id "
                    "from product_characteristic where chain_product_id = any(:ids) "
                    "order by chain_product_id, characteristic_id"
                ),
                {"ids": product_ids},
            )
        ],
        "links": [
            tuple(row)
            for row in session.execute(
                text(
                    "select canonical_id, category_id, accepted, source, model, batch, created_at "
                    "from canonical_category_link where canonical_id = any(:ids) "
                    "order by canonical_id, category_id"
                ),
                {"ids": canonical_ids},
            )
        ],
    }


def test_the_plan_moves_renames_writes_and_reports(db: World) -> None:
    plan = plan_consolidation(db.session, mapping())
    c = db.canonicals
    p = db.products
    gouda = db.categories["cons_queso_gouda"]
    lonchas = db.categories["cons_queso_lonchas"]

    assert plan.errors == ()
    assert sorted(plan.moved) == sorted([c["A"], c["B"], c["C"], c["R"]])
    # The retired «Queso gouda» of the sliced leaf would meet the live one in the new type.
    assert plan.renamed == (c["R"],)
    assert {
        (w.product_id, w.characteristic_id, w.value_key, w.via_category_id) for w in plan.writes
    } == {
        (p["p1"], db.characteristics["variedad"], "gouda", gouda),
        (p["p2"], db.characteristics["variedad"], "gouda", gouda),
        (p["p5"], db.characteristics["variedad"], "gouda", gouda),
        # Gouda slices were linked to the sliced-cheese leaf: they inherit its value.
        (p["p5"], db.characteristics["presentacion"], "lonchas", lonchas),
    }
    assert {w.product_id: w.prior is not None for w in plan.writes if w.product_id != p["p5"]} == {
        p["p1"]: False,
        p["p2"]: True,
    }
    assert plan.already == 1
    assert {
        (x.product_id, x.characteristic, x.implied, x.existing, x.via) for x in plan.conflicts
    } == {
        (p["p4"], "variedad", "gouda", "edam", "cons_queso_gouda"),
        (p["p6"], "presentacion", "lonchas", "not_applicable", "cons_queso_lonchas"),
    }
    assert {(link.canonical_id, link.category_id) for link in plan.links} == {
        (c["B"], lonchas),
        (c["T"], lonchas),
    }
    assert plan.cross_links == ((c["B"], "cons_tabla"),)
    assert plan.same_values == ()
    assert plan.disagreements == ()


def test_apply_moves_the_canonicals_writes_the_values_and_removes_the_links(db: World) -> None:
    consolidation_id = apply(db)
    queso = db.categories["cons_queso"]

    assert canonical(db, "A").category_id == queso
    assert canonical(db, "B").category_id == queso
    assert canonical(db, "C").category_id == queso
    assert canonical(db, "R").category_id == queso
    assert canonical(db, "R").variant_key == f"consolidated:{db.canonicals['R']}"
    assert canonical(db, "T").category_id == db.categories["cons_tabla"]

    written = value(db, "p2", "variedad")
    assert (written.status, written.value_key, written.source) == (
        "value",
        "gouda",
        "leaf_migration",
    )
    assert written.consolidation_id == consolidation_id
    assert written.entry_run_id is None
    assert value(db, "p5", "presentacion").value_key == "lonchas"
    # Conflicts and values already stated are never overwritten.
    assert (value(db, "p3", "variedad").source, value(db, "p3", "variedad").value_key) == (
        "rule",
        "gouda",
    )
    assert value(db, "p4", "variedad").value_key == "edam"
    assert value(db, "p6", "presentacion").status == "not_applicable"

    links = snapshot(db)["links"]
    assert [(row[0], row[1]) for row in links] == [
        (db.canonicals["B"], db.categories["cons_tabla"])
    ]
    # The facets follow the values the products now hold.
    assert canonical(db, "A").facets == {"variedad": ["edam", "gouda"]}

    leaves = db.session.execute(
        text(
            "select old_category_id, new_category_id, implied_values "
            "from category_consolidation_leaf where consolidation_id = :id order by old_category_id"
        ),
        {"id": consolidation_id},
    ).all()
    assert [(row.old_category_id, row.new_category_id, row.implied_values) for row in leaves] == [
        (db.categories["cons_queso_gouda"], queso, {"variedad": "gouda"}),
        (db.categories["cons_queso_lonchas"], queso, {"presentacion": "lonchas"}),
    ]


def test_undo_puts_the_family_back_exactly(db: World) -> None:
    before = snapshot(db)
    consolidation_id = apply(db)
    assert snapshot(db) != before

    result = undo_consolidation(db.session, consolidation_id)

    assert snapshot(db) == before
    assert result.canonicals_restored == 4
    assert result.values_restored == 4
    assert result.values_kept == 0
    assert result.links_restored == 2
    undone = db.session.execute(
        text("select undone_at from category_consolidation where id = :id"),
        {"id": consolidation_id},
    ).scalar_one()
    assert undone is not None
    # A second undo is a no-op.
    assert undo_consolidation(db.session, consolidation_id).canonicals_restored == 0


def test_a_dry_run_writes_nothing(db: World) -> None:
    before = snapshot(db)
    plan = plan_consolidation(db.session, mapping())

    result = apply_consolidation(db.session, plan, source="fixture", run_id=None, dry_run=True)

    assert result.consolidation_id is None
    assert result.summary["canonicals_moved"] == 4
    assert result.summary["values_written"] == 4
    assert snapshot(db) == before
    assert db.session.execute(text("select count(*) from category_consolidation")).scalar_one() == 0


def test_a_family_has_one_active_consolidation(db: World) -> None:
    first = apply(db)
    again = plan_consolidation(db.session, mapping())

    with pytest.raises(ValueError, match="already has consolidation"):
        apply_consolidation(db.session, again, source="fixture", run_id=None, dry_run=False)

    undo_consolidation(db.session, first)
    assert apply(db) != first


def test_two_live_twins_block_the_plan(db: World) -> None:
    # A live «Queso gouda» already in the type would meet the one coming from the gouda leaf.
    _canonical(db, "twin", "cons_queso", "Queso gouda")

    plan = plan_consolidation(db.session, mapping())

    assert any("merge the twins first" in error for error in plan.errors)
    with pytest.raises(ValueError, match="errors"):
        apply_consolidation(db.session, plan, source="fixture", run_id=None, dry_run=False)


def test_a_category_holding_canonicals_must_be_in_the_table(db: World) -> None:
    table = mapping(leaves=TABLE["leaves"][:2])

    plan = plan_consolidation(db.session, table)

    assert plan.errors == ("cons_tabla holds canonicals and is not in the table",)


@pytest.mark.parametrize(
    ("leaves", "message"),
    [
        ([{"old": "cons_queso_gouda", "new": "cons_otra_hoja"}], "is not a category of family"),
        ([{"old": "cons_queso_gouda", "new": "cons_quesos"}], "is not a leaf"),
        (
            [{"old": "cons_queso_gouda", "new": "cons_queso", "implied": {"leche": "oveja"}}],
            "is not a characteristic",
        ),
        (
            [{"old": "cons_queso_gouda", "new": "cons_queso", "implied": {"variedad": "brie"}}],
            "is not a value of variedad",
        ),
    ],
)
def test_names_the_family_does_not_have_are_errors(
    db: World, leaves: list[dict[str, Any]], message: str
) -> None:
    table = mapping(leaves=[*leaves, *TABLE["leaves"][1:]])

    plan = plan_consolidation(db.session, table)

    assert any(message in error for error in plan.errors)


def test_a_table_that_is_not_a_family_is_an_error(db: World) -> None:
    assert plan_consolidation(db.session, mapping(family="cons_nada")).errors == (
        "family cons_nada does not exist",
    )
    assert plan_consolidation(db.session, mapping(family="cons_queso")).errors == (
        "cons_queso is not a family (level 2)",
    )


def test_leaves_that_imply_the_same_values_are_reported(db: World) -> None:
    table = mapping(
        leaves=[
            {"old": "cons_queso_gouda", "new": "cons_queso"},
            {"old": "cons_queso_lonchas", "new": "cons_queso"},
            {"old": "cons_tabla", "new": "cons_tabla"},
        ]
    )

    plan = plan_consolidation(db.session, table)

    assert plan.errors == ()
    assert plan.same_values == (("cons_queso_gouda", "cons_queso_lonchas"),)


def test_a_linked_leaf_that_disagrees_with_the_own_leaf_writes_nothing(db: World) -> None:
    # Both leaves now imply a variety: B is a gouda by its leaf and an edam by its link.
    table = mapping(
        leaves=[
            TABLE["leaves"][0],
            {"old": "cons_queso_lonchas", "new": "cons_queso", "implied": {"variedad": "edam"}},
            TABLE["leaves"][2],
        ]
    )

    plan = plan_consolidation(db.session, table)

    assert plan.disagreements == ((db.canonicals["B"], "variedad", ("edam", "gouda")),)
    assert all(w.product_id != db.products["p5"] for w in plan.writes)


def test_a_consolidated_leaf_resolves_to_its_type_and_values(db: World) -> None:
    keys = {"cons_queso", "cons_queso_gouda", "cons_queso_lonchas", "cons_tabla"}
    before = load_categories(db.session, keys)
    assert before["cons_queso_lonchas"].category_id == db.categories["cons_queso_lonchas"]
    assert before["cons_queso_lonchas"].implied == ()
    assert not before["cons_queso"].gathers

    consolidation_id = apply(db)
    after = load_categories(db.session, keys)

    queso = db.categories["cons_queso"]
    assert after["cons_queso_lonchas"].category_id == queso
    assert after["cons_queso_lonchas"].implied == (("presentacion", "lonchas"),)
    assert after["cons_queso_gouda"].implied == (("variedad", "gouda"),)
    # The canonicals it held stay its own, and so does the one linked to it (not the rejected).
    c = db.canonicals
    assert after["cons_queso_lonchas"].members == {c["C"], c["R"], c["B"]}
    assert after["cons_queso_gouda"].members == {c["A"], c["B"]}
    assert after["cons_queso_lonchas"].translated
    # The leaf keeps its own name, so «lonchas» stays a word of the shelf, not of the line.
    assert after["cons_queso_lonchas"].name == before["cons_queso_lonchas"].name
    # The type gathers leaves, so a line on it is narrowed by its words before the plain
    # choice; its old leaves translate to it and gather too. A leaf kept as a type is itself.
    assert after["cons_queso"].gathers
    assert after["cons_queso_lonchas"].gathers
    assert after["cons_tabla"] == before["cons_tabla"]

    undo_consolidation(db.session, consolidation_id)
    assert load_categories(db.session, keys) == before


def test_a_moved_canonical_weighs_where_it_was(db: World) -> None:
    # The lexicon gives a word to the leaf with most products: a type gathering leaves must not
    # take the words of leaves of other families, and an old leaf keeps its weight.
    db.session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "select id, id, 0 from category where key like 'cons_%' "
            "union all select parent_id, id, 1 from category "
            "where key like 'cons_%' and parent_id is not null "
            "on conflict do nothing"
        )
    )
    keys = ["cons_queso", "cons_queso_gouda", "cons_queso_lonchas", "cons_quesos"]

    def weights() -> dict[str, int]:
        return {row.key: row.products for row in db.session.execute(_WEIGHT_SQL, {"keys": keys})}

    before = weights()
    assert before["cons_queso_gouda"] > 0
    consolidation_id = apply(db)
    assert weights() == before
    undo_consolidation(db.session, consolidation_id)
    assert weights() == before


def test_a_moved_canonical_is_judged_by_the_characteristics_of_its_old_leaf(db: World) -> None:
    # Only the type separates the ripening: «curado» on the sliced cheese the sliced leaf held
    # must not turn it unusual while that leaf's lines still read its verdict.
    session = db.session
    ripening = session.execute(
        text(
            "insert into characteristic "
            "  (family_category_id, key, name, role, schema_version, leaf_keys) "
            "values (:family, 'curacion', 'curacion', 'separates', 1, '{cons_queso}') "
            "returning id"
        ),
        {"family": db.categories["cons_quesos"]},
    ).scalar_one()
    for position, (key, plain) in enumerate((("tierno", True), ("curado", False))):
        session.execute(
            text(
                "insert into characteristic_value "
                "  (characteristic_id, key, name, position, ordinary) "
                "values (:characteristic, :key, :key, :position, :plain)"
            ),
            {"characteristic": ripening, "key": key, "position": position, "plain": plain},
        )
    session.execute(
        text("update characteristic_value set ordinary = true where characteristic_id = :id"),
        {"id": db.characteristics["variedad"]},
    )
    session.execute(
        text(
            "insert into product_characteristic (chain_product_id, characteristic_id, "
            "  value_key, status, source, models, schema_version) "
            "values (:product, :ripening, 'curado', 'value', 'rule', '{}', 1), "
            "       (:product, :variety, 'gouda', 'value', 'rule', '{}', 1)"
        ),
        {
            "product": db.products["p6"],
            "ripening": ripening,
            "variety": db.characteristics["variedad"],
        },
    )
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "select id, id, 0 from category where key like 'cons_%' "
            "union all select parent_id, id, 1 from category "
            "where key like 'cons_%' and parent_id is not null "
            "on conflict do nothing"
        )
    )
    sliced = db.canonicals["C"]

    def verdict() -> bool | None:
        refresh_canonical_ordinary(session, [sliced])
        return session.execute(
            text("select ordinary from canonical_product where id = :id"), {"id": sliced}
        ).scalar_one()

    assert verdict() is True
    consolidation_id = apply(db)
    assert canonical(db, "C").category_id == db.categories["cons_queso"]
    assert verdict() is True
    # Judged in the type, as it will be once the leaves are retired, the ripening settles it.
    session.execute(
        text("update category_consolidation set undone_at = now() where id = :id"),
        {"id": consolidation_id},
    )
    assert verdict() is False


def test_the_entry_agent_is_not_offered_a_consolidated_leaf(db: World) -> None:
    # A new product goes to the type, where the canonicals of the old leaf now are.
    old = {db.categories["cons_queso_gouda"], db.categories["cons_queso_lonchas"]}
    assert old <= load_index(db.session).leaf_ids
    consolidation_id = apply(db)
    offered = load_index(db.session).leaf_ids
    assert old.isdisjoint(offered)
    assert db.categories["cons_queso"] in offered
    undo_consolidation(db.session, consolidation_id)
    assert old <= load_index(db.session).leaf_ids


def test_a_consolidated_line_takes_the_canonicals_carrying_its_values() -> None:
    sliced = {"canonical_facets": {"presentacion": ["lonchas"], "variedad": ["gouda"]}}
    whole = {"canonical_facets": {"presentacion": ["cuna"], "variedad": ["gouda"]}}
    bare = {"canonical_facets": {}}
    implied = (("presentacion", "lonchas"),)
    assert [_carries(row, implied) for row in (sliced, whole, bare)] == [True, False, False]
    both = (("presentacion", "lonchas"), ("variedad", "gouda"))
    assert _carries(sliced, both)
    assert _carries(bare, ())


def test_a_mixed_canonical_answers_with_each_product_s_own_value() -> None:
    # A cleaner of which one product disinfects: the line asking for a disinfectant wants that one.
    mixed = {"canonical_facets": {"funcion": ["desinfectante", "limpieza_general"]}}
    implied = (("funcion", "desinfectante"),)
    disinfects = {**mixed, "own_values": {"funcion": "desinfectante"}}
    cleans = {**mixed, "own_values": {"funcion": "limpieza_general"}}
    silent = {**mixed, "own_values": {"funcion": None}}
    assert [_carries(row, implied) for row in (disinfects, cleans, silent)] == [True, False, False]


def test_the_rows_of_a_mixed_canonical_bring_their_own_values(db: World) -> None:
    apply(db)
    products = list(db.products.values())
    rows = [
        {"product_id": product, "canonical_facets": {"variedad": ["brie", "gouda"]}}
        for product in products
    ]
    found = _with_own_values(db.session, rows, {"variedad"})
    stated = dict(
        db.session.execute(
            text(
                "select pc.chain_product_id, pc.value_key from product_characteristic pc "
                "join characteristic ch on ch.id = pc.characteristic_id and ch.key = 'variedad' "
                "where pc.status = 'value'"
            )
        ).all()
    )
    assert stated
    assert [row["own_values"]["variedad"] for row in found] == [stated.get(p) for p in products]
    agreed = [{"product_id": products[0], "canonical_facets": {"variedad": ["gouda"]}}]
    assert _with_own_values(db.session, agreed, {"variedad"}) == agreed


def test_a_consolidated_line_keeps_the_canonicals_its_leaf_held() -> None:
    # «Queso azul» has no value yet: the line takes what the leaf held, never the whole type.
    blue = CategoryInfo(9, None, "Queso azul", None, None, False, translated=True, members={1})
    held = {"canonical_id": 1, "canonical_facets": {}}
    other = {"canonical_id": 2, "canonical_facets": {"variedad": ["gouda"]}}
    assert [_meant(row, blue) for row in (held, other)] == [True, False]
    sliced = CategoryInfo(
        9,
        None,
        "Queso en lonchas",
        None,
        None,
        False,
        translated=True,
        implied=(("presentacion", "lonchas"),),
        members=frozenset({1}),
    )
    gouda_sliced = {"canonical_id": 3, "canonical_facets": {"presentacion": ["lonchas"]}}
    assert [_meant(row, sliced) for row in (held, other, gouda_sliced)] == [True, False, True]


def test_implied_values_widen_the_line_only_when_they_say_all_its_leaf_says() -> None:
    sliced = {
        "name": "Quesos en lonchas",
        "type_name": "Queso",
        "implied": {"presentacion": "lonchas"},
        "implied_forms": ["Lonchas", "en lonchas", "loncha"],
    }
    assert _implied(sliced) == (("presentacion", "lonchas"),)
    # No value says Nespresso yet: the line keeps to what the leaf held, not every capsule.
    nespresso = {
        "name": "Cápsulas Nespresso",
        "type_name": "Café",
        "implied": {"presentacion_preparado": "en_capsulas"},
        "implied_forms": ["En cápsulas", "cápsulas"],
    }
    assert _implied(nespresso) == ()
    assert _implied({"name": "Queso azul", "type_name": "Queso", "implied": {}}) == ()


def test_a_type_that_gains_a_characteristic_fills_what_its_products_lack(db: World) -> None:
    # The seed lists the type under the characteristics of the leaves it gathers (F1): its
    # products without a row get what the rules read in the name, else `not_applicable`.
    db.session.execute(
        text(
            "update characteristic set leaf_keys = leaf_keys || '{cons_queso}' where id = any(:ids)"
        ),
        {"ids": list(db.characteristics.values())},
    )
    db.session.execute(
        text("update characteristic_value set forms = '{en lonchas}' where key = 'lonchas'")
    )
    db.session.execute(
        text("update chain_product set name = 'Queso gouda en lonchas' where id = :id"),
        {"id": db.products["p1"]},
    )
    plan = plan_consolidation(db.session, mapping())
    filled = {(w.product_id, w.characteristic_id): w.value_key for w in plan.writes if w.filled}
    p, ch = db.products, db.characteristics
    # The gouda leaf never had a presentation: p1's name says sliced, p2 says nothing. The sliced
    # leaf never had a variety: p6 gets `not_applicable`. Implied values and stated rows win.
    assert filled[(p["p1"], ch["presentacion"])] == "lonchas"
    assert filled[(p["p2"], ch["presentacion"])] is None
    assert filled[(p["p6"], ch["variedad"])] is None
    assert all((p["p5"], c) not in filled for c in ch.values())
    assert all((p[k], ch["variedad"]) not in filled for k in ("p1", "p2", "p3", "p4"))
    assert (p["p6"], ch["presentacion"]) not in filled
    assert plan.summary()["values_filled"] == len(filled)

    consolidation_id = apply(db)
    row = value(db, "p6", "variedad")
    assert (row.status, row.value_key, row.source) == ("not_applicable", None, "leaf_migration")
    undo_consolidation(db.session, consolidation_id)
    assert value(db, "p6", "variedad") is None


def test_an_unspecified_value_gives_way_to_the_implied_one_and_comes_back(db: World) -> None:
    # «Sin especificar» says nothing the gouda leaf does not: the leaf's value replaces it as it
    # replaces an unknown, and the undo writes it back. A stated edam stays a conflict.
    db.session.execute(
        text(
            "insert into characteristic_value (characteristic_id, key, name, position) "
            "values (:id, 'sin_especificar', 'Sin especificar', 9)"
        ),
        {"id": db.characteristics["variedad"]},
    )
    db.session.execute(
        text(
            "insert into product_characteristic (chain_product_id, characteristic_id, "
            "  value_key, status, source, models, schema_version) "
            "values (:product, :variety, 'sin_especificar', 'value', 'rule', '{}', 1)"
        ),
        {"product": db.products["p1"], "variety": db.characteristics["variedad"]},
    )
    plan = plan_consolidation(db.session, mapping())
    written = {(w.product_id, w.characteristic_id): w for w in plan.writes}
    write = written[(db.products["p1"], db.characteristics["variedad"])]
    assert write.value_key == "gouda"
    assert write.prior is not None
    assert write.prior.value_key == "sin_especificar"
    conflicting = {c.product_id for c in plan.conflicts if c.characteristic == "variedad"}
    assert conflicting == {db.products["p4"]}

    consolidation_id = apply(db)
    assert value(db, "p1", "variedad").value_key == "gouda"
    undo_consolidation(db.session, consolidation_id)
    row = value(db, "p1", "variedad")
    assert (row.status, row.value_key, row.source) == ("value", "sin_especificar", "rule")


def test_a_conflict_a_review_resolved_takes_the_implied_value_and_comes_back(db: World) -> None:
    # p4 says edam in the gouda leaf: a blind review found the leaf right, so the table lists the
    # pair and the leaf's gouda replaces it; the undo writes edam back.
    table = mapping(resolved=[{"product": db.products["p4"], "characteristic": "variedad"}])
    assert table.as_json()["resolved"] == [
        {"product": db.products["p4"], "characteristic": "variedad"}
    ]
    plan = plan_consolidation(db.session, table)
    assert not any(c.product_id == db.products["p4"] for c in plan.conflicts)
    before = snapshot(db)
    consolidation_id = apply(db, table)
    row = value(db, "p4", "variedad")
    assert (row.value_key, row.source) == ("gouda", "leaf_migration")
    undo_consolidation(db.session, consolidation_id)
    assert snapshot(db) == before


def test_a_canonical_sent_on_its_own_goes_to_its_type_and_comes_back(db: World) -> None:
    # The sliced leaf is a catch-all here: its «Queso en lonchas» is really a board, so the
    # table sends that canonical to the board type with its own values, not the leaf's.
    table = mapping(canonicals=[{"id": db.canonicals["C"], "new": "cons_tabla"}])
    assert table.as_json()["canonicals"] == [
        {"id": db.canonicals["C"], "new": "cons_tabla", "implied": {}}
    ]
    plan = plan_consolidation(db.session, table)
    assert not plan.errors
    moved = {change.canonical_id: change for change in plan.changes}
    assert moved[db.canonicals["C"]].new_category_id == db.categories["cons_tabla"]
    assert moved[db.canonicals["A"]].new_category_id == db.categories["cons_queso"]
    # The leaf implies sliced; the canonical sent on its own takes none of it.
    assert not any(write.product_id == db.products["p6"] for write in plan.writes)

    before = snapshot(db)
    consolidation_id = apply(db, table)
    assert canonical(db, "C").category_id == db.categories["cons_tabla"]
    # The sliced leaf's line still finds the canonical it held, in the type it went to.
    sliced = load_categories(db.session, {"cons_queso_lonchas"})["cons_queso_lonchas"]
    assert sliced.elsewhere == (db.categories["cons_tabla"],)
    assert sliced.sent == {db.canonicals["C"]}
    undo_consolidation(db.session, consolidation_id)
    assert snapshot(db) == before


def test_a_leaf_kept_as_a_type_others_went_to_still_means_what_it_held(db: World) -> None:
    # The board leaf stays a type and receives «Queso en lonchas» C from the sliced leaf: a
    # line written for the board leaf keeps to the canonicals it held.
    table = mapping(canonicals=[{"id": db.canonicals["C"], "new": "cons_tabla"}])
    consolidation_id = apply(db, table)
    board = load_categories(db.session, {"cons_tabla"})["cons_tabla"]
    assert board.translated
    assert db.canonicals["T"] in board.members
    assert db.canonicals["C"] not in board.members
    # B stays linked to the board, a link across types: the board's line still means it.
    assert db.canonicals["B"] in board.members
    undo_consolidation(db.session, consolidation_id)
    board = load_categories(db.session, {"cons_tabla"})["cons_tabla"]
    assert not board.translated


def test_a_canonical_that_arrived_is_not_what_the_kept_leaf_held(db: World) -> None:
    # A review regrouped N into the board leaf before the consolidation. The board's line keeps
    # to what the leaf held, and N is judged by all the type separates, the variety that only
    # reached it with the leaves that joined it included.
    session = db.session
    arrival = _canonical(db, "N", "cons_tabla", "Tabla de gouda")
    session.execute(
        text("update chain_product set canonical_id = :canonical where id = :product"),
        {"canonical": arrival, "product": db.products["p3"]},
    )
    session.execute(
        text(
            "update characteristic set leaf_keys = leaf_keys || '{cons_tabla}', "
            "  widened_keys = '{cons_tabla}' "
            "where key = 'variedad' and family_category_id = :family"
        ),
        {"family": db.categories["cons_quesos"]},
    )
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "select id, id, 0 from category where key like 'cons_%' "
            "union all select parent_id, id, 1 from category "
            "where key like 'cons_%' and parent_id is not null "
            "on conflict do nothing"
        )
    )
    table = mapping(
        canonicals=[
            {"id": db.canonicals["C"], "new": "cons_tabla"},
            {"id": arrival, "new": "cons_tabla", "arrived": True},
        ]
    )
    assert table.as_json()["canonicals"][1]["arrived"] is True
    before = snapshot(db)
    plan = plan_consolidation(session, table)
    assert arrival not in plan.moved
    assert plan.summary()["canonicals_arrived"] == 1

    consolidation_id = apply(db, table)
    board = load_categories(session, {"cons_tabla"})["cons_tabla"]
    assert db.canonicals["T"] in board.members
    assert arrival not in board.members
    verdicts = dict(
        session.execute(
            text("select id, ordinary from canonical_product where id = any(:ids)"),
            {"ids": [arrival, db.canonicals["T"]]},
        ).all()
    )
    assert verdicts == {arrival: False, db.canonicals["T"]: None}
    undo_consolidation(session, consolidation_id)
    assert snapshot(db) == before


def test_a_leaf_still_finds_a_linked_canonical_that_went_to_another_type(db: World) -> None:
    # B was linked to the sliced leaf; the table sends it to the board type, and the link goes
    # with the consolidation: the sliced leaf's line still finds B there.
    table = mapping(canonicals=[{"id": db.canonicals["B"], "new": "cons_tabla"}])
    consolidation_id = apply(db, table)
    sliced = load_categories(db.session, {"cons_queso_lonchas"})["cons_queso_lonchas"]
    assert sliced.elsewhere == (db.categories["cons_tabla"],)
    assert sliced.sent == {db.canonicals["B"]}
    undo_consolidation(db.session, consolidation_id)
    sliced = load_categories(db.session, {"cons_queso_lonchas"})["cons_queso_lonchas"]
    assert (sliced.elsewhere, sliced.sent) == ((), frozenset())


def test_a_leaf_kept_as_a_type_still_finds_what_it_sent_away(db: World) -> None:
    # The board leaf stays a type of its own, so it has no translation; the canonical it sends
    # to cheese is still what its line meant.
    table = mapping(canonicals=[{"id": db.canonicals["T"], "new": "cons_queso"}])
    consolidation_id = apply(db, table)
    board = load_categories(db.session, {"cons_tabla"})["cons_tabla"]
    assert not board.translated
    assert board.elsewhere == (db.categories["cons_queso"],)
    assert board.sent == {db.canonicals["T"]}
    undo_consolidation(db.session, consolidation_id)
    board = load_categories(db.session, {"cons_tabla"})["cons_tabla"]
    assert (board.elsewhere, board.sent) == ((), frozenset())


def test_a_canonical_sent_on_its_own_must_come_from_the_table(db: World) -> None:
    outside = _canonical(db, "X", "cons_otra_hoja", "Otra cosa")
    plan = plan_consolidation(
        db.session, mapping(canonicals=[{"id": outside, "new": "cons_tabla"}])
    )
    assert plan.errors == (f"canonical {outside} is not in a leaf of the table",)
    plan = plan_consolidation(
        db.session,
        mapping(
            canonicals=[{"id": db.canonicals["C"], "new": "cons_tabla", "implied": {"x": "y"}}]
        ),
    )
    assert plan.errors == (
        f"canonical {db.canonicals['C']}: x is not a characteristic of the family",
    )
    with pytest.raises(ValueError, match="which is moved"):
        mapping(canonicals=[{"id": db.canonicals["C"], "new": "cons_queso_gouda"}])


def test_undo_refuses_a_later_merge(db: World) -> None:
    consolidation_id = apply(db)
    db.session.execute(
        text(
            "insert into canonical_merge (target_canonical_id, kind, sources, created_at) "
            "values (:target, 'key', '[]'::jsonb, now() + interval '1 second')"
        ),
        {"target": db.canonicals["A"]},
    )

    with pytest.raises(ValueError, match=r"merge \d+ was applied after consolidation"):
        undo_consolidation(db.session, consolidation_id)


def test_undo_refuses_a_canonical_that_moved_since(db: World) -> None:
    consolidation_id = apply(db)
    db.session.execute(
        text("update canonical_product set category_id = :tabla where id = :id"),
        {"tabla": db.categories["cons_tabla"], "id": db.canonicals["C"]},
    )

    with pytest.raises(ValueError, match="changed leaf or variant"):
        undo_consolidation(db.session, consolidation_id)


def test_undo_refuses_when_another_canonical_took_an_old_name(db: World) -> None:
    consolidation_id = apply(db)
    _canonical(db, "newcomer", "cons_queso_lonchas", "Queso en lonchas")

    with pytest.raises(ValueError, match="now holds the name and variant"):
        undo_consolidation(db.session, consolidation_id)


def test_undo_keeps_a_value_rewritten_since(db: World) -> None:
    consolidation_id = apply(db)
    db.session.execute(
        text(
            "update product_characteristic set value_key = 'edam', source = 'author', "
            "  consolidation_id = null "
            "where chain_product_id = :product and characteristic_id = :characteristic"
        ),
        {"product": db.products["p1"], "characteristic": db.characteristics["variedad"]},
    )

    result = undo_consolidation(db.session, consolidation_id)

    assert result.values_kept == 1
    assert result.values_restored == 3
    kept = value(db, "p1", "variedad")
    assert (kept.source, kept.value_key) == ("author", "edam")


def test_the_cli_dry_run_writes_the_report_and_changes_nothing(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = snapshot(db)
    table = tmp_path / "cons_quesos.json"
    table.write_text(json.dumps(TABLE), encoding="utf-8")
    report = tmp_path / "report.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    code = catalog_cli.main(
        ["consolidate", "--mapping", str(table), "--dry-run", "--report", str(report)]
    )

    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["consolidation_id"] is None
    assert payload["summary"]["canonicals_moved"] == 4
    # The conflict against «not applicable» comes first: it usually means a misplaced product.
    assert [item["product_id"] for item in payload["conflicts"]] == [
        db.products["p6"],
        db.products["p4"],
    ]
    assert payload["cross_links"] == [{"canonical_id": db.canonicals["B"], "leaf": "cons_tabla"}]
    assert snapshot(db) == before


def test_the_cli_applies_and_undoes_a_table(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = snapshot(db)
    table = tmp_path / "cons_quesos.json"
    table.write_text(json.dumps(TABLE), encoding="utf-8")
    report = tmp_path / "report.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    assert catalog_cli.main(["consolidate", "--mapping", str(table), "--report", str(report)]) == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["run_id"] is not None
    assert payload["source"].startswith("cons_quesos.json#sha256:")
    assert canonical(db, "A").category_id == db.categories["cons_queso"]

    args = argparse.Namespace(consolidation_id=payload["consolidation_id"])
    assert catalog_cli._undo_consolidation(args) == 0
    assert snapshot(db) == before


def test_the_cli_reports_a_table_with_errors_and_applies_nothing(
    db: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = tmp_path / "cons_quesos.json"
    table.write_text(json.dumps({**TABLE, "leaves": TABLE["leaves"][:2]}), encoding="utf-8")
    report = tmp_path / "report.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    code = catalog_cli.main(["consolidate", "--mapping", str(table), "--report", str(report)])

    assert code == 1
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["errors"] == ["cons_tabla holds canonicals and is not in the table"]
    assert db.session.execute(text("select count(*) from category_consolidation")).scalar_one() == 0


# --- the synthetic family ---------------------------------------------------------------------


def _seed(session: Session) -> World:
    world = World(session, {}, {}, {}, {})

    def category(key: str, name: str, level: int, parent: str | None) -> None:
        world.categories[key] = session.execute(
            text(
                "insert into category (key, name, level, parent_id) "
                "values (:key, :name, :level, :parent) returning id"
            ),
            {
                "key": key,
                "name": name,
                "level": level,
                "parent": world.categories[parent] if parent else None,
            },
        ).scalar_one()

    category("cons_alimentacion", "Alimentación (prueba)", 1, None)
    category("cons_quesos", "Quesos (prueba)", 2, "cons_alimentacion")
    category("cons_otra", "Otra familia (prueba)", 2, "cons_alimentacion")
    category("cons_otra_hoja", "Otra hoja", 3, "cons_otra")
    category("cons_queso", "Queso", 3, "cons_quesos")
    category("cons_queso_gouda", "Queso gouda", 3, "cons_quesos")
    category("cons_queso_lonchas", "Queso en lonchas", 3, "cons_quesos")
    category("cons_tabla", "Tabla de quesos", 3, "cons_quesos")
    category("cons_vacia", "Hoja vacía", 3, "cons_quesos")

    for key, values in (("variedad", ("gouda", "edam")), ("presentacion", ("lonchas", "bloque"))):
        characteristic_id = session.execute(
            text(
                "insert into characteristic "
                "  (family_category_id, key, name, role, schema_version, leaf_keys) "
                "values (:family, :key, :key, 'separates', 1, :leaves) returning id"
            ),
            {
                "family": world.categories["cons_quesos"],
                "key": key,
                # Listed by leaf as the seed does: the types gain them only when filled.
                "leaves": ["cons_queso_gouda", "cons_queso_lonchas"],
            },
        ).scalar_one()
        world.characteristics[key] = characteristic_id
        for position, value_key in enumerate(values):
            session.execute(
                text(
                    "insert into characteristic_value (characteristic_id, key, name, position) "
                    "values (:characteristic, :key, :key, :position)"
                ),
                {"characteristic": characteristic_id, "key": value_key, "position": position},
            )

    _canonical(world, "A", "cons_queso_gouda", "Queso gouda")
    _canonical(world, "B", "cons_queso_gouda", "Queso gouda en lonchas")
    _canonical(world, "C", "cons_queso_lonchas", "Queso en lonchas")
    _canonical(world, "R", "cons_queso_lonchas", "Queso gouda", merged_into=world.canonicals["A"])
    _canonical(world, "T", "cons_tabla", "Tabla de quesos")

    chain_id = session.execute(
        text("insert into chain (code, name) values ('cons_chain', 'Cadena prueba') returning id")
    ).scalar_one()
    for product, owner in (
        ("p1", "A"),
        ("p2", "A"),
        ("p3", "A"),
        ("p4", "A"),
        ("p5", "B"),
        ("p6", "C"),
        ("p7", "T"),
    ):
        world.products[product] = session.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
                "  canonical_id, match_method) "
                "values (:chain, :sku, :sku, 1, 'kg', :canonical, 'rule') returning id"
            ),
            {"chain": chain_id, "sku": product, "canonical": world.canonicals[owner]},
        ).scalar_one()

    def state(product: str, characteristic: str, status: str, value: str | None, source: str):
        session.execute(
            text(
                "insert into product_characteristic (chain_product_id, characteristic_id, "
                "  value_key, status, source, models, schema_version, entry_run_id) "
                "values (:product, :characteristic, :value, :status, :source, :models, 1, :run)"
            ),
            {
                "product": world.products[product],
                "characteristic": world.characteristics[characteristic],
                "value": value,
                "status": status,
                "source": source,
                "models": ["ember", "savant"] if source == "agreed" else [],
                "run": ENTRY_RUN if status == "unknown" else None,
            },
        )

    state("p2", "variedad", "unknown", None, "agreed")
    state("p3", "variedad", "value", "gouda", "rule")
    state("p4", "variedad", "value", "edam", "agreed")
    state("p6", "presentacion", "not_applicable", None, "agreed")

    def link(owner: str, leaf: str, accepted: bool) -> None:
        session.execute(
            text(
                "insert into canonical_category_link "
                "  (canonical_id, category_id, accepted, source, model, batch) "
                "values (:canonical, :category, :accepted, 'llm', 'opus', 'fixture')"
            ),
            {
                "canonical": world.canonicals[owner],
                "category": world.categories[leaf],
                "accepted": accepted,
            },
        )

    link("B", "cons_queso_lonchas", True)
    link("T", "cons_queso_lonchas", False)
    link("B", "cons_tabla", True)
    return world


def _canonical(
    world: World, label: str, leaf: str, name: str, *, merged_into: int | None = None
) -> int:
    world.canonicals[label] = world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, merged_into) "
            "values (:category, :name, '', 'kg', :merged) returning id"
        ),
        {"category": world.categories[leaf], "name": name, "merged": merged_into},
    ).scalar_one()
    return world.canonicals[label]
