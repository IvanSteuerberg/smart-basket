"""How the values of the filters read on screen."""

from __future__ import annotations

import pytest

from smart_basket.navigation.service import shown_label


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("fresa_y_sandia", "Fresa y sandia"),
        ("en lonchas", "En lonchas"),
        ("Curado o madurado", "Curado o madurado"),
        ("iO3", "iO3"),
        ("si", "Sí"),
        ("4 capas", "4 capas"),
    ],
)
def test_a_value_reads_as_words(name: str, shown: str) -> None:
    assert shown_label(name) == shown
