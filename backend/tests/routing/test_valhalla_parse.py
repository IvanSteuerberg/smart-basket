"""Valhalla client against a fake transport: request shape and response parsing only.

The real engine is not exercised in unit tests (it needs the routing service and map data).
"""

import json
from decimal import Decimal as D

import httpx
import pytest

from smart_basket.routing import GeoPoint, RoutingError, StoreLocation, TravelMode, ValhallaClient
from smart_basket.routing.valhalla import decode_polyline, recent_matrices


@pytest.fixture(autouse=True)
def forget_recent_matrices():
    recent_matrices.clear()


ORIGIN = GeoPoint(42.5987, -5.5671)
STORES = [StoreLocation(7, GeoPoint(42.60, -5.57)), StoreLocation(9, GeoPoint(42.59, -5.56))]
# Encoded by Valhalla's precision-6 algorithm for (42.5987, -5.5671) -> (42.6, -5.57).
TWO_POINT_SHAPE = "wq_gpAvfxrIgpAftD"


def client(handler) -> ValhallaClient:
    return ValhallaClient(
        "http://routing:8002",
        client=httpx.Client(base_url="http://routing:8002", transport=httpx.MockTransport(handler)),
    )


def test_matrix_request_and_minutes():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        n = len(seen["body"]["sources"])
        rows = [
            [
                {
                    "from_index": i,
                    "to_index": j,
                    "time": None if (i, j) == (2, 1) else 90 * j,
                    "distance": 1.0,
                }
                for j in range(n)
            ]
            for i in range(n)
        ]
        return httpx.Response(200, json={"sources_to_targets": rows})

    times = client(handler).travel_times(ORIGIN, STORES, TravelMode.WALK)
    assert seen["path"] == "/sources_to_targets"
    assert seen["body"]["costing"] == "pedestrian"
    assert seen["body"]["sources"][0] == {"lat": 42.5987, "lon": -5.5671}
    assert times.store_ids == (7, 9)
    assert times.minutes[0][1] == D("1.50")
    assert times.minutes[0][2] == D("3.00")
    assert times.minutes[1][1] == D(0)
    assert times.minutes[2][1] is None


def test_car_uses_auto_costing():
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["costing"] == "auto"
        rows = [[{"from_index": i, "to_index": j, "time": 60} for j in range(3)] for i in range(3)]
        return httpx.Response(200, json={"sources_to_targets": rows})

    client(handler).travel_times(ORIGIN, STORES, TravelMode.CAR)


@pytest.mark.parametrize("side", ["sources", "targets"])
def test_a_one_sided_car_matrix_can_recover_only_the_missing_origin_legs(side):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        times = [[0, None, None], [100, 0, None], [150, 40, 0]]
        if len(requests) == 2:
            times = [[0, 120, None], [90, 0, 120], [110, 30, 0]]
        if side == "targets":
            times = list(zip(*times, strict=True))
        return matrix_response(times)

    engine = client(handler)
    result = engine.travel_times(ORIGIN, STORES, TravelMode.CAR)
    assert engine.travel_times(ORIGIN, STORES, TravelMode.CAR) == result
    assert len(requests) == 2
    expected = requests[0]
    expected[side][0]["radius"] = 75
    assert requests[1] == expected
    matrix = result.minutes
    if side == "targets":
        matrix = tuple(zip(*matrix, strict=True))
    assert matrix[0] == (D(0), D(2), None)
    assert matrix[1] == (D("1.67"), D(0), None)
    assert matrix[2] == (D("2.50"), D("0.67"), D(0))


def matrix_response(times):
    rows = [
        [{"from_index": i, "to_index": j, "time": t} for j, t in enumerate(row)]
        for i, row in enumerate(times)
    ]
    return httpx.Response(200, json={"sources_to_targets": rows})


@pytest.mark.parametrize(
    ("mode", "times"),
    [
        (TravelMode.CAR, [[0, None, 100], [100, 0, None], [None, 40, 0]]),
        (TravelMode.CAR, [[0, None, None], [None, 0, 120], [None, 40, 0]]),
        (TravelMode.WALK, [[0, None, None], [100, 0, 120], [150, 40, 0]]),
    ],
)
def test_a_normal_or_disconnected_matrix_does_not_change_the_search(mode, times):
    requests = []

    def handler(request):
        requests.append(request)
        return matrix_response(times)

    client(handler).travel_times(ORIGIN, STORES, mode)
    assert len(requests) == 1


def test_a_failed_origin_search_keeps_one_way_times_without_caching_the_error():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 2:
            return httpx.Response(503)
        return matrix_response([[0, 60, 120], [None, 0, 60], [None, 60, 0]])

    engine = client(handler)
    result = engine.travel_times(ORIGIN, STORES, TravelMode.CAR)
    assert result.minutes[0][1] == D(1)
    assert result.minutes[1][0] is None
    engine.travel_times(ORIGIN, STORES, TravelMode.CAR)
    assert len(calls) == 4


def test_errors_become_routing_errors():
    with pytest.raises(RoutingError):
        client(lambda r: httpx.Response(500, text="boom")).travel_times(
            ORIGIN, STORES, TravelMode.WALK
        )
    with pytest.raises(RoutingError):
        client(lambda r: httpx.Response(200, json={})).travel_times(ORIGIN, STORES, TravelMode.WALK)


def test_polyline_decodes_lat_lon_pairs():
    assert decode_polyline(TWO_POINT_SHAPE) == [(42.5987, -5.5671), (42.6, -5.57)]
    assert decode_polyline("") == []


def test_route_shape_requests_the_route_and_joins_every_leg():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"trip": {"legs": [{"shape": TWO_POINT_SHAPE}, {"shape": TWO_POINT_SHAPE}]}},
        )

    points = [GeoPoint(42.5987, -5.5671), GeoPoint(42.6, -5.57)]
    shape = client(handler).route_shape(points, TravelMode.WALK)
    assert seen["path"] == "/route"
    assert seen["body"]["costing"] == "pedestrian"
    assert seen["body"]["locations"] == [
        {"lat": 42.5987, "lon": -5.5671},
        {"lat": 42.6, "lon": -5.57},
    ]
    assert shape == [
        (42.5987, -5.5671),
        (42.6, -5.57),
        (42.5987, -5.5671),
        (42.6, -5.57),
    ]


def test_route_shape_errors_become_routing_errors():
    with pytest.raises(RoutingError):
        client(lambda r: httpx.Response(200, json={})).route_shape(
            [GeoPoint(42.6, -5.57), GeoPoint(42.61, -5.56)], TravelMode.WALK
        )
    with pytest.raises(RoutingError):
        client(lambda r: httpx.Response(200, json={"trip": {"legs": [{}]}})).route_shape(
            [GeoPoint(42.6, -5.57), GeoPoint(42.61, -5.56)], TravelMode.WALK
        )


def test_the_same_trip_is_asked_once_and_another_mode_is_another_trip():
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["costing"])
        cells = [[{"from_index": i, "to_index": j, "time": 60} for j in range(2)] for i in range(2)]
        return httpx.Response(200, json={"sources_to_targets": cells})

    origin, stores = GeoPoint(42.6, -5.57), [StoreLocation(7, GeoPoint(42.61, -5.56))]
    first = client(handler).travel_times(origin, stores, TravelMode.WALK)
    again = client(handler).travel_times(origin, stores, TravelMode.WALK)
    client(handler).travel_times(origin, stores, TravelMode.CAR)
    assert again == first
    assert asked == ["pedestrian", "auto"]
