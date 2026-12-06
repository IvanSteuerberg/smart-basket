"""I21 E0b attribute classes: lookup, identity keys and the remaining stubs."""

from __future__ import annotations

import pytest

from smart_basket.matching import attributes
from smart_basket.matching.attributes import (
    SEPARATING,
    Attribute,
    AttributeClass,
    AttributeClasses,
    AttributeSource,
    ClassificationReport,
)


def _classes() -> AttributeClasses:
    return AttributeClasses(
        [
            Attribute("mini", AttributeClass.SIZE, AttributeSource.RULE),
            Attribute("24_unidades", AttributeClass.SIZE, AttributeSource.RULE),
            Attribute("integral", AttributeClass.IDENTITY, AttributeSource.RULE),
            Attribute("formato:peso", AttributeClass.UNIT, AttributeSource.RULE),
            Attribute(
                "chocolate", AttributeClass.IDENTITY, AttributeSource.RULE, "sabor:chocolate"
            ),
            Attribute("hacendado", AttributeClass.PREFERENCE, AttributeSource.AUTHOR),
        ]
    )


def test_unknown_token_is_identity() -> None:
    classes = _classes()

    assert classes.classify("desconocido") is AttributeClass.IDENTITY
    assert classes.get("desconocido") is None


def test_identity_key_drops_size_and_preference() -> None:
    classes = _classes()

    assert classes.identity_key("integral|mini|sabor:fresa|24_unidades") == "integral|sabor:fresa"
    assert classes.identity_key("hacendado|integral") == "integral"


def test_identity_key_keeps_unit_and_normalizes() -> None:
    classes = _classes()

    assert classes.identity_key("chocolate|formato:peso") == "formato:peso|sabor:chocolate"


def test_identity_key_deduplicates_and_sorts() -> None:
    classes = _classes()

    assert classes.identity_key("chocolate|integral|chocolate") == "integral|sabor:chocolate"
    assert classes.normalize("chocolate") == "sabor:chocolate"


def test_identity_key_empty_and_spaces() -> None:
    classes = _classes()

    assert classes.split("") == []
    assert classes.split(" a | b | ") == ["a", "b"]
    assert classes.identity_key("") == ""
    assert classes.identity_key("mini|hacendado") == ""


def test_preference_tokens() -> None:
    classes = _classes()

    assert classes.preference_tokens("hacendado|integral|hacendado") == ("hacendado",)


def test_len_and_classification_report() -> None:
    classes = _classes()

    assert len(classes) == 6
    report = ClassificationReport(
        tokens_total=6,
        by_rule=5,
        by_llm=0,
        unclassified=1,
        by_class={"identity": 2},
        llm_calls=0,
        dry_run=True,
    )
    assert report.dry_run is True


def test_separating_is_identity_and_unit() -> None:
    assert frozenset({AttributeClass.IDENTITY, AttributeClass.UNIT}) == SEPARATING


def test_stubs_raise_not_implemented() -> None:
    with pytest.raises(NotImplementedError, match="I21 E1"):
        attributes.rule_attribute("mini", ())
    with pytest.raises(NotImplementedError, match="I21 E1"):
        attributes.load_attribute_classes(None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError, match="I21 E1"):
        attributes.save_attributes(None, ())  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError, match="I21 E1"):
        attributes.classify_tokens_with_llm(None, (), {})  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError, match="I21 E1"):
        attributes.classify_variant_tokens(None, None, dry_run=True)  # type: ignore[arg-type]
