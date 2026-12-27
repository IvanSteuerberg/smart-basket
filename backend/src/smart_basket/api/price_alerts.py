"""Price alerts for what a shopper usually buys (FR-43).

The browser keeps what the shopper buys and asks with those identifiers; nothing of the request
is stored. Of a general product, an alert is only worth it when the cheaper package is the best
buy of that product: a dear brand that is a little less dear is not news. The end of an offer is
told only in the chains whose prices were seen to go up after it (FR-45).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.price_signals import DROP_DAYS, PriceSignal, Reading, read_signals
from smart_basket.api.recommendations import get_today
from smart_basket.api.unit_price import UNIT_PRICE_SQL
from smart_basket.api.validation import RowId, StorableText
from smart_basket.api.zones import _CHAIN_ZONE_ON_DAY
from smart_basket.db.engine import get_session
from smart_basket.photos import PhotoUrl
from smart_basket.price_quality import ECI_ZONE_CHECK_START, FRESH_HOURS

router = APIRouter(tags=["catalog"])

MAX_IDS = 200
MAX_ALERTS = 20
#: An offer is told to be ending from this many days before its last one.
ENDING_DAYS = 7

# Filter before the window minimum and the one-alert-per-product limit. A price
# the home page cannot show must not displace a visible local offer.
_PRODUCTS_SQL = (
    _CHAIN_ZONE_ON_DAY
    + f"""
select cp.id, cp.name, cp.image_url, cp.canonical_id, cp.base_unit, c.name as chain,
       pc.last_seen_at,
       cp.id = any(cast(:products as bigint[])) as chosen,
       min({UNIT_PRICE_SQL}) over (partition by cp.canonical_id, cp.base_unit) as best_unit_price
from chain_product cp
join chain c on c.id = cp.chain_id
join chosen cz on cz.chain_id = cp.chain_id
join chain_product_zone cpz
    on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
join shelf_prices pc on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
where cp.is_active
  and (cp.id = any(cast(:products as bigint[]))
       or cp.canonical_id = any(cast(:canonicals as bigint[])))
  and (cast(:chains as text[]) is null or c.code = any(cast(:chains as text[])))
  and (c.code <> 'elcorteingles' or pc.last_seen_at >= :eci_start)
  and pc.price > 0 and pc.last_seen_at >= :fresh_since
"""
)


class AlertsRequest(BaseModel):
    products: list[RowId] = Field(default_factory=list, max_length=MAX_IDS)
    canonicals: list[RowId] = Field(default_factory=list, max_length=MAX_IDS)
    #: Chains the shopper buys in; null means all of them.
    chains: list[StorableText] | None = None


class AlertOut(BaseModel):
    kind: Literal["drop", "upcoming", "ending"]
    product_id: int
    canonical_id: int | None
    name: str
    chain: str
    image_url: PhotoUrl
    price: str
    price_seen_at: datetime
    signal: PriceSignal


class AlertsResponse(BaseModel):
    items: list[AlertOut]
    #: Days a drop stays in the alerts, for the text that explains them.
    drop_days: int = DROP_DAYS


def _is_best(unit_price: Decimal | None, best: Decimal | None) -> bool:
    return unit_price is not None and best is not None and unit_price <= best


def alert_time() -> datetime:
    """Measure elapsed hours in UTC, including on clock-change days."""
    return datetime.now(UTC)


@router.post("/price-alerts", response_model=AlertsResponse)
def price_alerts(
    body: AlertsRequest,
    session: Annotated[Session, Depends(get_session)],
    today: Annotated[date, Depends(get_today)],
    now: Annotated[datetime, Depends(alert_time)],
) -> AlertsResponse:
    """The drops and announced offers worth telling, best first and one per general product."""
    if not body.products and not body.canonicals:
        return AlertsResponse(items=[])
    rows = {
        row["id"]: row
        for row in session.execute(
            text(_PRODUCTS_SQL),
            {
                "products": body.products,
                "canonicals": body.canonicals,
                "chains": body.chains or None,
                "today": today,
                "fresh_since": now - timedelta(hours=FRESH_HOURS),
                "eci_start": ECI_ZONE_CHECK_START,
            },
        ).mappings()
    }
    found: list[tuple[Decimal, AlertOut]] = []
    for product_id, reading in read_signals(session, rows, today).items():
        row = rows[product_id]
        kind, share = _news(reading, row["chosen"], row["best_unit_price"], today)
        if kind is None:
            continue
        found.append(
            (
                share,
                AlertOut(
                    kind=kind,
                    product_id=product_id,
                    canonical_id=row["canonical_id"],
                    name=row["name"],
                    chain=row["chain"],
                    image_url=row["image_url"],
                    price=f"{reading.price:.2f}",
                    price_seen_at=row["last_seen_at"],
                    signal=reading.signal,
                ),
            )
        )
    found.sort(key=lambda pair: (-pair[0], pair[1].product_id))
    items: list[AlertOut] = []
    told: set[int] = set()
    for _, alert in found:
        if alert.canonical_id is not None:
            if alert.canonical_id in told:
                continue
            told.add(alert.canonical_id)
        items.append(alert)
    return AlertsResponse(items=items[:MAX_ALERTS])


def _news(
    reading: Reading, chosen: bool, best: Decimal | None, today: date
) -> tuple[Literal["drop", "upcoming", "ending"] | None, Decimal]:
    """What to tell of a product and how much it saves, as a share of the price."""
    if reading.signal.drop is not None and (chosen or _is_best(reading.unit_price, best)):
        return "drop", reading.drop_share
    if reading.coming is not None and (chosen or _is_best(reading.coming_unit_price, best)):
        return "upcoming", 1 - reading.coming / reading.price
    last_day, after = reading.signal.offer_ends_on, reading.signal.after_offer
    if (
        after is not None
        and last_day is not None
        and last_day <= today + timedelta(days=ENDING_DAYS)
        and (chosen or _is_best(reading.unit_price, best))
    ):
        # A probable rise is told after the changes that are certain, the soonest first.
        return "ending", Decimal((today - last_day).days - 1)
    return None, Decimal(0)
