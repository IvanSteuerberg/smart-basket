"""Candidate stores around the origin: active, priced in their zone and within the radius."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.routing.base import GeoPoint, TravelMode
from smart_basket.stores.hours import weekly_hours


@dataclass(frozen=True, slots=True)
class CandidateStore:
    """A store the optimizer may visit, with the distance used to rank candidates."""

    store_id: int
    chain_id: int
    name: str
    chain: str
    address: str | None
    latitude: float
    longitude: float
    zone_id: int
    distance_m: float
    opening_status: str = "unknown"
    opening_hours: tuple[str, ...] = ()
    excluded_product_ids: frozenset[int] = frozenset()
    chain_code: str = ""


def candidate_stores(
    session: Session,
    origin: GeoPoint,
    mode: TravelMode,
    settings: Settings,
    chains: frozenset[str] = frozenset(),
    *,
    shopping_date: date | None = None,
    excluded_products: tuple[tuple[int, int], ...] = (),
    route_store_ids: tuple[int, ...] = (),
) -> list[CandidateStore]:
    """The nearest store of each chain, price zone and set of flyers within the radius.

    A chain charges the same in every store of a zone, so a second store of it adds no price
    and would only crowd out other chains: in the centre of León the ten nearest stores were
    all Alimerka, Froiz, Dia and Mercadona, and Alcampo or Carrefour never entered a plan. The
    flyers a store is covered by still count: a Carrefour hypermarket has the flyer offers its
    Express stores lack. Nearest first.
    `chains` limits the result to those chain codes; empty means every chain.
    """
    radius = settings.walk_radius_m if mode is TravelMode.WALK else settings.car_radius_m
    chain_filter = "and c.code in :chains" if chains else ""
    route_filter = "and s.id = any(cast(:route as bigint[]))" if route_store_ids else ""
    statement = text(
        f"""
        with origin as (
            select st_setsrid(st_makepoint(:lon, :lat), 4326)::geography as point
        )
            select s.id, s.chain_id, s.name, s.address, c.name as chain, c.code as chain_code,
                   s.zone_id,
                   s.opening_hours, flyers.ids as flyer_ids,
                   st_y(s.geom::geometry) as latitude,
                   st_x(s.geom::geometry) as longitude,
                   st_distance(s.geom, origin.point) as distance_m
            from store s
            join chain c on c.id = s.chain_id
            cross join origin
            cross join lateral (
                select coalesce(array_agg(f.id order by f.id), '{{}}') as ids from flyer f
                where s.id = any(f.store_ids)
                  and upper(f.valid) > coalesce(cast(:day as date), current_date)
            ) flyers
            where s.is_active
              {chain_filter}
              {route_filter}
              and exists (
                  select 1 from price_current pc where pc.zone_id = s.zone_id
              )
              and st_dwithin(s.geom, origin.point, :radius)
            order by distance_m, s.id
        """
    )
    if chains:
        statement = statement.bindparams(bindparam("chains", expanding=True))
    rows = session.execute(
        statement,
        {
            "lat": origin.latitude,
            "lon": origin.longitude,
            "radius": radius,
            "day": shopping_date,
            "route": list(route_store_ids),
            "chains": sorted(chains),
        },
    ).mappings()
    excluded: dict[int, set[int]] = {}
    for store_id, product_id in excluded_products:
        excluded.setdefault(store_id, set()).add(product_id)
    # Group only after discarding closed stores. A shortage makes two otherwise identical
    # branches distinct. During an in-store replacement the exact stops matter.
    seen = set()
    candidates = []
    for row in rows:
        status, hours = weekly_hours(row["opening_hours"], shopping_date)
        if status == "closed":
            continue
        omitted = frozenset(excluded.get(row["id"], ()))
        key = (row["chain_id"], row["zone_id"], tuple(row["flyer_ids"]), omitted)
        if not route_store_ids and key in seen:
            continue
        seen.add(key)
        candidates.append(
            CandidateStore(
                store_id=row["id"],
                chain_id=row["chain_id"],
                name=row["name"],
                chain=row["chain"],
                chain_code=row["chain_code"],
                address=row["address"],
                latitude=row["latitude"],
                longitude=row["longitude"],
                zone_id=row["zone_id"],
                distance_m=row["distance_m"],
                opening_status=status,
                opening_hours=hours,
                excluded_product_ids=omitted,
            )
        )
        if not route_store_ids and len(candidates) >= settings.candidate_stores:
            break
    return candidates


def other_chain_zones(session: Session, chain_ids: set[int]) -> set[int]:
    """The price zone with most stores of each chain that is not among `chain_ids`."""
    return set(
        session.execute(
            text(
                """
                select zone_id from (
                    select distinct on (s.chain_id) s.chain_id, s.zone_id
                    from store s
                    where s.is_active and s.zone_id is not null
                      and not s.chain_id = any(cast(:chain_ids as bigint[]))
                      and exists (select 1 from price_current pc where pc.zone_id = s.zone_id)
                    group by s.chain_id, s.zone_id
                    order by s.chain_id, count(*) desc, s.zone_id
                ) main
                """
            ),
            {"chain_ids": sorted(chain_ids)},
        ).scalars()
    )
