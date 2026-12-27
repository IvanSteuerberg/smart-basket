"""Counts and measures explicitly written inside a retail pack."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from smart_basket.preprocessor import rules_es as R

CONTAINERS = frozenset(
    {"caja", "cajas", "paquete", "paquetes", "pack", "packs", "bandeja", "bandejas"}
)
_UNITS = {term.form: term for term in R.UNITS}
_SINGLE_CONTAINERS = frozenset(
    {
        "botellas",
        "botellines",
        "latas",
        "briks",
        "bricks",
        "tetrabriks",
        "botes",
        "tarros",
    }
)
_NOT_COUNTS = frozenset(
    {
        "%",
        "cm",
        "mm",
        "mg",
        "m",
        "capas",
        "meses",
        "anos",
        "cereales",
        "quesos",
        "sabores",
    }
)


@dataclass(frozen=True, slots=True)
class RetailFormat:
    boxes: Decimal
    pieces: Decimal
    #: Weight or volume of a single piece, in the unit shown to the shopper.
    each: Decimal | None
    unit: str
    #: The traditional "pack de 6" quantity counts pieces. "2 packs de 6" counts packs.
    bare_pack: bool
    #: Positions of product words, excluding both counts and the stated size.
    product: tuple[int, ...]

    @property
    def quantity(self) -> Decimal:
        if self.each is not None:
            return self.boxes * self.pieces * self.each
        return self.pieces if self.bare_pack else self.boxes


def _number(key: str) -> Decimal | None:
    if key in R.NUMBER_WORDS:
        return R.NUMBER_WORDS[key]
    return Decimal(key) if key.isdigit() and len(key) <= 4 else None


def _normalized(key: str) -> str:
    expanded = R.ABBREVIATIONS.get(key)
    return expanded[0] if expanded and len(expanded) == 1 else key


def retail_format(words: tuple[str, ...]) -> RetailFormat | None:
    """Read an outer count, an inner count and, only when unambiguous, a size per piece.

    A trailing weight with no "de", "cada" or multiplier can describe the whole
    package. Leave that to the ordinary quantity rules.
    """
    if len(words) < 2:
        return None
    boxes = _number(words[0])
    start = int(boxes is not None)
    container = _normalized(words[start])
    if container not in CONTAINERS or boxes == 0:
        return None
    bare = not start and container == "pack"
    i = start + 1
    if words[i : i + 1] == ("de",):
        i += 1
    if i >= len(words):
        return None
    tail = words[i:]
    if tail[:2] in (("una", "docena"), ("media", "docena")):
        pieces = Decimal(12 if tail[0] == "una" else 6)
        i += 2
    elif len(tail) >= 4 and tail[-3] == "de" and _normalized(tail[-1]) in {"ud", "unidades"}:
        pieces = _number(tail[-2])
        words = words[:-3]
    else:
        pieces = _number(tail[0])
        i += 1
    if not pieces or pieces < 2 or i >= len(words):
        return None
    following = _normalized(words[i])
    term = _UNITS.get(following)
    if following in _NOT_COUNTS or (term and term.unit != "ud"):
        return None
    if words[i] == "de" and tail[:2] in (("una", "docena"), ("media", "docena")):
        i += 1
    keep = list(range(i, len(words)))
    each, unit = None, "ud"
    for pos in range(i + 1, len(words) - 1):
        measure = _UNITS.get(_normalized(words[pos + 1]))
        if not measure or measure.unit == "ud" or not words[pos][0].isdigit():
            continue
        number = words[pos].replace(",", ".")
        if not number.replace(".", "", 1).isdigit() or len(number) > 10:
            return None
        size = Decimal(number) * measure.factor
        if size <= 0 or each is not None or "total" in words:
            return None
        before = words[pos - 1]
        after = words[pos + 2 :]
        per_piece = before in R.MULTIPLIERS or before == "de" or following in _SINGLE_CONTAINERS
        drink = following in ("cervezas", "refrescos") and measure.unit == "ml"
        if not per_piece and not drink and after[:1] != ("cada",):
            return None
        # Egg weight is a grade. The shopper still wants the stated number of eggs.
        if not (following == "huevos" and measure.unit == "g" and 40 <= size <= 90):
            each, unit = size, measure.unit
        first = pos - int(before in R.MULTIPLIERS or before == "de")
        end = pos + 2
        if after[:2] in (("cada", "una"), ("cada", "uno")):
            end += 2
        if first == i and words[end : end + 1] == ("de",):
            end += 1
        keep = [index for index in keep if not first <= index < end]
    if not keep or (following in R.MULTIPLIERS and each is None):
        return None
    return RetailFormat(boxes or Decimal(1), pieces, each, unit, bare, tuple(keep))
