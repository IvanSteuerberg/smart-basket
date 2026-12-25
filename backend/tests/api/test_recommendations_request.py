"""Validation of a recommendation line, including its navigation view (no database)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from smart_basket.api import recommendations
from smart_basket.api.recommendations import (
    ItemRequest,
    RecommendationRequest,
    create_recommendation,
)
from smart_basket.navigation.sections import UnknownNavSection

#: A view line: the family as its category, cow milk on sliced cheese.
VIEW = {
    "text": "Añadir cualquier queso de vaca en lonchas",
    "category_key": "quesos",
    "family": "quesos",
    "values": ["leche:vaca", "presentacion:lonchas"],
    "quantity": "1",
    "unit": "kg",
}


def line(**overrides) -> dict:
    return {**VIEW, **overrides}


def test_a_view_line_carries_its_family_section_and_values():
    request = ItemRequest(**line(nav="en_lonchas"))
    assert request.family == "quesos"
    assert request.nav == "en_lonchas"
    assert request.values == ["leche:vaca", "presentacion:lonchas"]


def test_a_view_line_may_accept_any_product():
    assert ItemRequest(**line(accept="any")).accept == "any"


@pytest.mark.parametrize(
    "body",
    [
        # `nav` and `values` without a family.
        {"family": None, "nav": "en_lonchas", "values": None},
        {"family": None, "nav": None, "values": ["leche:vaca"]},
        # The family must also be the category key.
        {"category_key": "queso"},
        # A view is not a concrete product.
        {"product_id": 1},
        # A view never asks for an exact product.
        {"accept": "exact"},
        # Each value needs a non-empty characteristic and value.
        {"values": ["leche"]},
        {"values": [":vaca"]},
        {"values": ["leche:"]},
    ],
)
def test_an_invalid_view_line_is_rejected(body):
    with pytest.raises(ValidationError):
        ItemRequest(**line(**body))


def test_a_line_without_family_keeps_its_old_validation():
    assert ItemRequest(text="yogur", category_key="yogur", quantity="1", unit="ud").family is None
    with pytest.raises(ValidationError):
        ItemRequest(text="yogur", quantity="1", unit="ud")


def _request(nav: str = "en_lonchas") -> RecommendationRequest:
    return RecommendationRequest(
        items=[ItemRequest(**line(nav=nav))],
        origin={"lat": 42.6, "lon": -5.57},
        mode="walk",
        max_stores=1,
    )


def test_a_view_naming_an_unknown_section_is_a_422(monkeypatch):
    def fail(*args, **kwargs):
        raise UnknownNavSection("unknown navigation section 'no-existe' of family 'quesos'")

    monkeypatch.setattr(recommendations, "recommend_with_basket", fail)

    with pytest.raises(HTTPException) as raised:
        create_recommendation(_request(), object(), object(), date(2026, 12, 12))

    assert raised.value.status_code == 422
    assert "unknown navigation section" in raised.value.detail


def test_another_value_error_is_not_turned_into_a_422(monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("something else broke")

    monkeypatch.setattr(recommendations, "recommend_with_basket", fail)

    with pytest.raises(ValueError, match="something else broke"):
        create_recommendation(_request(), object(), object(), date(2026, 12, 12))


@pytest.mark.parametrize(
    ("quantity", "unit", "accepted"),
    [
        ("100", "kg", True),
        ("100000", "ml", True),
        ("1000", "ud", True),
        # Covering it with packs would keep the server busy for minutes.
        ("500", "kg", False),
        ("500000", "g", False),
        ("1e30", "ud", False),
    ],
)
def test_a_line_asks_for_what_a_household_can_buy(quantity, unit, accepted):
    body = {"text": "arroz", "category_key": "arroz", "quantity": quantity, "unit": unit}
    if accepted:
        assert ItemRequest(**body).quantity == Decimal(quantity)
    else:
        with pytest.raises(ValidationError, match="La cantidad es demasiado grande"):
            ItemRequest(**body)


def test_a_line_is_no_longer_than_a_whole_list():
    with pytest.raises(ValidationError):
        ItemRequest(text="9" * 5000 + " atunes", category_key="atun", quantity=1, unit="ud")
