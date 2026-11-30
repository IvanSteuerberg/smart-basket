"""OLTP/OLAP consistency validation of the BI facts (FR-29, FR-31, FR-34)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from smart_basket.bi.facts import refresh_bi, validate_bi_consistency
from tests.bi.test_facts import D1, D2, K1, R1, URL, engine, session, world  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture
def refreshed(session, world):  # noqa: F811
    refresh_bi(session, start_date=D1, end_date=D2)
    session.commit()
    return session


@pytest.mark.parametrize("day", [D1, D2])
def test_consistent_data_has_no_issues(refreshed, day):
    assert validate_bi_consistency(refreshed, day) == ()


def test_detects_a_changed_recommendation(refreshed):
    refreshed.execute(
        text(
            "update bi.fact_recommendation set total_cost = total_cost + 1 "
            "where recommendation_id = :r"
        ),
        {"r": R1},
    )
    issues = validate_bi_consistency(refreshed, D1)
    assert [issue.check for issue in issues] == ["recommendation_total_cost"]
    assert validate_bi_consistency(refreshed, D2) == ()


def test_detects_a_missing_recommendation_and_its_lines(refreshed):
    refreshed.execute(
        text("delete from bi.fact_recommendation where recommendation_id = :r"), {"r": R1}
    )
    checks = {issue.check for issue in validate_bi_consistency(refreshed, D1)}
    assert checks == {"recommendation_count", "recommendation_total_cost", "recommendation_lines"}


def test_detects_a_changed_price_fact(refreshed):
    refreshed.execute(
        text("update bi.fact_price_category_daily set products = products + 1 where date_key = :k"),
        {"k": K1},
    )
    issues = validate_bi_consistency(refreshed, D1)
    assert {issue.check for issue in issues} == {"price_products"}
    assert issues[0].expected != issues[0].actual


def test_detects_too_many_promotions(refreshed):
    refreshed.execute(
        text("update bi.fact_promotion_daily set promotions = promotions + 5 where date_key = :k"),
        {"k": K1},
    )
    checks = {issue.check for issue in validate_bi_consistency(refreshed, D1)}
    assert checks == {"promotions_active"}
