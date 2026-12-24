"""Round trip of `scripts/catalog_snapshot.py`: export, a new crawl, restore, regroup, finish.

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL. The
catalog is synthetic.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_regroup import apply_regroup, load_grouping, plan_regroup
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.canonical_facets import refresh_canonical_facets
from smart_basket.matching.canonical_ordinary import refresh_canonical_ordinary
from smart_basket.recommender.catalog import load_categories

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "catalog_snapshot.py"

FAMILY = "snap_huevos"
TYPE = "snap_huevos_gallina"
OLD_LEAF = "snap_huevos_camperos"
#: A type that only received a canonical merged away since.
EMPTIED = "snap_claras"
SIBLING = "snap_huevos_codorniz"
#: The products of the crawl: (SKU, name, on sale).
PRODUCTS = (
    ("1", "Huevos camperos L", True),
    ("2", "Huevos camperos L docena", True),
    ("3", "Huevos camperos L retirados", False),
    ("4", "Huevos M", True),
    ("5", "Huevos sin leer", True),
    ("6", "Claras", True),
)


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("catalog_snapshot", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        db = Session(bind=connection)
        # Another suite may have left a catalog behind: this one starts from none.
        db.execute(text("truncate chain, category, canonical_product cascade"))
        _seed(db)
        yield db
        db.close()
        transaction.rollback()


def _seed(db: Session) -> None:
    """What the packaged seed and a crawl bring, without any curated data."""
    db.execute(text("insert into chain (code, name) values ('snap', 'Snap')"))
    for key, parent, level, unit in (
        ("snap_frescos", None, 1, None),
        (FAMILY, "snap_frescos", 2, None),
        (TYPE, FAMILY, 3, "ud"),
        (OLD_LEAF, FAMILY, 3, "ud"),
        (SIBLING, FAMILY, 3, "ud"),
        (EMPTIED, FAMILY, 3, "ud"),
    ):
        db.execute(
            text(
                "insert into category (key, name, parent_id, level, base_unit) values "
                "(:key, :key, (select id from category where key = :parent), :level, :unit)"
            ),
            {"key": key, "parent": parent, "level": level, "unit": unit},
        )
    db.execute(
        text(
            "with recursive tree as (select id as a, id as d, 0 as depth from category "
            "  union all select t.a, c.id, t.depth + 1 from tree t "
            "  join category c on c.parent_id = t.d) "
            "insert into category_closure (ancestor_id, descendant_id, depth) select * from tree"
        )
    )
    for position, (key, values) in enumerate(
        (("crianza", ("suelo", "campero")), ("talla", ("l", "m")))
    ):
        characteristic = db.execute(
            text(
                "insert into characteristic (family_category_id, key, name, role, leaf_keys, "
                "  position, schema_version) values "
                "  ((select id from category where key = :family), "
                "  :key, :key, 'separates', :leaves, :position, 1) returning id"
            ),
            {
                "family": FAMILY,
                "key": key,
                "leaves": [TYPE, OLD_LEAF, SIBLING],
                "position": position,
            },
        ).scalar_one()
        for index, value in enumerate(values):
            db.execute(
                text(
                    "insert into characteristic_value (characteristic_id, key, name, ordinary) "
                    "values (:characteristic, :value, :value, :ordinary)"
                ),
                {"characteristic": characteristic, "value": value, "ordinary": index == 0},
            )
    _crawl(db)


def _crawl(db: Session) -> None:
    for sku, name, active in PRODUCTS:
        db.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
                "  is_active) values ((select id from chain where code = 'snap'), :sku, :name, "
                "  12, 'ud', :active)"
            ),
            {"sku": sku, "name": name, "active": active},
        )


def _curate(db: Session) -> None:
    """The work a crawl does not bring back."""
    for name, variant, skus in (
        ("Huevos camperos", "campero|talla:l", ["1", "2", "3"]),
        ("Huevos", "talla:m", ["4"]),
        ("Claras", "", ["6"]),
    ):
        db.execute(
            text(
                "with made as (insert into canonical_product (category_id, name, variant_key, "
                "  base_unit, default_quantity) values "
                "  ((select id from category where key = :leaf), :name, :variant, 'ud', 12) "
                "  returning id) "
                "update chain_product set canonical_id = made.id, match_method = 'review' "
                "from made where chain_sku = any(:skus)"
            ),
            {
                "leaf": EMPTIED if name == "Claras" else TYPE,
                "name": name,
                "variant": variant,
                "skus": skus,
            },
        )
    for sku, key, value, status, source, models in (
        ("1", "crianza", "campero", "value", "leaf_migration", []),
        ("1", "talla", "l", "value", "agreed", ["a", "b"]),
        ("2", "crianza", "campero", "value", "rule", []),
        ("2", "talla", None, "unknown", "agreed", ["a", "b"]),
        ("3", "talla", None, "not_applicable", "rule", []),
        ("4", "talla", "m", "value", "rule", []),
        ("5", "talla", "m", "value", "rule", []),
    ):
        db.execute(
            text(
                "insert into product_characteristic (chain_product_id, characteristic_id, "
                "  value_key, status, source, models, schema_version) values "
                "  ((select id from chain_product where chain_sku = :sku), "
                "  (select id from characteristic where key = :key), :value, :status, :source, "
                "  :models, 1)"
            ),
            {
                "sku": sku,
                "key": key,
                "value": value,
                "status": status,
                "source": source,
                "models": models,
            },
        )
    # One undone consolidation, which must stay out, and one in force.
    for undone in ("now()", "null"):
        db.execute(
            text(
                "insert into category_consolidation (family_category_id, source, mapping, "
                f"  undone_at) select id, 'snap.json', '{{}}', {undone} from category "
                "where key = :family"
            ),
            {"family": FAMILY},
        )
    params = {"old": OLD_LEAF, "new": TYPE, "sibling": SIBLING}
    for statement in (
        "insert into category_consolidation_leaf (consolidation_id, old_category_id, "
        "  new_category_id, implied_values) "
        'select k.id, o.id, n.id, \'{"crianza": "campero"}\' '
        "from category_consolidation k, category o, category n "
        "where o.key = :old and n.key = :new",
        "insert into category_consolidation_canonical (consolidation_id, canonical_id, "
        "  old_category_id, new_category_id, old_variant_key, new_variant_key) "
        "select k.id, c.id, o.id, n.id, 'talla:l', c.variant_key "
        "from category_consolidation k, canonical_product c, category o, category n "
        "where c.name = 'Huevos camperos' and o.key = :old and n.key = :new",
        "insert into category_consolidation_link (consolidation_id, canonical_id, category_id, "
        "  accepted, source, created_at) "
        "select k.id, c.id, o.id, true, 'author', now() "
        "from category_consolidation k, canonical_product c, category o "
        "where c.name = 'Huevos' and o.key = :old",
        "insert into canonical_product (category_id, name, variant_key, base_unit, merged_into) "
        "select category_id, 'Claras viejas', '', 'ud', id from canonical_product "
        "where name = 'Claras'",
        "insert into category_consolidation_canonical (consolidation_id, canonical_id, "
        "  old_category_id, new_category_id, old_variant_key, new_variant_key) "
        "select k.id, c.id, o.id, c.category_id, '', '' "
        "from category_consolidation k, canonical_product c, category o "
        "where c.name = 'Claras viejas' and o.key = :old",
        "insert into catalog_leaf_proposal (category_key, category_name, signals_json, "
        "  product_ids_json) select key, name, '[]', '[]' from category where key = :sibling",
        "insert into canonical_category_link (canonical_id, category_id, accepted, source) "
        "select c.id, s.id, false, 'author' from canonical_product c, category s "
        "where c.name = 'Huevos' and s.key = :sibling",
    ):
        used = {key: value for key, value in params.items() if f":{key}" in statement}
        db.execute(text(statement), used)
    db.execute(
        text("update category set forms = '{huevos de codorniz}' where key = :key"),
        {"key": SIBLING},
    )
    refresh_canonical_ordinary(db)
    refresh_canonical_facets(db)


def _forget(db: Session) -> None:
    """Back to a new crawl: other ids, no canonical layer."""
    db.execute(text("truncate canonical_product, chain_product, category_consolidation cascade"))
    db.execute(text("delete from catalog_leaf_proposal"))
    _crawl(db)


def _export(script: ModuleType, db: Session, folder: Path) -> tuple[Path, Path]:
    files = folder / "snapshot.json", folder / "characteristics.json"
    script.write_snapshot(files[0], script.export(db))
    script.write_snapshot(files[1], script.export_characteristics(db), ("products",))
    return files


def _restore(
    script: ModuleType, db: Session, files: tuple[Path, Path], folder: Path
) -> Counter[str]:
    snapshot = script.read_snapshot(files[0])
    script.restore_categories(db, snapshot)
    stats: Counter[str] = Counter()
    located = script._locate(db, snapshot, stats)
    script.stage_unmatched(db, located, stats)
    grouping = folder / "grouping.json"
    groups = script.build_grouping(db, located, stats)
    grouping.write_text(json.dumps({"groups": groups}), encoding="utf-8")
    plan = plan_regroup(db, load_grouping(grouping))
    apply_regroup(db, plan, source="test", run_id=None, dry_run=False)
    return script.finish(db, snapshot, script.read_characteristics(files[1]))


def _columns(db: Session) -> list[tuple]:
    return [
        tuple(row)
        for row in db.execute(
            text(
                "select name, variant_key, base_unit, default_quantity, ordinary, unusual, facets "
                "from canonical_product where merged_into is null order by name"
            )
        )
    ]


def _leaf(db: Session, key: str = OLD_LEAF) -> dict[str, object]:
    info = load_categories(db, {key})[key]
    names = dict(db.execute(text("select id, name from canonical_product")).all())
    return {
        "type": info.category_id,
        "translated": info.translated,
        "implied": info.implied,
        "values": info.own_value_ids,
        "members": {names[member] for member in info.members},
    }


def test_round_trip_gives_the_same_catalog_and_the_same_files(script, session, tmp_path) -> None:
    _curate(session)
    files = _export(script, session, tmp_path)
    first = [file.read_bytes() for file in files]
    columns, leaf = _columns(session), _leaf(session)
    emptied = _leaf(session, EMPTIED)
    assert emptied["translated"]
    assert leaf["translated"]
    assert leaf["members"] == {"Huevos", "Huevos camperos", "Claras viejas"}

    _forget(session)
    assert not _leaf(session)["translated"]
    stats = _restore(script, session, files, tmp_path)

    assert stats["characteristic values stored"] == 7
    assert stats["consolidations restored"] == 1
    assert _columns(session) == columns
    assert _leaf(session) == leaf
    assert _leaf(session, EMPTIED) == emptied
    assert [file.read_bytes() for file in _export(script, session, tmp_path)] == first


def test_finish_twice_changes_nothing(script, session, tmp_path) -> None:
    _curate(session)
    files = _export(script, session, tmp_path)
    _forget(session)
    _restore(script, session, files, tmp_path)
    again = script.finish(
        session, script.read_snapshot(files[0]), script.read_characteristics(files[1])
    )
    assert again["characteristic values stored"] == 0
    assert again["consolidations restored"] == 0
    assert again["variant keys set from the snapshot"] == 0
    assert again["links restored"] == 0


@pytest.mark.parametrize("command_name", ["restore", "finish"])
def test_a_database_without_products_is_left_as_it_is(
    script, session, tmp_path, monkeypatch, capsys, command_name
) -> None:
    _curate(session)
    path, _characteristics = _export(script, session, tmp_path)
    _forget(session)
    session.execute(text("truncate chain_product cascade"))
    session.execute(text("delete from category_consolidation"))
    monkeypatch.setattr(script, "session_scope", lambda: nullcontext(session))
    grouping = tmp_path / "empty.json"
    arguments = [command_name, str(path), "--grouping", str(grouping), "--apply"]
    monkeypatch.setattr(sys, "argv", ["catalog_snapshot.py", *arguments])

    assert script.main() == 1

    assert "no products" in capsys.readouterr().err
    assert not grouping.exists()
    assert session.execute(text("select count(*) from category_consolidation")).scalar_one() == 0


def test_the_files_hold_no_sku_name_or_undone_consolidation(script, session, tmp_path) -> None:
    _curate(session)
    files = _export(script, session, tmp_path)
    snapshot, characteristics = (json.loads(f.read_text(encoding="utf-8")) for f in files)
    assert len(snapshot["consolidations"]) == 1
    assert "retirados" not in files[0].read_text(encoding="utf-8")
    # The unmatched product keeps its values too.
    assert characteristics["counts"] == {"lines": 5, "values": 7}


def test_a_value_the_schema_lost_is_counted_and_left_out(script, session, tmp_path) -> None:
    _curate(session)
    files = _export(script, session, tmp_path)
    _forget(session)
    session.execute(text("delete from characteristic_value where key = 'm'"))
    stats = _restore(script, session, files, tmp_path)
    assert stats["characteristic values the schema no longer has"] == 2
    assert stats["characteristic values stored"] == 5


def test_a_format_3_snapshot_is_still_read(script, tmp_path) -> None:
    old = tmp_path / "old.json"
    old.write_text(
        '{"format":3,"schema_revision":"0031","categories":[],"canonicals":[],"links":[]}',
        encoding="utf-8",
    )
    assert script.read_snapshot(old)["consolidations"] == []
