"""Read diaper sizes before tokenization drops the plus sign."""

import re
from decimal import Decimal

from smart_basket.photos import photo_key

_SIZE = re.compile(
    r"\b(?:talla|t)[.:\s-]*(\d{1,2})(?!\d)"
    r"(?:(\+|\s+\+(?!\s*\d))|\s*[-/]\s*(\d{1,2})(?!\d))?",
    re.IGNORECASE,
)


def diaper_size(text: str) -> str | None:
    """Keep 5, 5+ and 5-6 distinct. The plus in 'T7 +15 kg' belongs to the weight."""
    match = _SIZE.search(text)
    if not match:
        return None
    size, plus, end = match.groups()
    if end:
        return f"{size}-{end}"
    if plus:
        return f"{size}+"
    return size


def requested_diaper_size(key: str | None, text: str) -> str | None:
    if key == "panales" or (key and key.startswith("panales_")):
        return diaper_size(text)
    return None


# Printed sizes verified on 2026-12-27. Keep the retailer text in storage.
# A different name, image address or count invalidates the review. Never
# infer a size from extra absorption, a weight range or a canonical alone.
_REVIEWED_SIZES = {
    "Pañales talla 6, 14 + kilos 44 uds Dodot Activity": (
        "71e4bfacf870d4876fa11d860b2c167d",
        44,
        "6+",
    ),
    "Pañal DODOT sensitive extra T4 10-15KG 48 unidades": (
        "9e03d99b1f49ab08bd22209d8c57d3db",
        48,
        "4+",
    ),
    "Pañal Dodot Activity extra T6 44 u": ("69d438a5083eeb748ee0eb9e42235bdc", 44, "6+"),
    "Pañales HUGGIES little swimmers talla mediana maxi pack 19 unidades": (
        "1e879334cc22029c8ac975fa1973ce86",
        19,
        "5-6",
    ),
    "Pañales hipoalergénicos Extra Care Disney con cuidado de la piel 11-25 kg HUGGIES": (
        "af5fdd0120a2df87eae8e1f3a9a2c8da",
        66,
        "5",
    ),
    "Sensitive pañales Extra Absorción de 12 a 17 kg DODOT": (
        "2d030a64828929425bd08c486b01ff51",
        88,
        "5+",
    ),
}


def reviewed_label(
    name: str, image_url: str | None, quantity: Decimal | None, unit: str | None, packs: int | None
) -> str:
    """Restore the size printed on a reviewed package, without changing its price or count."""
    review = _REVIEWED_SIZES.get(name)
    if not review or not image_url or unit != "ud" or packs != 1:
        return name
    photo, count, size = review
    if quantity != count or photo_key(image_url) != photo:
        return name
    if printed := _SIZE.search(name):
        return name[: printed.start(1)] + size + name[printed.end() :]
    return f"{name} (T{size})"
