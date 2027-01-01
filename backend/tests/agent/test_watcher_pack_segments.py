"""Shelf comparison boundaries for the price watcher's packaging segments."""

from decimal import Decimal

import pytest

from smart_basket.agent.watcher_detector import (
    _normal_in_its_segment,
    _segment_marker,
    _unit_details,
)


def _water(i, **overrides):
    return {
        "product_id": i,
        "chain_id": i,
        "canonical_name": "Agua mineral natural",
        "product_name": "Agua en botella de vidrio",
        "packaging": "Botella | 75 Cl",
        "base_quantity": Decimal("0.75"),
        "pack_count": 1,
        "base_unit": "l",
        "packets_only": False,
        "price": Decimal("1.50"),
        "price_per_unit": Decimal("2.00"),
        "group_size": 30,
        "group_chains": 5,
        "brand_id": None,
        "is_private_label": False,
        **overrides,
    }


def _brush(i, **overrides):
    return (
        _water(
            i,
            canonical_name="Cepillo de dientes duro",
            product_name="Cepillo dental duro 1 ud.",
            packaging=None,
            base_quantity=Decimal(1),
            base_unit="ud",
            price=Decimal(2),
        )
        | overrides
    )


def _details(target, *peers):
    items = [target, *peers]
    markers = [_segment_marker(x, items, []) for x in items]
    return _unit_details(target, items, markers, markers[0])


@pytest.mark.parametrize(
    ("target", "peers", "marker"),
    [
        (
            _water(1, price=Decimal("3.75"), price_per_unit=Decimal("5")),
            [_water(2, product_name="Agua en cristal"), _water(3)],
            "agua en vidrio",
        ),
        (
            _brush(1, price=Decimal("5"), price_per_unit=Decimal("5")),
            [_brush(2, product_name="Cepillo de dientes duro"), _brush(3)],
            "cepillo dental individual",
        ),
    ],
)
def test_verified_packs_use_a_leave_one_out_median(target, peers, marker):
    details = _details(target, *peers)
    assert details["segment_marker"] == marker
    assert details["segment_peer_count"] == 2
    assert details["segment_median"] == "2.00"
    assert _normal_in_its_segment(Decimal(5), details, Decimal("0.25"), Decimal(4))
    assert not _normal_in_its_segment(Decimal(12), details, Decimal("0.25"), Decimal(4))


@pytest.mark.parametrize(
    "unsafe",
    [
        _water(1, packaging=None),
        _water(1, packaging="Botella | 50 cl"),
        _water(1, canonical_name="Agua de colonia"),
        _water(1, product_name="Agua mineral natural 75 cl"),
        _water(1, price_per_unit=Decimal(20)),
        _water(1, pack_count=2),
        _brush(1, product_name="Cepillo dental duro 4 ud."),
        _brush(1, product_name="Cepillo dental pack ahorro"),
        _brush(1, product_name="Cepillo dental eléctrico"),
        _brush(1, packets_only=True),
        _brush(1, base_quantity=Decimal(3), price=Decimal(6)),
    ],
)
def test_no_pack_comparison_without_a_matching_presentation(unsafe):
    assert _segment_marker(unsafe, [unsafe], []) is None


def test_distinct_chains_and_identical_glass_volume_required():
    other_size = _water(
        4, packaging="Botella | 50 cl", base_quantity=Decimal("0.5"), price=Decimal(1)
    )
    details = _details(_water(1), _water(2), _water(3, chain_id=2), other_size)
    assert details["segment_peer_count"] == 2
    assert "segment_median" not in details
