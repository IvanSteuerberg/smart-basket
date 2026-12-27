"""Chains the shopper can browse (iteration 17, Wave 0).

Only a chain with at least one active store has products to shop in Leon, so the web lists just
those: the number of active stores, the priced products in the chain's chosen zone and the date
of the latest price. A chain without active stores is hidden even if it still has priced rows,
which is what happens to Carrefour before its OpenStreetMap stores are loaded.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.products import _CHAIN_ZONE, SECTIONS_TTL_SECONDS
from smart_basket.db.engine import get_session
from smart_basket.loyalty import LOYALTY_PROGRAMS
from smart_basket.navigation.service import KeyedCache
from smart_basket.stores.hours import weekly_hours

router = APIRouter(tags=["catalog"])

SessionDep = Annotated[Session, Depends(get_session)]

#: Chains with at least one active store; counts follow `_ACTIVE_PRICED_PRODUCT_FROM` in a left
#: join so a chain with stores but no priced products still appears with zero products.
_ACTIVE_CHAINS_SQL = (
    _CHAIN_ZONE
    + """
select
    ch.code,
    ch.name,
    array(select distinct b.opening_hours from store b
          where b.chain_id = ch.id and b.is_active) as schedules,
    count(distinct s.id) as store_count,
    count(distinct cp.id) filter (
        where cpz.chain_product_id is not null and pc.chain_product_id is not null
    ) as product_count,
    max(pc.valid_from) as last_price_at
from chain ch
join store s on s.chain_id = ch.id and s.is_active
join chosen cz on cz.chain_id = ch.id
left join chain_product cp on cp.chain_id = ch.id and cp.is_active
left join chain_product_zone cpz
    on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
left join shelf_prices pc
    on cpz.chain_product_id is not null
    and pc.chain_product_id = cp.id
    and pc.zone_id = cz.zone_id
group by ch.id, ch.code, ch.name
order by ch.name
"""
)


class ChainSummary(BaseModel):
    code: str
    name: str
    store_count: int
    product_count: int
    last_price_at: datetime | None
    #: ISO weekdays when every active store is normally closed. Unknown hours stay eligible.
    closed_weekdays: list[int]
    #: The chain's card or app whose member prices the plan applies once marked; None without.
    loyalty_program: str | None = None


class ChainsResponse(BaseModel):
    chains: list[ChainSummary]


#: The counts change with the nightly load, as the sections summary does.
default_chains: KeyedCache[ChainsResponse] = KeyedCache(SECTIONS_TTL_SECONDS)


@router.get("/chains", response_model=ChainsResponse)
def chains(session: SessionDep) -> ChainsResponse:
    """Chains with at least one active store, ordered by name."""
    return default_chains.cached(0, lambda: _load_chains(session))


def _closed_weekdays(schedules: list[str | None]) -> list[int]:
    if not schedules or None in schedules:
        return []
    monday = date(2026, 1, 5)
    return [
        offset + 1
        for offset in range(7)
        if all(
            weekly_hours(hours, monday + timedelta(days=offset))[0] == "closed"
            for hours in schedules
        )
    ]


def _load_chains(session: Session) -> ChainsResponse:
    rows = session.execute(text(_ACTIVE_CHAINS_SQL)).mappings().all()
    return ChainsResponse(
        chains=[
            ChainSummary(
                code=row["code"],
                name=row["name"],
                store_count=row["store_count"],
                product_count=row["product_count"],
                last_price_at=row["last_price_at"],
                closed_weekdays=_closed_weekdays(row["schedules"]),
                loyalty_program=LOYALTY_PROGRAMS.get(row["code"]),
            )
            for row in rows
        ]
    )
