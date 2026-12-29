"""Match a flyer offer to the chain's products: fuzzy candidates, a model's choice, code guards.

A flyer names an offer as people read it («Leche PASCUAL, Entera o desnatada, 1 L»); the
shop names its products otherwise («PASCUAL Leche entera de vaca 1 l.»). Fuzzy search picks
the candidates, Claude (adaptive thinking, effort high) chooses the ones that are exactly the
offer, and code checks what can be checked without judgement: the brand is in the name, the
size and pack agree, and the printed price fits the shelf price. A candidate any check rejects
is dropped, whatever the model said: a missed offer costs a few cents, a wrong one misleads.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from rapidfuzz import fuzz, process

from smart_basket.flyers.reader import FlyerOffer, Option, price_agrees
from smart_basket.llm.base import LLMError
from smart_basket.llm.completion import complete

#: The chains' own brands as their shops write them in product names.
OWN_BRANDS: Mapping[str, tuple[str, ...]] = {
    "alcampo": ("auchan", "producto alcampo", "alcampo"),
    "carrefour": ("carrefour", "el mercado", "simpl", "les cracs"),
}

CANDIDATES = 40
#: Bumped when MATCH_SYSTEM, the candidates or the twin search change, so offers are matched again.
MATCHER_VERSION = 8
SIZE_SLACK = Decimal("0.05")

MATCH_SYSTEM = """Emparejas una oferta de un folleto de supermercado con los productos de la
tienda online de la misma cadena. Te doy la oferta tal como está impresa (con sus opciones
numeradas) y una lista de candidatos (id | nombre | precio actual de una unidad | kilos o
litros que contiene, si se saben).

Devuelve los candidatos que son exactamente lo que anuncia la oferta, cada uno con el número de
la opción a la que corresponde. Reglas, todas obligatorias:
1. Marca: el candidato lleva la marca de la oferta. La misma marca puede estar escrita con
   otros espacios, guiones, tildes o mayúsculas («FINCA CASANUEVA» y «FINCA CASA NUEVA»). Si la
   oferta es de marca propia de la cadena, el candidato es de esa marca propia (Auchan,
   Producto Alcampo, Alcampo, Carrefour, El Mercado…), nunca de otra marca.
2. Producto y variedad: es el mismo producto. Si la oferta nombra variedades («Entera o
   desnatada», «72% u 85%», «Fuji»), el candidato es una de ellas; si dice «Variedades» o
   «sabores», vale cualquier variedad de esa misma marca y línea. Otra fruta, otra variedad u
   otra categoría (bombones frente a turrón, helado frente a turrón) no vale. Una variedad que
   la oferta no nombra tampoco vale: si dice «Contramuslos de pollo», no valen los de pollo
   campero, ecológico o de corral; si dice «Jamón de cebo», no vale el de bellota.
3. Formato: el mismo tamaño y el mismo número de unidades. Un pack de 2 botellas de 2 L no es
   una botella de 2 L; 400 g no es 200 g; un lote no es una pieza; un envase con producto de
   regalo («+60% gratis») no es el envase normal. Si el folleto da un rango («de 150 g a
   190 g»), vale un tamaño dentro del rango. Una oferta por kilo («el kg») vale para el mismo
   producto vendido al peso o en bandeja de peso variable (la carne, el pescado, el queso al
   corte o la charcutería de la tienda online suelen venir sin peso en el nombre), no para un
   envase de peso fijo distinto del impreso. Una oferta de mostrador o venta al corte vale
   para el mismo producto al corte o al peso, no para lonchas o bandejas ya envasadas.
4. Precio: solo sirve para desempatar. Una rebaja de folleto puede ser mucho menor que el
   precio actual (hasta la mitad), y en un 3x2 o una 2.ª unidad el precio impreso de una unidad
   es el normal. No descartes por el precio un candidato que cumple las reglas 1 a 3.
Si dudas de un candidato, déjalo fuera. Si ninguno cumple todo, devuelve la lista vacía.
"""

MATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "option": {"type": "integer"}},
                "required": ["id", "option"],
            },
        },
        "reason": {"type": "string"},
    },
    "required": ["matches", "reason"],
}


def fold(value: str) -> str:
    """Lower case, without accents, every other character but letters and digits a space."""
    plain = unicodedata.normalize("NFKD", value.lower())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9%]+", " ", plain).strip()


def compact(value: str) -> str:
    return fold(value).replace(" ", "")


# --- sizes -----------------------------------------------------------------------------------

_NUM = r"(\d+(?:[.,]\d+)?)"
_UNIT = r"(kg|kgs|kilos?|gr|grs|g|litros?|l|ml|cl)"
_NOUN = (
    r"(?:ud|uds|unidades|unidad|u|botellas|botellines|latas|bricks?|briks?|tarrinas|sobres|"
    r"bolsas|piezas|capsulas|rollos|envases|tabletas|vasos|frascos)"
)
_RANGE = re.compile(rf"de\s+{_NUM}\s*{_UNIT}?\s+a\s+{_NUM}\s*{_UNIT}\b")
#: «7,75 kg a 8,25 kg», «7,75 - 8,25 kg»: a piece's weight span without «de». A span wider than
#: half again its low end is not a piece's weight («2 - 500 g» is a pack and a size).
_SPAN = re.compile(rf"\b{_NUM}\s*{_UNIT}?\s*(?:\ba\b|-)\s*{_NUM}\s*{_UNIT}\b")
_SPAN_WIDTH = Decimal("1.5")
_ALTERNATIVES = re.compile(r"\s+o\s+")
_PACK = re.compile(rf"\b(\d+)\s*(?:x|{_NOUN}\.?\s*(?:x|de|,)?)\s*{_NUM}\s*{_UNIT}\b")
#: «100 g, Pack 4 unidades», «80 g. Pack 2 unidades»: the count printed after each one's size.
_PACK_AFTER = re.compile(
    rf"\b{_NUM}\s*{_UNIT}\b\.?\s*[,.;]?\s*(?:pack|caja|estuche|bandeja)\s*(?:de\s*)?(\d+)\b"
)
_SINGLE = re.compile(rf"\b{_NUM}\s*{_UNIT}\b")
_SCALE = {
    "kg": (Decimal(1), "mass"),
    "kgs": (Decimal(1), "mass"),
    "kilo": (Decimal(1), "mass"),
    "kilos": (Decimal(1), "mass"),
    "g": (Decimal("0.001"), "mass"),
    "gr": (Decimal("0.001"), "mass"),
    "grs": (Decimal("0.001"), "mass"),
    "l": (Decimal(1), "volume"),
    "litro": (Decimal(1), "volume"),
    "litros": (Decimal(1), "volume"),
    "ml": (Decimal("0.001"), "volume"),
    "cl": (Decimal("0.01"), "volume"),
}


@dataclass(frozen=True, slots=True)
class Size:
    """`count` units of `low`–`high` kg or l each (`low == high` unless a range is printed)."""

    count: int
    low: Decimal
    high: Decimal


def _amount(number: str, unit: str) -> Decimal:
    return Decimal(number.replace(",", ".")) * _SCALE[unit][0]


def parse_size(text: str | None) -> Size | None:
    """The pack and quantity a flyer or a product name prints, in kg or l (g and ml alike)."""
    if not text:
        return None
    folded = unicodedata.normalize("NFKD", text.lower())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    ranged = _RANGE.search(folded)
    if ranged:
        low_number, low_unit, high_number, high_unit = ranged.groups()
        low = _amount(low_number, low_unit or high_unit)
        high = _amount(high_number, high_unit)
        if Decimal(0) < low <= high:
            return Size(1, low, high)
    spanned = _SPAN.search(folded)
    if spanned:
        low_number, low_unit, high_number, high_unit = spanned.groups()
        low = _amount(low_number, low_unit or high_unit)
        high = _amount(high_number, high_unit)
        if Decimal(0) < low < high <= low * _SPAN_WIDTH:
            return Size(1, low, high)
    pack = _PACK.search(folded)
    if pack:
        count = int(pack.group(1))
        each = _amount(pack.group(2), pack.group(3))
        if 1 < count <= 200 and each > 0:
            return Size(count, each, each)
    after = _PACK_AFTER.search(folded)
    if after:
        count = int(after.group(3))
        each = _amount(after.group(1), after.group(2))
        if 1 < count <= 200 and each > 0:
            return Size(count, each, each)
    single = _SINGLE.search(folded)
    if single:
        each = _amount(single.group(1), single.group(2))
        if each > 0:
            return Size(1, each, each)
    return None


#: The printed price per kilo checks the size it is printed beside.
UNIT_PRICE_SLACK = Decimal("0.05")


def checked_size(size: Size, price: Decimal | None, unit_price: Decimal | None) -> Size:
    """A pack whose printed price per kilo says its weight is the whole pack's, not each
    unit's («4 ud., 160 g (kg 11,18 €)» for 1,79 € is 160 g in all)."""
    if price is None or unit_price is None or unit_price <= 0 or size.count == 1:
        return size
    weight = price / unit_price
    if abs(weight - size.low) <= size.low * UNIT_PRICE_SLACK:
        return Size(1, size.low, size.high)
    return size


def parse_sizes(text: str | None) -> list[Size]:
    """Every size a text offers as alternatives («8 ud. x 20 g o 12 ud. x 18 g»)."""
    if not text:
        return []
    found = [parse_size(part) for part in _ALTERNATIVES.split(text)]
    return [size for size in found if size is not None]


def sizes_agree(offer: Size, product: Size) -> bool:
    """Same units of the same size, or the same total (a pack stored as its total)."""
    low = offer.low * (1 - SIZE_SLACK)
    high = offer.high * (1 + SIZE_SLACK)
    if offer.count == product.count and low <= product.low and product.high <= high:
        return True
    total = product.low * product.count
    return low * offer.count <= total <= high * offer.count


# --- products --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShopProduct:
    """A product of the chain with its price in the flyer's zone."""

    id: int
    name: str
    price: Decimal
    base_quantity: Decimal | None
    base_unit: str | None
    pack_count: int

    @property
    def folded(self) -> str:
        return fold(self.name)

    def sizes(self) -> list[Size]:
        found = []
        if self.base_quantity and self.base_unit in ("kg", "l"):
            found.append(Size(max(self.pack_count, 1), self.base_quantity, self.base_quantity))
        named = parse_size(self.name)
        if named is not None:
            found.append(named)
        return found

    def measure_quantity(self) -> Decimal | None:
        """The product's kilos or litres, to scale a per-kilo price."""
        if self.base_quantity and self.base_unit in ("kg", "l"):
            return self.base_quantity * max(self.pack_count, 1)
        named = parse_size(self.name)
        return named.low * named.count if named else None


def offer_text(offer: FlyerOffer) -> str:
    parts = [offer.product, offer.brand or "", offer.size or ""]
    parts += [option.variant or "" for option in offer.options]
    return " ".join(part for part in parts if part)


def _brand_alternatives(brand: str) -> list[str]:
    return [part for part in re.split(r"\s+(?:o|y|u|e)\s+|/|,|&", brand) if part.strip()]


def brand_in_name(brand: str, name: str) -> bool:
    """The printed brand (or one of «A o B») is in the product name, spacing aside."""
    name_compact = compact(name)
    name_words = set(fold(name).split())
    for alternative in _brand_alternatives(brand):
        if compact(alternative) and compact(alternative) in name_compact:
            return True
        words = [word for word in fold(alternative).split() if len(word) >= 3]
        if words and all(word in name_words for word in words):
            return True
    return False


def is_own_brand(chain: str, name: str) -> bool:
    name_compact = compact(name)
    return any(compact(marker) in name_compact for marker in OWN_BRANDS.get(chain, ()))


def candidates(
    offer: FlyerOffer, chain: str, products: Sequence[ShopProduct], limit: int = CANDIDATES
) -> list[ShopProduct]:
    """The products most like the offer: its brand's (or the chain's own) first."""
    names = {product.id: product.folded for product in products}
    by_id = {product.id: product for product in products}
    queries = [fold(offer_text(offer))]
    queries += [
        fold(f"{offer.product} {option.variant}") for option in offer.options if option.variant
    ]
    preferred: set[int] = set()
    if offer.brand and not offer.own_brand:
        preferred = {p.id for p in products if brand_in_name(offer.brand, p.name)}
    elif offer.own_brand:
        preferred = {p.id for p in products if is_own_brand(chain, p.name)}
    ranked: list[int] = []
    pools: list[Mapping[int, str]] = []
    if preferred:
        pools.append({pid: names[pid] for pid in preferred})
    pools.append(names)
    for pool in pools:
        for query in queries:
            for scorer in (fuzz.token_set_ratio, fuzz.WRatio):
                for _name, _score, pid in process.extract(query, pool, scorer=scorer, limit=15):
                    if pid not in ranked:
                        ranked.append(pid)
    return [by_id[pid] for pid in ranked[:limit]]


@dataclass(frozen=True, slots=True)
class Choice:
    """A product the offer applies to, with the printed option it takes its price from."""

    product: ShopProduct
    option: Option
    index: int


def guard(chain: str, offer: FlyerOffer, option: Option, product: ShopProduct) -> str | None:
    """Why a product the model chose cannot be the offer, or None when the checks pass."""
    if offer.brand and not offer.own_brand and not brand_in_name(offer.brand, product.name):
        return "brand not in the name"
    if offer.own_brand and offer.brand and not is_own_brand(chain, product.name):
        return "not the chain's own brand"
    printed = [
        checked_size(size, offer.single_price(option), offer.unit_price)
        for size in parse_sizes(option.variant) or parse_sizes(offer.size)
    ]
    if printed and offer.price_per == "unit":
        sizes = product.sizes()
        if sizes and not any(sizes_agree(size, each) for size in printed for each in sizes):
            return "size differs"
    measure = product.measure_quantity()
    if not price_agrees(offer, option, shelf_price=product.price, measure_quantity=measure):
        return "price does not fit"
    return None


def _measure(product: ShopProduct) -> str:
    quantity = product.measure_quantity()
    if quantity is None:
        return "peso no indicado"
    unit = "l" if product.base_unit == "l" else "kg"
    return f"{quantity.normalize():f} {unit}"


def _listing(offer: FlyerOffer) -> str:
    shown = {
        "producto": offer.product,
        "marca": offer.brand,
        "marca_propia": offer.own_brand,
        "formato": offer.size,
        "opciones": [
            {
                "opcion": index,
                "variante": option.variant,
                "precio": str(option.price) if option.price is not None else None,
                "precio_anterior": (
                    str(option.regular_price) if option.regular_price is not None else None
                ),
            }
            for index, option in enumerate(offer.options)
        ],
        "precio_por": offer.price_per,
        "gama": offer.covers_range,
        "mecanica": offer.label or offer.mechanic,
    }
    return json.dumps(shown, ensure_ascii=False)


def choose(
    client: Any,
    model: str,
    chain: str,
    offer: FlyerOffer,
    found: Sequence[ShopProduct],
    *,
    effort: str,
) -> tuple[list[Choice], list[str], str]:
    """The model's choice among `found`, the guards' rejections and the model's reason."""
    if not found or not offer.options:
        return [], [], "no candidates"
    lines = "\n".join(f"{p.id} | {p.name} | {p.price} € | {_measure(p)}" for p in found)
    text = complete(
        client,
        model,
        MATCH_SYSTEM,
        [{"role": "user", "content": f"Oferta:\n{_listing(offer)}\n\nCandidatos:\n{lines}"}],
        schema=MATCH_SCHEMA,
        max_tokens=16000,
        effort=effort,
        component="flyer_matcher",
        thinking="adaptive",
    )
    try:
        answer = json.loads(text)
    except ValueError as exc:
        raise LLMError("flyer matcher returned invalid JSON") from exc
    by_id = {product.id: product for product in found}
    chosen: list[Choice] = []
    rejected: list[str] = []
    seen: set[int] = set()
    for match in answer.get("matches") or ():
        product = by_id.get(match.get("id"))
        index = match.get("option")
        if product is None or product.id in seen:
            continue
        if not isinstance(index, int) or not 0 <= index < len(offer.options):
            index = 0
        option = offer.options[index]
        reason = guard(chain, offer, option, product)
        if reason is not None:
            rejected.append(f"{product.id}: {reason}")
            continue
        seen.add(product.id)
        chosen.append(Choice(product, option, index))
    return chosen, rejected, str(answer.get("reason") or "")


def shop_products(rows: Iterable[Mapping[str, Any]]) -> list[ShopProduct]:
    return [
        ShopProduct(
            id=int(row["id"]),
            name=str(row["name"]),
            price=Decimal(row["price"]),
            base_quantity=row["base_quantity"],
            base_unit=row["base_unit"],
            pack_count=int(row["pack_count"] or 1),
        )
        for row in rows
    ]
