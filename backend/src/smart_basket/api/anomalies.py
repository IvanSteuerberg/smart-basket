"""Price watcher anomalies (ADR 0022, iteration 19 E3).

A read-only listing over `price_anomaly` for the web and for operators. The totals cover the
whole filtered set, not just the requested page, so a dashboard can show the breakdown while
the table pages through the rows. Rows are ordered by severity (critical first) and then by
recency.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db.engine import get_session

router = APIRouter(tags=["watcher"])

SessionDep = Annotated[Session, Depends(get_session)]

StatusFilter = Literal["open", "acknowledged", "resolved", "dismissed", "all"]
SeverityFilter = Literal["low", "medium", "high", "critical"]
KindFilter = Literal[
    "price_spike",
    "price_drop",
    "unit_price_outlier",
    "shrinkflation",
    "promo_anomaly",
    "ingest_drop",
]
ClassificationFilter = Literal["market_event", "data_error", "false_positive", "needs_review"]

#: Severity rank used by the ordering clause (critical first).
_SEVERITY_ORDER = (
    "case a.severity when 'critical' then 0 when 'high' then 1 when 'medium' then 2 else 3 end"
)


class AnomalyItem(BaseModel):
    id: UUID
    anomaly_kind: str
    classification: str
    severity: str
    status: str
    chain_code: str
    chain_name: str
    product_id: int | None
    product_name: str | None
    canonical_name: str | None
    observed_value: Decimal | None
    baseline_value: Decimal | None
    delta_pct: Decimal | None
    summary: str
    evidence: dict
    confidence: float | None
    policy_name: str
    model_name: str | None
    detected_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None


class AnomalyTotals(BaseModel):
    by_classification: dict[str, int]
    by_severity: dict[str, int]


class AnomaliesResponse(BaseModel):
    items: list[AnomalyItem]
    totals: AnomalyTotals
    count: int


def _filters(
    status: StatusFilter,
    severity: SeverityFilter | None,
    kind: KindFilter | None,
    classification: ClassificationFilter | None,
    chain: str | None,
) -> tuple[list[str], dict[str, str]]:
    """Build the shared `where` clauses and bound parameters for the totals and page queries."""
    clauses: list[str] = []
    params: dict[str, str] = {}
    if status != "all":
        clauses.append("a.status = :status")
        params["status"] = status
    if severity is not None:
        clauses.append("a.severity = :severity")
        params["severity"] = severity
    if kind is not None:
        clauses.append("a.anomaly_kind = :kind")
        params["kind"] = kind
    if classification is not None:
        clauses.append("a.classification = :classification")
        params["classification"] = classification
    if chain is not None:
        clauses.append("chain.code = :chain")
        params["chain"] = chain
    return clauses, params


@router.get("/anomalies", response_model=AnomaliesResponse)
def anomalies(
    session: SessionDep,
    status: Annotated[StatusFilter, Query()] = "open",
    severity: Annotated[SeverityFilter | None, Query()] = None,
    kind: Annotated[KindFilter | None, Query()] = None,
    classification: Annotated[ClassificationFilter | None, Query()] = None,
    chain: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AnomaliesResponse:
    """List the watcher's anomalies, newest and most severe first, with totals for the filter."""
    clauses, params = _filters(status, severity, kind, classification, chain)
    where = " and ".join(clauses) if clauses else "true"

    totals_rows = session.execute(
        text(
            "select a.classification, a.severity, count(*) as n"
            " from price_anomaly a"
            " join chain on chain.id = a.chain_id"
            f" where {where}"
            " group by a.classification, a.severity"
        ),
        params,
    ).mappings()
    by_classification: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    count = 0
    for row in totals_rows:
        by_classification[row["classification"]] = (
            by_classification.get(row["classification"], 0) + row["n"]
        )
        by_severity[row["severity"]] = by_severity.get(row["severity"], 0) + row["n"]
        count += row["n"]

    item_rows = session.execute(
        text(
            "select"
            " a.id, a.anomaly_kind, a.classification, a.severity, a.status,"
            " chain.code as chain_code, chain.name as chain_name,"
            " a.product_id, product.name as product_name,"
            " canonical.name as canonical_name,"
            " a.observed_value, a.baseline_value, a.delta_pct,"
            " a.summary, a.evidence_json as evidence, a.confidence,"
            " a.policy_name, a.model_name,"
            " a.detected_at, a.last_seen_at, a.resolved_at"
            " from price_anomaly a"
            " join chain on chain.id = a.chain_id"
            " left join chain_product product on product.id = a.product_id"
            " left join canonical_product canonical on canonical.id = a.canonical_id"
            f" where {where}"
            f" order by {_SEVERITY_ORDER}, a.detected_at desc, a.id"
            " limit :limit"
        ),
        dict(params, limit=limit),
    ).mappings()

    return AnomaliesResponse(
        items=[AnomalyItem(**dict(row)) for row in item_rows],
        totals=AnomalyTotals(by_classification=by_classification, by_severity=by_severity),
        count=count,
    )
