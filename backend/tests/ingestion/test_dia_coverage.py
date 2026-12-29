"""Replay checks for the transition from partial to complete Dia listings."""

import gzip
import hashlib
import runpy
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_dia_coverage.py"
coverage = runpy.run_path(str(SCRIPT))


def test_api_and_html_pages_share_an_archive_category():
    category = coverage["listing_category"]
    assert category("/api/v1/plp-back/reduced/a/c/L2195?navigation=L2195&page=1") == "L2195"
    assert category("/a/b/pag-2/c/L2195") == "L2195"
    with pytest.raises(SystemExit, match="Unrecognized"):
        category("/a/b/pag-2/c/")


def _archive(day, status, products):
    return coverage["Archive"](
        datetime(2026, 12, day, tzinfo=UTC),
        len(products),
        status,
        products=dict.fromkeys(products, "cakes"),
        categories={"cakes"},
    )


@pytest.mark.parametrize("final", ["partial", "succeeded"])
def test_equal_total_can_hide_a_return_a_new_product_and_two_absences(final, capsys):
    archives = {
        1: _archive(23, "succeeded", ["a", "b", "c", "d"]),
        2: _archive(24, "partial", ["a", "b", "d"]),
        3: _archive(25, final, ["a", "c", "e"]),
    }
    coverage["validate"](archives, 1, 3)
    coverage["report"](archives)
    result = capsys.readouterr().out
    assert "previous_only=2 current_only=2 new_in_window=1 returned=1" in result
    assert "absent=2 held=0 would_be_unavailable=2" in result


def test_a_complete_run_in_the_middle_must_be_used_as_the_new_baseline():
    archives = {day: _archive(day, "succeeded", ["a"]) for day in (23, 24, 25)}
    with pytest.raises(SystemExit, match="resets the baseline"):
        coverage["validate"](archives, 23, 25)
    archives[24].status = "partial"
    archives[24].expected = 2
    with pytest.raises(SystemExit, match="recorded product counts differ"):
        coverage["validate"](archives, 23, 25)


def test_a_recovered_catalog_only_holds_recent_absences_in_a_collapsed_category(capsys):
    baseline = _archive(10, "succeeded", list("abcdefghijklmnopqrst"))
    partial = _archive(24, "partial", ["a", "b", "c"])
    current = _archive(27, "succeeded", ["a", "b"])
    # Another category keeps the overall catalog above the completeness threshold.
    for archive in (baseline, partial, current):
        archive.products.update({str(i): "other" for i in range(20)})
        archive.categories.add("other")
        archive.expected += 20
    coverage["report"]({1: baseline, 2: partial, 3: current})
    result = capsys.readouterr().out
    assert "absent=18 held=1 would_be_unavailable=17" in result
    assert "older_than_hold=17" in result


def test_a_wrong_capture_cannot_change_the_archive_counts(tmp_path):
    path = tmp_path / "listing.gz"
    body = b'{"plp_items":[{"object_id":"one","units_in_stock":1}]}'
    path.write_bytes(gzip.compress(body))
    archive = _archive(23, "succeeded", [])
    with pytest.raises(SystemExit, match="Unexpected Dia archive content"):
        archive.read("cakes", path, "0" * 64)
    assert archive.products == {}
    archive.read("cakes", path, hashlib.sha256(body).hexdigest())
    assert archive.products == {"one": "cakes"}
