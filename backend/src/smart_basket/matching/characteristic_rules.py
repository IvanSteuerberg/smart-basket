"""Characteristic values a rule reads from a product name, for sure (decision 0031).

Most values of a product come from language models, but a few are written in the name in a way
no reading can mistake: a closed form of a value («sin lactosa», «fresa») or a calibre range
(«20-22»). A rule reads those and never guesses from the leaf or the canonical, so the models
are asked less and a rule always wins over them: when the name is in doubt (two values of the
same characteristic, a key that is not in the schema) nothing is read and the models decide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from smart_basket.matching.characteristics import Characteristic, FamilySchema
from smart_basket.preprocessor.text import fold

#: The only characteristic whose values are ranges of numbers instead of words.
CALIBRE_KEY = "calibre"

#: Units that turn two numbers into a size, a format or a pack, never into a calibre. The name is
#: folded before matching, so a written unit is listed without its accent («cápsula» -> capsula).
_UNITS = frozenset(
    {
        "kg",
        "g",
        "mg",
        "ml",
        "cl",
        "dl",
        "l",
        "ud",
        "uds",
        "unidad",
        "unidades",
        "%",
        "kilo",
        "kilos",
        "gr",
        "grs",
        "gramo",
        "gramos",
        "litro",
        "litros",
        "mililitro",
        "mililitros",
        "pieza",
        "piezas",
        "lavado",
        "lavados",
        "rollo",
        "rollos",
        "capsula",
        "capsulas",
    }
)

# The longest unit first, so "uds" wins over "ud" and "litros" over "l". The lookahead on a word
# character keeps a short unit from matching the start of a longer word.
_UNIT_RE = re.compile(
    r"\s*(?:"
    + "|".join(sorted((re.escape(unit) for unit in _UNITS), key=len, reverse=True))
    + r")(?!\w)"
)

# Two integers of at most three digits, the first smaller, joined by "-" or "/": "20-22", "13/18".
# A number next to a decimal separator or to another digit is not a range of its own.
_RANGE_RE = re.compile(r"(?<![\w.,])(\d{1,3})\s*[-/]\s*(\d{1,3})(?!\d)")


@dataclass(frozen=True, slots=True)
class RuleValue:
    """A characteristic value read by a rule, and the form of the name it was read from."""

    characteristic: str  # characteristic key
    value: str  # value key
    form: str  # the form found in the name, for the record


def extract_by_rules(name: str, leaf_key: str, family: FamilySchema) -> dict[str, RuleValue]:
    """Values a rule can read for sure from a product name; nothing when in doubt."""
    folded_name = _folded(name)
    read: dict[str, RuleValue] = {}
    for characteristic in family.for_leaf(leaf_key):
        matches = _form_matches(folded_name, characteristic)
        if len(matches) == 1:
            read[characteristic.key] = matches[0]
            continue
        if matches:
            # Two values of the same characteristic: any choice would be a guess.
            continue
        if characteristic.key == CALIBRE_KEY:
            calibre = _calibre(folded_name, characteristic)
            if calibre is not None:
                read[characteristic.key] = calibre
    return read


def _form_matches(folded_name: str, characteristic: Characteristic) -> tuple[RuleValue, ...]:
    """One match per value whose forms appear in the name, the longest form of each one.

    A value whose every occurrence lies inside the occurrence of another value's longer form
    gives way to it («chocolate» inside «chocolate blanco»). Values found apart in the name stay
    matches, however long their forms, so «chocolate con leche y avellanas» is a real doubt.
    """
    spans: dict[str, list[tuple[int, int]]] = {}
    forms: dict[str, str] = {}
    for value in characteristic.values:
        # A blank form would match every name, so it is never a form of a value.
        for form in (_folded(form) for form in value.forms):
            if not form:
                continue
            found = [match.span() for match in _phrase(form).finditer(folded_name)]
            if found:
                spans.setdefault(value.key, []).extend(found)
                if len(form) > len(forms.get(value.key, "")):
                    forms[value.key] = form
    kept = [
        key
        for key, own in spans.items()
        if not all(
            any(
                start <= o_start and o_end <= end and (start, end) != (o_start, o_end)
                for other, theirs in spans.items()
                if other != key
                for start, end in theirs
            )
            for o_start, o_end in own
        )
    ]
    return tuple(
        RuleValue(characteristic=characteristic.key, value=key, form=forms[key]) for key in kept
    )


def _calibre(folded_name: str, characteristic: Characteristic) -> RuleValue | None:
    """The range of the name when exactly one of its keys is a value of the characteristic."""
    found: dict[str, str] = {}
    for match in _RANGE_RE.finditer(folded_name):
        low, high = int(match.group(1)), int(match.group(2))
        if low >= high or _UNIT_RE.match(folded_name, match.end()):
            continue
        key = f"{low}_{high}"
        if characteristic.value(key) is not None and key not in found:
            found[key] = match.group(0)
    if len(found) != 1:
        return None
    key, form = next(iter(found.items()))
    return RuleValue(characteristic=characteristic.key, value=key, form=form)


def _phrase(form: str) -> re.Pattern[str]:
    """The folded `form` as whole words: a multi-word form only as a contiguous phrase."""
    return re.compile(rf"(?<!\w){re.escape(form)}(?!\w)")


def _folded(text: str) -> str:
    """Folded with single spaces, so a form and a name are compared the same way."""
    return " ".join(fold(text).split())
