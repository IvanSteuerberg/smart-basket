"""Keep ECI's published price evidence separate from the delivery catalog."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.flyers.eci import Listing, Pack, match_prices, printed_prices
from smart_basket.flyers.eci_source import Edition, fetch_edition, valid_viewer_url

SOURCE = "eci-ipaper"
MATCHER = "eci-pack-v1"


@dataclass(frozen=True, slots=True)
class AdvertisedPrice:
    price: str
    valid_from: date
    valid_until: date
    page: int
    url: str


def advertised_price(session: Session, product_id: int, today: date) -> AdvertisedPrice | None:
    """Recheck the SKU and pack at display time. Hide overlapping or ambiguous readings."""
    rows = session.execute(
        text(
            """
            select o.offer->>'price' as price, o.offer->>'url' as url, o.page,
                   lower(f.valid) as start_date, upper(f.valid) - 1 as end_date
            from flyer f join flyer_offer o on o.flyer_id = f.id
            join chain c on c.id = f.chain_id and c.code = 'elcorteingles'
            join chain_product p on p.chain_id = c.id and p.id = :id
            where f.source = :source and f.applies and f.valid @> cast(:today as date)
              and not upper_inf(f.valid) and o.page between 1 and f.pages
              and o.matcher = :matcher and o.status = 'matched'
              and o.choices = jsonb_build_array(jsonb_build_object(
                    'product_id', p.id, 'option', 0, 'sku', p.chain_sku, 'name', p.name,
                    'packaging', p.packaging, 'size', p.base_quantity::text,
                    'unit', p.base_unit, 'count', p.pack_count))
            limit 2
            """
        ),
        {"source": SOURCE, "matcher": MATCHER, "today": today, "id": product_id},
    ).all()
    if len(rows) != 1:
        return None
    row = rows[0]
    if not valid_viewer_url(row.url or "") or not re.fullmatch(r"\d+\.\d{2}", row.price or ""):
        return None
    return AdvertisedPrice(
        row.price, row.start_date, row.end_date, row.page, f"{row.url}?page={row.page}"
    )


def read_edition(session: Session, edition: Edition, *, apply: bool = False) -> str:
    """Resolve the whole issue before replacing its previous evidence in one transaction."""
    chain_id = session.execute(
        text("select id from chain where code = 'elcorteingles'")
    ).scalar_one()
    rows = session.execute(
        text(
            "select id, chain_sku, name, packaging, base_quantity, base_unit, pack_count "
            "from chain_product where chain_id = :chain and is_active "
            "and base_quantity > 0 and base_unit in ('kg', 'l')"
        ),
        {"chain": chain_id},
    ).all()
    listings = (
        Listing(
            row.id,
            row.chain_sku,
            row.name,
            Pack(
                row.base_quantity,
                row.base_unit,
                row.pack_count,
                "escurrido" in (row.packaging or "").lower(),
            ),
        )
        for row in rows
        if (row.packaging or "").lower() != "al peso"
    )
    prices = list(printed_prices(edition.pages))
    matches = match_prices(prices, listings)
    if not matches:
        raise ValueError("No unambiguous ECI prices in this edition")
    if apply:
        flyer_id = session.execute(
            text(
                """
                insert into flyer (chain_id, source, slug, title, valid, pages, applies,
                                   scope_note, matched_at)
                values (:chain, :source, :slug, 'El Corte Inglés Supermercado',
                        daterange(:start, :end, '[]'), :pages, true,
                        'Península y Baleares. Advertised prices only.', now())
                on conflict (chain_id, source, slug) do update set
                    valid = excluded.valid, pages = excluded.pages, matched_at = now()
                returning id
                """
            ),
            {
                "chain": chain_id,
                "source": SOURCE,
                "slug": edition.url.rstrip("/").rsplit("/", 1)[-1],
                "start": edition.valid_from,
                "end": edition.valid_until,
                "pages": len(edition.pages),
            },
        ).scalar_one()
        session.execute(text("delete from flyer_offer where flyer_id = :id"), {"id": flyer_id})
        packaging = {row.id: row.packaging for row in rows}
        records = []
        for position, (price, item) in enumerate(matches):
            evidence = {
                "product": price.name,
                "price": str(price.price),
                "price_per": str(price.unit_price),
                "url": edition.url,
                "text_sha256": hashlib.sha256(edition.pages[price.page - 1].encode()).hexdigest(),
            }
            choice = {
                "product_id": item.id,
                "sku": item.sku,
                "name": item.name,
                "packaging": packaging[item.id],
                "size": str(item.pack.size),
                "unit": item.pack.unit,
                "count": item.pack.count,
                "option": 0,
            }
            records.append(
                {
                    "id": flyer_id,
                    "page": price.page,
                    "position": position,
                    "matcher": MATCHER,
                    "offer": json.dumps(evidence),
                    "choices": json.dumps([choice]),
                }
            )
        session.execute(
            text(
                "insert into flyer_offer (flyer_id, page, position, offer, status, matcher, "
                "choices) values (:id, :page, :position, cast(:offer as jsonb), 'matched', "
                ":matcher, cast(:choices as jsonb))"
            ),
            records,
        )
    return (
        f"ECI {edition.valid_from} to {edition.valid_until}: {len(edition.pages)} pages, "
        f"{len(prices)} printed prices, {len(matches)} matched "
        f"({'saved' if apply else 'dry run'}), no delivery price changes"
    )


def refresh_eci(url: str, *, apply: bool = False) -> str:
    today = datetime.now(ZoneInfo("Europe/Madrid")).date()
    edition = fetch_edition(url, today=today)
    with session_scope() as session:
        if not apply:
            session.execute(text("set transaction read only"))
        return read_edition(session, edition, apply=apply)
