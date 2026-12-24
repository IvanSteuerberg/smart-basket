"""A request the database cannot hold is a 422, not a server error."""

from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from smart_basket.api.recommendations import get_routing_engine

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"),
]

NUL, HALF_EMOJI = "a\x00b", "\ud83d"


@pytest.fixture
def web(client):
    client.app.dependency_overrides[get_routing_engine] = lambda: None
    return TestClient(client.app, raise_server_exceptions=False)


def _post(web, path: str, body: dict):
    # `json.dumps` writes half an emoji as the browser does.
    return web.post(path, content=json.dumps(body), headers={"Content-Type": "application/json"})


@pytest.mark.parametrize(
    ("path", "parameter"),
    [
        ("/api/products", "section"),
        ("/api/products", "chains"),
        ("/api/canonicals", "category"),
        ("/api/canonicals", "family"),
        ("/api/canonicals", "dietary"),
        ("/api/families", "section"),
    ],
)
def test_a_filter_with_a_nul_is_a_422(web, path, parameter):
    response = web.get(path, params={parameter: NUL})
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)


def test_a_path_with_a_nul_is_a_422(web):
    assert web.get("/api/families/a%00b").status_code == 422


def _recommendation(**line) -> dict:
    item = {"text": "atún", "category_key": "atun", "quantity": 1, "unit": "ud", **line}
    origin = {"lat": 42.6, "lon": -5.57}
    return {"items": [item], "origin": origin, "mode": "car", "max_stores": 1}


@pytest.mark.parametrize("value", [NUL, HALF_EMOJI], ids=["nul", "half an emoji"])
def test_a_body_with_text_the_database_cannot_hold_is_a_422(web, value):
    bodies = [
        ("/api/interpret", {"text": value}),
        ("/api/price-alerts", {"canonicals": [1], "chains": [value]}),
        ("/api/recommendations", _recommendation(text=value)),
        ("/api/recommendations", _recommendation(brand=value)),
        ("/api/recommendations", _recommendation(category_key=value)),
        ("/api/recommendations", _recommendation() | {"chains": [value]}),
        ("/api/recommendations", _recommendation() | {"loyalty_chains": [value]}),
    ]
    found = {path + str(n): _post(web, path, body) for n, (path, body) in enumerate(bodies)}
    assert {name: answer.status_code for name, answer in found.items()} == dict.fromkeys(found, 422)


TOO_BIG = 2**63


def test_an_id_or_a_page_past_the_bigint_is_a_422(web):
    answers = [
        _post(web, "/api/price-alerts", {"products": [TOO_BIG]}),
        _post(web, "/api/price-alerts", {"canonicals": [TOO_BIG]}),
        _post(web, "/api/recommendations", _recommendation(canonical_id=TOO_BIG)),
        web.get("/api/products", params={"chains": "dia", "page": TOO_BIG}),
        web.get("/api/canonicals", params={"chains": "dia", "page": TOO_BIG}),
    ]
    assert [answer.status_code for answer in answers] == [422] * len(answers)
