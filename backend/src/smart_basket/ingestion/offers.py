"""Multi-buy offers as the chains word them, read into one shape (decision 0007, point 5).

Every chain prints its multi-buys its own way («2ª UD AL 50% DTO.», «2da unidad al 70%»,
«2.ª unidad -50 %», «2x1», «3 X 2», «2 UD A 3 EURO», «2ª unidad gratis», «3ª UD 15%»). The text
is read from its start, where the mechanic is; a text read no other way is left out rather than
guessed.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from smart_basket.ingestion.base import OfferObservation

PERCENT_STEP = Decimal("0.01")

_ORDINAL = r"([2-9])\s*(?:\.\s*)?(?:ª|º|a\b|da\b|nd\b|era\b|ta\b)?"
_UNIT = r"(?:unidades|unidad|unid|unds|und|uds|ud|u)\b\.?"
_SECOND_UNIT_RE = re.compile(
    rf"^{_ORDINAL}\s*(?:{_UNIT})?\s*(?:al|a)?\s*-?\s*(\d{{1,3}}(?:[.,]\d+)?)\s*%", re.IGNORECASE
)
#: A later unit (the third or more) needs a written ordinal: «3 uds -15 %» may be a discount on
#: all three, «3ª ud -15 %» is the third one alone.
_LATER_ORDINAL = re.compile(r"^[3-9](?:\.\s*)?(?:ª|º|a\b|era\b|ta\b)", re.IGNORECASE)
_SECOND_HALF_RE = re.compile(
    rf"^{_ORDINAL}\s*(?:{_UNIT})?\s*(?:a\s+)?(?:mitad|½)\s*(?:de\s+)?precio", re.IGNORECASE
)
_SECOND_FREE_RE = re.compile(rf"^{_ORDINAL}\s*(?:{_UNIT})?\s*gratis", re.IGNORECASE)
_NXM_RE = re.compile(r"^([2-9]|1[0-9])\s*[xX×]\s*([1-9]|1[0-8])\b(?!\s*(?:g|kg|ml|cl|l)\b)")
_PAIR_FOR_RE = re.compile(
    rf"^2\s*(?:{_UNIT})?\s*(?:a|por|x)\s+(\d+(?:[.,]\d{{1,2}})?)\s*(?:€|eur(?:os?)?\b)",
    re.IGNORECASE,
)

#: A second unit needs an ordinal or the word «unidad», so «20% DTO» never reads as one.
_HAS_SECOND_MARK = re.compile(rf"^2\s*(?:\.\s*)?(?:ª|º|a\b|da\b|nd\b|\s*{_UNIT})", re.IGNORECASE)


def multibuy_offer(
    text: str,
    price: Decimal,
    *,
    source: Literal["web", "flyer"],
    requires_loyalty: bool = False,
    valid_from: str | None = None,
    valid_until: str | None = None,
) -> OfferObservation | None:
    """The multi-buy `text` says, on a product whose single unit costs `price`; None otherwise.

    The second unit at X % off, at half price or free, «N x M» (buy N, pay M), and «2 for X
    EUR» as the second unit at the discount that makes the pair cost X. A later unit with a
    written ordinal («3ª UD 15%») is the n-th unit of each group of n (`buy_n`). The label keeps
    the chain's own words.
    """
    clean = " ".join(text.split())
    label = clean[:120]

    def offer(**values: object) -> OfferObservation:
        return OfferObservation(
            source=source,
            requires_loyalty=requires_loyalty,
            valid_from=valid_from,
            valid_until=valid_until,
            label=label,
            **values,  # type: ignore[arg-type]
        )

    percent: Decimal | None = None
    group: int | None = None
    if _HAS_SECOND_MARK.match(clean) or _LATER_ORDINAL.match(clean):
        nth = int(clean[0])
        group = nth if nth > 2 else None
        if match := _SECOND_UNIT_RE.match(clean):
            percent = Decimal(match.group(2).replace(",", "."))
        elif _SECOND_HALF_RE.match(clean):
            percent = Decimal(50)
        elif _SECOND_FREE_RE.match(clean):
            return offer(kind="nxm", buy_n=nth, pay_m=nth - 1)
    if percent is None and (match := _PAIR_FOR_RE.match(clean)):
        pair = Decimal(match.group(1).replace(",", "."))
        if price > 0:
            percent = ((2 * price - pair) / price * 100).quantize(
                PERCENT_STEP, rounding=ROUND_HALF_UP
            )
    if percent is not None:
        if not 0 < percent <= 100:
            return None
        if percent == 100:
            nth = group or 2
            return offer(kind="nxm", buy_n=nth, pay_m=nth - 1)
        return offer(kind="second_unit", percent=percent, buy_n=group)
    if match := _NXM_RE.match(clean):
        buy, pay = int(match.group(1)), int(match.group(2))
        if pay < buy:
            return offer(kind="nxm", buy_n=buy, pay_m=pay)
    return None
