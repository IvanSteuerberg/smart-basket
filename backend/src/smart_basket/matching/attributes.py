"""Attribute classes of the `variant_key` tokens: which ones make two canonicals differ (I21).

A canonical is «what you would write on the list without thinking about the brand»: the flavour
and the base unit change what the product is, so they separate canonicals; the brand line or
range is only a filter; and counts, packs and "mini" are compared by price per unit instead. The
tokens of a variant key are classified into `AttributeClass` values, and only the classes in
`SEPARATING` (`identity` and `unit`) survive in a canonical's identity key. A token that nobody
has classified is treated as `identity` (conservative: it never merges two canonicals by mistake).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from smart_basket.llm.base import LLMProvider
from smart_basket.matching.names import variant_key as _joined_key


class AttributeClass(StrEnum):
    """Token classes. Only `identity` and `unit` separate canonicals (see the module docstring)."""

    IDENTITY = "identity"  # changes what the product is: flavour, lactose-free, wholegrain, species
    UNIT = "unit"  # I20 unit-split marker: formato:peso|volumen|unidades
    PREFERENCE = "preference"  # brand line or range: a filter, never a separate canonical
    SIZE = "size"  # counts, sizes, "mini": compared by price per unit instead


class AttributeSource(StrEnum):
    RULE = "rule"
    LLM = "llm"
    AUTHOR = "author"


#: The classes whose tokens survive in a canonical's identity key and separate canonicals.
SEPARATING: frozenset[AttributeClass] = frozenset({AttributeClass.IDENTITY, AttributeClass.UNIT})


@dataclass(frozen=True, slots=True)
class Attribute:
    token: str
    cls: AttributeClass
    source: AttributeSource
    normalized_to: str | None = None
    model: str | None = None


@dataclass(frozen=True, slots=True)
class ClassificationReport:
    tokens_total: int
    by_rule: int
    by_llm: int
    unclassified: int  # left as identity by default
    by_class: Mapping[str, int]
    llm_calls: int
    dry_run: bool


class AttributeClasses:
    """Token -> Attribute lookup; unknown tokens are identity."""

    def __init__(self, attributes: Iterable[Attribute] = ()) -> None:
        self._attributes = {attribute.token: attribute for attribute in attributes}

    def get(self, token: str) -> Attribute | None:
        return self._attributes.get(token)

    def classify(self, token: str) -> AttributeClass:
        """The class of `token`; an unknown token is `identity` (conservative)."""
        attribute = self._attributes.get(token)
        return AttributeClass.IDENTITY if attribute is None else attribute.cls

    def normalize(self, token: str) -> str:
        """The token a classified token maps to (`normalized_to`), or the token itself."""
        attribute = self._attributes.get(token)
        if attribute is not None and attribute.normalized_to:
            return attribute.normalized_to
        return token

    def split(self, variant_key: str) -> list[str]:
        """The non-empty, stripped `|`-separated tokens of a variant key; `''` -> `[]`."""
        return [token.strip() for token in variant_key.split("|") if token.strip()]

    def identity_key(self, variant_key: str) -> str:
        """The separating tokens, normalized, deduplicated, sorted and `|`-joined; or `''`."""
        normalized = (
            self.normalize(token)
            for token in self.split(variant_key)
            if self.classify(token) in SEPARATING
        )
        return _joined_key(list(normalized))

    def preference_tokens(self, variant_key: str) -> tuple[str, ...]:
        """The `preference` tokens (not normalized), deduplicated and sorted."""
        return tuple(
            sorted(
                {
                    token
                    for token in self.split(variant_key)
                    if self.classify(token) is AttributeClass.PREFERENCE
                }
            )
        )

    def __len__(self) -> int:
        return len(self._attributes)


def rule_attribute(token: str, lexicon_variants: Collection[str]) -> Attribute | None:
    """Classify a token by deterministic rules, using the lexicon's variant keys as context."""
    raise NotImplementedError("I21 E1")


def load_attribute_classes(session: Session) -> AttributeClasses:
    """Load every stored attribute classification into an `AttributeClasses` lookup."""
    raise NotImplementedError("I21 E1")


def save_attributes(session: Session, attributes: Iterable[Attribute]) -> int:
    """Persist attribute classifications, returning how many were written."""
    raise NotImplementedError("I21 E1")


def classify_tokens_with_llm(
    provider: LLMProvider,
    tokens: Sequence[str],
    examples: Mapping[str, Sequence[str]],
) -> list[Attribute]:
    """Ask the model to classify `tokens`, giving it a few canonical names per token."""
    raise NotImplementedError("I21 E1")


def classify_variant_tokens(
    session: Session,
    provider: LLMProvider | None,
    *,
    dry_run: bool,
    limit: int | None = None,
    batch_size: int = 150,
) -> ClassificationReport:
    """Classify the canonicals' variant tokens by rule and, when needed, by the model."""
    raise NotImplementedError("I21 E1")
