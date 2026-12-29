"""Find a flyer offer's item in the other chains when the chain's own shop does not sell it.

RadarSuper mirrors the online shops, and Alcampo's has almost no household brands: its flyer
offers Dixan, Finish or Nicky, which no Alcampo product carries. Another chain usually sells
the same item, and the curated catalog groups it in one canonical with its twins. The model
picks the canonicals that are exactly the offer; code checks what can be checked without
judgement: the brand is in a twin's name, a twin has the printed size, and the printed price
is not far from what the twins cost. The chain then gets the product from the flyer
(`service.FlyerRefresher`), priced as printed and only where and when the flyer says.
"""

from __future__ import annotations

import json
import re
import statistics
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from rapidfuzz import fuzz

from smart_basket.flyers.matcher import (
    ShopProduct,
    Size,
    brand_in_name,
    checked_size,
    fold,
    offer_text,
    parse_sizes,
    sizes_agree,
)
from smart_basket.flyers.reader import FlyerOffer, Option, price_agrees
from smart_basket.llm.base import LLMError
from smart_basket.llm.completion import complete

#: Canonicals shown to the model, and products shown per canonical.
GROUPS = 12
#: An item without a brand is looked for by name among every product: the best matches and
#: how alike a name must be.
GENERIC_SCORE = 0.5
#: Words that say nothing of what an item is: articles, links, «y otras», sizes, the chains'
#: own brand words.
_STOPWORDS = frozenset(
    [
        "de",
        "del",
        "la",
        "las",
        "el",
        "los",
        "y",
        "e",
        "o",
        "u",
        "con",
        "en",
        "al",
        "a",
        "para",
        "por",
        "otra",
        "otro",
        "otras",
        "otros",
        "variedad",
        "variedades",
        "tipo",
        "producto",
        "alcampo",
        "auchan",
        "carrefour",
        "collection",
        "kg",
        "g",
        "gr",
        "l",
        "ml",
        "cl",
        "ud",
        "uds",
    ]
)
BY_WEIGHT = ("kg", "l")
PER_GROUP = 4
#: The printed price against the twins' median price: a flyer rarely halves it beyond this,
#: and a price far above the twins' is most likely another size.
PRICE_LOW = Decimal("0.4")
PRICE_HIGH = Decimal("1.5")

_COUNT_NOUN = (
    r"(?:lavados|dosis|rollos|uds?|unds?|unidades|pastillas|capsulas|toallitas|bolsitas|"
    r"servicios|panales|compresas|salvaslips|protegeslips|tabletas|sobres|piezas|u)"
)
_COUNT = re.compile(rf"\b(\d+)(?:\s*\+\s*(\d+))?\s*{_COUNT_NOUN}\b\.?")
_CARD_OPTION = re.compile(r"\b(?:club|socios?|tarjeta|mi carrefour|app)\b")

TWIN_SYSTEM = """Una cadena de supermercados anuncia en su folleto un producto que no se ha
encontrado en su tienda online. Te doy la oferta tal como está impresa (con sus opciones
numeradas) y fichas del catálogo: cada ficha agrupa un tipo de artículo vendido en varias
cadenas («ficha <id> «nombre de la ficha»» y debajo algunos de sus productos: cadena |
nombre | tamaño | precio).
Las líneas «ESTA CADENA (producto <id>)» son productos de la propia cadena del folleto.

Devuelve las fichas en las que está exactamente el artículo de la oferta, cada una con el
número de la opción del precio que paga cualquiera, sin tarjeta. Si en esa ficha la propia
cadena ya vende exactamente ese artículo y en el mismo tamaño (el folleto puede nombrar al
fabricante, «A. AGUINAGA», o a la marca madre, «FERRERO ROCHER», y la tienda a la marca del
producto, «LA GULA DEL NORTE», «FERRERO»), pon su id en «producto_propio»; si no, pon 0.
Reglas, todas obligatorias:
1. Marca: si la oferta lleva marca y no es la marca propia de la cadena, los productos de la
   ficha llevan esa marca (con otros espacios, guiones, tildes o mayúsculas vale). Si no lleva
   marca o es la propia de la cadena, la ficha puede ser de cualquier marca, pero tiene que ser
   el mismo producto: la misma pieza o corte, la misma variedad y el mismo estado (fresco,
   congelado, cocido, en conserva). Lo que se vende al peso («El kg») es el producto fresco,
   no un elaborado ni un plato.
2. Producto y variedad: es el mismo producto de la misma línea. Si la oferta nombra
   variedades, la ficha es una de ellas; si dice «Variedades» o «sabores», vale cualquier
   variedad de esa misma marca y línea, y puedes devolver varias fichas. Si no nombra
   ninguna, vale la ficha del producto corriente de la línea («Detergente DIXAN» es el Dixan
   de siempre, no Dixan Adiós al Separar). Otra línea de la marca (Finish Quantum frente a
   Finish Ultimate, Sanex Men frente a Sanex Zero) o una variedad especial que la oferta no
   nombra no valen.
3. Formato: una ficha reúne el mismo artículo en varios tamaños, así que el de la oferta no
   tiene por qué estar en ella, pero sí tiene que medirse igual: lavados, dosis y pastillas
   cuentan igual («30 + 30 dosis» son 60), rollos con rollos, kilos con kilos, litros con
   litros. Un lote, estuche o neceser de regalo no es el producto suelto.
4. El precio solo sirve para desempatar: el folleto puede rebajarlo mucho.
5. Una variedad, una ficha. En «variedad» pon cuál de las variedades o alternativas de la
   oferta es esa ficha, con las palabras del folleto («perdiz», «secreto al Pedro Ximénez»),
   y en «nombre» el nombre de ese artículo como lo pondría el folleto si anunciara solo esa
   variedad, con su marca y sin tamaño ni precio («Paté de perdiz Carrefour Extra»). Si la
   oferta es un solo artículo, deja los dos vacíos. Si dos fichas tienen el mismo artículo
   (dos nombres del mismo producto), devuelve solo la que mejor lo recoge.
Si dudas de una ficha, déjala fuera. Si ninguna cumple todo, devuelve la lista vacía.
"""

TWIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "canonical": {"type": "integer"},
                    "option": {"type": "integer"},
                    "producto_propio": {"type": "integer"},
                    "variedad": {"type": "string"},
                    "nombre": {"type": "string"},
                },
                "required": ["canonical", "option", "producto_propio", "variedad", "nombre"],
            },
        },
        "reason": {"type": "string"},
    },
    "required": ["matches", "reason"],
}


@dataclass(frozen=True, slots=True)
class Twin:
    """A product in a canonical of the curated catalog: another chain's, or the flyer's own
    chain's (`own`), which the model sees to tell an item the chain already sells."""

    id: int
    chain: str
    name: str
    canonical_id: int
    price: Decimal
    base_quantity: Decimal | None
    base_unit: str | None
    pack_count: int
    own: bool = False
    canonical_name: str = ""

    def shop(self) -> ShopProduct:
        return ShopProduct(
            self.id, self.name, self.price, self.base_quantity, self.base_unit, self.pack_count
        )


@dataclass(frozen=True, slots=True)
class Measure:
    """The size of the item a flyer prints: `pack_count` units of `quantity` `unit` each."""

    unit: str
    quantity: Decimal
    pack_count: int = 1

    @property
    def total(self) -> Decimal:
        return self.quantity * self.pack_count


@dataclass(frozen=True, slots=True)
class TwinChoice:
    """A canonical the offer's item belongs to, with the printed option it is priced by.

    `own_product_id` is set when the chain already sells the item under another name: the
    offer is then that product's, and no product is made from the flyer."""

    canonical_id: int
    index: int
    measure: Measure
    price: Decimal
    twin_id: int
    own_product_id: int | None = None
    #: The variety's own name when the offer prints several («Paté de perdiz Carrefour
    #: Extra» from «Paté con faisán y trufa, ciervo, jabalí o perdiz»), or "".
    name: str = ""


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in folded if not unicodedata.combining(char))


def parse_count(text: str | None) -> int | None:
    """How many washes, doses, rolls or units a text prints, or None when it prints none or
    several different ones («40 dosis o cápsulas, 33 dosis»)."""
    if not text:
        return None
    found = {
        int(match.group(1)) + int(match.group(2) or 0)
        for match in _COUNT.finditer(_plain(text))
        if int(match.group(1)) > 0
    }
    return found.pop() if len(found) == 1 else None


def _printed_pack(offer: FlyerOffer, option: Option) -> Measure | None:
    """Reconcile a single physical pack whose count and size appear in separate fields."""
    if (
        offer.price_per != "unit"
        or offer.mechanic != "price"
        or offer.covers_range
        or len(offer.options) != 1
    ):
        return None
    size = _plain(offer.size or "").strip()
    product = _plain(offer.product).strip()
    # One shared size, sometimes repeated with the two bottle counts in the size field.
    # A plus elsewhere (gifts, promotions, cases of mixed volumes) is not evidence.
    if (
        not option.variant
        and re.fullmatch(r"(?:caja\s+2\s+botellas\s*\+\s*2\s+botellas\s+)?75\s*cl", size)
        and re.fullmatch(r"caja\s+2\s+botellas\b[^+]*\+\s*2\s+botellas\b[^+]*\b75\s*cl", product)
        and len(re.findall(r"\d\s*(?:ml|cl|l|litros?)\b", product)) == 1
        and offer.unit_price is None
        and not re.search(r"\b(?:gratis|regalo|lleva|paga)\b|\s+o\s+", product)
    ):
        return Measure("l", Decimal("0.75"), 4)

    # A weight alongside "Pack N unidades" can describe one piece or the full pack.
    # Require exactly one interpretation to reproduce the printed €/kg to the cent.
    pack = re.fullmatch(r"pack\s+([2-9])\s+unidades", _plain(option.variant or "").strip())
    grams = re.fullmatch(r"([1-9]\d{0,3})\s*g", size)
    price = offer.single_price(option)
    if not pack or not grams or not price or not offer.unit_price or parse_sizes(product):
        return None
    kg = Decimal(grams[1]) / 1000
    matches = [
        measure
        for measure in (Measure("kg", kg), Measure("kg", kg, int(pack[1])))
        if (price / measure.total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        == offer.unit_price
    ]
    return matches[0] if len(matches) == 1 else None


def offer_measure(offer: FlyerOffer, option: Option) -> Measure | None:
    """The size the flyer prints for one option: its variant's, the offer's or its name's.

    An item priced by the kilo or litre is one kilo or litre at its printed price."""
    if offer.price_per in BY_WEIGHT:
        return Measure(offer.price_per, Decimal(1))
    if pack := _printed_pack(offer, option):
        return pack
    price = offer.single_price(option)
    for text in (option.variant, offer.size, offer.product):
        sizes = parse_sizes(text)
        if len(set(sizes)) > 1:
            # «8 ud. x 20 g o 12 ud. x 18 g» for one price: which one is not printed.
            return None
        size = sizes[0] if sizes else None
        if size is not None:
            if size.low != size.high:
                return None
            size = checked_size(size, price, offer.unit_price)
            unit = "l" if re.search(r"\d\s*(?:ml|cl|l|litros?)\b", _plain(text or "")) else "kg"
            return Measure(unit, size.low, size.count)
        count = parse_count(text)
        if count is not None:
            return Measure("ud", Decimal(count))
    return None


def _counts(product: ShopProduct) -> set[int]:
    found = set()
    if product.base_unit == "ud" and product.base_quantity:
        found.add(int(product.base_quantity * max(product.pack_count, 1)))
    named = parse_count(product.name)
    if named is not None:
        found.add(named)
    return found


def measure_agrees(measure: Measure, product: ShopProduct) -> bool:
    """The product is the printed size: the same count, or the same weight or volume."""
    if measure.unit == "ud":
        return int(measure.quantity) in _counts(product)
    if product.base_unit not in (None, measure.unit, "ud"):
        return False
    size = Size(measure.pack_count, measure.quantity, measure.quantity)
    return any(sizes_agree(size, each) for each in product.sizes())


def _stem(word: str) -> str:
    """A word in the singular for comparison: «mejillones» and «mejillón» are «mejillon»,
    «tomates» and «tomate» are «tomat». Only the same stem on both sides matters."""
    if len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


def _words(text: str) -> list[str]:
    """The words of a name that say what it is, folded and in the singular, in order."""
    return [
        _stem(word)
        for word in re.findall(r"[a-z]+", _plain(text))
        if word not in _STOPWORDS and len(word) >= 2
    ]


def name_words(text: str) -> list[str]:
    """The words of a name that say what it is, as the twin search compares them."""
    return _words(text)


def name_score(query: Sequence[str], name: Sequence[str]) -> float:
    """How much of `query` a name holds, half a point more when both start alike."""
    return _name_score(query, name)


def _name_score(query: Sequence[str], name: Sequence[str]) -> float:
    """How much of the offer's name a canonical's name holds, and half a point more when both
    name the same thing first («Naranja …» and «Naranja de mesa», not «Zumo de naranja»)."""
    if not query or not name:
        return 0.0
    score = len(set(query) & set(name)) / len(set(query))
    return score + 0.5 if query[0] == name[0] else score


def generic(offer: FlyerOffer) -> bool:
    """An item with no brand of its own, or the chain's own brand: any brand of its canonical
    stands for it."""
    return not offer.brand or offer.own_brand


def wants_twin(offer: FlyerOffer) -> bool:
    """An offer a twin can stand for: an item priced by the unit with a size printed, or a
    fresh item without a brand priced by the kilo or litre."""
    if offer.price_per in BY_WEIGHT and not generic(offer):
        return False
    return offer.price_per in ("unit", *BY_WEIGHT) and any(
        offer_measure(offer, option) is not None for option in offer.options
    )


def groups(offer: FlyerOffer, twins: Sequence[Twin]) -> list[tuple[int, list[Twin]]]:
    """The canonicals where other chains sell the offer's item, most like it first, each with
    those products and every product the flyer's own chain has in it.

    A brand's item is looked for among the products of that brand; an item without a brand of
    its own, by its name among every product."""
    by_canonical: dict[int, list[Twin]] = defaultdict(list)
    own: dict[int, list[Twin]] = defaultdict(list)
    if generic(offer):
        names: dict[int, str] = {}
        for twin in twins:
            (own if twin.own else by_canonical)[twin.canonical_id].append(twin)
            if not twin.own and twin.canonical_name:
                names.setdefault(twin.canonical_id, twin.canonical_name)
        query = _words(offer.product)
        joined = " ".join(query)
        scored = [
            (score, fuzz.ratio(joined, " ".join(words)), canonical)
            for canonical, name in names.items()
            if (score := _name_score(query, words := _words(name))) >= GENERIC_SCORE
        ]
        ranked = [canonical for *_scores, canonical in sorted(scored, reverse=True)[:GROUPS]]
        return [(canonical, by_canonical[canonical] + own[canonical]) for canonical in ranked]
    if not offer.brand:
        return []
    for twin in twins:
        if twin.own:
            own[twin.canonical_id].append(twin)
        elif brand_in_name(offer.brand, twin.name):
            by_canonical[twin.canonical_id].append(twin)
    query = fold(offer_text(offer))
    ranked_items = sorted(
        by_canonical.items(),
        key=lambda item: -max(fuzz.token_set_ratio(query, fold(t.name)) for t in item[1]),
    )
    return [(canonical, found + own[canonical]) for canonical, found in ranked_items[:GROUPS]]


def _size_text(twin: Twin) -> str:
    if not twin.base_quantity or not twin.base_unit:
        return "tamaño no indicado"
    each = f"{twin.base_quantity.normalize():f} {twin.base_unit}"
    return f"{twin.pack_count} x {each}" if twin.pack_count > 1 else each


def _listing(offer: FlyerOffer) -> str:
    return json.dumps(
        {
            "producto": offer.product,
            "marca": offer.brand,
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
            "marca_propia_de_la_cadena": offer.own_brand,
            "precio_por": offer.price_per,
            "gama": offer.covers_range,
            "mecanica": offer.label or offer.mechanic,
        },
        ensure_ascii=False,
    )


def _basics(offer: FlyerOffer, option: Option) -> tuple[str | None, Decimal | None, Measure | None]:
    """Why the option cannot stand for an item at all (or None), its price and its measure."""
    if offer.price_per not in ("unit", *BY_WEIGHT):
        return "priced per 100 g or 100 ml", None, None
    if offer.price_per in BY_WEIGHT and not generic(offer):
        return "a brand priced by weight", None, None
    if option.variant and _CARD_OPTION.search(_plain(option.variant)):
        return "card price", None, None
    price = offer.single_price(option)
    if price is None:
        return "no price printed", None, None
    measure = offer_measure(offer, option)
    if measure is None:
        return "no size printed", price, None
    return None, price, measure


def _total(twin: Twin, measure: Measure) -> Decimal | None:
    """How much of the offer's measure the twin holds: its count, kilos or litres."""
    if measure.unit == "ud":
        counts = _counts(twin.shop())
        return Decimal(counts.pop()) if len(counts) == 1 else None
    if twin.base_unit == measure.unit and twin.base_quantity:
        return twin.base_quantity * max(twin.pack_count, 1)
    return None


def guard(
    offer: FlyerOffer, option: Option, members: Sequence[Twin]
) -> tuple[str | None, Measure | None, Twin | None]:
    """Why the canonical cannot be the offer's item (or None), its measure and best twin.

    A canonical holds one item in several sizes. Twins of the printed size check the printed
    price; without them, the twins measured alike check the price per wash, roll or kilo.
    """
    reason, price, measure = _basics(offer, option)
    if reason is not None or price is None or measure is None:
        return reason, measure, None
    alike = [
        twin
        for twin in members
        if not twin.own
        and (generic(offer) or (offer.brand and brand_in_name(offer.brand, twin.name)))
    ]
    same = [twin for twin in alike if measure_agrees(measure, twin.shop())]
    # The price of one, the offer's price or the price each when the multi-buy is met: a 2x1
    # prints the dear single price (Finish 30 + 30 at 14,95 €, 7,49 € each for two).
    printed = {p for p in (price, option.price, offer.multi_price) if p is not None and p > 0}
    if same:
        median = Decimal(statistics.median(twin.price for twin in same))
        if not any(median * PRICE_LOW <= p <= median * PRICE_HIGH for p in printed):
            return "price does not fit its twins", measure, None
        return None, measure, min(same, key=lambda twin: abs(twin.price - median))
    sized = [(twin, total) for twin in alike if (total := _total(twin, measure))]
    if not sized:
        return "no twin measured alike", measure, None
    median = Decimal(statistics.median(twin.price / total for twin, total in sized))
    each = [p / measure.total for p in printed]
    if not any(median * PRICE_LOW <= p <= median * PRICE_HIGH for p in each):
        return "price per unit does not fit its twins", measure, None
    return None, measure, min(sized, key=lambda item: abs(item[0].price / item[1] - median))[0]


def own_guard(offer: FlyerOffer, option: Option, measure: Measure, own: Twin | None) -> str | None:
    """Why the chain's own product the model named cannot take the offer, or None."""
    if own is None:
        return "not shown"
    if offer.price_per not in BY_WEIGHT and not measure_agrees(measure, own.shop()):
        # A price by the kilo fits a tray of any weight: the price check scales it.
        return "size differs"
    shop = own.shop()
    if not price_agrees(
        offer, option, shelf_price=shop.price, measure_quantity=shop.measure_quantity()
    ):
        return "price does not fit"
    return None


def choose_twins(
    client: Any,
    model: str,
    offer: FlyerOffer,
    found: Sequence[tuple[int, list[Twin]]],
    *,
    effort: str,
) -> tuple[list[TwinChoice], list[str], str]:
    """The canonicals the model picks among `found`, the guards' rejections and its reason.

    The guards look at every twin of a canonical, not only those shown to the model."""
    if not found or not offer.options:
        return [], [], "no twins in other chains"
    query = fold(offer_text(offer))
    blocks = []
    for canonical_id, twins in found:
        others = sorted(
            (t for t in twins if not t.own),
            key=lambda t: (-fuzz.token_set_ratio(query, fold(t.name)), t.chain, t.name),
        )
        own = sorted(
            (t for t in twins if t.own), key=lambda t: -fuzz.token_set_ratio(query, fold(t.name))
        )
        lines = [
            f"  {twin.chain} | {twin.name} | {_size_text(twin)} | {twin.price} €"
            for twin in others[:PER_GROUP]
        ] + [
            f"  ESTA CADENA (producto {twin.id}) | {twin.name} | {_size_text(twin)} | "
            f"{twin.price} €"
            for twin in own[:PER_GROUP]
        ]
        title = next((t.canonical_name for t in twins if t.canonical_name), "")
        heading = f"ficha {canonical_id} «{title}»" if title else f"ficha {canonical_id}"
        blocks.append(heading + "\n" + "\n".join(lines))
    text = complete(
        client,
        model,
        TWIN_SYSTEM,
        [
            {
                "role": "user",
                "content": f"Oferta:\n{_listing(offer)}\n\nFichas:\n" + "\n".join(blocks),
            }
        ],
        schema=TWIN_SCHEMA,
        max_tokens=16000,
        effort=effort,
        component="flyer_twins",
        thinking="adaptive",
    )
    try:
        answer = json.loads(text)
    except ValueError as exc:
        raise LLMError("flyer twin matcher returned invalid JSON") from exc
    members = dict(found)
    chosen: list[TwinChoice] = []
    rejected: list[str] = []
    seen: set[int] = set()
    varieties: dict[tuple[int, str], int] = {}
    for match in answer.get("matches") or ():
        canonical_id = match.get("canonical")
        index = match.get("option")
        if canonical_id not in members or canonical_id in seen:
            continue
        if not isinstance(index, int) or not 0 <= index < len(offer.options):
            index = 0
        option = offer.options[index]
        variety, name = _variety(offer, option, match)
        if (index, variety) in varieties:
            # One item in two canonicals («Mini vol au vent», «Mini volovanes»): one product.
            rejected.append(f"ficha {canonical_id}: same item as ficha {varieties[index, variety]}")
            continue
        own_id = match.get("producto_propio") or 0
        if own_id:
            # The chain sells it under another name: the offer is that product's, checked on
            # its own size and price, and no product is made. A product that fails the check
            # is not the item (another size, or a dearer quality: «Calidad Extra» oranges at
            # 5,79 €/kg against 1,69 € printed), and the twins decide as for any offer.
            reason, price, measure = _basics(offer, option)
            own = {t.id: t for t in members[canonical_id] if t.own}.get(own_id)
            problem = reason
            if problem is None and measure is not None:
                problem = own_guard(offer, option, measure, own)
            if problem is None and price is not None and measure is not None and own:
                seen.add(canonical_id)
                varieties[index, variety] = canonical_id
                chosen.append(TwinChoice(canonical_id, index, measure, price, own.id, own.id))
                continue
            rejected.append(f"ficha {canonical_id}: own product {own_id} {problem}")
        reason, measure, best = guard(offer, option, members[canonical_id])
        if reason is not None or measure is None or best is None:
            rejected.append(f"ficha {canonical_id}: {reason}")
            continue
        price = offer.single_price(option)
        assert price is not None  # the guard checked it
        seen.add(canonical_id)
        varieties[index, variety] = canonical_id
        chosen.append(TwinChoice(canonical_id, index, measure, price, best.id, name=name))
    return chosen, rejected, str(answer.get("reason") or "")


def _variety(offer: FlyerOffer, option: Option, match: Mapping[str, Any]) -> tuple[str, str]:
    """The variety a canonical stands for, folded, and its own name when the offer prints
    several. A variety whose words the flyer does not print is one of an offer's «Variedades»
    (the name stays the printed one), or not a variety at all: the canonical is then the
    offer's item as printed."""
    variety = _words(str(match.get("variedad") or ""))
    printed = set(_words(" ".join(filter(None, (offer.product, option.variant)))))
    if not variety or not set(variety) <= printed:
        return (" ".join(variety), "") if offer.covers_range else ("", "")
    name = str(match.get("nombre") or "").strip()
    named = set(_words(name))
    if not set(variety) <= named or not named <= printed | set(_words(offer.brand or "")):
        name = ""
    return " ".join(variety), name


def canonical_variety_name(offer: FlyerOffer, option: Option, canonical_name: str) -> str:
    """The canonical's name for an item the flyer prints among alternatives («Flan de turrón o
    plátano y dulce de leche») when the model named no variety: only a name whose words are
    all printed, so the product never says more than the flyer."""
    printed_text = " ".join(filter(None, (offer.product, option.variant)))
    if not re.search(r"\so\s", printed_text, re.IGNORECASE):
        return ""
    named = set(_words(canonical_name))
    printed = set(_words(printed_text)) | set(_words(offer.brand or ""))
    return canonical_name.strip() if named and named <= printed else ""


def twins_from_rows(rows: Iterable[Mapping[str, Any]]) -> list[Twin]:
    return [
        Twin(
            id=int(row["id"]),
            chain=str(row["chain"]),
            name=str(row["name"]),
            canonical_id=int(row["canonical_id"]),
            price=Decimal(row["price"]),
            base_quantity=row["base_quantity"],
            base_unit=row["base_unit"],
            pack_count=int(row["pack_count"] or 1),
            own=bool(row.get("own", False)),
            canonical_name=str(row.get("canonical_name") or ""),
        )
        for row in rows
    ]
