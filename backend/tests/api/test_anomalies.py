"""`GET /api/anomalies`: read-only listing of the price watcher's anomalies (ADR 0022)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

_INSERT_SQL = (
    "insert into price_anomaly (chain_id, product_id, anomaly_kind, classification, severity, "
    "status, observed_value, baseline_value, delta_pct, summary, evidence_json, policy_name, "
    "model_name, detected_at, last_seen_at) "
    "values (:chain, :product, :kind, :classification, :severity, :status, :observed, :baseline, "
    ":delta, :summary, cast(:evidence as jsonb), :policy, :model, :detected_at, :detected_at) "
    "returning id"
)


@pytest.fixture(autouse=True)
def _clear_anomalies(session: Session):
    session.execute(text("delete from price_anomaly"))
    session.commit()
    return


def _chain(session: Session, code: str = "mercadona") -> int:
    return session.execute(
        text("select id from chain where code = :code"), {"code": code}
    ).scalar_one()


def _insert(
    session: Session,
    chain_id: int,
    *,
    kind: str,
    classification: str = "market_event",
    severity: str = "medium",
    status: str = "open",
    detected_at: datetime | None = None,
    delta_pct: float | None = None,
    observed: float | None = None,
    baseline: float | None = None,
    product_id: int | None = None,
    evidence: dict | None = None,
) -> str:
    anomaly_id = session.execute(
        text(_INSERT_SQL),
        {
            "chain": chain_id,
            "product": product_id,
            "kind": kind,
            "classification": classification,
            "severity": severity,
            "status": status,
            "observed": observed,
            "baseline": baseline,
            "delta": delta_pct,
            "summary": f"Synthetic {kind}",
            "evidence": json.dumps(evidence or {}),
            "policy": "test_policy",
            "model": "test_model",
            "detected_at": detected_at or datetime.now(UTC),
        },
    ).scalar_one()
    session.commit()
    return str(anomaly_id)


def _get(client, **params) -> dict:
    response = client.get("/api/anomalies", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_default_lists_only_open(client, session):
    chain_id = _chain(session)
    open_id = _insert(session, chain_id, kind="price_spike")
    _insert(session, chain_id, kind="price_drop", status="resolved")
    _insert(session, chain_id, kind="shrinkflation", status="dismissed")

    body = _get(client)

    assert [item["id"] for item in body["items"]] == [open_id]
    assert body["count"] == 1


def test_status_filter(client, session):
    chain_id = _chain(session)
    _insert(session, chain_id, kind="price_spike")
    resolved_id = _insert(session, chain_id, kind="price_drop", status="resolved")

    body = _get(client, status="resolved")

    assert [item["id"] for item in body["items"]] == [resolved_id]


def test_severity_filter(client, session):
    chain_id = _chain(session)
    _insert(session, chain_id, kind="price_spike", severity="low")
    critical_id = _insert(session, chain_id, kind="price_drop", severity="critical")

    body = _get(client, severity="critical")

    assert [item["id"] for item in body["items"]] == [critical_id]


def test_kind_filter(client, session):
    chain_id = _chain(session)
    _insert(session, chain_id, kind="price_spike")
    drop_id = _insert(session, chain_id, kind="price_drop")

    body = _get(client, kind="price_drop")

    assert [item["id"] for item in body["items"]] == [drop_id]


def test_classification_filter(client, session):
    chain_id = _chain(session)
    _insert(session, chain_id, kind="price_spike", classification="market_event")
    error_id = _insert(session, chain_id, kind="price_drop", classification="data_error")

    body = _get(client, classification="data_error")

    assert [item["id"] for item in body["items"]] == [error_id]


def test_chain_filter(client, session):
    mercadona = _chain(session, "mercadona")
    dia = _chain(session, "dia")
    _insert(session, mercadona, kind="price_spike")
    dia_id = _insert(session, dia, kind="price_drop")

    body = _get(client, chain="dia")

    assert [item["id"] for item in body["items"]] == [dia_id]


def test_all_returns_every_status(client, session):
    chain_id = _chain(session)
    _insert(session, chain_id, kind="price_spike")
    _insert(session, chain_id, kind="price_drop", status="resolved")
    _insert(session, chain_id, kind="shrinkflation", status="dismissed")

    body = _get(client, status="all")

    assert body["count"] == 3
    assert {item["status"] for item in body["items"]} == {"open", "resolved", "dismissed"}


def test_order_is_severity_then_recency(client, session):
    chain_id = _chain(session)
    now = datetime.now(UTC)
    low_id = _insert(session, chain_id, kind="price_spike", severity="low", detected_at=now)
    critical_id = _insert(
        session, chain_id, kind="price_drop", severity="critical", detected_at=now
    )
    high_id = _insert(
        session, chain_id, kind="unit_price_outlier", severity="high", detected_at=now
    )
    medium_id = _insert(session, chain_id, kind="shrinkflation", severity="medium", detected_at=now)

    body = _get(client, status="all")

    assert [item["id"] for item in body["items"]] == [
        critical_id,
        high_id,
        medium_id,
        low_id,
    ]


def test_totals_cover_the_filtered_set_beyond_the_limit(client, session):
    chain_id = _chain(session)
    now = datetime.now(UTC)
    _insert(session, chain_id, kind="price_spike", severity="critical", detected_at=now)
    _insert(
        session,
        chain_id,
        kind="price_drop",
        severity="medium",
        detected_at=now - timedelta(minutes=5),
    )
    _insert(
        session,
        chain_id,
        kind="unit_price_outlier",
        severity="medium",
        detected_at=now - timedelta(minutes=10),
    )

    body = _get(client, limit=2)

    assert len(body["items"]) == 2
    assert body["count"] == 3
    assert body["totals"]["by_severity"] == {"critical": 1, "medium": 2}
    assert body["totals"]["by_classification"] == {"market_event": 3}


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_bounds_are_validated(client, limit):
    assert client.get("/api/anomalies", params={"limit": limit}).status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"status": "bogus"},
        {"severity": "bogus"},
        {"kind": "bogus"},
        {"classification": "bogus"},
    ],
)
def test_invalid_enums_are_rejected(client, params):
    assert client.get("/api/anomalies", params=params).status_code == 422


def test_empty_table_returns_empty_totals(client):
    body = _get(client)

    assert body == {"items": [], "totals": {"by_classification": {}, "by_severity": {}}, "count": 0}


def test_item_carries_product_and_evidence(client, session, add_product: Callable[..., int]):
    chain_id = _chain(session)
    product_id = add_product("pan_molde", sku="pan-anomaly")
    anomaly_id = _insert(
        session,
        chain_id,
        kind="price_spike",
        product_id=product_id,
        observed=1.50,
        baseline=1.10,
        delta_pct=36.36,
        evidence={"current_price": "1.50", "previous_price": "1.10"},
    )

    body = _get(client)

    item = body["items"][0]
    assert item["id"] == anomaly_id
    assert item["product_id"] == product_id
    assert item["product_name"] == "Producto pan-anomaly"
    assert item["evidence"] == {"current_price": "1.50", "previous_price": "1.10"}
    assert Decimal(item["observed_value"]) == Decimal("1.5")
    assert Decimal(item["baseline_value"]) == Decimal("1.1")
    assert Decimal(item["delta_pct"]) == Decimal("36.36")
    assert item["policy_name"] == "test_policy"
