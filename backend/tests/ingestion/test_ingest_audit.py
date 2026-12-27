"""Batch checks need neither a browser nor a database."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from smart_basket.worker.ingest_audit import Run, audit

START = datetime(2026, 12, 27, 5, 7, tzinfo=UTC)


def run(number, chain, start, end, status="succeeded", reason="", url=None):
    return Run(
        number,
        chain,
        "A",
        START + timedelta(seconds=start),
        START + timedelta(seconds=end) if end is not None else None,
        status,
        10,
        [{"url": url, "error": reason}] if reason else [],
    )


def test_counts_overlap_once_at_three_sources_and_checks_limit():
    runs = [run(3, "lupa", 5, 10), run(2, "dia", 2, 8), run(1, "aldi", 0, 7)]
    report = audit(runs, {"lupa/A", "dia/A", "aldi/A"}, 2, True)
    assert report["span_seconds"] == 10
    assert report["parallel_seconds"] == 6
    assert report["peak_runs"] == report["peak_sources"] == 3
    assert report["issues"] == ["peak 3 exceeds limit 2"]


def test_touching_reads_are_serial_and_offer_denial_does_not_block_radarsuper():
    runs = [
        run(
            1, "carrefour", 0, 5, "succeeded", "HTTP 403; offers stop", "https://www.carrefour.es/x"
        ),
        run(2, "alcampo", 5, 8),
    ]
    report = audit(runs, {"carrefour/A", "alcampo/A"}, 1, True)
    assert report["runs"][0]["denied"] == ["https://www.carrefour.es"]
    assert report["warning_counts"] == {"carrefour_offers": 1}
    assert report["issues"] == ["no overlap between independent sources"]


def test_successful_targets_keep_warnings_by_zone_without_exposing_error_details():
    reason = (
        "category private-name: only 1 of 10 available products seen; "
        "its unseen products stay available for up to a week"
    )
    dia = run(1, "dia", 0, 1, reason=reason)
    dia.errors.append({"url": "A", "error": reason})
    other_zone = replace(run(2, "dia", 1, 2), zone="B")
    aldi = run(
        3, "aldi", 2, 3, reason="private-name", url="https://www.aldi.es/api/offer/es/current"
    )
    report = audit([dia, other_zone, aldi], {"dia/A", "dia/B", "aldi/A"}, 1, False)
    assert report["issues"] == []
    assert report["final_status"] == {"succeeded": 3}
    assert report["warning_counts"] == {"category_retention": 2, "aldi_offers": 1}
    assert report["warning_target_count"] == 2
    assert report["warning_targets"] == {
        "dia/A": {"status": "succeeded", "counts": {"category_retention": 2}},
        "aldi/A": {"status": "succeeded", "counts": {"aldi_offers": 1}},
    }
    assert "private-name" not in repr(report)


DELIVERY = "https://www.elcorteingles.es/api/food-firefly/set-delivery-cp/"


@pytest.mark.parametrize(
    ("chain", "reason", "url", "kind"),
    [
        ("elcorteingles", "HTTP 403", DELIVERY, "eci_delivery"),
        ("elcorteingles", "HTTP 403", DELIVERY + "?cp=private", "catalog"),
        ("elcorteingles", "HTTP 403", None, "catalog"),
        ("elcorteingles", "Initial navigation HTTP 403", "/", "eci_initial_403"),
        ("elcorteingles", "Unverified delivery postcode for zone A", "/", "eci_zone_unverified"),
        ("elcorteingles", "Delivery postcode B differs from zone A", "/", "eci_zone_unverified"),
        ("aldi", "HTTP 500", "https://www.aldi.es/products", "catalog"),
        ("carrefour", "HTTP 500", "https://www.carrefour.es.example/x", "catalog"),
    ],
)
def test_failed_catalog_warning_scope(chain, reason, url, kind):
    attempt = run(1, chain, 0, 2, "failed", reason, url)
    report = audit([attempt], {attempt.target}, 1, False)
    assert report["issues"] == ["incomplete final coverage"]
    assert report["warning_targets"][attempt.target] == {"status": "failed", "counts": {kind: 1}}
    assert "private" not in repr(report)


def test_shared_host_overlap_does_not_count_as_parallel_sources():
    runs = [run(1, "carrefour", 0, 6), run(2, "alcampo", 5, 8)]
    report = audit(runs, {"carrefour/A", "alcampo/A"}, 3, False)
    assert report["peak_runs"] == 2
    assert report["peak_sources"] == 1
    assert report["parallel_seconds"] == 0
    assert report["issues"] == ["2: concurrent reads of radarsuper"]


@pytest.mark.parametrize(
    ("chain", "reason", "next_chain"),
    [
        ("carrefour", "HTTP 403", "alcampo"),
        ("dia", "could not bind postal code 24001: HTTP 429", "dia"),
        ("elcorteingles", "Initial navigation HTTP 401", "elcorteingles"),
        ("elcorteingles", "Delivery postcode 28224 differs from zone 24001", "elcorteingles"),
    ],
)
def test_read_after_a_stop_is_reported(chain, reason, next_chain):
    runs = [run(1, chain, 0, 6, "failed", reason), run(2, next_chain, 7, 9)]
    report = audit(runs, {r.target for r in runs}, 1, False)
    assert "2: read after refusal or zone rejection" in report["issues"]


def test_one_retry_recovers_coverage_but_a_third_read_is_a_duplicate():
    runs = [run(1, "dia", 0, 2, "failed", "HTTP 500"), run(2, "dia", 3, 5)]
    report = audit(runs[::-1], {"dia/A"}, 1, False)
    assert report["warning_counts"] == report["warning_targets"] == {}
    assert report["warning_target_count"] == 0
    assert report["issues"] == []
    assert report["repeated"] == ["dia/A"]
    assert report["final_status"] == {"succeeded": 1}
    runs.append(run(3, "dia", 7, 8))
    assert audit(runs, {"dia/A"}, 1, False)["issues"] == ["3: unexpected repeat of dia/A"]


def test_retry_must_wait_for_other_sources_to_finish():
    runs = [run(1, "dia", 0, 2, "failed"), run(2, "aldi", 1, 7), run(3, "dia", 3, 5)]
    report = audit(runs, {"dia/A", "aldi/A"}, 2, True)
    assert report["issues"] == ["3: retry before first pass finished"]


def test_unfinished_and_abandoned_attempts_do_not_inflate_times_or_coverage():
    runs = [
        run(1, "dia", 0, 90, "failed", "abandoned run"),
        run(2, "lupa", 1, None, "running"),
        run(3, "aldi", 2, 5, "partial"),
    ]
    report = audit(runs, {"dia/A", "lupa/A", "aldi/A", "gadis/A"}, 3, False)
    assert report["missing"] == ["gadis/A"]
    assert "incomplete final coverage" in report["issues"]
    assert report["span_seconds"] == 3
    assert report["peak_runs"] == 1
