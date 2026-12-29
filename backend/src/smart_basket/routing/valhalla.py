"""Valhalla client for the `/sources_to_targets` matrix API (decision 0009).

Not exercised by unit tests: it needs the `routing` service with the León extract.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from smart_basket.optimizer.models import TravelTimes
from smart_basket.routing.base import GeoPoint, RoutingError, StoreLocation, TravelMode

COSTING = {TravelMode.WALK: "pedestrian", TravelMode.CAR: "auto"}
MINUTE_STEP = Decimal("0.01")
# The nearest car edge can be a dead end near a pedestrian square.
ORIGIN_SEARCH_METRES = 75
#: Valhalla encodes its route shapes with six decimals of precision.
SHAPE_PRECISION = 6

Minutes = tuple[tuple[Decimal | None, ...], ...]


def decode_polyline(encoded: str, precision: int = SHAPE_PRECISION) -> list[tuple[float, float]]:
    """Decode an encoded polyline into `[lat, lon]` pairs (latitude first, as Valhalla)."""
    factor = 10**precision
    coordinates: list[tuple[float, float]] = []
    index = 0
    lat = lon = 0
    while index < len(encoded):
        for axis in ("lat", "lon"):
            value = shift = 0
            while True:
                if index >= len(encoded):
                    raise RoutingError("unexpected valhalla response: truncated polyline")
                chunk = ord(encoded[index]) - 63
                index += 1
                value |= (chunk & 0x1F) << shift
                shift += 5
                if chunk < 0x20:
                    break
            delta = ~(value >> 1) if value & 1 else value >> 1
            if axis == "lat":
                lat += delta
            else:
                lon += delta
        coordinates.append((lat / factor, lon / factor))
    return coordinates


class _RecentMatrices:
    """The last travel matrices, for a few minutes and only in memory.

    The same shopper asks again after changing a line of the list: the way there is the same.
    """

    def __init__(self, ttl_seconds: float = 600, size: int = 256) -> None:
        self._ttl, self._size = ttl_seconds, size
        self._entries: OrderedDict[tuple[Any, ...], tuple[float, Minutes]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[Any, ...]) -> Minutes | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or time.monotonic() - entry[0] > self._ttl:
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, key: tuple[Any, ...], minutes: Minutes) -> None:
        with self._lock:
            self._entries[key] = (time.monotonic(), minutes)
            self._entries.move_to_end(key)
            while len(self._entries) > self._size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


recent_matrices = _RecentMatrices()


class ValhallaClient:
    def __init__(
        self, base_url: str, timeout: float = 10.0, client: httpx.Client | None = None
    ) -> None:
        self._client = client or httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def travel_times(
        self, origin: GeoPoint, stores: Sequence[StoreLocation], mode: TravelMode
    ) -> TravelTimes:
        nodes = [origin, *(s.point for s in stores)]
        store_ids = tuple(s.store_id for s in stores)
        key = (
            str(self._client.base_url),
            mode,
            tuple((point.latitude, point.longitude) for point in nodes),
        )
        known = recent_matrices.get(key)
        if known is not None:
            return TravelTimes(store_ids=store_ids, minutes=known)
        locations = [{"lat": p.latitude, "lon": p.longitude} for p in nodes]
        body = {
            "sources": locations,
            "targets": locations,
            "costing": COSTING[mode],
            "units": "kilometers",
            "verbose": True,
        }
        minutes = self._matrix(body, len(nodes))
        if mode is TravelMode.CAR and stores:
            outgoing = any(t is not None for t in minutes[0][1:])
            incoming = any(row[0] is not None for row in minutes[1:])
            if outgoing != incoming:
                # A one-sided matrix can disagree with individual routes from the same
                # point. Search nearby car edges only on the missing side of the origin.
                # Preserve the measured reverse direction and all store-to-store legs.
                side = "targets" if outgoing else "sources"
                wider = [{**locations[0], "radius": ORIGIN_SEARCH_METRES}, *locations[1:]]
                try:
                    extra = self._matrix({**body, side: wider}, len(nodes))
                except RoutingError:
                    # Keep usable one-way trips, but don't cache a transient failure.
                    return TravelTimes(store_ids=store_ids, minutes=minutes)
                minutes = tuple(
                    tuple(
                        extra[i][j] if t is None and (j if outgoing else i) == 0 else t
                        for j, t in enumerate(row)
                    )
                    for i, row in enumerate(minutes)
                )
        recent_matrices.put(key, minutes)
        return TravelTimes(store_ids=store_ids, minutes=minutes)

    def _matrix(self, body: dict[str, Any], size: int) -> Minutes:
        try:
            response = self._client.post("/sources_to_targets", json=body)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RoutingError(f"valhalla matrix request failed: {exc}") from exc
        return self._parse(data, size)

    def route_shape(
        self, points: Sequence[GeoPoint], mode: TravelMode
    ) -> list[tuple[float, float]]:
        """Route through `points` in order, as `[lat, lon]` pairs of every leg's shape."""
        body = {
            "locations": [{"lat": p.latitude, "lon": p.longitude} for p in points],
            "costing": COSTING[mode],
            "units": "kilometers",
        }
        try:
            response = self._client.post("/route", json=body)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RoutingError(f"valhalla route request failed: {exc}") from exc
        legs = (data.get("trip") or {}).get("legs")
        if not isinstance(legs, list) or not legs:
            raise RoutingError("unexpected valhalla response: no trip legs")
        shape: list[tuple[float, float]] = []
        for leg in legs:
            encoded = leg.get("shape") if isinstance(leg, dict) else None
            if not isinstance(encoded, str):
                raise RoutingError("unexpected valhalla response: leg without shape")
            shape.extend(decode_polyline(encoded))
        if len(shape) < 2:
            raise RoutingError("unexpected valhalla response: route shape too short")
        return shape

    @staticmethod
    def _parse(data: dict[str, Any], n: int) -> tuple[tuple[Decimal | None, ...], ...]:
        rows = data.get("sources_to_targets")
        if not isinstance(rows, list) or len(rows) != n:
            raise RoutingError("unexpected valhalla response: no sources_to_targets matrix")
        matrix: list[list[Decimal | None]] = [[None] * n for _ in range(n)]
        for row in rows:
            for cell in row:
                i, j = cell.get("from_index"), cell.get("to_index")
                seconds = cell.get("time")
                if i is None or j is None:
                    raise RoutingError("unexpected valhalla response: cell without indices")
                if i == j:
                    matrix[i][j] = Decimal(0)
                elif seconds is not None:
                    minutes = Decimal(str(seconds)) / 60
                    matrix[i][j] = minutes.quantize(MINUTE_STEP, rounding=ROUND_HALF_UP)
        return tuple(tuple(r) for r in matrix)
