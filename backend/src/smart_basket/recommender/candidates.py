"""Candidate stores around the origin: active, priced in their zone and within the radius."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.routing.base import GeoPoint, TravelMode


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


def candidate_stores(
    session: Session,
    origin: GeoPoint,
    mode: TravelMode,
    settings: Settings,
    chains: frozenset[str] = frozenset(),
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
    statement = text(
        f"""
        with origin as (
            select st_setsrid(st_makepoint(:lon, :lat), 4326)::geography as point
        )
        select * from (
            select distinct on (s.chain_id, s.zone_id, flyers.ids)
                   s.id, s.chain_id, s.name, s.address, c.name as chain, s.zone_id,
                   st_y(s.geom::geometry) as latitude,
                   st_x(s.geom::geometry) as longitude,
                   st_distance(s.geom, origin.point) as distance_m
            from store s
            join chain c on c.id = s.chain_id
            cross join origin
            cross join lateral (
                select coalesce(array_agg(f.id order by f.id), '{{}}') as ids from flyer f
                where s.id = any(f.store_ids) and upper(f.valid) > current_date
            ) flyers
            where s.is_active
              {chain_filter}
              and exists (
                  select 1 from price_current pc where pc.zone_id = s.zone_id
              )
              and st_dwithin(s.geom, origin.point, :radius)
            order by s.chain_id, s.zone_id, flyers.ids, distance_m, s.id
        ) nearest
        order by distance_m, id
        limit :limit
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
            "limit": settings.candidate_stores,
            "chains": sorted(chains),
        },
    ).mappings()
    return [
        CandidateStore(
            store_id=row["id"],
            chain_id=row["chain_id"],
            name=row["name"],
            chain=row["chain"],
            address=row["address"],
            latitude=row["latitude"],
            longitude=row["longitude"],
            zone_id=row["zone_id"],
            distance_m=row["distance_m"],
        )
        for row in rows
    ]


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
