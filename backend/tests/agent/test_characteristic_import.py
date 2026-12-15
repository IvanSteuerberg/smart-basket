"""Import of the characteristics two models agreed on, and their coverage (decision 0031, E2b).

The database tests seed one family with two leaves and write the answer files the batch scripts
produce: JSON Lines, one product per line, already normalised.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import characteristics_cli
from smart_basket.agent.characteristic_import import ImportReport, coverage, import_answers
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.characteristics import parse_schema, seed_schema

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

A_MODEL = "muse-ember-1.1-free"
B_MODEL = "subq-savant-1.4"
T_MODEL = "deepseek-v4-flash"

SCHEMA: dict[str, Any] = {
    "version": 3,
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
                    ],
                },
                {
                    "key": "grasa",
                    "role": "filter",
                    "plain": "any",
                    "leaves": ["yogur_griego"],
                    "values": [{"key": "entera", "ordinary": True}],
                },
            ],
        }
    ],
}


@pytest.fixture(scope="module")
def engine():
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        db = Session(bind=connection)
        yield db
        db.close()
        transaction.rollback()


def _insert(session: Session, sql: str, **values: Any) -> int:
    return int(session.execute(text(sql + " returning id"), values).scalar_one())


def seed(session: Session) -> dict[str, int]:
    """One family with two leaves, its schema, one canonical and two placed products."""
    session.execute(
        text(
            "truncate product_characteristic, characteristic, chain_product, canonical_product, "
            "category_closure, category, chain restart identity cascade"
        )
    )
    chain = _insert(session, "insert into chain (code, name) values ('cadena', 'Cadena')")
    root = _insert(
        session, "insert into category (key, name, level) values ('frescos', 'Frescos', 1)"
    )
    family = _insert(
        session,
        "insert into category (key, name, level, parent_id) "
        "values ('yogures', 'Yogures', 2, :root)",
        root=root,
    )
    leaf = _insert(
        session,
        "insert into category (key, name, level, parent_id, base_unit) "
        "values ('yogur', 'Yogur', 3, :family, 'kg')",
        family=family,
    )
    _insert(
        session,
        "insert into category (key, name, level, parent_id, base_unit) "
        "values ('yogur_griego', 'Yogur griego', 3, :family, 'kg')",
        family=family,
    )
    canonical = _insert(
        session,
        "insert into canonical_product (category_id, name, base_unit) "
        "values (:leaf, 'Yogur natural', 'kg')",
        leaf=leaf,
    )
    seed_schema(session, parse_schema(SCHEMA))

    def product(sku: str, name: str, canonical_id: int | None) -> int:
        return _insert(
            session,
            "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method, "
            "base_quantity, base_unit, pack_count) "
            "values (:chain, :sku, :name, :canonical, :method, 0.125, 'kg', 1)",
            chain=chain,
            sku=sku,
            name=name,
            canonical=canonical_id,
            method="rule" if canonical_id is not None else None,
        )

    # The model tests use names no rule reads; a test that wants a rule changes the name.
    return {
        "family": family,
        "plain": product("1", "Yogur MARCA 125 g", canonical),
        "strawberry": product("2", "Yogur MARCA 250 g", canonical),
        "loose": product("3", "Yogur sin ficha MARCA 125 g", None),
    }


def write_answers(path: Path, model: str, rows: dict[int, dict[str, str]]) -> Path:
    """One JSON Lines answer file, as the batch scripts leave it."""
    path.write_text(
        "".join(
            json.dumps({"product_id": product_id, "model": model, "values": values}) + "\n"
            for product_id, values in rows.items()
        ),
        encoding="utf-8",
    )
    return path


def stored(session: Session, product_id: int) -> tuple | None:
    """The one row a product has: value, status, source, models and schema version."""
    row = session.execute(
        text(
            "select value_key, status, source, models, schema_version from product_characteristic "
            "where chain_product_id = :id"
        ),
        {"id": product_id},
    ).one_or_none()
    return None if row is None else tuple(row)


def test_equal_answers_are_stored_as_agreed(session: Session, tmp_path: Path) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed, report.tiebreak, report.pending) == (1, 1, 0, 0)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )


def test_a_disagreement_waits_for_a_tiebreak_that_agrees_with_one_of_them(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed, report.pending) == (0, 0, 1)
    assert stored(session, ids["plain"]) is None
    assert report.pending_items == [
        {
            "product_id": ids["plain"],
            "characteristic": "sabor",
            "answers": {"a": "natural", "b": "fresa", "t": None},
        }
    ]

    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "natural"}})
    report = import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    assert (report.stored, report.tiebreak, report.pending) == (1, 1, 0)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "tiebreak",
        [A_MODEL, T_MODEL],
        3,
    )


def test_answers_are_stripped_and_lowercased_before_comparison(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": " Natural "}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "NATURAL"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed) == (1, 1)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )


def test_a_reimport_replaces_a_tiebreak_row_once_both_models_agree(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})
    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "natural"}})
    import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})
    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed, report.tiebreak) == (1, 1, 0)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )


def test_a_reimport_that_leaves_a_pair_pending_deletes_the_stale_row(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})
    import_answers(session, file_a, file_b, None, dry_run=False)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )

    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})
    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert report.pending == 1
    assert stored(session, ids["plain"]) is None

    # A tiebreak row is stale too once a re-import leaves the pair pending again.
    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "natural"}})
    import_answers(session, file_a, file_b, tiebreak, dry_run=False)
    assert stored(session, ids["plain"]) == (
        "natural",
        "value",
        "tiebreak",
        [A_MODEL, T_MODEL],
        3,
    )

    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "otra"}})
    report = import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    assert report.pending == 1
    assert stored(session, ids["plain"]) is None


def test_no_aplica_and_desconocido_store_their_status_without_a_value(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    answers = {ids["plain"]: {"sabor": "no_aplica"}, ids["strawberry"]: {"sabor": "desconocido"}}
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, answers)
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, answers)

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed, report.pending) == (2, 2, 0)
    assert stored(session, ids["plain"]) == (
        None,
        "not_applicable",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )
    assert stored(session, ids["strawberry"]) == (
        None,
        "unknown",
        "agreed",
        [A_MODEL, B_MODEL],
        3,
    )


def test_a_new_value_and_an_unknown_key_stay_pending_and_are_counted(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(
        tmp_path / "a.jsonl",
        A_MODEL,
        {ids["plain"]: {"sabor": "nuevo:vainilla"}, ids["strawberry"]: {"sabor": "vainilla"}},
    )
    file_b = write_answers(
        tmp_path / "b.jsonl",
        B_MODEL,
        {ids["plain"]: {"sabor": "natural"}, ids["strawberry"]: {"sabor": "vainilla"}},
    )

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.pending, report.invalid) == (0, 2, 2)
    assert report.new_values == Counter({("yogures", "sabor", "vainilla"): 1})
    assert stored(session, ids["plain"]) is None


def test_a_tiebreak_answer_counts_only_when_the_pair_reaches_the_tiebreak(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})
    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "vainilla"}})

    report = import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    assert (report.stored, report.pending, report.invalid) == (0, 1, 1)
    assert report.new_values == Counter()


def test_a_tiebreak_answer_is_ignored_when_one_model_already_stops_the_pair(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(
        tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "nuevo:vainilla"}}
    )
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})
    tiebreak = write_answers(tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "otra"}})

    report = import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    assert (report.stored, report.pending, report.invalid) == (0, 1, 0)
    assert report.new_values == Counter({("yogures", "sabor", "vainilla"): 1})


def test_a_tiebreak_new_value_counts_when_the_pair_reaches_the_tiebreak(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})
    tiebreak = write_answers(
        tmp_path / "t.jsonl", T_MODEL, {ids["plain"]: {"sabor": "nuevo:vainilla"}}
    )

    report = import_answers(session, file_a, file_b, tiebreak, dry_run=False)

    assert (report.stored, report.pending, report.invalid) == (0, 1, 0)
    assert report.new_values == Counter({("yogures", "sabor", "vainilla"): 1})


def test_a_rule_row_is_never_overwritten(session: Session, tmp_path: Path) -> None:
    ids = seed(session)
    characteristic = session.execute(
        text("select id from characteristic where key = 'sabor'")
    ).scalar_one()
    session.execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, schema_version) "
            "values (:product, :characteristic, 'fresa', 'value', 'rule', 3)"
        ),
        {"product": ids["plain"], "characteristic": characteristic},
    )
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.agreed, report.pending) == (0, 0, 0)
    assert stored(session, ids["plain"]) == ("fresa", "value", "rule", [], 3)


def test_a_rule_value_wins_over_two_models_that_agree_on_another(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    session.execute(
        text("update chain_product set name = 'Yogur natural MARCA 125 g' where id = :id"),
        {"id": ids["plain"]},
    )
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "fresa"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "fresa"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.rule, report.agreed, report.pending, report.invalid) == (
        1,
        1,
        0,
        0,
        0,
    )
    assert report.new_values == Counter()
    assert stored(session, ids["plain"]) == ("natural", "value", "rule", [], 3)


def test_a_characteristic_restricted_to_another_leaf_is_ignored(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"grasa": "entera"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"grasa": "entera"}})

    report = import_answers(session, file_a, file_b, None, dry_run=False)

    # The product is in `yogur`, and `grasa` only applies to `yogur_griego`: nothing to decide.
    assert (report.stored, report.pending, report.invalid, report.skipped_products) == (0, 0, 0, 0)
    assert stored(session, ids["plain"]) is None


def test_coverage_counts_the_filled_pairs_and_the_separating_ones_missing(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})
    import_answers(session, file_a, file_b, None, dry_run=False)

    (row,) = coverage(session)
    assert row["family"] == "yogures"
    assert (row["products"], row["pairs"], row["filled"], row["missing"]) == (2, 2, 1, 1)
    assert row["by_status"] == {"value": 1, "not_applicable": 0, "unknown": 0}
    assert row["by_source"] == {"rule": 0, "agreed": 1, "tiebreak": 0, "author": 0}
    assert row["missing_separating"] == ["sabor"]

    # The product without a canonical is skipped by the import and offers no pair to cover.
    unplaced = {ids["strawberry"]: {"sabor": "fresa"}, ids["loose"]: {"sabor": "fresa"}}
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, unplaced)
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, unplaced)
    report = import_answers(session, file_a, file_b, None, dry_run=False)

    assert (report.stored, report.skipped_products) == (1, 1)
    (row,) = coverage(session, "yogures")
    assert (row["products"], row["pairs"], row["filled"], row["missing"]) == (2, 2, 2, 0)
    assert row["missing_separating"] == []
    with pytest.raises(ValueError, match="no_existe"):
        coverage(session, "no_existe")


def test_a_dry_run_reports_what_it_would_store_and_stores_nothing(
    session: Session, tmp_path: Path
) -> None:
    ids = seed(session)
    file_a = write_answers(tmp_path / "a.jsonl", A_MODEL, {ids["plain"]: {"sabor": "natural"}})
    file_b = write_answers(tmp_path / "b.jsonl", B_MODEL, {ids["plain"]: {"sabor": "natural"}})

    report = import_answers(session, file_a, file_b, None, dry_run=True)

    assert (report.stored, report.agreed) == (1, 1)
    assert session.execute(text("select count(*) from product_characteristic")).scalar_one() == 0


# -- the command line ---------------------------------------------------------------------


def test_the_cli_parses_both_commands_and_prints_one_summary_line(capsys) -> None:
    parser = characteristics_cli.build_parser()

    imported = parser.parse_args(["import", "--a", "a.jsonl", "--b", "b.jsonl", "--dry-run"])
    assert (imported.command, imported.tiebreak, imported.dry_run) == ("import", None, True)
    reported = parser.parse_args(["report", "--family", "yogures"])
    assert (reported.command, reported.family) == ("report", "yogures")

    line = characteristics_cli._import_line(
        ImportReport(stored=2, agreed=1, tiebreak=1, pending=3, skipped_products=4), dry_run=True
    )

    assert line.startswith("characteristics: stored=2 (agreed=1, tiebreak=1, rule=0)")
    assert line.endswith("(dry run)")
    assert capsys.readouterr().out == ""


def test_the_coverage_table_prints_a_row_per_family(capsys) -> None:
    characteristics_cli._print_coverage(
        [
            {
                "family": "yogures",
                "products": 120,
                "pairs": 240,
                "filled": 200,
                "missing": 40,
                "by_status": {"value": 150, "not_applicable": 30, "unknown": 20},
                "by_source": {"rule": 0, "agreed": 200, "tiebreak": 0, "author": 0},
                "missing_separating": ["sabor"],
            }
        ]
    )

    header, row = capsys.readouterr().out.splitlines()
    assert header.split() == [
        "family",
        "products",
        "pairs",
        "filled",
        "missing",
        "value",
        "n/a",
        "unknown",
        "rule",
        "agreed",
        "tie",
        "author",
        "separating",
        "missing",
    ]
    assert (row.split()[:5], row.split()[-1]) == (["yogures", "120", "240", "200", "40"], "sabor")
