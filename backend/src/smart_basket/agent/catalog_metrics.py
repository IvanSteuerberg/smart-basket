"""Catalog comparability and matching-autonomy metrics (I21 E4b).

Every target is computed from the database and only reads: the leave-one-out pass of R4 runs
inside a savepoint that is always rolled back, so measuring never changes a canonical centroid.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.catalog import split_routes
from smart_basket.matching.embeddings import nearest_canonicals_hybrid

#: `match_method` values that count as an automatic assignment for R6.
AUTOMATIC_METHODS = ("ean", "rule", "embedding")


@dataclass(frozen=True, slots=True)
class Ratio:
    """A fraction together with the counts it was built from."""

    value: float | None
    numerator: int
    denominator: int


@dataclass(frozen=True, slots=True)
class CatalogMetrics:
    """Every I21 target, measured at once."""

    r1: Ratio
    r2: Ratio
    r4_top8: Ratio | None
    r4_top1: Ratio | None
    r4_skipped: int
    r5: Ratio | None
    r6_auto: Ratio
    r6_review: Ratio
    new_products: int
    measured_at: str


def catalog_metrics(
    session: Session,
    *,
    gold: Mapping | None = None,
    now: datetime | None = None,
) -> CatalogMetrics:
    """Measure R1, R2, R4 (with `gold`), R5 and R6 against the configured database."""
    measured_at = now or datetime.now(UTC)
    r4_top8, r4_top1, r4_skipped = _r4(session, gold, measured_at)
    r6_auto, r6_review, new_products = _r6(session, measured_at)
    return CatalogMetrics(
        r1=_r1(session),
        r2=_r2(session),
        r4_top8=r4_top8,
        r4_top1=r4_top1,
        r4_skipped=r4_skipped,
        r5=_r5(session, measured_at),
        r6_auto=r6_auto,
        r6_review=r6_review,
        new_products=new_products,
        measured_at=measured_at.isoformat(),
    )


def _ratio(numerator: int, denominator: int) -> Ratio:
    return Ratio(
        value=None if denominator == 0 else numerator / denominator,
        numerator=numerator,
        denominator=denominator,
    )


def _r1(session: Session) -> Ratio:
    """Matched active products whose canonical is comparable across two or more chains."""
    row = session.execute(
        text(
            "with target as ("
            "  select cp.canonical_id from chain_product cp"
            "  where cp.is_active and cp.canonical_id is not null"
            "), scored as ("
            "  select ("
            "    select count(distinct other.chain_id) from chain_product other"
            "    where other.canonical_id = target.canonical_id and other.is_active"
            "  ) as chains"
            "  from target"
            ") "
            "select count(*) filter (where chains >= 2) as hit, count(*) as total from scored"
        )
    ).one()
    return _ratio(int(row.hit), int(row.total))


def _r2(session: Session) -> Ratio:
    """Live canonicals with active products that hold exactly one of them."""
    row = session.execute(
        text(
            "with counts as ("
            "  select cp.canonical_id, count(*) as products"
            "  from chain_product cp"
            "  join canonical_product c on c.id = cp.canonical_id"
            "  where cp.is_active and c.merged_into is null"
            "  group by cp.canonical_id"
            ") "
            "select count(*) filter (where products = 1) as hit, count(*) as total from counts"
        )
    ).one()
    return _ratio(int(row.hit), int(row.total))


def _r4(
    session: Session, gold: Mapping | None, now: datetime
) -> tuple[Ratio | None, Ratio | None, int]:
    """Gold-set recall at 8 and at 1, leaving each product out of its canonical centroid."""
    if gold is None:
        return None, None, 0
    routes = split_routes(session)
    top8_hit = top1_hit = considered = skipped = 0
    for item in gold.get("items", ()):
        product_id = int(item["product_id"])
        product = (
            session.execute(
                text(
                    "select embedding::real[] as embedding, embedding_model, name, base_unit, "
                    "  is_active "
                    "from chain_product where id = :id"
                ),
                {"id": product_id},
            )
            .mappings()
            .one_or_none()
        )
        if product is None or not product["is_active"] or product["embedding"] is None:
            skipped += 1
            continue
        expected = routes.follow(int(item["canonical_id"]), product_id, product["base_unit"])
        savepoint = session.begin_nested()
        try:
            _leave_one_out_centroid(session, expected, product_id, product["embedding_model"])
            matches = nearest_canonicals_hybrid(
                session,
                product["embedding"],
                product["name"],
                model=product["embedding_model"],
                base_unit=product["base_unit"],
                top_k=8,
            )
            ranked = [match.canonical_id for match in matches]
        finally:
            savepoint.rollback()
        considered += 1
        if expected in ranked:
            top8_hit += 1
        if ranked and ranked[0] == expected:
            top1_hit += 1
    return _ratio(top8_hit, considered), _ratio(top1_hit, considered), skipped


def _leave_one_out_centroid(
    session: Session, canonical_id: int, product_id: int, model: str | None
) -> None:
    """Replace the canonical centroid with the normalized mean of its other products."""
    session.execute(
        text(
            "update canonical_product c set "
            "  embedding = coalesce(loo.vec, c.name_embedding, c.embedding), "
            "  embedding_model = case when loo.vec is not null then :model "
            "    else c.embedding_model end "
            "from ("
            "  select l2_normalize(sum(p.embedding)) as vec"
            "  from chain_product p"
            "  where p.canonical_id = :canonical and p.is_active"
            "    and p.embedding is not null"
            "    and p.embedding_model is not distinct from :model"
            "    and p.id <> :product"
            ") loo "
            "where c.id = :canonical"
        ),
        {"canonical": canonical_id, "product": product_id, "model": model},
    )


def _r5(session: Session, now: datetime) -> Ratio | None:
    """Share of the automatic audit's sample judged correct in the last seven days."""
    row = session.execute(
        text(
            "select coalesce(sum(correct), 0) as correct, "
            "  coalesce(sum(sample_size), 0) as total "
            "from catalog_auto_audit where day > :cutoff"
        ),
        {"cutoff": now.date() - timedelta(days=7)},
    ).one()
    if int(row.total) == 0:
        return None
    return _ratio(int(row.correct), int(row.total))


def _r6(session: Session, now: datetime) -> tuple[Ratio, Ratio, int]:
    """Automatic assignment and pending review shares among products first seen this week."""
    row = session.execute(
        text(
            "with fresh as ("
            "  select cp.id, cp.match_method, exists ("
            "    select 1 from match_review mr"
            "    where mr.chain_product_id = cp.id and mr.status = 'pending'"
            "  ) as pending"
            "  from chain_product cp"
            "  where cp.is_active and cp.first_seen >= :cutoff"
            ") "
            "select count(*) filter (where match_method = any(:methods)) as auto, "
            "  count(*) filter (where pending) as review, count(*) as total "
            "from fresh"
        ),
        {"cutoff": now - timedelta(days=7), "methods": list(AUTOMATIC_METHODS)},
    ).one()
    total = int(row.total)
    return _ratio(int(row.auto), total), _ratio(int(row.review), total), total
