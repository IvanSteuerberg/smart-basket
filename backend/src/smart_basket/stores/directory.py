"""The chains' own store lists, from RadarSuper, to complete and check OpenStreetMap.

OpenStreetMap misses stores and keeps old brands: the Dia shops Alcampo bought in 2024 still
read «La Plaza» or are not mapped at all, and a chain's flyer may be valid in exactly those
stores. RadarSuper (robots.txt allows its store pages) lists each chain's stores per province
with name, street, postcode and coordinates (schema.org GroceryStore).

Its coordinates are geocoded from the street and are sometimes hundreds of metres off (a Dia
of «Av Padre Isla, 10» sits 1.3 km from that number), so a listed store is matched to ours by
street and number first, then by distance, and for a mapped store without an address by the
streets around it. A listed store we lack is added when its coordinates lie by its own street,
or else where OpenStreetMap's geocoder (Nominatim) finds that street in that town; the rest are
logged. Stores the map has and the list lacks are logged, never deactivated here: the list may
be incomplete.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from urllib.parse import urlencode

from sqlalchemy import text

from smart_basket.db import session_scope
from smart_basket.ingestion.http import Fetcher
from smart_basket.stores.osm import OVERPASS_QUERY_TIMEOUT_SECONDS, BoundingBox, OverpassClient
from smart_basket.stores.places import fold_words, street_key, town_key

log = logging.getLogger("smart_basket.stores.directory")

BASE_URL = "https://radarsuper.com"
#: OpenStreetMap's geocoder; its policy allows light use (one request a second, a named agent).
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

#: Our chain code → RadarSuper's. Alimerka, Froiz, Gadis and the rest have no store list there.
DIRECTORY_SLUGS: Mapping[str, str] = {
    "alcampo": "alcampo",
    "aldi": "aldi",
    "carrefour": "carrefour",
    "dia": "dia",
    "lidl": "lidl",
    "mercadona": "mercadona",
}

#: A listed store this close to one of ours of the same chain is that store.
MATCH_METRES = 120.0
#: A mapped store without an address is matched by the streets this close to it.
NEAR_STREET_METRES = 45
#: A listed store we lack is added only if its own street passes this close to its point.
STREET_CHECK_METRES = 150

_LINK = re.compile(r'href="(/[a-z0-9]{1,3}/([a-z0-9-]+)/([a-z0-9-]+)/[a-z0-9-]+)"')
_LD_JSON = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
_NUMBER = re.compile(r"\b(\d{1,4})\b")


@dataclass(frozen=True, slots=True)
class ListedStore:
    """One store of a chain's list."""

    chain: str
    ref: str
    name: str
    street: str | None
    postal_code: str | None
    locality: str | None
    lat: float
    lon: float

    @property
    def address(self) -> str:
        place = " ".join(part for part in (self.postal_code, self.locality) if part)
        return ", ".join(part for part in (self.street, place) if part)


@dataclass(frozen=True, slots=True)
class KnownStore:
    """One active store of ours."""

    id: int
    chain: str
    directory_ref: str | None
    address: str | None
    lat: float
    lon: float
    osm_id: str | None = None


@dataclass(slots=True)
class Reconciliation:
    matched: dict[str, int] = field(default_factory=dict)
    new: list[ListedStore] = field(default_factory=list)
    unlisted: list[int] = field(default_factory=list)


@dataclass(slots=True)
class DirectorySummary:
    listed: int = 0
    matched: int = 0
    addresses: int = 0
    added: list[str] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)
    unlisted: list[int] = field(default_factory=list)
    removed: int = 0
    errors: list[str] = field(default_factory=list)

    def message(self) -> str:
        return (
            f"directory: {self.listed} stores listed here, {self.matched} matched, "
            f"{self.addresses} addresses filled, {len(self.added)} added, "
            f"{len(self.unplaced)} not placed, {len(self.unlisted)} of ours not listed, "
            f"{self.removed} removed, {len(self.errors)} errors"
        )


class Geocoder(Protocol):
    def locate(self, store: ListedStore) -> tuple[float, float] | None:
        """Where the store's street is in its town, or None when it cannot be told."""
        ...


class NominatimGeocoder:
    """Finds a listed store's street and number in its town with Nominatim.

    The answer counts only if its road carries every word of the store's street and it lies in
    the store's town (as municipality, town, village or city), so a namesake street elsewhere
    never places a store.
    """

    def __init__(self, fetcher: Fetcher, url: str = NOMINATIM_URL) -> None:
        self._fetcher = fetcher
        self._url = url

    def locate(self, store: ListedStore) -> tuple[float, float] | None:
        key = street_key(store.street)
        if not key or not store.locality:
            return None
        number = house_number(store.street)
        street = " ".join(part for part in (number, " ".join(key)) if part)
        query = {
            "street": street,
            "city": store.locality,
            "postalcode": store.postal_code or "",
            "countrycodes": "es",
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": 5,
        }
        found = self._fetcher.get(f"{self._url}?{urlencode(query)}").json()
        if not found and store.postal_code:
            # A postcode Nominatim files under another place hides the street: try without it.
            query["postalcode"] = ""
            found = self._fetcher.get(f"{self._url}?{urlencode(query)}").json()
        return geocoded(store, found)


def geocoded(
    store: ListedStore, results: Iterable[Mapping[str, Any]]
) -> tuple[float, float] | None:
    """The first Nominatim result on the store's street in the store's town."""
    key = set(street_key(store.street))
    town = town_key(store.locality or "")
    for result in results:
        address = result.get("address") or {}
        road = set(fold_words(str(address.get("road") or "")))
        towns = {
            town_key(str(address[field]))
            for field in ("municipality", "city", "town", "village", "suburb")
            if address.get(field)
        }
        if key and key <= road and town in towns:
            return float(result["lat"]), float(result["lon"])
    return None


def store_links(page: str, province: str) -> list[str]:
    """The store pages a chain's province page links to, as site paths."""
    return sorted({m.group(1) for m in _LINK.finditer(page) if m.group(2) == province})


def parse_store(page: str, chain: str, ref: str) -> ListedStore | None:
    """The store of a RadarSuper store page, from its schema.org data; None without one."""
    for block in _LD_JSON.findall(page):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        items = data.get("@graph") if isinstance(data, dict) else None
        for item in items or [data]:
            if not isinstance(item, dict) or not isinstance(item.get("geo"), dict):
                continue
            try:
                lat = float(item["geo"]["latitude"])
                lon = float(item["geo"]["longitude"])
            except KeyError, TypeError, ValueError:
                continue
            address = item.get("address") if isinstance(item.get("address"), dict) else {}
            return ListedStore(
                chain=chain,
                ref=ref,
                name=str(item.get("name") or chain).strip(),
                street=_text(address.get("streetAddress")),
                postal_code=_text(address.get("postalCode")),
                locality=_text(address.get("addressLocality")),
                lat=lat,
                lon=lon,
            )
    return None


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


def house_number(address: str | None) -> str | None:
    """The first house number of an address; postcodes (five digits) are not numbers."""
    if not address:
        return None
    match = _NUMBER.search(address.split("(")[0])
    return match.group(1) if match else None


def same_street(one: str | None, other: str | None) -> bool:
    """Whether two addresses name the same street and number («Av Padre Isla, 10» and
    «Avenida del Padre Isla 10, 24002 León»). A corner («Esq Brianda de Oliveros») may add
    words; a number on one side only does not decide."""
    first, second = set(street_key(one)), set(street_key(other))
    if not first or not second:
        return False
    small, large = sorted((first, second), key=len)
    if not small <= large:
        return False
    numbers = house_number(one), house_number(other)
    return None in numbers or numbers[0] == numbers[1]


def street_named(key: Sequence[str], names: Iterable[str]) -> bool:
    """Whether one of the street `names` is the street of `key` (its words, in any type)."""
    wanted = set(key)
    return bool(wanted) and any(wanted <= set(street_key(name) or ()) for name in names)


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def reconcile(
    listed: Sequence[ListedStore],
    known: Sequence[KnownStore],
    near_streets: Callable[[Sequence[KnownStore]], Mapping[int, Sequence[str]]],
) -> Reconciliation:
    """Pair a chain's listed stores with ours: by reference, by street and number, by
    distance, and for our stores without an address by the streets around them."""
    result = Reconciliation()
    free = {store.id: store for store in known}
    pending = list(listed)

    def take(item: ListedStore, store_id: int) -> None:
        result.matched[item.ref] = store_id
        del free[store_id]

    for rule in ("ref", "street", "distance"):
        waiting = []
        for item in pending:
            found = _find(rule, item, free.values())
            if found is None:
                waiting.append(item)
            else:
                take(item, found)
        pending = waiting
    addressless = [store for store in free.values() if not store.address]
    if pending and addressless:
        around = near_streets(addressless)
        waiting = []
        for item in pending:
            key = street_key(item.street)
            fits = [
                s.id
                for s in addressless
                if s.id in free and street_named(key, around.get(s.id, ()))
            ]
            if len(fits) == 1:
                take(item, fits[0])
            else:
                waiting.append(item)
        pending = waiting
    result.new = pending
    result.unlisted = sorted(free)
    return result


def _find(rule: str, item: ListedStore, stores: Iterable[KnownStore]) -> int | None:
    if rule == "ref":
        return next((s.id for s in stores if s.directory_ref == item.ref), None)
    if rule == "street":
        hits = [s.id for s in stores if same_street(item.street, s.address)]
        return hits[0] if len(hits) == 1 else None
    scored = sorted(
        (metres(item.lat, item.lon, s.lat, s.lon), s.id)
        for s in stores
        if metres(item.lat, item.lon, s.lat, s.lon) <= MATCH_METRES
    )
    return scored[0][1] if scored else None


def nearby_streets_query(points: Sequence[tuple[int, float, float]], radius: int) -> str:
    """One Overpass query for the names of the streets within `radius` m of each point."""
    lines = [f"[out:json][timeout:{OVERPASS_QUERY_TIMEOUT_SECONDS}];"]
    for key, lat, lon in points:
        lines.append(
            f'way(around:{radius},{lat:.6f},{lon:.6f})["highway"]["name"]->.w;'
            f'.w convert street ::id=id(),key="{int(key)}",name=t["name"];out;'
        )
    return "\n".join(lines)


def parse_nearby_streets(elements: Iterable[Mapping[str, Any]]) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {}
    for element in elements:
        tags = element.get("tags") or {}
        key, name = tags.get("key"), tags.get("name")
        if key and name and str(key).isdigit():
            found.setdefault(int(key), []).append(str(name))
    return found


class StoreDirectory:
    """Reads the chains' store lists of one province from RadarSuper."""

    def __init__(self, fetcher: Fetcher) -> None:
        self._fetcher = fetcher

    def stores(self, chain: str, province: str) -> list[ListedStore]:
        slug = DIRECTORY_SLUGS[chain]
        page = self._fetcher.get(f"{BASE_URL}/folletos/{slug}/provincia/{province}").text
        found = []
        for ref in store_links(page, province):
            store = parse_store(self._fetcher.get(BASE_URL + ref).text, chain, ref)
            if store is not None:
                found.append(store)
        return found


def sync_directory(
    directory: StoreDirectory,
    overpass: OverpassClient,
    bbox: BoundingBox,
    province: str,
    *,
    chains: Iterable[str] = DIRECTORY_SLUGS,
    database_url: str | None = None,
    geocoder: Geocoder | None = None,
) -> DirectorySummary:
    """Match each chain's listed stores to ours, fill missing addresses and add the stores the
    map lacks; a store added from the list and no longer listed is deactivated."""
    summary = DirectorySummary()
    for chain in chains:
        try:
            _sync_chain(directory, overpass, bbox, province, chain, summary, database_url, geocoder)
        except Exception as exc:
            # One chain's failure (a list that moved, Overpass busy) leaves the others alone.
            log.warning("store list of %s failed: %s", chain, exc)
            summary.errors.append(f"{chain}: {exc}")
    return summary


def _sync_chain(
    directory: StoreDirectory,
    overpass: OverpassClient,
    bbox: BoundingBox,
    province: str,
    chain: str,
    summary: DirectorySummary,
    database_url: str | None,
    geocoder: Geocoder | None = None,
) -> None:
    from smart_basket.stores.store import _default_warehouse, _zone_for

    def near(stores: Sequence[KnownStore]) -> Mapping[int, Sequence[str]]:
        points = [(s.id, s.lat, s.lon) for s in stores]
        return parse_nearby_streets(overpass.run(nearby_streets_query(points, NEAR_STREET_METRES)))

    listed = directory.stores(chain, province)
    here = [s for s in listed if bbox.covers(s.lat, s.lon, margin=0.02)]
    summary.listed += len(here)
    with session_scope(database_url) as session:
        chain_id = session.execute(
            text("select id from chain where code = :code"), {"code": chain}
        ).scalar_one_or_none()
        if chain_id is None:
            return
        known = [
            KnownStore(
                int(row.id), chain, row.directory_ref, row.address, row.lat, row.lon, row.osm_id
            )
            for row in session.execute(
                text(
                    "select id, directory_ref, address, osm_id, st_y(geom::geometry) as lat, "
                    "st_x(geom::geometry) as lon from store where chain_id = :chain "
                    "and is_active and st_covers(st_makeenvelope(:west, :south, :east, "
                    ":north, 4326)::geography, geom)"
                ),
                {"chain": chain_id, **bbox.as_params()},
            )
        ]
    result = reconcile(here, known, near)
    by_id = {store.id: store for store in known}
    with session_scope(database_url) as session:
        for ref, store_id in result.matched.items():
            item = next(s for s in here if s.ref == ref)
            session.execute(
                text(
                    "update store set directory_ref = :ref, "
                    "address = coalesce(address, :address) where id = :id"
                ),
                {"ref": ref, "address": item.address, "id": store_id},
            )
            if not by_id[store_id].address:
                summary.addresses += 1
        summary.matched += len(result.matched)
        to_place = [s for s in result.new if bbox.covers(s.lat, s.lon)]
        placed = _placed(overpass, to_place)
        for index, item in enumerate(to_place):
            if item.ref in placed or geocoder is None:
                continue
            # Its point is off its street (RadarSuper geocodes loosely): ask the map's geocoder.
            try:
                point = geocoder.locate(item)
            except Exception as exc:
                log.warning("geocoder failed for %s %s: %s", chain, item.ref, exc)
                continue
            if point is not None and bbox.covers(*point):
                to_place[index] = replace(item, lat=point[0], lon=point[1])
                placed.add(item.ref)
                log.info("listed store placed by the geocoder: %s %s", chain, item.ref)
        zone_id = _zone_for(session, int(chain_id), chain, _default_warehouse()) if placed else 0
        for item in to_place:
            if item.ref not in placed:
                summary.unplaced.append(f"{chain}: {item.address} ({item.ref})")
                log.warning("listed store not placed by its street: %s %s", chain, item.ref)
                continue
            session.execute(
                text(
                    "insert into store (chain_id, zone_id, osm_id, directory_ref, name, "
                    "format, address, geom, is_active) values (:chain, :zone, null, :ref, "
                    ":name, :format, :address, "
                    "st_setsrid(st_makepoint(:lon, :lat), 4326)::geography, true) "
                    "on conflict (directory_ref) do update set is_active = true, "
                    "name = excluded.name, address = excluded.address, geom = excluded.geom"
                ),
                {
                    "chain": chain_id,
                    "zone": zone_id,
                    "ref": item.ref,
                    "name": item.name,
                    "format": listed_format(item.name),
                    "address": item.address,
                    "lat": item.lat,
                    "lon": item.lon,
                },
            )
            summary.added.append(f"{chain}: {item.name}, {item.address}")
        # A store added from the list and gone from it closed or moved; a store of the map
        # missing from the list is only reported.
        if len(here) * 2 >= sum(1 for s in known if s.osm_id is None):
            listed_refs = [s.ref for s in here]
            removed = session.execute(
                text(
                    "update store set is_active = false where chain_id = :chain and is_active "
                    "and osm_id is null and directory_ref is not null "
                    "and not (directory_ref = any(cast(:refs as text[])))"
                ),
                {"chain": chain_id, "refs": listed_refs},
            )
            summary.removed += removed.rowcount
    for store_id in result.unlisted:
        if by_id[store_id].osm_id is not None:
            summary.unlisted.append(store_id)
            log.warning("store %s of %s is not in the chain's list", store_id, chain)


def _placed(overpass: OverpassClient, stores: Sequence[ListedStore]) -> set[str]:
    """The listed stores whose point lies by their own street (their geocoding is right)."""
    if not stores:
        return set()
    points = [(index, s.lat, s.lon) for index, s in enumerate(stores)]
    around = parse_nearby_streets(overpass.run(nearby_streets_query(points, STREET_CHECK_METRES)))
    return {
        store.ref
        for index, store in enumerate(stores)
        if street_named(street_key(store.street), around.get(index, ()))
    }


def run_directory_sync(settings: Any, overpass: OverpassClient) -> DirectorySummary:
    """Sync the store lists of the configured province, then name the new stores' towns."""
    from smart_basket.stores.store import fill_municipalities

    fetcher = Fetcher(delay=settings.ingest_delay_seconds)
    # Nominatim asks for at most one request a second.
    geocoding = Fetcher(delay=max(1.5, settings.ingest_delay_seconds))
    try:
        summary = sync_directory(
            StoreDirectory(fetcher),
            overpass,
            BoundingBox.parse(settings.stores_bbox),
            settings.flyer_province,
            geocoder=NominatimGeocoder(geocoding),
        )
    finally:
        fetcher.close()
        geocoding.close()
    fill_municipalities(overpass)
    return summary


def listed_format(name: str) -> str:
    """A store format from a listed store's name, in the words OSM uses."""
    lowered = name.lower()
    for word, store_format in (
        ("express", "Express"),
        ("market", "Market"),
        ("planet", "Planet"),
        ("hiper", "hypermarket"),
    ):
        if word in lowered:
            return store_format
    return "supermarket"
