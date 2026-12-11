"""Overpass answers, and the tags that decide which chain a supermarket belongs to.

Only the chains of the seed matter: every other brand is ignored, so a store of the database is
always a chain the recommender can price (decisions 0002, 0006).
"""

import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any

import httpx

DEFAULT_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_TIMEOUT_SECONDS = 90.0
OVERPASS_QUERY_TIMEOUT_SECONDS = 90

# Normalised OSM `brand` and `name` values (case, accents and punctuation stripped).
CHAIN_ALIASES: dict[str, str] = {
    "mercadona": "mercadona",
    "dia": "dia",
    "diago": "dia",
    "diamarket": "dia",
    "diamaxi": "dia",
    "maxidia": "dia",
    "laplazadedia": "dia",
    "alimerka": "alimerka",
    "lidl": "lidl",
    "alcampo": "alcampo",
    "alcamposupermercado": "alcampo",
    "mialcampo": "alcampo",
    "eleclerc": "eleclerc",
    "leclerc": "eleclerc",
    "lupa": "lupa",
    "carrefour": "carrefour",
    "carrefourexpress": "carrefour",
    "carrefourmarket": "carrefour",
    "hipermercadocarrefour": "carrefour",
    "carrefourhipermercado": "carrefour",
    "carrefourleon": "carrefour",
    "carrefourexpressleon": "carrefour",
    "carrefourmarketleon": "carrefour",
    "carrefourplanet": "carrefour",
    "gadis": "gadis",
    "claudio": "gadis",
    "froiz": "froiz",
    "supermercadosfroiz": "froiz",
    "hiperfroiz": "froiz",
    "elcorteingles": "elcorteingles",
    "supermercadoelcorteingles": "elcorteingles",
    "supercor": "elcorteingles",
    "supercorexpres": "elcorteingles",
    "hipercor": "elcorteingles",
    "aldi": "aldi",
}

# Brand variants that name a store format rather than another chain.
STORE_FORMATS: dict[str, str] = {
    "carrefourexpress": "Express",
    "carrefourmarket": "Market",
    "carrefourexpressleon": "Express",
    "carrefourmarketleon": "Market",
    "carrefourplanet": "Planet",
    "diago": "Dia&Go",
    "laplazadedia": "La Plaza",
    "hiperfroiz": "Hiper Froiz",
    "supercor": "Supercor",
    "supercorexpres": "Supercor Exprés",
    "hipercor": "Hipercor",
}

#: OSM `shop` values that already describe a whole supermarket.
STORE_SHOPS = frozenset({"supermarket", "hypermarket"})

#: Other `shop` values: a store of the seed only when the tags name one of its chains (Carrefour
#: Express, Dia&Go and Supercor are mapped as convenience stores; hypermarkets sit in malls).
CHAIN_ONLY_SHOPS = frozenset(
    {"convenience", "department_store", "general", "variety_store", "mall"}
)

#: Generic words that may precede a chain in a name ("Hipermercado Carrefour").
_GENERIC_PREFIXES = frozenset({"hipermercado", "supermercado", "supermercados", "hiper", "super"})
_MAX_ALIAS_WORDS = 3

# Brand or name spellings a chain is known by, for the Overpass regex that finds a chain-named
# building without a `shop` tag. It may over-match: `chain_for_tags` filters the aliases exactly.
CHAIN_SEARCH = (
    "merc[aá]dona|d[ií]a|alimerka|lidl|alcampo|leclerc|lupa|carrefour|gadis|claudio|aldi"
    "|froiz|corte ingl[eé]s|supercor|hipercor"
)

# Fallback `name` when OSM does not name the store (same names as the seed).
CHAIN_NAMES: dict[str, str] = {
    "mercadona": "Mercadona",
    "carrefour": "Carrefour",
    "dia": "Dia",
    "alcampo": "Alcampo",
    "gadis": "Gadis",
    "lupa": "Lupa",
    "alimerka": "Alimerka",
    "aldi": "Aldi",
    "lidl": "Lidl",
    "eleclerc": "E.Leclerc",
    "froiz": "Froiz",
    "elcorteingles": "El Corte Inglés",
}


@dataclass(frozen=True, slots=True)
class StoreObservation:
    """One supermarket of a known chain, ready to be persisted."""

    osm_id: str
    chain_code: str
    name: str
    format: str | None
    address: str | None
    lon: float
    lat: float
    opening_hours: str | None


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """The search area of the Overpass query, in degrees."""

    south: float
    west: float
    north: float
    east: float

    @classmethod
    def parse(cls, value: str) -> BoundingBox:
        """Build the box from the `south,west,north,east` setting."""
        parts = [part.strip() for part in value.split(",")]
        if len(parts) != 4:
            raise ValueError(f"a bounding box needs four numbers, not {len(parts)}: {value!r}")
        try:
            south, west, north, east = (float(part) for part in parts)
        except ValueError as exc:
            raise ValueError(f"a bounding box needs four numbers: {value!r}") from exc
        if south >= north or west >= east:
            raise ValueError(f"a bounding box needs south < north and west < east: {value!r}")
        return cls(south=south, west=west, north=north, east=east)

    def covers(self, lat: float, lon: float, *, margin: float = 0.0) -> bool:
        """Whether a point lies inside the box widened by `margin` degrees."""
        return (
            self.south - margin <= lat <= self.north + margin
            and self.west - margin <= lon <= self.east + margin
        )

    def as_params(self) -> dict[str, float]:
        """The corners as SQL parameters for `st_makeenvelope(:west, :south, :east, :north)`."""
        return {"west": self.west, "south": self.south, "east": self.east, "north": self.north}

    def query(self) -> str:
        """The Overpass QL query: supermarkets, hypermarkets and chain-named buildings."""
        corners = f"{self.south},{self.west},{self.north},{self.east}"
        chain_shops = "convenience|mall|department_store|general|variety_store"
        return (
            f"[out:json][timeout:{OVERPASS_QUERY_TIMEOUT_SECONDS}];\n"
            # A union: without it, `out` would print only the last statement's result.
            "(\n"
            f'  nwr["shop"~"^(supermarket|hypermarket)$"]({corners});\n'
            f'  nwr["shop"~"^({chain_shops})$"]["brand"~"{CHAIN_SEARCH}",i]({corners});\n'
            f'  nwr["shop"~"^({chain_shops})$"]["name"~"{CHAIN_SEARCH}",i]({corners});\n'
            f'  nwr["building"]["brand"~"{CHAIN_SEARCH}",i]({corners});\n'
            f'  nwr["building"]["name"~"{CHAIN_SEARCH}",i]({corners});\n'
            ");\n"
            "out center tags;"
        )


def normalize(value: str | None) -> str:
    """Case, accent and punctuation insensitive form used for every tag comparison."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(character for character in decomposed.casefold() if character.isalnum())


def _words(value: str) -> list[str]:
    """Accent and case insensitive words of a tag value."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return "".join(char if char.isalnum() else " " for char in plain).split()


def _alias_for_value(value: str) -> str | None:
    """The `CHAIN_ALIASES` key of a tag value: the whole value, else its leading words.

    "Carrefour León" and "Hipermercado Carrefour" lead with a known chain; "Restaurante Carrefour"
    and "Edificio Mercadona Viejo" do not, so a chain name in the middle never counts.
    """
    if normalize(value) in CHAIN_ALIASES:
        return normalize(value)
    words = _words(value)
    while words and words[0] in _GENERIC_PREFIXES:
        words = words[1:]
    for size in range(min(_MAX_ALIAS_WORDS, len(words)), 0, -1):
        candidate = "".join(words[:size])
        if candidate in CHAIN_ALIASES:
            return candidate
    return None


def chain_for_tags(tags: dict[str, str]) -> str | None:
    """The chain code of `tags` by brand, then name, then operator; None when not in the seed."""
    for key in ("brand", "name", "operator"):
        value = tags.get(key)
        if value and (alias := _alias_for_value(value)) is not None:
            return CHAIN_ALIASES[alias]
    return None


def store_format(tags: dict[str, str]) -> str | None:
    """The brand variant when it names a format ("Express"), else the OSM `shop` value."""
    for key in ("brand", "name"):
        value = tags.get(key)
        alias = _alias_for_value(value) if value else None
        if alias is not None and (variant := STORE_FORMATS.get(alias)) is not None:
            return variant
    return tags.get("shop") or None


def build_address(tags: dict[str, str]) -> str | None:
    """The postal address from the `addr:*` tags OSM has, or None when it has none."""
    street = " ".join(
        part for part in (tags.get("addr:street"), tags.get("addr:housenumber")) if part
    )
    locality = " ".join(part for part in (tags.get("addr:postcode"), tags.get("addr:city")) if part)
    return ", ".join(part for part in (street, locality) if part) or None


def is_store(tags: dict[str, str]) -> bool:
    """True for an OSM supermarket, a chain-named building, or a chain-named convenience store.

    Convenience stores, department stores and malls (Carrefour Express, Dia&Go, Supercor,
    El Corte Inglés in way/26956135 of León) are stores of the seed only when the tags name one
    of its chains; any other bazaar or corner shop stays out, and so does a petrol station.
    """
    if tags.get("amenity") == "fuel" or tags.get("shop") == "fuel":
        return False
    if "shop" in tags:
        shop = tags["shop"]
        if shop in STORE_SHOPS:
            return True
        return shop in CHAIN_ONLY_SHOPS and chain_for_tags(tags) is not None
    return "building" in tags


def parse_elements(elements: Iterable[dict[str, Any]]) -> tuple[StoreObservation, ...]:
    """Keep the supermarkets of the ten chains, and their buildings tagged only by name."""
    observations: dict[str, StoreObservation] = {}
    for element in elements:
        kind, element_id = element.get("type"), element.get("id")
        if not kind or element_id is None:
            continue
        tags = element.get("tags") or {}
        if not is_store(tags):
            continue
        chain_code = chain_for_tags(tags)
        if chain_code is None:
            continue
        position = _position(element)
        if position is None:
            continue
        lon, lat = position
        osm_id = f"{kind}/{element_id}"
        observations[osm_id] = StoreObservation(
            osm_id=osm_id,
            chain_code=chain_code,
            name=(tags.get("name") or "").strip() or CHAIN_NAMES[chain_code],
            # A building without a `shop` tag does not know its format.
            format=None if "shop" not in tags else store_format(tags),
            address=build_address(tags),
            lon=lon,
            lat=lat,
            opening_hours=tags.get("opening_hours"),
        )
    return tuple(observations.values())


def _position(element: dict[str, Any]) -> tuple[float, float] | None:
    """A node carries `lon`/`lat`; a way or a relation carries them in its `center`."""
    if element.get("type") == "node":
        lon, lat = element.get("lon"), element.get("lat")
    else:
        center = element.get("center") or {}
        lon, lat = center.get("lon"), center.get("lat")
    if lon is None or lat is None:
        return None
    return float(lon), float(lat)


def user_agent() -> str:
    """Overpass asks every client to identify itself: `smart-basket/<package version>`."""
    try:
        package_version = version("smart-basket")
    except PackageNotFoundError:
        package_version = "unknown"
    return f"smart-basket/{package_version}"


class OverpassError(RuntimeError):
    """The Overpass answer could not be obtained; the import is then skipped."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error = message


class OverpassClient:
    """Posts one Overpass query, politely, with a single retry for timeouts and 5xx."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        url: str = DEFAULT_OVERPASS_URL,
        timeout: float = OVERPASS_TIMEOUT_SECONDS,
        retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client or httpx.Client(timeout=timeout)
        self._url = url
        self._retries = retries
        self._sleep = sleep

    def __enter__(self) -> OverpassClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def fetch(self, bbox: BoundingBox) -> list[dict[str, Any]]:
        """The Overpass elements inside `bbox`, or `OverpassError` after the retries."""
        return self.run(bbox.query())

    def run(self, query: str) -> list[dict[str, Any]]:
        """The elements one Overpass query answers, or `OverpassError` after the retries."""
        for attempt in range(self._retries + 1):
            if attempt:
                # A busy server (502, 504, 429) gets a growing pause before the next try.
                self._sleep(min(60.0, 10.0 * 2 ** (attempt - 1)))
            try:
                response = self._client.post(
                    self._url, data={"data": query}, headers={"User-Agent": user_agent()}
                )
            except httpx.TimeoutException as exc:
                if attempt == self._retries:
                    raise OverpassError(f"{self._url}: timeout: {exc}") from exc
                continue
            except httpx.HTTPError as exc:
                raise OverpassError(f"{self._url}: {exc}") from exc
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == self._retries:
                    raise OverpassError(f"{self._url}: HTTP {response.status_code}")
                continue
            if response.status_code >= 400:
                raise OverpassError(f"{self._url}: HTTP {response.status_code}")
            try:
                payload = response.json()
            except ValueError as exc:
                raise OverpassError(f"{self._url}: the answer is not JSON") from exc
            elements = payload.get("elements") if isinstance(payload, dict) else None
            if not isinstance(elements, list):
                raise OverpassError(f"{self._url}: the answer has no elements list")
            return elements
        raise AssertionError("unreachable")


def municipality_query(points: Sequence[tuple[int, float, float]]) -> str:
    """One Overpass query naming the municipality (admin level 8) of each `(key, lat, lon)`.

    Each answer element carries the key it belongs to, so the order of the answer does not
    matter. A chain's flyer names the towns whose stores it is valid in, so a store needs its
    town, which its OSM address rarely gives.
    """
    lines = [f"[out:json][timeout:{OVERPASS_QUERY_TIMEOUT_SECONDS}];"]
    for key, lat, lon in points:
        lines.append(
            f"is_in({lat:.6f},{lon:.6f})->.a;"
            'area.a["boundary"="administrative"]["admin_level"="8"]->.m;'
            f'.m convert municipality ::id=id(),key="{int(key)}",name=t["name"];out;'
        )
    return "\n".join(lines)


def parse_municipalities(elements: Iterable[dict[str, Any]]) -> dict[int, str]:
    """The municipality name of each key in a `municipality_query` answer."""
    found: dict[int, str] = {}
    for element in elements:
        tags = element.get("tags") or {}
        key, name = tags.get("key"), tags.get("name")
        if key and name and str(key).isdigit():
            found.setdefault(int(key), str(name))
    return found


def fetch_stores(client: OverpassClient, bbox: BoundingBox) -> tuple[StoreObservation, ...]:
    """Fetch the Overpass answer and keep the supermarkets of the ten chains."""
    return parse_elements(client.fetch(bbox))
