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
    """The nearest store of each chain and price zone within the mode's radius, nearest first.

    A chain charges the same in every store of a zone, so a second store of it adds no price
    and would only crowd out other chains: in the centre of León the ten nearest stores were
    all Alimerka, Froiz, Dia and Mercadona, and Alcampo or Carrefour never entered a plan.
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
            select distinct on (s.chain_id, s.zone_id)
                   s.id, s.chain_id, s.name, s.address, c.name as chain, s.zone_id,
                   st_y(s.geom::geometry) as latitude,
                   st_x(s.geom::geometry) as longitude,
                   st_distance(s.geom, origin.point) as distance_m
            from store s
            join chain c on c.id = s.chain_id
            cross join origin
            where s.is_active
              {chain_filter}
              and exists (
                  select 1 from price_current pc where pc.zone_id = s.zone_id
              )
              and st_dwithin(s.geom, origin.point, :radius)
            order by s.chain_id, s.zone_id, distance_m, s.id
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
