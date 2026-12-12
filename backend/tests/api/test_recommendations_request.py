"""Validation of a recommendation line, including its navigation view (no database)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from smart_basket.api.recommendations import ItemRequest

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
