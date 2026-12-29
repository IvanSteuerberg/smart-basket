"""Read a flyer page with a vision model: the offers as printed, and the flyer's scope.

The chains print the mechanics as pictures (a red «3x2» badge, «2ª unidad -50%», «Club
Alcampo 15%»), so no text layer carries them. Claude reads the page picture into a fixed JSON
shape (structured outputs); this module turns it into `FlyerOffer`s and decides which
promotion each offer makes for one product.
"""

from __future__ import annotations

import base64
import io
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from smart_basket.ingestion.sizes import parse_size
from smart_basket.llm.base import LLMError
from smart_basket.llm.completion import complete
from smart_basket.stores.places import fold_words, street_key, town_key

READ_SYSTEM = """Lees páginas de folletos de supermercados españoles y devuelves sus ofertas tal
como están impresas, sin inventar nada. Si un dato no está impreso, null.

Una oferta es cada producto (o grupo de productos) con precio en la página. Para cada una:
- product: el nombre completo impreso, con la marca y la variedad («Leche PASCUAL»).
- brand: la marca impresa, o null; own_brand: true si es marca de la cadena (Carrefour,
  Auchan, Producto Alcampo, El Mercado, Carrefour Extra…).
- size: el formato impreso («6 ud. x 100 g», «Malla 1,5 kg», «250 g», «El kg»), o null.
- options: una entrada por cada variante con su propio precio («Entera 1,22€», «Desnatada
  1,08€»); si todas cuestan lo mismo, una sola entrada con variant null o con la lista de
  variantes que nombra («Variedades», «72% u 85%»). En cada entrada:
  - price: lo que cuesta UNA unidad tal como se vende, sin tarjeta y sin comprar varias (si
    pone «1 ud - 9,39€», es 9,39; en «Malla 1,5 kg 2,68€» es 2,68; si solo hay precio por kilo,
    ese precio).
  - regular_price: el precio anterior tachado de una unidad, o null (nunca el precio por
    kilo ni el de 100 g).
- price_per: a qué cantidad se refiere price: "unit" (envase o pieza), "kg", "l", "100g" o
  "100ml" («2,49 €/100 g»).
- unit_price: el precio por kilo o litro impreso aparte («El kg sale a 1,79», «(kg 6,65€)»,
  «Venta al corte, el kg 24,90€»), o null.
- covers_range: true si la oferta vale para una gama («Variedades», «todos los sabores», «toda
  la gama», «varios formatos»).
- mechanic:
  - "price": precio rebajado o de folleto, sin condición de cantidad ni tarjeta (aunque
    muestre un porcentaje como «-24%» o el precio anterior tachado).
  - "nxm": llevas buy_n y pagas pay_m (3x2, 2x1).
  - "nth_unit": la unidad unit_index (2.ª, 3.ª) con percent de descuento («2ª unidad -50%»).
  - "percent_off": un porcentaje que se descuenta en caja y que el precio impreso no incluye.
  - "card_price": un precio distinto solo con la tarjeta o el club de la cadena.
  - "card_percent": un porcentaje de descuento solo con la tarjeta o el club.
  - "card_accumulate": no rebaja el precio, acumula saldo en la tarjeta o en un cupón para
    otra compra («acumula 50%», «descuento en cupón canjeable», «acumula en tu tarjeta»,
    «en tu Chequeahorro»). «No acumulable» es otra cosa: que no se suma a otras ofertas.
  - "other": otra mecánica (descríbela en label).
- buy_n, pay_m, unit_index: los números enteros de la mecánica, o 0 si no tiene; percent: el
  porcentaje, o null.
- card_price: el precio con tarjeta impreso («Club Alcampo 7,52 €/kg»), o null.
- multi_price: el precio por unidad cuando se cumple la mecánica («2ª ud te sale a 2€», «Si
  llevas 2, la ud. te sale a 2,49€»), o null.
- requires_card: true si la mecánica exige tarjeta, club o app de la cadena.
- label: la mecánica tal como está impresa («2ª unidad -50%», «3x2», «Club Alcampo 15%»), o
  null.

Además, para la página:
- valid_from y valid_until: las fechas de validez impresas en la página, AAAA-MM-DD (año {year}
  si no se dice), o null.
- scope: las condiciones de tienda o región impresas («Solo en hipermercados», «No disponible
  en…»), o null.
- notes: condiciones generales impresas que cambian cómo se aplica una mecánica, o null.
- card_accumulates: true si la página dice que los descuentos de la tarjeta o el club de la
  cadena se acumulan como saldo en la tarjeta o en un cheque en lugar de descontarse en caja
  («Promoción Club Alcampo: acumula en tu tarjeta el descuento sobre el precio en tienda»);
  false si no lo dice. «No acumulable a otras ofertas» no cuenta.
"""

#: Bumped when READ_SYSTEM or PAGE_SCHEMA change, so the pages are read again.
READER_VERSION = 3

PRICE_BASES = ("unit", "kg", "l", "100g", "100ml")

MECHANICS = (
    "price",
    "nxm",
    "nth_unit",
    "percent_off",
    "card_price",
    "card_percent",
    "card_accumulate",
    "other",
)

_OPTION = {
    "type": "object",
    "properties": {
        "variant": {"type": ["string", "null"]},
        "price": {"type": ["number", "null"]},
        "regular_price": {"type": ["number", "null"]},
    },
    "required": ["variant", "price", "regular_price"],
}
_OFFER_PROPERTIES: dict[str, Any] = {
    "product": {"type": "string"},
    "brand": {"type": ["string", "null"]},
    "own_brand": {"type": "boolean"},
    "size": {"type": ["string", "null"]},
    "options": {"type": "array", "items": _OPTION},
    "price_per": {"type": "string", "enum": list(PRICE_BASES)},
    "unit_price": {"type": ["number", "null"]},
    "covers_range": {"type": "boolean"},
    "mechanic": {"type": "string", "enum": list(MECHANICS)},
    "buy_n": {"type": "integer"},
    "pay_m": {"type": "integer"},
    "percent": {"type": ["number", "null"]},
    "unit_index": {"type": "integer"},
    "card_price": {"type": ["number", "null"]},
    "multi_price": {"type": ["number", "null"]},
    "requires_card": {"type": "boolean"},
    "label": {"type": ["string", "null"]},
}
PAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "valid_from": {"type": ["string", "null"]},
        "valid_until": {"type": ["string", "null"]},
        "scope": {"type": ["string", "null"]},
        "notes": {"type": ["string", "null"]},
        "card_accumulates": {"type": "boolean"},
        "offers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": _OFFER_PROPERTIES,
                "required": list(_OFFER_PROPERTIES),
            },
        },
    },
    "required": ["valid_from", "valid_until", "scope", "notes", "card_accumulates", "offers"],
}

SCOPE_SYSTEM = """Decides a qué tiendas de una cadena de supermercados se aplica un folleto. Te
doy el título del folleto, la portada, la última página y la mitad inferior de la última
página ampliada (donde suele estar la lista de centros, en letra pequeña), y las
localidades donde tenemos tiendas de la cadena.

Devuelve:
- grocery: true si el folleto anuncia productos de supermercado (alimentación, bebida,
  droguería, higiene, mascotas); false si es solo de juguetes, electrónica, hogar, textil,
  decoración, regalos no alimentarios o una lista de alérgenos.
- formats: los formatos de tienda a los que se aplica: hypermarket, supermarket, convenience
  o department_store. Si dice «Supermercados», solo supermarket; «Hipermercados», solo
  hypermarket; «Express», solo convenience. Si no lo dice, los folletos de Carrefour son de
  sus hipermercados, y los de Alcampo son de supermercados si el título lleva «SM» o
  «Supermercados» y de hipermercados si lleva «HG». Lista vacía si vale en todos.
- centers: los centros que el folleto lista («Folleto y precios válidos … en estos centros:
  Aguilar de Campoo • Aller • …»), uno por localidad, copiados tal como están impresos y
  con su calle o centro comercial entre paréntesis si la lleva («Burgos (C/Lorca, 7,
  C/ Miranda, 10)»), sin los asteriscos. Las localidades pueden ir en negrita o en letra
  normal: cuéntalas todas, sin añadir ni quitar ninguna. Lista vacía si no lista centros.
- centers_rule: "only" si el folleto vale solo en los centros listados, "except" si vale en
  todos salvo los listados, "none" si no lista centros. Una nota que excluye una promoción
  concreta de unas calles («*Promoción no disponible en C/…») no es la lista del folleto.
- our_towns: una entrada por cada localidad nuestra que te doy, en el mismo orden: listed
  true si aparece en la lista de centros (aunque se escriba distinto, «San Andrés de
  Rabanedo» por «San Andrés del Rabanedo»), y entry con la entrada tal como está impresa,
  con su calle entre paréntesis; listed false y entry null si no aparece. Búscala en la
  imagen ampliada letra a letra antes de contestar.
- card_accumulates: true si el folleto dice que los descuentos de la tarjeta o el club de la
  cadena se acumulan como saldo en la tarjeta o en un cheque en lugar de descontarse en caja
  («Promoción Club Alcampo: acumula en tu tarjeta el descuento sobre el precio en tienda»,
  «acumulable en tarjeta», «Chequeahorro»); false si no lo dice. «No acumulable a otras
  ofertas» no cuenta.
- region_ok: false si el folleto es de otra región sin lista de centros (versión en catalán,
  «Canarias», la apertura de una tienda de otra ciudad); true si es nacional.
- valid_from, valid_until: las fechas impresas en la portada, AAAA-MM-DD, o null.
- reason: una frase con lo que te ha hecho decidir.
"""

#: Bumped when SCOPE_SYSTEM or SCOPE_SCHEMA change, so every flyer's scope is decided again.
SCOPE_VERSION = 2

STORE_FORMATS = ("hypermarket", "supermarket", "convenience", "department_store")

SCOPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "grocery": {"type": "boolean"},
        "formats": {"type": "array", "items": {"type": "string", "enum": list(STORE_FORMATS)}},
        "centers": {"type": "array", "items": {"type": "string"}},
        "centers_rule": {"type": "string", "enum": ["only", "except", "none"]},
        "our_towns": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "town": {"type": "string"},
                    "listed": {"type": "boolean"},
                    "entry": {"type": ["string", "null"]},
                },
                "required": ["town", "listed", "entry"],
            },
        },
        "card_accumulates": {"type": "boolean"},
        "region_ok": {"type": "boolean"},
        "valid_from": {"type": ["string", "null"]},
        "valid_until": {"type": ["string", "null"]},
        "reason": {"type": "string"},
    },
    "required": [
        "grocery",
        "formats",
        "centers",
        "centers_rule",
        "our_towns",
        "card_accumulates",
        "region_ok",
        "valid_from",
        "valid_until",
        "reason",
    ],
}


def center_covers(center: str, municipality: str | None, address: str | None) -> bool:
    """Whether a printed center («Burgos (C/Lorca, 7, C/ Miranda, 10)», «León») names a store
    in `municipality` at `address`. A center naming streets needs the store's street among
    them; a store of unknown street is then left out."""
    if not municipality or town_key(center) != town_key(municipality):
        return False
    streets = " ".join(re.findall(r"\(([^)]*)\)", center))
    if not streets.strip():
        return True
    key = street_key(address)
    printed = set(fold_words(streets))
    return bool(key) and all(word in printed for word in key)


def town_listed(municipality: str | None, centers: Sequence[str]) -> bool:
    """Whether a store's town is among a flyer's printed centers («San Andrés de Rabanedo»
    is the OSM «San Andrés del Rabanedo»)."""
    if not municipality:
        return False
    key = town_key(municipality)
    return bool(key) and any(town_key(center) == key for center in centers)


def scope_centers(answer: Mapping[str, Any]) -> list[str]:
    """The flyer's centers: the list as transcribed, plus any of our towns the model found in
    it when asked about them one by one but left out of the list (a town printed in plain
    type among bold ones was missed once)."""
    centers = [str(center).strip() for center in answer.get("centers") or () if str(center).strip()]
    for town in answer.get("our_towns") or ():
        entry = str(town.get("entry") or "").strip() if isinstance(town, Mapping) else ""
        if (
            isinstance(town, Mapping)
            and town.get("listed")
            and entry
            and not any(town_key(center) == town_key(entry) for center in centers)
        ):
            centers.append(entry)
    return centers


def zoomed_bottom(picture: bytes, *, share: float = 0.45, width: int = 1568) -> bytes | None:
    """The bottom `share` of a page, enlarged to `width` pixels, as PNG; None if unreadable.

    The model sees a page scaled to fit about 1568 pixels, which blurs the small print of a
    flyer's list of centers; the bottom alone, enlarged, keeps it legible.
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(picture)) as image:
            image = image.convert("RGB")
            top = int(image.height * (1 - share))
            part = image.crop((0, top, image.width, image.height))
            scale = width / part.width
            part = part.resize((width, max(1, int(part.height * scale))), Image.LANCZOS)
            out = io.BytesIO()
            part.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


#: The page reading in a cent-level shape; a model answer that cannot fit raises LLMError.
CENT = Decimal("0.01")


def media_type(picture: bytes) -> str:
    """The picture's MIME type from its first bytes (RadarSuper serves WebP as .jpg)."""
    if picture[:4] == b"RIFF" and picture[8:12] == b"WEBP":
        return "image/webp"
    if picture[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return "image/jpeg"


def _image_block(picture: bytes) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type(picture),
            "data": base64.standard_b64encode(picture).decode(),
        },
    }


def _json(text: str) -> dict[str, Any]:
    try:
        answer = json.loads(text)
    except ValueError as exc:
        raise LLMError("flyer reader returned invalid JSON") from exc
    if not isinstance(answer, dict):
        raise LLMError("flyer reader returned no JSON object")
    return answer


def read_page(client: Any, model: str, picture: bytes, *, year: int, effort: str) -> dict[str, Any]:
    """The page's offers as printed (the `PAGE_SCHEMA` shape)."""
    text = complete(
        client,
        model,
        READ_SYSTEM.replace("{year}", str(year)),
        [
            {
                "role": "user",
                "content": [_image_block(picture), {"type": "text", "text": "Extrae las ofertas."}],
            }
        ],
        schema=PAGE_SCHEMA,
        max_tokens=16000,
        effort=effort,
        component="flyer_reader",
    )
    return _json(text)


def read_scope(
    client: Any,
    model: str,
    *,
    title: str,
    cover: bytes,
    last: bytes | None,
    towns: Sequence[str],
    effort: str,
) -> dict[str, Any]:
    """Whether the flyer is for groceries, its store formats, its centers and printed dates.

    `towns` are the towns of our stores of the chain, asked about one by one.
    """
    content: list[dict[str, Any]] = [_image_block(cover)]
    if last is not None:
        content.append(_image_block(last))
        zoomed = zoomed_bottom(last)
        if zoomed is not None:
            content.append(_image_block(zoomed))
    content.append(
        {
            "type": "text",
            "text": f"Título: {title}\nNuestras localidades: {', '.join(towns) or 'ninguna'}",
        }
    )
    text = complete(
        client,
        model,
        SCOPE_SYSTEM,
        [{"role": "user", "content": content}],
        schema=SCOPE_SCHEMA,
        max_tokens=16000,
        effort=effort,
        component="flyer_scope",
        thinking="adaptive",
    )
    return _json(text)


def _money(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value)).quantize(CENT)
    except InvalidOperation:
        return None
    return amount if amount > 0 else None


@dataclass(frozen=True, slots=True)
class Option:
    variant: str | None
    price: Decimal | None
    regular_price: Decimal | None


_PACK_COUNT = re.compile(r"\bpack\s*(\d+)|\b(\d+)\s*(?:unidades|uds?\b|ud\.)", re.IGNORECASE)
#: Printed price over printed size against the printed price per kilo or litre.
_PACK_PRICE_SLACK = Decimal("0.03")


def _price_basis(raw: Mapping[str, Any], options: Sequence[Option]) -> str:
    """Whether the printed price is the one of a kilo, litre or 100 g, or of the item as sold.

    The model reads «El kg sale a 11,98 €» under a 500 g box at 5,99 € as a price per kilo
    (Carrefour's flyers print it under every pack). When the price over the printed size gives
    the printed price per kilo, the price is the pack's. A printed volume is always the
    bottle's: drinks are not sold loose, and the flyer's own price per litre may be wrong
    (Belarossa 75 cl at 3,89 € «El litro sale a 4,19 €»).
    """
    basis = raw.get("price_per") if raw.get("price_per") in PRICE_BASES else "unit"
    size = str(raw.get("size") or "")
    if basis == "unit" or not size:
        return basis
    dimension = "l" if basis in ("l", "100ml") else "kg"
    totals: list[Decimal] = []
    for part in re.split(r"\s+/\s+|\s+o\s+", size):
        quantity, unit, pack = parse_size(part)
        if quantity is None or unit != dimension or not re.search(r"\d", part):
            continue
        counts = {pack} | {
            int(n) for m in _PACK_COUNT.finditer(part) for n in m.groups() if n and int(n) > 1
        }
        totals.extend(quantity * count for count in counts)
    if not totals:
        return basis
    if dimension == "l":
        return "unit"
    unit_price = _money(raw.get("unit_price"))
    if not unit_price:
        return basis
    for option in options:
        price = option.price if option.price is not None else option.regular_price
        if price is None:
            continue
        for total in totals:
            for per in (price / total, price / (total * 10)):
                if abs(per - unit_price) <= unit_price * _PACK_PRICE_SLACK:
                    return "unit"
    return basis


@dataclass(frozen=True, slots=True)
class FlyerOffer:
    """One offer of a page as printed, with the mechanic's numbers checked."""

    product: str
    brand: str | None
    own_brand: bool
    size: str | None
    options: tuple[Option, ...]
    price_per: str
    unit_price: Decimal | None
    covers_range: bool
    mechanic: str
    buy_n: int
    pay_m: int
    percent: Decimal | None
    unit_index: int
    card_price: Decimal | None
    multi_price: Decimal | None
    requires_card: bool
    label: str | None

    @classmethod
    def from_reading(cls, raw: Mapping[str, Any]) -> FlyerOffer:
        options = tuple(
            Option(
                variant=(option.get("variant") or None),
                price=_money(option.get("price")),
                regular_price=_money(option.get("regular_price")),
            )
            for option in raw.get("options") or ()
        )
        percent = raw.get("percent")
        mechanic = raw.get("mechanic") if raw.get("mechanic") in MECHANICS else "other"
        return cls(
            product=str(raw.get("product") or "").strip(),
            brand=(raw.get("brand") or None),
            own_brand=bool(raw.get("own_brand")),
            size=(raw.get("size") or None),
            options=options,
            price_per=_price_basis(raw, options),
            unit_price=_money(raw.get("unit_price")),
            covers_range=bool(raw.get("covers_range")),
            mechanic=str(mechanic),
            buy_n=int(raw.get("buy_n") or 0),
            pay_m=int(raw.get("pay_m") or 0),
            percent=_money(percent) if percent is not None else None,
            unit_index=int(raw.get("unit_index") or 0),
            card_price=_money(raw.get("card_price")),
            multi_price=_money(raw.get("multi_price")),
            requires_card=bool(raw.get("requires_card")),
            label=(raw.get("label") or None),
        )

    @property
    def is_multi_buy(self) -> bool:
        return self.mechanic in ("nxm", "nth_unit")

    def single_price(self, option: Option) -> Decimal | None:
        """What one unit costs without a card or a multi-buy."""
        prices = [p for p in (option.price, option.regular_price) if p is not None]
        if not prices:
            return None
        # A separate reading of a Club badge may repeat its conditional price as the
        # single. It cannot establish a second, cheaper product or a public promotion.
        if self.card_price is not None and prices[0] == self.card_price:
            return next((p for p in prices if p > self.card_price), None)
        if self.is_multi_buy:
            # «When you take two» may come first and the single as the old price.
            return max(prices)
        return prices[0]

    def nxm_agrees(self, single: Decimal) -> bool:
        """Check a known single against the printed average, never infer it by division.

        Some readings put the group total in multi_price instead (e.g. 9.50 for
        three at 4.75 each, paying two). For a 2x1 the total alone would be
        indistinguishable from a duplicated price, so it cannot confirm the single.
        """
        if self.mechanic != "nxm" or self.multi_price is None:
            return True
        if self.multi_price == single:
            return False
        if not 1 <= self.pay_m < self.buy_n:
            # Invalid counts already prevent issuing any multi-buy terms.
            return True
        total = single * self.pay_m
        if self.multi_price > single:
            return self.multi_price == total
        # Allow printed rounding such as 7.49 each for two at 14.95.
        return abs(self.multi_price * self.buy_n - total) <= 2 * CENT * self.buy_n

    def flyer_price(self, option: Option, *, deferred: bool) -> Decimal | None:
        """An offer alone must establish a shelf price before we create a product."""
        single = self.single_price(option)
        if single is not None and not deferred and not self.nxm_agrees(single):
            return None
        return single

    def shelf_confirms_nxm(self, option: Option, shelf_price: Decimal) -> bool:
        """An independently sold pack can settle a conflicting flyer reading."""
        if self.mechanic != "nxm" or self.multi_price is None:
            return False
        single = self.single_price(option)
        return (
            self.price_per == "unit"
            and self.multi_price < shelf_price
            and single is not None
            and not self.nxm_agrees(single)
            and 1 <= self.pay_m < self.buy_n
            and self.nxm_agrees(shelf_price)
        )


@dataclass(frozen=True, slots=True)
class Terms:
    """One promotion row for a product: the `promotion` columns it fills."""

    kind: str
    promo_price: Decimal | None = None
    percent: Decimal | None = None
    buy_n: int | None = None
    pay_m: int | None = None
    requires_loyalty: bool = False


#: Mechanics whose printed price is the regular one: a percentage or a free unit does the rest.
PERCENT_MECHANICS = frozenset({"nxm", "nth_unit", "percent_off", "card_percent"})


def _fits(offer: FlyerOffer, amount: Decimal, shelf_price: Decimal) -> bool:
    """Whether a printed price for one product fits the shelf price.

    A multi-buy or percentage prints the regular price, the shelf price give or take a quarter:
    the shop's own rounding, and a store whose shelf is above the online price (Alcampo's
    Fénix flyer printed 2,99 € for a YOPRO sold online at 2,42 €). The discount applies to the
    shelf price, so the printed one only checks the product. A plain flyer price is at most a
    little above the shelf (the shop already lowered it) and rarely under half of it; outside
    that the match is most likely another size or another product.
    """
    if offer.mechanic in PERCENT_MECHANICS:
        return shelf_price * Decimal("0.75") <= amount <= shelf_price * Decimal("1.25")
    return shelf_price * Decimal("0.45") <= amount <= shelf_price * Decimal("1.1")


def price_scale(
    offer: FlyerOffer, option: Option, *, shelf_price: Decimal, measure_quantity: Decimal | None
) -> Decimal | None:
    """What the printed prices are multiplied by to price one product, or None if none fits.

    1 for a price per unit. A price per kilo, litre or 100 g is multiplied by the product's
    kilos or litres (`measure_quantity`, times ten for 100 g); when that does not fit the shelf
    price but the printed price itself does, the «€/kg» is a misprint over the pack's price
    (Alcampo printed «Malla 500 g (kg 3,98 €) … 1,99 €/kg») and the factor is 1. A product of
    unknown weight cannot be priced from a price per kilo: None.
    """
    single = offer.single_price(option)
    # A card-only reading can match an existing item on the exact printed basis.
    # Never reinterpret a card amount per kg as a pack amount.
    amount = single
    if amount is None and offer.card_price in (option.price, option.regular_price):
        amount = offer.card_price
    if amount is None:
        return None
    if offer.price_per == "unit":
        return Decimal(1) if _fits(offer, amount, shelf_price) else None
    if measure_quantity is None or measure_quantity <= 0:
        return None
    factor = measure_quantity * (10 if offer.price_per in ("100g", "100ml") else 1)
    if _fits(offer, amount * factor, shelf_price):
        return factor
    return Decimal(1) if single is not None and _fits(offer, single, shelf_price) else None


def _variable_weight(offer: FlyerOffer, measure_quantity: Decimal | None) -> bool:
    """A per-kilo percentage on a tray the shop prices whole without its weight."""
    return (
        offer.price_per != "unit"
        and measure_quantity is None
        and offer.mechanic in PERCENT_MECHANICS
    )


def price_agrees(
    offer: FlyerOffer, option: Option, *, shelf_price: Decimal, measure_quantity: Decimal | None
) -> bool:
    """Whether the printed prices fit the product: a guard on the match.

    A percentage on a tray of variable weight cannot be checked by price and applies alike.
    """
    if _variable_weight(offer, measure_quantity) or offer.shelf_confirms_nxm(option, shelf_price):
        return True
    scale = price_scale(offer, option, shelf_price=shelf_price, measure_quantity=measure_quantity)
    return scale is not None


def _times(amount: Decimal | None, scale: Decimal | None) -> Decimal | None:
    if amount is None or scale is None:
        return None
    return (amount * scale).quantize(CENT)


_LATER = re.compile(r"acumul|cheque\s*ahorro|pr[oó]xima\s+compra", re.IGNORECASE)
_NO_STACKING = re.compile(r"\bno\s+acumulables?\b", re.IGNORECASE)
#: «En promociones señalizadas con 2x1 Acumulación: …», «señaladas con 3x2: …».
_LEGEND = re.compile(r"se[ñn]al(?:iz)?ad[ao]s?\s+con\s+([^:.]{1,30})", re.IGNORECASE)


def _label_key(text: str) -> str:
    return "".join(word for word in fold_words(text) if not word.startswith("acumul"))


def saved_for_later(offer: FlyerOffer, notes: str | None = None) -> bool:
    """Whether the offer's saving comes back on a later purchase, not at the till: a coupon
    «para tu próxima compra», or Carrefour's blue «2x1 … Acumula» paid into the ChequeAhorro,
    which the page's legend tells from the red «3x2» it takes off at once."""
    if _LATER.search(_NO_STACKING.sub("", offer.label or "")):
        return True
    if not notes or not offer.label:
        return False
    later, now = set(), set()
    for found in _LEGEND.finditer(notes):
        legend = _NO_STACKING.sub("", found.group(1))
        (later if _LATER.search(legend) else now).add(_label_key(legend))
    key = _label_key(offer.label)
    return bool(key) and key in later and key not in now


def promotion_terms(
    offer: FlyerOffer,
    option: Option,
    *,
    shelf_price: Decimal,
    measure_quantity: Decimal | None,
    card_accumulates: bool = False,
    saved_later: bool = False,
) -> list[Terms]:
    """The promotions an offer makes for one product whose shelf price is `shelf_price`.

    Printed prices are scaled to the product (`price_scale`); a tray of variable weight gets
    only the percentages and multi-buys. A flyer price that is not below the shelf price
    makes nothing: the shelf already charges it. When the flyer says the card's discounts
    are saved as balance (`card_accumulates`, Club Alcampo), a card offer lowers nothing at
    the till and makes nothing; its price without the card still counts. Neither does an
    offer whose saving comes back on a later purchase (`saved_later`, `saved_for_later`).
    """
    scale = price_scale(offer, option, shelf_price=shelf_price, measure_quantity=measure_quantity)
    single = _times(offer.single_price(option), scale)
    card = _times(offer.card_price, scale)
    found: list[Terms] = []
    loyalty = offer.requires_card
    if card_accumulates:
        card = None
    mechanic = offer.mechanic
    if card_accumulates and loyalty and mechanic not in ("price", "card_price", "card_percent"):
        mechanic = "card_accumulate"
    if saved_later:
        card = None
        if mechanic not in ("price", "card_price"):
            mechanic = "card_accumulate"
    match mechanic:
        case "nxm" if 1 <= offer.pay_m < offer.buy_n:
            # A cached shop match may now sell at the advertised effective price.
            if offer.price_per == "unit" and offer.multi_price == shelf_price:
                return []
            if not price_agrees(
                offer, option, shelf_price=shelf_price, measure_quantity=measure_quantity
            ):
                return []
            if offer.flyer_price(option, deferred=False) is None and not offer.shelf_confirms_nxm(
                option, shelf_price
            ):
                return []
            found.append(
                Terms("nxm", buy_n=offer.buy_n, pay_m=offer.pay_m, requires_loyalty=loyalty)
            )
        case "nth_unit" if offer.percent is not None and offer.unit_index >= 2:
            found.append(
                Terms(
                    "second_unit",
                    percent=offer.percent,
                    buy_n=offer.unit_index if offer.unit_index > 2 else None,
                    requires_loyalty=loyalty,
                )
            )
        case "percent_off" if offer.percent is not None:
            found.append(Terms("percent_off", percent=offer.percent, requires_loyalty=loyalty))
        case "card_price" | "card_percent" if not card_accumulates:
            if card is not None and card < shelf_price:
                found.append(Terms("loyalty_price", promo_price=card, requires_loyalty=True))
            elif (
                offer.mechanic == "card_percent"
                and offer.percent is not None
                and (offer.card_price is None or _variable_weight(offer, measure_quantity))
            ):
                found.append(Terms("percent_off", percent=offer.percent, requires_loyalty=True))
        case _:
            pass
    if (
        offer.mechanic in ("price", "card_price", "card_percent")
        and single is not None
        and single < shelf_price
    ):
        found.append(Terms("promo_price", promo_price=single))
    # A card price printed beside a plain price («PVP no socio 8,85 / Club 7,52»).
    if (
        offer.mechanic == "price"
        and card is not None
        and card < min(shelf_price, single or shelf_price)
    ):
        found.append(Terms("loyalty_price", promo_price=card, requires_loyalty=True))
    return found
