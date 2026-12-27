"""Single-pack prices printed in the general El Corte Inglés supermarket edition.

The viewer links whole departments. Match a product only when its printed words,
brand, pack and unit price identify one SKU. A flyer is evidence of an advertised
price, never a delivery-zone observation, a stock check or an extra discount.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from smart_basket.preprocessor.text import fold

_PRICE = re.compile(
    r"(?<![\w/])(?P<name>[A-ZÁÉÍÓÚÑÜ][A-ZÁÉÍÓÚÑÜÇÀÈÙÎÔ'’ .&\-]{3,110}?)"
    r"(?:\s+(?P<variant>[A-ZÁÉÍÓÚÑÜ][a-záéíóúñü]{2,}),)?\s+"
    r"(?:Pack de (?P<pack>\d{1,2}) x )?(?P<size>\d+(?:,\d+)?)\s*"
    r"(?P<unit>g|gne|kg|ml|cl|L)\.\s+(?:Unidad\s+)?(?P<price>\d+\s*,\s*\d\d)\s*€"
    r"(?:\s*(?P<ppu>\d+,\d\d)\s*€\s*/\s*(?P<base>kg|L)\b"
    r"|\s*(?P<litre>\d+)\s+El litro sale a\s*,\s*(?P<cents>\d\d)\s*€)"
)
_HEADINGS = re.compile(
    r"^(?:(?:UNIDAD|EXCLUSIVO|ESPECIAL NAVIDAD|CONGELADOS|ULTR A MA RI N O S)\s+)+"
)
_CONDITIONAL = re.compile(
    r"\b(?:hasta el|desde el|del \d+ al|tarjeta|cupón|solo en|sólo en|excepto en|"
    r"exclusiv[ao] para|por compras|al comprar|compra mínima|precio socios)\b",
    re.I,
)
_CONNECTORS = {"a", "al", "de", "del", "el", "en", "la", "las", "los", "su", "y"}
_SCALE = {"kg": 1, "g": 1000, "gne": 1000, "L": 1, "cl": 100, "ml": 1000}


@dataclass(frozen=True, slots=True)
class Pack:
    size: Decimal
    unit: str
    count: int
    drained: bool


@dataclass(frozen=True, slots=True)
class Listing:
    id: int
    sku: str
    name: str
    pack: Pack


@dataclass(frozen=True, slots=True)
class PrintedPrice:
    page: int
    name: str
    pack: Pack
    price: Decimal
    unit_price: Decimal


def _words(name: str) -> set[str]:
    # Keep qualifiers such as "sin" and "con". Fold common regular plurals only.
    return {
        word.removesuffix("s") if word.endswith(("as", "os", "es")) else word
        for word in re.findall("[a-z0-9]+", fold(name.replace("’", "").replace("'", "")))
        if word not in _CONNECTORS
    }


def printed_prices(pages: Iterable[str]) -> Iterable[PrintedPrice]:
    """Read contiguous blocks only. Never use a 'Comprando 2' average as a shelf price."""
    for number, content in enumerate(pages, 1):
        page = " ".join(unicodedata.normalize("NFC", content).split())
        if _CONDITIONAL.search(page):
            continue
        for match in _PRICE.finditer(page):
            name = _HEADINGS.sub("", match["name"]).strip()
            if match["variant"]:
                name += " " + match["variant"]
            if re.search(r"\b(?:O|REGALO|GRATIS|TOD[AO]S?|LOTE|SURTIDO)\b", name, re.I):
                continue
            if len(_words(name)) < 3 or page[: match.start()].endswith(("/", "+ ", " x ")):
                continue
            unit = match["unit"]
            base = "kg" if unit in ("kg", "g", "gne") else "l"
            size = Decimal(match["size"].replace(",", ".")) / _SCALE[unit]
            count = int(match["pack"] or 1)
            price = Decimal(match["price"].replace(" ", "").replace(",", "."))
            if not size or not count or not price or (match["base"] or "L").lower() != base:
                continue
            per = Decimal((match["ppu"] or f"{match['litre']},{match['cents']}").replace(",", "."))
            if (price / (size * count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != per:
                continue
            yield PrintedPrice(number, name, Pack(size, base, count, unit == "gne"), price, per)


def match_prices(
    prices: Iterable[PrintedPrice], listings: Iterable[Listing]
) -> list[tuple[PrintedPrice, Listing]]:
    """Require a unique match without using the previous price to disambiguate."""
    by_pack: dict[Pack, list[Listing]] = defaultdict(list)
    for item in listings:
        by_pack[item.pack].append(item)
    found: dict[int, list[tuple[PrintedPrice, Listing]]] = defaultdict(list)
    for printed in prices:
        words = _words(printed.name)
        matches = []
        for item in by_pack[printed.pack]:
            # The shop capitalises the brand in a mixed-case product name.
            brands = _words(" ".join(w for w in item.name.split() if w.isupper() and len(w) > 2))
            if not brands & words or item.name.isupper() or not words <= _words(item.name):
                continue
            if re.search(r"\b(?:peso aproximado|a granel|regalo|gratis)\b", item.name, re.I):
                continue
            matches.append(item)
        if len(matches) == 1:
            found[matches[0].id].append((printed, matches[0]))
    return [values[0] for values in found.values() if len(values) == 1]
