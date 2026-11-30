"""The reference baskets seed loads and only names leaves of the category taxonomy (FR-31)."""

import pytest
from pydantic import ValidationError

from smart_basket.bi.models import ReferenceBasketsFile
from smart_basket.seed import DEFAULT_DATA_DIR
from smart_basket.seed.models import TaxonomyFile


def _load(model, name):
    return model.model_validate_json((DEFAULT_DATA_DIR / name).read_text(encoding="utf-8"))


def test_reference_baskets_load_with_known_leaf_categories():
    baskets = _load(ReferenceBasketsFile, "reference_baskets_es.json")
    taxonomy = _load(TaxonomyFile, "taxonomy_es.json")

    assert baskets.version == 1
    assert [basket.code for basket in baskets.baskets] == ["leon_basica", "leon_despensa"]

    leaves = {node.key: node for node, _, _ in taxonomy.walk() if node.is_leaf}
    for basket in baskets.baskets:
        assert basket.items, basket.code
        for item in basket.items:
            assert item.category_key in leaves, item.category_key
            assert leaves[item.category_key].base_unit is not None, item.category_key
            assert item.quantity > 0
            assert item.weight > 0


def test_reference_baskets_reject_duplicates_and_unknown_keys():
    with pytest.raises(ValidationError):
        ReferenceBasketsFile.model_validate(
            {
                "version": 1,
                "baskets": [
                    {
                        "code": "dup",
                        "name": "One",
                        "items": [{"category_key": "leche", "quantity": 1, "weight": 1}],
                    },
                    {
                        "code": "dup",
                        "name": "Two",
                        "items": [{"category_key": "arroz", "quantity": 1, "weight": 1}],
                    },
                ],
            }
        )
    with pytest.raises(ValidationError):
        ReferenceBasketsFile.model_validate(
            {
                "version": 1,
                "baskets": [
                    {
                        "code": "b1",
                        "name": "Dup item",
                        "items": [
                            {"category_key": "leche", "quantity": 1, "weight": 1},
                            {"category_key": "leche", "quantity": 2, "weight": 1},
                        ],
                    }
                ],
            }
        )
    with pytest.raises(ValidationError):
        ReferenceBasketsFile.model_validate(
            {
                "version": 1,
                "baskets": [
                    {
                        "code": "b1",
                        "name": "Extra key",
                        "items": [{"category_key": "leche", "quantity": 1, "weight": 1, "foo": 1}],
                    }
                ],
            }
        )
