"""An explicitly shared product must not narrow to just one of the two pets."""

import pytest

from smart_basket.matching.characteristic_rules import extract_by_rules
from smart_basket.matching.characteristics import load_schema
from smart_basket.seed import DEFAULT_DATA_DIR


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Cuenco para perros y gatos", "perro_y_gato"),
        ("Cubo para gatos y perros pequeños", "perro_y_gato"),
        ("Comedero para perro y gato", "perro_y_gato"),
        ("Bandeja para gato y perro", "perro_y_gato"),
        ("Arenero para gatos", "gato"),
        ("Cojín para mascotas", "mascota"),
        ("Cesta para perro", None),
        ("Transportín para perro y gato, arenero de gato incluido", None),
    ],
)
def test_shared_pet_accessories(title, expected):
    family = load_schema(DEFAULT_DATA_DIR / "characteristics_es.json").families["otras_mascotas"]
    found = extract_by_rules(title, "accesorios_y_comedero_para_mascotas", family)
    if expected is None:
        assert "animal_destino" not in found
    else:
        assert found["animal_destino"].value == expected
