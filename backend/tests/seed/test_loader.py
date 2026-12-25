"""Seed loading against a real PostgreSQL, same setup as `tests/db/test_migrations.py`.

Skipped unless TEST_DATABASE_URL points at a disposable database (CI sets it). Every test
starts from empty seed tables and uses the small synthetic fixtures.
"""

import json
import os
import shutil
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.matching.characteristics import SchemaError, family_category_id
from smart_basket.seed.loader import load_seed

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture(scope="module")
def engine():
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        session.execute(text("truncate chain, category restart identity cascade"))
        session.commit()
        yield session


def load(session: Session, data_dir: Path):
    report = load_seed(session, data_dir)
    session.commit()
    return report


def copy_seed(seed_dir: Path, tmp_path: Path) -> Path:
    target = tmp_path / "seed"
    shutil.copytree(seed_dir, target)
    return target


def update_json(path: Path, update: Callable[[dict], None]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    update(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def closure_of(session: Session, key: str) -> list[tuple[str, int]]:
    rows = session.execute(
        text(
            "select ancestor.key, cc.depth from category_closure cc "
            "join category ancestor on ancestor.id = cc.ancestor_id "
            "join category descendant on descendant.id = cc.descendant_id "
            "where descendant.key = :key order by cc.depth"
        ),
        {"key": key},
    )
    return [(row[0], row[1]) for row in rows]


def count(session: Session, table: str) -> int:
    return session.execute(text(f"select count(*) from {table}")).scalar_one()


def test_load_twice_has_no_duplicates_and_correct_closure(session, seed_dir):
    first = load(session, seed_dir)
    assert (first.chain.inserted, first.chain.updated) == (2, 0)
    assert (first.zone.inserted, first.zone.updated) == (3, 0)
    assert (first.category.inserted, first.category.updated) == (6, 0)
    assert (first.chain_category.inserted, first.chain_category.updated) == (3, 0)
    assert first.category_closure.inserted == 12
    assert (first.brand.inserted, first.brand.updated) == (3, 0)

    second = load(session, seed_dir)
    assert (second.chain.inserted, second.chain.updated) == (0, 2)
    assert (second.zone.inserted, second.zone.updated) == (0, 3)
    assert (second.category.inserted, second.category.updated) == (0, 6)
    assert (second.chain_category.inserted, second.chain_category.updated) == (0, 3)
    assert second.category_closure.inserted == 12
    assert (second.brand.inserted, second.brand.updated) == (0, 3)

    for table, expected in [
        ("chain", 2),
        ("zone", 3),
        ("category", 6),
        ("chain_category", 3),
        ("category_closure", 12),
        ("brand", 3),
    ]:
        assert count(session, table) == expected, table
    assert closure_of(session, "yogur_griego") == [
        ("yogur_griego", 0),
        ("yogures", 1),
        ("lacteos_huevos", 2),
    ]
    assert closure_of(session, "agua") == [("agua", 0), ("bebidas", 1)]
    assert closure_of(session, "lacteos_huevos") == [("lacteos_huevos", 0)]


def test_optional_fields_and_defaults_are_stored(session, seed_dir):
    load(session, seed_dir)
    row = session.execute(
        text(
            "select level, base_unit, default_quantity, forms, is_vague, options "
            "from category where key = 'yogur_griego'"
        )
    ).one()
    assert row.level == 3
    assert row.base_unit == "kg"
    assert row.default_quantity == Decimal("0.5")
    assert row.forms == ["yogur griego", "griego"]
    assert row.is_vague is False
    assert row.options == []

    natural = session.execute(
        text("select default_quantity, forms from category where key = 'yogur_natural'")
    ).one()
    assert natural.default_quantity is None
    assert natural.forms == ["yogur natural"]

    yogures = session.execute(
        text("select base_unit, forms, is_vague, options from category where key = 'yogures'")
    ).one()
    assert yogures.base_unit is None
    assert yogures.forms == ["yogur", "yogures"]
    assert yogures.is_vague is True
    assert yogures.options == ["yogur_griego", "yogur_natural"]


def test_exact_only_is_stored_and_defaults_to_false(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)

    def mark(data: dict) -> None:
        for group in data["categories"]:
            for child in group.get("children", []):
                if child["key"] == "yogures":
                    for leaf in child["children"]:
                        if leaf["key"] == "yogur_natural":
                            leaf["exact_only"] = True

    update_json(data_dir / "taxonomy_es.json", mark)
    load(session, data_dir)
    flags = dict(session.execute(text("select key, exact_only from category")).all())
    assert flags["yogur_natural"] is True
    assert flags["yogur_griego"] is False
    assert flags["yogures"] is False


def test_mapping_change_on_the_second_load_updates_category_id(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    load(session, data_dir)

    def remap(data: dict) -> None:
        for category in data["categories"]:
            if category["code"] == "1011":
                category["category"] = "yogur_natural"

    update_json(data_dir / "chain_categories" / "mercadona.json", remap)
    report = load(session, data_dir)
    assert (report.chain_category.inserted, report.chain_category.updated) == (0, 3)

    mapped = session.execute(
        text(
            "select c.key from chain_category cc join category c on c.id = cc.category_id "
            "where cc.code = '1011'"
        )
    ).scalar_one()
    assert mapped == "yogur_natural"


def test_category_removed_from_the_file_stays_and_is_reported_stale(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    load(session, data_dir)

    update_json(
        data_dir / "taxonomy_es.json",
        lambda data: data.update(
            categories=[c for c in data["categories"] if c["key"] != "bebidas"]
        ),
    )
    report = load(session, data_dir)
    assert report.stale_categories == ["agua", "bebidas"]
    keys = set(session.execute(text("select key from category")).scalars())
    assert {"agua", "bebidas"} <= keys
    assert closure_of(session, "agua") == [("agua", 0), ("bebidas", 1)]


def test_renamed_key_with_same_name_and_parent_reloads(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    load(session, data_dir)

    def rename(data: dict) -> None:
        for root in data["categories"]:
            for child in root.get("children", []):
                if child["key"] == "agua":
                    child["key"] = "agua_mineral"

    update_json(data_dir / "taxonomy_es.json", rename)
    report = load(session, data_dir)

    assert report.stale_categories == ["agua"]
    stale = session.execute(text("select name, forms from category where key = 'agua'")).one()
    assert stale.name == "Agua (obsoleta agua)"
    assert stale.forms == []
    forms = session.execute(
        text("select forms from category where key = 'agua_mineral'")
    ).scalar_one()
    assert forms == ["agua"]


def test_chain_wide_zone_exists_once_per_chain(session, seed_dir):
    load(session, seed_dir)
    load(session, seed_dir)
    rows = session.execute(
        text(
            "select c.code, z.code from zone z join chain c on c.id = z.chain_id "
            "where z.kind = 'chain' order by c.code"
        )
    ).all()
    assert rows == [("carrefour", "all"), ("mercadona", "all")]


def test_private_label_has_its_chain_and_manufacturer_has_none(session, seed_dir):
    load(session, seed_dir)
    private = session.execute(
        text(
            "select b.is_private_label, b.aliases, b.implies_category, b.match_name, c.code "
            "from brand b join chain c on c.id = b.owner_chain_id where b.name = 'Marca Blanca'"
        )
    ).one()
    assert private.is_private_label is True
    assert private.code == "mercadona"
    assert private.aliases == ["blanca"]
    assert private.implies_category is None
    assert private.match_name is False

    manufacturer = session.execute(
        text(
            "select is_private_label, owner_chain_id, aliases, implies_category, match_name "
            "from brand where name = 'Coca-Cola'"
        )
    ).one()
    assert manufacturer.is_private_label is False
    assert manufacturer.owner_chain_id is None
    assert manufacturer.aliases == ["coca cola", "cocacola"]
    assert manufacturer.implies_category == "yogur_natural"
    assert manufacturer.match_name is True


def test_brand_removed_from_the_file_stays_and_is_reported_stale(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    load(session, data_dir)

    update_json(
        data_dir / "brands_es.json",
        lambda data: data.update(brands=[b for b in data["brands"] if b["name"] != "Otra Marca"]),
    )
    report = load(session, data_dir)
    assert report.stale_brands == ["Otra Marca"]
    names = set(session.execute(text("select name from brand")).scalars())
    assert "Otra Marca" in names


def test_form_aliases_are_added_after_the_seeded_forms_on_every_load(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    (data_dir / "form_aliases_es.json").write_text(
        json.dumps(
            {
                "version": 1,
                "aliases": {
                    "yogur_griego": ["Yogur griego", "yogur estilo griego"],
                    "agua": ["agua mineral"],
                    "hoja_que_no_existe": ["nada"],
                },
            }
        ),
        encoding="utf-8",
    )
    load(session, data_dir)
    load(session, data_dir)
    forms = dict(session.execute(text("select key, forms from category")).all())
    assert forms["yogur_griego"] == ["yogur griego", "griego", "yogur estilo griego"]
    assert forms["agua"] == ["agua", "agua mineral"]
    assert forms["yogur_natural"] == ["yogur natural"]
    assert "hoja_que_no_existe" not in forms


def test_form_alias_keeps_a_category_outside_the_seed_in_the_lexicon(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    load(session, data_dir)
    # A leaf a regroup created: not in the taxonomy file and without a leaf proposal.
    session.execute(
        text(
            "insert into category (key, name, level, parent_id, base_unit, forms) "
            "select 'agua_de_mar', 'Agua de mar', 3, id, 'l', '{agua de mar}' "
            "from category where key = 'bebidas'"
        )
    )
    session.commit()
    report = load(session, data_dir)
    assert report.stale_categories == ["agua_de_mar"]
    forms = session.execute(
        text("select forms from category where key = 'agua_de_mar'")
    ).scalar_one()
    assert forms == []

    (data_dir / "form_aliases_es.json").write_text(
        json.dumps({"version": 1, "aliases": {"agua_de_mar": ["agua de mar"]}}), encoding="utf-8"
    )
    load(session, data_dir)
    forms = session.execute(
        text("select forms from category where key = 'agua_de_mar'")
    ).scalar_one()
    assert forms == ["agua de mar"]


def _schema(*values: dict) -> dict:
    return {
        "version": 1,
        "families": [
            {
                "family": "yogures",
                "characteristics": [
                    {"key": "flavour", "role": "separates", "values": list(values)}
                ],
            }
        ],
    }


def _write_schema(data_dir: Path, data: dict) -> None:
    (data_dir / "characteristics_es.json").write_text(json.dumps(data), encoding="utf-8")


def test_characteristics_are_seeded_once_and_updated_on_reload(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    _write_schema(
        data_dir,
        _schema(
            {"key": "natural", "forms": ["natural"], "ordinary": True},
            {"key": "strawberry", "forms": ["fresa"]},
        ),
    )

    first = load(session, data_dir)
    assert first.characteristics is not None
    assert first.characteristics.characteristics_inserted == 1
    assert first.characteristics.characteristics_updated == 0
    assert first.characteristics.values_inserted == 2
    assert first.characteristics.values_updated == 0
    assert count(session, "characteristic") == 1
    assert count(session, "characteristic_value") == 2

    second = load(session, data_dir)
    assert second.characteristics is not None
    assert second.characteristics.characteristics_inserted == 0
    assert second.characteristics.characteristics_updated == 1
    assert second.characteristics.values_inserted == 0
    assert second.characteristics.values_updated == 2
    assert count(session, "characteristic") == 1
    assert count(session, "characteristic_value") == 2


def test_removed_value_is_deleted_unless_a_product_holds_it(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    _write_schema(
        data_dir,
        _schema(
            {"key": "natural", "forms": ["natural"], "ordinary": True},
            {"key": "strawberry", "forms": ["fresa"]},
            {"key": "banana", "forms": ["platano"]},
        ),
    )
    load(session, data_dir)

    kept_id = session.execute(
        text("select id from characteristic_value where key = 'natural'")
    ).scalar_one()
    characteristic_id = session.execute(
        text("select id from characteristic where key = 'flavour'")
    ).scalar_one()
    chain_id = session.execute(text("select id from chain where code = 'mercadona'")).scalar_one()
    product_id = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'char-1', 'Yogur natural') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    session.execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, 'natural', 'value', 'author', 1)"
        ),
        {"product": product_id, "characteristic": characteristic_id},
    )
    # A product on a value the file no longer has keeps it: the seed never deletes stored values.
    other_id = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'char-2', 'Yogur de fresa') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    session.execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, 'strawberry', 'value', 'author', 1)"
        ),
        {"product": other_id, "characteristic": characteristic_id},
    )
    session.commit()

    _write_schema(
        data_dir,
        _schema({"key": "natural", "forms": ["natural"], "ordinary": True}),
    )
    report = load(session, data_dir)

    assert report.characteristics is not None
    assert report.characteristics.values_removed == 1
    assert report.characteristics.values_kept == 1
    remaining = set(session.execute(text("select key from characteristic_value")).scalars())
    assert remaining == {"natural", "strawberry"}
    kept_after = session.execute(
        text("select id from characteristic_value where key = 'natural'")
    ).scalar_one()
    assert kept_after == kept_id
    stored = session.execute(
        text("select chain_product_id, value_key from product_characteristic order by value_key")
    ).all()
    assert stored == [(product_id, "natural"), (other_id, "strawberry")]
    assert "1 kept (products hold them)" in str(report)


def test_removed_characteristic_goes_with_its_values_and_other_families_stay(
    session, seed_dir, tmp_path
):
    data_dir = copy_seed(seed_dir, tmp_path)
    schema = _schema({"key": "natural", "forms": ["natural"], "ordinary": True})
    schema["families"][0]["characteristics"].append(
        {"key": "diet", "role": "separates", "values": [{"key": "normal", "ordinary": True}]}
    )
    schema["families"].append(
        {
            "family": "agua",
            "characteristics": [
                {"key": "fat", "role": "separates", "values": [{"key": "whole", "ordinary": True}]}
            ],
        }
    )
    _write_schema(data_dir, schema)
    load(session, data_dir)

    schema["families"][0]["characteristics"].pop()
    schema["families"].pop()
    _write_schema(data_dir, schema)
    report = load(session, data_dir)

    assert report.characteristics is not None
    assert report.characteristics.characteristics_removed == 1
    keys = set(session.execute(text("select key from characteristic")).scalars())
    assert keys == {"flavour", "fat"}
    assert count(session, "characteristic_value") == 2


def test_removed_characteristic_stays_while_a_product_holds_it(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    schema = _schema({"key": "natural", "forms": ["natural"], "ordinary": True})
    schema["families"][0]["characteristics"].append(
        {"key": "diet", "role": "separates", "values": [{"key": "normal", "ordinary": True}]}
    )
    _write_schema(data_dir, schema)
    load(session, data_dir)
    diet_id = session.execute(text("select id from characteristic where key = 'diet'")).scalar_one()
    chain_id = session.execute(text("select id from chain where code = 'mercadona'")).scalar_one()
    product_id = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'char-3', 'Yogur natural') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    session.execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, 'normal', 'value', 'rule', 1)"
        ),
        {"product": product_id, "characteristic": diet_id},
    )
    session.commit()

    # An older file without `diet` must not take the product's value with it.
    schema["families"][0]["characteristics"].pop()
    _write_schema(data_dir, schema)
    report = load(session, data_dir)

    assert report.characteristics is not None
    assert report.characteristics.characteristics_removed == 0
    assert report.characteristics.characteristics_kept == 1
    keys = set(session.execute(text("select key from characteristic")).scalars())
    assert keys == {"flavour", "diet"}
    assert count(session, "product_characteristic") == 1


def test_unknown_family_key_raises_schema_error(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    _write_schema(
        data_dir,
        {"version": 1, "families": [{"family": "no_existe", "characteristics": []}]},
    )
    with pytest.raises(SchemaError, match="no_existe"):
        load(session, data_dir)


def test_family_category_id_of_a_leaf_is_its_level2_parent(session, seed_dir):
    load(session, seed_dir)
    ids = dict(session.execute(text("select key, id from category")).all())
    assert family_category_id(session, ids["yogur_griego"]) == ids["yogures"]
    assert family_category_id(session, ids["yogures"]) == ids["yogures"]
    assert family_category_id(session, ids["lacteos_huevos"]) is None
    assert family_category_id(session, -1) is None


def test_the_scores_of_the_agents_are_replaced_on_every_load(session, seed_dir, tmp_path):
    data_dir = copy_seed(seed_dir, tmp_path)
    score = {
        "agent": "watcher",
        "exam": "Ciego",
        "variant": "Agente",
        "blind": True,
        "taken_on": "2026-12-24",
        "cases": 56,
        "solved": 51,
    }
    path = data_dir / "agent_exams_es.json"
    path.write_text(json.dumps({"version": 1, "exams": [score]}), encoding="utf-8")
    load(session, data_dir)
    row = session.execute(text("select solved_share, low_95, high_95 from bi.v_agent_exam")).one()
    assert tuple(row) == (Decimal("0.9107"), Decimal("0.8074"), Decimal("0.9613"))

    path.write_text(json.dumps({"version": 1, "exams": []}), encoding="utf-8")
    load(session, data_dir)
    assert count(session, "agent_exam") == 0
