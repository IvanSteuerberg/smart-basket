"""Shared parser for the Spanish size expressions of every chain catalog (task I20 E1).

Sizes are normalized to `(base_quantity, base_unit, pack_count)` with `base_unit` in `kg`, `l`
or `ud`: `"4 x 100 g"` keeps the per-unit size and the pack count, `"1,5 l"` is one unit, and a
count-only pack (`"pack 6"`) is six units of one. `parse_size` first runs the parser the
adapters have always shared (`_legacy_parse`): when that parser recognizes a size it is returned
untouched, so no catalog result already interpreted changes. Only names the legacy parser
leaves empty go through the extra rules below: the units `grs`, `unds`, `comprimidos`, `sobres`,
`cápsulas`, `lavados` and `dosis`, the multipack forms `"4 x 125 grs"` and `"2 unds x 125 grs"`
(per-unit size), the form `"N uds Q g"` (Q is the total of the package) and the bulk words
`kilo`, `al peso` and `granel` without a number (one kilogram, unless the name says a fraction).
A name with no recognizable size stays `(None, None, 1)`: no size is ever invented.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

SIZE_STEP = Decimal("0.0001")

# Divisor to reach the base unit of each Spanish size expression. Unknown units stay empty.
_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    "kg": (Decimal(1), "kg"),
    "kilo": (Decimal(1), "kg"),
    "kilos": (Decimal(1), "kg"),
    "g": (Decimal(1000), "kg"),
    "gr": (Decimal(1000), "kg"),
    "gramo": (Decimal(1000), "kg"),
    "gramos": (Decimal(1000), "kg"),
    "l": (Decimal(1), "l"),
    "litro": (Decimal(1), "l"),
    "litros": (Decimal(1), "l"),
    "ml": (Decimal(1000), "l"),
    "cl": (Decimal(100), "l"),
    "ud": (Decimal(1), "ud"),
    "uds": (Decimal(1), "ud"),
    "unidad": (Decimal(1), "ud"),
    "unidades": (Decimal(1), "ud"),
}
_UNIT_PATTERN = r"(?:kg|kilos?|gramos?|gr|g|litros?|l|ml|cl|unidades?|uds?|ud)"
_MULTIPACK = re.compile(
    rf"(?P<pack>\d+)\s*[x×]\s*(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
_SINGLE_SIZE = re.compile(
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# A pack declared only by its count (`"Actimel pack 6"`), with no weight or volume.
_COUNT_ONLY_PACK = re.compile(r"\bpack\s+(?:de\s+)?(?P<pack>\d+)\b", re.IGNORECASE)

# Units only understood by the extra rules, never by the legacy parser.
_NEW_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    "grs": (Decimal(1000), "kg"),
    "unds": (Decimal(1), "ud"),
    "comprimidos": (Decimal(1), "ud"),
    "sobres": (Decimal(1), "ud"),
    "cápsulas": (Decimal(1), "ud"),
    "capsulas": (Decimal(1), "ud"),
    "lavados": (Decimal(1), "ud"),
    "dosis": (Decimal(1), "ud"),
    "monodosis": (Decimal(1), "ud"),
    "unidad": (Decimal(1), "ud"),
    "bolsitas": (Decimal(1), "ud"),
    "bolsas": (Decimal(1), "ud"),
    "rollos": (Decimal(1), "ud"),
    "recambios": (Decimal(1), "ud"),
    "filtros": (Decimal(1), "ud"),
    "piezas": (Decimal(1), "ud"),
    "pastillas": (Decimal(1), "ud"),
    "toallitas": (Decimal(1), "ud"),
    "pañales": (Decimal(1), "ud"),
    "u": (Decimal(1), "ud"),
}
# The extra rules read every legacy unit too (`"4 unds 300 g"`, `"3 uds x 52 g"`).
_ALL_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    **_UNIT_FACTORS,
    "lt": (Decimal(1), "l"),
    "lts": (Decimal(1), "l"),
    **_NEW_UNIT_FACTORS,
}
# Longest words first; the bare `u` ("6u", "6 u") must come last.
_NEW_UNIT_PATTERN = (
    r"(?:grs|unds|comprimidos|sobres|c[áa]psulas|lavados|monodosis|dosis|unidad|bolsitas|bolsas"
    r"|rollos|recambios|filtros|piezas|pastillas|toallitas|pañales|u)"
)
# `"4 x 125 grs"`, `"2 unds x 125 grs"`: the weight or volume is per unit and the pack count is
# kept, unlike the legacy multipack that only knows the old units.
_NEW_MULTIPACK = re.compile(
    rf"(?P<pack>\d+)\s*(?:unds?|uds?|unidades?)?\s*[x×]\s*"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_NEW_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# `"4 unds 300 grs"`: the weight or volume is the total of the package, not per unit. An `x`
# after the count (`"2 unds x 125 grs"`) switches to the per-unit multipack convention, which
# `_NEW_MULTIPACK` handles first.
_COUNT_THEN_SIZE = re.compile(
    rf"(?P<pack>\d+)\s*(?:unds?|uds?|unidades?)\s+(?:[x×]\s*)?"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN}|grs)\b",
    re.IGNORECASE,
)
# `"3 uds x 52 g"`, `"pack de 4 unidades de 85 g"`, `"28 uds x 330 ml"`: a unit count followed by
# a weight or volume. With `x` or `de` the weight is per unit (pack count kept); without it
# (`"pack 3 unidades 129 g"`, `"5 ud.124 g"`) it is the package total.
_COUNT_THEN_WEIGHT = re.compile(
    r"(?P<pack>\d+)\s*(?:unidades|unidad|unds|und|uds|ud|u)\.?\s*(?P<sep>[x×]|de)?\s*"
    r"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|kilos?|gramos?|grs|gr|g|litros?|lts?|l|ml|cl)\b",
    re.IGNORECASE,
)
# Any weight or volume in the name, for a pack declared only by its count
# (`"Arroz 125 grs. pack 2"`, `"Refresco pack 2 x 1,5 Lt."`): the weight is per unit.
_WEIGHT_ANYWHERE = re.compile(
    r"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|kilos?|gramos?|grs|gr|g|litros?|lts?|l|ml|cl)\b",
    re.IGNORECASE,
)
_NEW_UNIT_SIZE = re.compile(
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_NEW_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# `"kilo"`, `"al peso"` and `"granel"` name a product sold by weight with no number.
_BULK_WORDS = re.compile(r"\b(?:kilos?|al peso|granel)\b", re.IGNORECASE)
# A fraction next to a bulk word (`"kilo y medio"`, `"1/2 kilo"`) is not one kilogram.
_BULK_FRACTIONS = re.compile(r"\b(?:medio|cuarto)\b|1\s*/\s*[24]", re.IGNORECASE)
_DIGIT = re.compile(r"\d")
# A name that ends in its selling unit (`"rodaballo 1-2 el kilo"`, `"nuez calibre 32mm+ kilo"`,
# `"tomate al peso."`) is priced per kilogram even when it carries other numbers.
_BULK_TAIL = re.compile(r"(?:\bkilos?|\bal peso)\s*\.?\s*$", re.IGNORECASE)


def parse_size(name: str) -> tuple[Decimal | None, str | None, int]:
    """Parse a Spanish size expression into (`base_quantity`, `base_unit`, `pack_count`).

    `"6 x 33 cl"`, `"4x100g"` and `"pack 4 x 125 g"` keep the per-unit size and the pack count;
    `"1,5 l"`, `"750 ml"`, `"200 g"` and `"1 kg"` are single units. A pack declared only by its
    count (`"Actimel pack 6"`) becomes one unit per pack. The extra rules then cover
    `"4 unds 300 grs"` (no `x`: 300 g is the package total, one unit), `"2 unds x 125 grs"`
    (with `x`: 125 g is per unit, two units), count units (`"20 sobres"`, `"40 lavados"`) and
    products sold in bulk (`"plátano kilo"`, `"tomate al peso"`, `"almendra granel"`).
    Sizes are normalized to kg, l or ud; a name without a recognizable size leaves the quantity
    and the unit empty.
    """
    quantity, unit, pack_count = _legacy_parse(name)
    if quantity is not None and unit != "ud":
        return (quantity, unit, pack_count)
    if not isinstance(name, str) or not name.strip():
        return (None, None, 1)
    text = unicodedata.normalize("NFC", name).replace("×", "x")
    weighed = _count_then_weight(text)
    if weighed is not None:
        return weighed
    if quantity == 1 and unit == "ud" and pack_count > 1:
        match = _WEIGHT_ANYWHERE.search(text)
        if match is not None:
            per_unit, weight_unit = _normalized_new_size(match.group("qty"), match.group("unit"))
            if per_unit is not None:
                return (per_unit, weight_unit, pack_count)
    if quantity is not None:
        return (quantity, unit, pack_count)
    match = _NEW_MULTIPACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count > 0:
            quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
            if quantity is not None:
                return (quantity, unit, pack_count)
    match = _COUNT_THEN_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    match = _NEW_UNIT_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    bulk = _BULK_TAIL.search(text) or (not _DIGIT.search(text) and _BULK_WORDS.search(text))
    if bulk and not _BULK_FRACTIONS.search(text):
        return (Decimal(1).quantize(SIZE_STEP), "kg", 1)
    return (None, None, 1)


def _count_then_weight(text: str) -> tuple[Decimal, str, int] | None:
    """A unit count followed by a weight or volume, which wins over the bare count."""
    match = _COUNT_THEN_WEIGHT.search(text)
    if match is None:
        return None
    pack_count = int(match.group("pack"))
    if pack_count <= 0:
        return None
    quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
    if quantity is None or unit is None:
        return None
    return (quantity, unit, pack_count if match.group("sep") else 1)


def _legacy_parse(name: str) -> tuple[Decimal | None, str | None, int]:
    """The size parser the adapters shared before I20 E1; kept byte-for-byte in behavior."""
    if not isinstance(name, str) or not name.strip():
        return (None, None, 1)
    text = name.replace("×", "x")
    match = _MULTIPACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count <= 0:
            return (None, None, 1)
        quantity, unit = _normalized_size(match.group("qty"), match.group("unit"))
        return (quantity, unit, pack_count) if quantity is not None else (None, None, 1)
    match = _SINGLE_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    match = _COUNT_ONLY_PACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count > 1:
            return (Decimal(1), "ud", pack_count)
    return (None, None, 1)


def _normalized_size(raw_quantity: str, raw_unit: str) -> tuple[Decimal | None, str | None]:
    return _normalize_quantity(raw_quantity, raw_unit, _UNIT_FACTORS)


def _normalized_new_size(raw_quantity: str, raw_unit: str) -> tuple[Decimal | None, str | None]:
    return _normalize_quantity(raw_quantity, raw_unit, _ALL_UNIT_FACTORS)


def _normalize_quantity(
    raw_quantity: str, raw_unit: str, factors: dict[str, tuple[Decimal, str]]
) -> tuple[Decimal | None, str | None]:
    quantity = _quantity_decimal(raw_quantity)
    factor = factors.get(raw_unit.strip().lower())
    if quantity is None or quantity == 0 or factor is None:
        return (None, None)
    divisor, unit = factor
    normalized = (quantity / divisor).quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
    return (normalized, unit) if normalized != 0 else (None, None)


def _quantity_decimal(value: object) -> Decimal | None:
    """A finite non-negative quantity from a size expression, in `SIZE_STEP`."""
    if value is None:
        return None
    text = str(value).strip().replace("\xa0", "").replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
