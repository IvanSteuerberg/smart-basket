"""Refresh the BI star-schema dimensions and seed the reference baskets (FR-28, FR-31, FR-33).

Every write is an idempotent upsert on the natural key of the dimension, so the refresh can run
again after each ingestion without duplicating rows. The SQL is explicit, in the style of
`smart_basket.seed.loader`, and runs inside the caller's transaction.
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.bi.models import DimensionsReport, ReferenceBasketsFile
from smart_basket.seed import DEFAULT_DATA_DIR

log = logging.getLogger(__name__)

REFERENCE_BASKETS_FILE = "reference_baskets_es.json"

#: Sentinels of the brand dimension: a product without brand still needs a row to join to.
NO_BRAND_NAME = "Sin marca"
NO_BRAND_TYPE = "unknown"

#: Holidays of León as observed in 2025-2027. Easter fixes the movable ones.
HOLIDAY_YEARS = (2025, 2026, 2027)

_FIXED_HOLIDAYS: tuple[tuple[int, int, str], ...] = (
    (1, 1, "Año Nuevo"),
    (1, 6, "Epifanía del Señor"),
    (4, 23, "Día de Castilla y León"),
    (5, 1, "Fiesta del Trabajo"),
    (6, 24, "San Juan"),
    (6, 29, "San Pedro"),
    (8, 15, "Asunción de la Virgen"),
    (10, 5, "San Froilán"),
    (10, 12, "Fiesta Nacional de España"),
    (11, 1, "Todos los Santos"),
    (12, 6, "Día de la Constitución"),
    (12, 8, "La Inmaculada Concepción"),
    (12, 25, "Navidad"),
)

_MOVABLE_HOLIDAYS: dict[int, tuple[tuple[date, str], ...]] = {
    2025: ((date(2025, 4, 17), "Jueves Santo"), (date(2025, 4, 18), "Viernes Santo")),
    2026: ((date(2026, 4, 2), "Jueves Santo"), (date(2026, 4, 3), "Viernes Santo")),
    2027: ((date(2027, 3, 25), "Jueves Santo"), (date(2027, 3, 26), "Viernes Santo")),
}


def _leon_holidays() -> tuple[tuple[date, str], ...]:
    days: list[tuple[date, str]] = []
    for year in HOLIDAY_YEARS:
        days.extend((date(year, month, day), name) for month, day, name in _FIXED_HOLIDAYS)
        days.extend(_MOVABLE_HOLIDAYS[year])
    return tuple(days)


LEON_HOLIDAYS = _leon_holidays()

_DIM_CHAIN = """
insert into bi.dim_chain (chain_id, code, name)
select id, code, name from public.chain
on conflict (chain_id) do update
set code = excluded.code, name = excluded.name
"""

_DIM_ZONE = """
insert into bi.dim_zone (zone_id, chain_key, kind, code)
select z.id, dc.chain_key, z.kind, z.code
from public.zone z
join bi.dim_chain dc on dc.chain_id = z.chain_id
on conflict (zone_id) do update
set chain_key = excluded.chain_key, kind = excluded.kind, code = excluded.code
"""

_DIM_STORE = """
insert into bi.dim_store
    (store_id, chain_key, name, format, longitude, latitude, valid_from, is_current)
select s.id, dc.chain_key, s.name, s.format,
       st_x(s.geom::geometry), st_y(s.geom::geometry), date '1900-01-01', s.is_active
from public.store s
join bi.dim_chain dc on dc.chain_id = s.chain_id
on conflict (store_id, valid_from) do update
set chain_key = excluded.chain_key, name = excluded.name, format = excluded.format,
    longitude = excluded.longitude, latitude = excluded.latitude, is_current = excluded.is_current
"""

# A leaf of the three-level taxonomy is its own level 3; the closure gives its ancestors.
_DIM_CATEGORY = """
insert into bi.dim_category (category_id, name, level1, level2, level3)
select c.id, c.name,
       max(a.name) filter (where a.level = 1),
       max(a.name) filter (where a.level = 2),
       max(a.name) filter (where a.level = 3)
from public.category c
join public.category_closure cc on cc.descendant_id = c.id
join public.category a on a.id = cc.ancestor_id
group by c.id, c.name
on conflict (category_id) do update
set name = excluded.name, level1 = excluded.level1, level2 = excluded.level2,
    level3 = excluded.level3
"""

_DIM_BRAND_NO_BRAND = """
insert into bi.dim_brand (brand_id, name, brand_type, valid_from)
values (null, :name, :brand_type, date '1900-01-01')
on conflict (brand_id, valid_from) do update
set name = excluded.name, brand_type = excluded.brand_type
"""

_DIM_BRAND = """
insert into bi.dim_brand (brand_id, name, brand_type, valid_from)
select b.id, b.name,
       case when b.is_private_label then 'private_label' else 'manufacturer' end,
       date '1900-01-01'
from public.brand b
on conflict (brand_id, valid_from) do update
set name = excluded.name, brand_type = excluded.brand_type
"""

_DIM_PRODUCT = """
insert into bi.dim_product
    (canonical_id, name, variant_key, base_unit, category_key, valid_from, is_current)
select cp.id, cp.name, cp.variant_key, cp.base_unit, dc.category_key,
       date '1900-01-01', cp.merged_into is null
from public.canonical_product cp
join bi.dim_category dc on dc.category_id = cp.category_id
on conflict (canonical_id, valid_from) do update
set name = excluded.name, variant_key = excluded.variant_key, base_unit = excluded.base_unit,
    category_key = excluded.category_key, is_current = excluded.is_current
"""

_DIM_REFERENCE_BASKET = """
insert into bi.dim_reference_basket (basket_id, code, name)
select id, code, name from public.reference_basket
on conflict (basket_id) do update
set code = excluded.code, name = excluded.name
"""

# Exact variant first; when the basket asks for the plain product and the leaf has no plain
# canonical, the canonical with the most active chain products is the closest substitute.
_RESOLVE_CANONICAL = """
select cp.id
from public.canonical_product cp
left join public.chain_product p on p.canonical_id = cp.id and p.is_active
where cp.category_id = :category and cp.merged_into is null
  and (:variant = '' or cp.variant_key = :variant)
group by cp.id, cp.variant_key
order by (cp.variant_key = :variant) desc, count(p.id) desc, cp.id
limit 1
"""


def seed_reference_baskets(session: Session, data_dir: Path = DEFAULT_DATA_DIR) -> int:
    """Load `reference_baskets_es.json` into the reference-basket tables; return baskets loaded.

    Each item resolves to a canonical product of its taxonomy leaf. Leaves without canonicals
    yet are skipped instead of failing, so the seed can run before the catalog is matched.
    """
    path = data_dir / REFERENCE_BASKETS_FILE
    if not path.is_file():
        raise FileNotFoundError(f"seed file not found: {path}")
    baskets = ReferenceBasketsFile.model_validate_json(path.read_text(encoding="utf-8"))

    for basket in baskets.baskets:
        basket_id = session.execute(
            text(
                "insert into reference_basket (code, name) values (:code, :name) "
                "on conflict (code) do update set name = excluded.name returning id"
            ),
            {"code": basket.code, "name": basket.name},
        ).scalar_one()
        # The file is the source of truth for the line set: replace it so removals disappear.
        session.execute(
            text("delete from reference_basket_item where basket_id = :basket"),
            {"basket": basket_id},
        )
        resolved: dict[int, tuple[Decimal, Decimal]] = {}
        skipped: list[str] = []
        for item in basket.items:
            canonical_id = _resolve_canonical(session, item.category_key, item.variant_key)
            if canonical_id is None:
                skipped.append(item.category_key)
                continue
            if canonical_id in resolved:
                prev_qty, prev_weight = resolved[canonical_id]
                resolved[canonical_id] = (prev_qty + item.quantity, prev_weight)
            else:
                resolved[canonical_id] = (item.quantity, item.weight)
        for canonical_id, (quantity, weight) in resolved.items():
            session.execute(
                text(
                    "insert into reference_basket_item (basket_id, canonical_id, quantity, weight) "
                    "values (:basket, :canonical, :quantity, :weight)"
                ),
                {
                    "basket": basket_id,
                    "canonical": canonical_id,
                    "quantity": quantity,
                    "weight": weight,
                },
            )
        if skipped:
            log.warning(
                "reference basket %s: skipped %d unresolved leaf categories (%s)",
                basket.code,
                len(skipped),
                ", ".join(skipped[:10]),
            )
    return len(baskets.baskets)


def _resolve_canonical(session: Session, category_key: str, variant_key: str) -> int | None:
    category_id = session.execute(
        text("select id from public.category where key = :key"), {"key": category_key}
    ).scalar_one_or_none()
    if category_id is None:
        return None
    return session.execute(
        text(_RESOLVE_CANONICAL),
        {"category": category_id, "variant": variant_key},
    ).scalar_one_or_none()


def sync_leon_holidays(session: Session) -> int:
    """Mark the 2025-2027 holidays of León in `bi.dim_date`; return the rows marked."""
    # Clear the years this function owns so a holiday dropped from the list stops being marked.
    session.execute(
        text(
            "update bi.dim_date set is_holiday_leon = false, holiday_name = null "
            "where year = any(:years)"
        ),
        {"years": list(HOLIDAY_YEARS)},
    )
    marked = 0
    for day, name in LEON_HOLIDAYS:
        marked += session.execute(
            text(
                "update bi.dim_date set is_holiday_leon = true, holiday_name = :name "
                "where date = :day"
            ),
            {"day": day, "name": name},
        ).rowcount
    return marked


def sync_dimensions(session: Session) -> DimensionsReport:
    """Upsert every `bi.dim_*` table from the transactional schema and return its row counts."""
    session.execute(text(_DIM_CHAIN))
    session.execute(text(_DIM_ZONE))
    session.execute(text(_DIM_STORE))
    session.execute(text(_DIM_CATEGORY))
    session.execute(text(_DIM_BRAND_NO_BRAND), {"name": NO_BRAND_NAME, "brand_type": NO_BRAND_TYPE})
    session.execute(text(_DIM_BRAND))
    session.execute(text(_DIM_PRODUCT))
    session.execute(text(_DIM_REFERENCE_BASKET))
    holidays_marked = sync_leon_holidays(session)
    return DimensionsReport(
        chains=_count(session, "bi.dim_chain"),
        zones=_count(session, "bi.dim_zone"),
        stores=_count(session, "bi.dim_store"),
        categories=_count(session, "bi.dim_category"),
        brands=_count(session, "bi.dim_brand"),
        products=_count(session, "bi.dim_product"),
        reference_baskets=_count(session, "bi.dim_reference_basket"),
        holidays_marked=holidays_marked,
    )


def _count(session: Session, table: str) -> int:
    return session.execute(text(f"select count(*) from {table}")).scalar_one()
