"""The table of a family's consolidation is validated before it reaches the database (0036)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from smart_basket.agent import catalog_cli
from smart_basket.agent.category_consolidation import LeafEntry, load_mapping, parse_mapping


def test_a_valid_table_is_read_with_its_values_sorted() -> None:
    mapping = parse_mapping(
        {
            "family": "quesos",
            "leaves": [
                {
                    "old": "queso_gouda_lonchas",
                    "new": "queso",
                    "implied": {"variedad": "gouda", "presentacion": "lonchas"},
                },
                {"old": "tabla_de_quesos", "new": "tabla_de_quesos"},
            ],
        }
    )

    assert mapping.family == "quesos"
    assert mapping.leaves == (
        LeafEntry(
            "queso_gouda_lonchas", "queso", (("presentacion", "lonchas"), ("variedad", "gouda"))
        ),
        LeafEntry("tabla_de_quesos", "tabla_de_quesos"),
    )
    assert mapping.leaves[1].kept
    assert mapping.as_json()["leaves"][0]["implied"] == {
        "presentacion": "lonchas",
        "variedad": "gouda",
    }


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "expected an object"),
        ({"family": "Quesos", "leaves": []}, "invalid family"),
        ({"family": "quesos", "leaves": []}, "non-empty list"),
        ({"family": "quesos", "leaves": ["queso"]}, "not an object"),
        ({"family": "quesos", "leaves": [{"old": "queso gouda", "new": "queso"}]}, "invalid `old`"),
        ({"family": "quesos", "leaves": [{"old": "queso_gouda"}]}, "invalid `new`"),
        (
            {
                "family": "quesos",
                "leaves": [
                    {"old": "queso_gouda", "new": "queso"},
                    {"old": "queso_gouda", "new": "queso"},
                ],
            },
            "appears twice",
        ),
        (
            {
                "family": "quesos",
                "leaves": [{"old": "queso_gouda", "new": "queso", "implied": ["gouda"]}],
            },
            "invalid `implied`",
        ),
        (
            {
                "family": "quesos",
                "leaves": [{"old": "queso_gouda", "new": "queso", "implied": {"variedad": 3}}],
            },
            "invalid value",
        ),
        (
            {
                "family": "quesos",
                "leaves": [{"old": "queso", "new": "queso", "implied": {"variedad": "gouda"}}],
            },
            "kept as a type",
        ),
        (
            {
                "family": "quesos",
                "leaves": [
                    {"old": "queso_gouda", "new": "queso_lonchas"},
                    {"old": "queso_lonchas", "new": "queso"},
                ],
            },
            "itself moved",
        ),
    ],
)
def test_an_invalid_table_is_refused(data: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_mapping(data)


def test_load_mapping_reports_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "quesos.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid JSON"):
        load_mapping(path)


def test_load_mapping_reads_a_file(tmp_path: Path) -> None:
    path = tmp_path / "quesos.json"
    path.write_text(
        json.dumps({"family": "quesos", "leaves": [{"old": "queso_gouda", "new": "queso"}]}),
        encoding="utf-8",
    )

    assert load_mapping(path).leaves == (LeafEntry("queso_gouda", "queso"),)


def test_the_cli_parses_consolidate_and_undo() -> None:
    parser = catalog_cli.build_parser()

    consolidate = parser.parse_args(["consolidate", "--mapping", "quesos.json", "--dry-run"])
    undo = parser.parse_args(["undo-consolidation", "--consolidation-id", "7"])

    assert consolidate.command == "consolidate"
    assert consolidate.dry_run
    assert undo.consolidation_id == 7
