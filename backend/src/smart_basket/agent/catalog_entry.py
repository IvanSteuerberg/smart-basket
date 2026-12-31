"""Entry of new products into the curated catalog (decision 0034).

The rule matcher is off since the catalog was regrouped, so a product a crawl brings, or a
flyer item no chain sells online, had no way into a canonical and no list could reach it. The
entry agent places each one: in the canonical of the same item, or in a new canonical in the
leaf a shopper would look in.

A model decides from the most similar canonicals and the leaves they hang from; code guards
check the answer. Similar means sharing the item's rarest words: a canonical whose name the
item's name holds («Mandarina» in «ALCAMPO … Mandarinas IGP barqueta 1 kg»), or whose
products' names hold most of the item's. A canonical outside the offer, a leaf outside it, a
product sold by another unit or at a price far from the canonical's, a new canonical while an
offered one names the item, or a doubt go to a stronger model, told what the first answered
and what stopped it. Every new canonical goes to the stronger model too, shown every canonical
of the leaf it would hang from: a duplicate is the worst error of the catalog. Every product
put in a canonical is checked by a reviewer of its own, asked only whether the product is that
article as the leaf's other canonicals draw the line; a «no» goes to the stronger model. A
wrong merge is as bad as a duplicate, and two cheap opinions that must agree cost far less than
the stronger model on every product. Whatever the stronger model cannot settle stays out of
the catalog and is reported.

Decisions are applied one by one, so two items of one new article (two chains, two sizes)
share the canonical the first created. Every decision is recorded in `catalog_entry` with its
run, which `undo_entry` reverses.
"""

from __future__ import annotations

import json
import logging
import math
import re
import statistics
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent.characteristic_audit import Signature, signatures
from smart_basket.flyers.matcher import fold
from smart_basket.flyers.twins import name_score, name_words
from smart_basket.ingestion.sizes import product_measures, size_text, states_no_size
from smart_basket.llm.answer_book import AnswerBook
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.completion import complete
from smart_basket.matching.characteristic_rules import extract_by_rules
from smart_basket.matching.characteristics import (
    Characteristic,
    FamilySchema,
    Role,
    Schema,
    family_category_id,
    schema_from_db,
)
from smart_basket.matching.comparable import sync_comparable_sizes
from smart_basket.matching.links import name_words as stems
from smart_basket.navigation.service import SILENT_VALUES
from smart_basket.offer_choices import grouped_offers
from smart_basket.preprocessor.text import fold as fold_text

log = logging.getLogger(__name__)

#: Bumped when the agent changes enough that unplaced flyer items are worth another look.
ENTRY_VERSION = 1
#: Canonicals offered to the model, products shown of each, and leaves offered.
CANDIDATES = 16
PRODUCTS_SHOWN = 4
LEAVES = 12
#: Canonicals of the leaf a new canonical or a join would hang from, shown in short (name and
#: two products) to the stronger model and to the reviewer: 99 % of the leaves hold fewer. A
#: leaf's ordinary canonical may carry a long name («Pan tostado tradicional extra crujiente»
#: holds every plain toast) and rank low by name, so the whole leaf is shown, not its top.
SIBLINGS = 100
SIBLING_EXAMPLES = 3
#: How much a percentage the item and a canonical share (or not) moves the canonical in the
#: search, against a name score between 0 and 1.
FIT = 0.3
#: Other offered canonicals the reviewer sees too.
REVIEW_OTHERS = 8
#: How much of the item's name a leaf's name must hold to be offered.
NAME_SCORE = 0.5
#: A canonical whose name shares no word with the item's is offered only when its products'
#: words hold this much of the item's name (a brand alone is not enough).
SHARED = 0.5
#: A product's price per kilo, litre or unit against its canonical's median: beyond this
#: factor either way it is most likely another item, or a size read wrong.
PRICE_SPREAD = Decimal(6)
#: A canonical this run created whose name holds this much of a new item's name is shown to the
#: model again before another one is created next to it.
RUN_OVERLAP = 0.75
#: A product the agent could not place is tried again after this many days, or when its name
#: changes: the catalog grows in between.
RETRY_DAYS = 14
#: Seconds a model call may take (the stronger model thinks for a while).
ENTRY_TIMEOUT_SECONDS = 120.0
#: Items decided in parallel and then applied, one chunk at a time: what a chunk creates is
#: offered to the next, and a cut run keeps what it applied.
CHUNK = 150

ENTRY_SYSTEM = """Eres el catalogador de un comparador de precios de supermercados. El \
catálogo agrupa en fichas los productos de varias cadenas: una ficha es un artículo (qué es y \
su variedad: sabor, receta, corte, dieta como sin gluten o sin lactosa, ecológico); la marca y \
el tamaño cambian dentro de una ficha salvo que su nombre los diga. Las fichas cuelgan de \
hojas (secciones).

Te llega un producto de una cadena que aún no tiene ficha, con las fichas más parecidas del \
catálogo (con algunos de sus productos) y las hojas donde podría ir. Decide:
- "ficha": el producto es el mismo artículo que una de las fichas; da su número en "ficha".
- "nueva": ninguna ficha es ese artículo; da en "hoja" la hoja más concreta de las ofrecidas \
donde lo buscaría un comprador, y en "nombre" el nombre de la ficha nueva: el artículo en \
genérico, al estilo de los nombres de las fichas, sin marca ni tamaño salvo que la marca sea el \
propio producto (Nocilla, Cola Cao), y sin añadir nada que el producto no diga.
- "duda": con lo que ves no se puede saber qué es el producto.

Reglas:
1. Una ficha repetida es el peor error: si una ficha es ese artículo, aunque lo nombre de otra \
forma, la respuesta es "ficha".
2. Meter un producto en la ficha de otro artículo es igual de grave: otra variedad, sabor, \
corte, dieta o público (infantil, bebé, mascotas) es otra ficha; otro formato de venta también \
(lonchas frente a pieza, congelado frente a fresco, monodosis frente a envase) cuando la ficha \
lo distingue. La hoja de cada ficha también dice qué es.
3. El nombre de una ficha puede decir más de lo que agrupa («Pan tostado tradicional extra \
crujiente» con todos los panes tostados normales): júzgala por sus productos.
4. El tamaño no separa fichas, salvo que la ficha lo nombre. Un sello de origen o calidad \
(IGP, DOP, bienestar animal, de temporada) tampoco, salvo que haya una ficha con ese sello; \
ecológico sí separa.
5. "ficha" y "hoja" son números de las listas; pon 0 en el que no uses. "motivo": una o dos \
frases."""

ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["ficha", "nueva", "duda"]},
        "ficha": {"type": "integer"},
        "hoja": {"type": "integer"},
        "nombre": {"type": "string"},
        "motivo": {"type": "string"},
    },
    "required": ["decision", "ficha", "hoja", "nombre", "motivo"],
    "additionalProperties": False,
}

REVIEW_SYSTEM = """Revisas el trabajo de un catalogador de un comparador de precios de \
supermercados. El catálogo agrupa en fichas los productos de varias cadenas: una ficha es un \
artículo (qué es y su variedad: sabor, receta, corte, dieta, público, ecológico, formato de \
venta); la marca y el tamaño cambian dentro de una ficha salvo que su nombre los diga.

Te llega un producto, la ficha donde el catalogador lo ha metido (con algunos de sus \
productos) y las otras fichas de su hoja y otras parecidas, que muestran dónde pone el \
catálogo la frontera entre artículos. Di si el producto es exactamente el artículo de esa \
ficha. Es "no" si dice algo que los productos de la ficha no tienen y que en el catálogo separa \
fichas (otra variedad, sabor, función, público, formato), o si otra ficha lo recoge mejor. \
Juzga las fichas por sus productos más que por su nombre. Un sello de \
origen o calidad (IGP, DOP, bienestar animal) no separa salvo que haya ficha con él. Si es \
el mismo artículo, "si". "motivo": una o dos frases; si es "no", di qué ficha lo recoge mejor \
o qué lo separa."""

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mismo": {"type": "string", "enum": ["si", "no"]},
        "motivo": {"type": "string"},
    },
    "required": ["mismo", "motivo"],
    "additionalProperties": False,
}

LEAF_SYSTEM = """Eres el catalogador de un comparador de precios de supermercados. El catálogo \
agrupa en fichas los productos de varias cadenas: una ficha es un artículo y su variedad, y \
cuelga de una hoja (sección). Te llega un producto de una cadena que aún no tiene ficha y las \
hojas donde podría ir.

Elige la hoja más concreta de las ofrecidas, donde lo buscaría un comprador, y escribe el nombre \
de la ficha nueva: el artículo en genérico, al estilo de los nombres de las fichas, sin marca ni \
tamaño salvo que la marca sea el propio producto (Nocilla, Cola Cao), y sin añadir nada que el \
producto no diga.

- "hoja": el número de la hoja elegida, de las ofrecidas.
- "nombre": el nombre de la ficha nueva.
- "motivo": una o dos frases."""

LEAF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hoja": {"type": "integer"},
        "nombre": {"type": "string"},
        "motivo": {"type": "string"},
    },
    "required": ["hoja", "nombre", "motivo"],
    "additionalProperties": False,
}

VALUES_SYSTEM = """Eres el catalogador de un comparador de precios de supermercados. Te llega un \
producto de una cadena, la hoja donde va y las características que definen su artículo, cada una \
con su lista cerrada de valores. Lee del nombre del producto el valor de cada característica.

Reglas:
1. Responde cada característica con el valor que el nombre diga y copia en la evidencia las \
palabras exactas del nombre que lo dicen.
2. Si el nombre no menciona la característica, responde el valor que va detrás de «sin \
mención =», no las palabras «sin mención».
3. Si el nombre menciona la característica pero no puedes leer su valor, responde "desconocido".
4. Si la característica no se aplica al producto, responde "no_aplica".
5. Si el valor no está en la lista cerrada, responde "nuevo:" seguido del texto leído.
6. El envase (lata, tarro, bolsa) y los packs de unidades iguales no cambian el valor de ninguna \
característica.

Responde {"valores": {"<característica>": ["<valor>", "<evidencia>"]}}."""

#: The guard that lets a new canonical stand next to an offered one only when both models agree.
NAMES_THE_ITEM = "names the item"


@dataclass(frozen=True, slots=True)
class EntryItem:
    """A product without a canonical: `pack_count` units of `quantity` `unit` at `price`.

    `product_id` is the chain product a crawl brought; `flyer_ref` (`flyer:page:position:option`)
    a flyer item no chain sells online, whose product the flyer reader makes once it has a
    canonical."""

    chain: str
    name: str
    quantity: Decimal | None
    unit: str | None
    pack_count: int = 1
    price: Decimal | None = None
    section: str = ""
    product_id: int | None = None
    flyer_ref: str | None = None
    packaging: str | None = None

    @property
    def unit_price(self) -> Decimal | None:
        if self.price is None or not self.quantity or not self.unit:
            return None
        return self.price / (self.quantity * max(self.pack_count, 1))

    def measures(self) -> dict[str, Decimal]:
        """Use exactly the same evidence as the comparable size writer."""
        return product_measures(
            self.quantity,
            self.unit,
            self.pack_count,
            size_text(self.chain, self.name, self.packaging),
            self.packaging,
        )

    @property
    def characteristic_label(self) -> str:
        """Keep an explicit pack count and presentation, but not the outer container.

        The box or bottle describes packaging. Tablets and capsules distinguish articles.
        Use the printed count only when the size parser confirms it for the whole product.
        """
        if self.chain == "elcorteingles" and self.packaging:
            content = self.packaging.rsplit("|", 1)[-1].strip()
            count = re.fullmatch(
                r"([1-9]\d*)\s+(?:unidad(?:es)?|comprimidos?|c[aá]psulas?(?: blandas?)?)",
                content,
                re.I,
            )
            if count and self.measures().get("ud") == int(count[1]):
                return f"{self.name} {content}"
        return self.name

    @property
    def is_bebe_spread(self) -> bool:
        """Bebé is the brand on the 230 g fruit spreads sold by several chains."""
        if self.unit != "kg" or self.quantity != Decimal("0.23"):
            return False
        name = _folded(self.name)
        return bool(
            re.search(r"\bbebe\b", name)
            and re.search(r"\b(?:mermeladas?|untables?|para untar)\b", name)
            and re.search(r"\b(?:0\s*%|sin azucar anadido\b)", name)
            and not re.search(r"\b(?:para (?:el )?bebe|de bebe|infantil|meses)\b", name)
        )


@dataclass(frozen=True, slots=True)
class Member:
    """A product of a canonical, as the model sees it."""

    chain: str
    name: str
    quantity: Decimal | None
    unit: str | None
    pack_count: int
    price: Decimal | None

    @property
    def unit_price(self) -> Decimal | None:
        if self.price is None or not self.quantity or not self.unit:
            return None
        return self.price / (self.quantity * max(self.pack_count, 1))


@dataclass(slots=True)
class Card:
    """A live canonical: its name's words and its products."""

    id: int
    name: str
    category_id: int
    unit: str
    members: list[Member] = field(default_factory=list)
    words: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.words:
            self.words = tuple(name_words(self.name))


@dataclass(frozen=True, slots=True)
class Answer:
    decision: str
    canonical_id: int
    leaf_id: int
    name: str
    reason: str

    @classmethod
    def from_json(cls, raw: str) -> Answer:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise LLMError("catalog entry returned invalid JSON") from exc
        return cls(
            decision=str(data.get("decision") or "duda"),
            canonical_id=int(data.get("ficha") or 0),
            leaf_id=int(data.get("hoja") or 0),
            name=" ".join(str(data.get("nombre") or "").split()),
            reason=" ".join(str(data.get("motivo") or "").split()),
        )

    def summary(self) -> str:
        if self.decision == "ficha":
            return f"ficha {self.canonical_id}"
        if self.decision == "nueva":
            return f"nueva «{self.name}» en la hoja {self.leaf_id}"
        return "duda"


@dataclass(frozen=True, slots=True)
class LeafChoice:
    """The leaf and the canonical name the model chose for an item with a schema."""

    leaf_id: int
    name: str
    reason: str

    @classmethod
    def from_json(cls, raw: str) -> LeafChoice:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise LLMError("catalog entry leaf answer returned invalid JSON") from exc
        try:
            return cls(
                leaf_id=int(data.get("hoja") or 0),
                name=" ".join(str(data.get("nombre") or "").split()),
                reason=" ".join(str(data.get("motivo") or "").split()),
            )
        except (TypeError, ValueError) as exc:
            raise LLMError("catalog entry leaf answer returned invalid JSON") from exc


@dataclass(frozen=True, slots=True)
class Reading:
    """One characteristic as read for an item: a value, `not_applicable` or still `unknown`."""

    characteristic: str
    status: str  # value | not_applicable | unknown
    value: str | None = None
    source: str = "agreed"


@dataclass(frozen=True, slots=True)
class Lookup:
    """An item placed by the values of its leaf instead of by a «same article» judgement."""

    leaf_id: int
    leaf_key: str
    family: FamilySchema
    name: str
    reason: str
    readings: Mapping[str, Reading]
    #: The separating values only: a key -> value key, or `None` for `not_applicable`.
    values: Mapping[str, str | None]
    #: Separating characteristics no value could be read for: the item waits.
    unknown: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Placement:
    """What the agent decided for an item: the answer to apply, or none and why."""

    item: EntryItem
    answer: Answer | None
    model: str
    note: str
    offered: tuple[int, ...] = ()
    leaves: tuple[int, ...] = ()
    lookup: Lookup | None = None


class CatalogIndex:
    """The live canonicals and the leaves, searchable by an item's name."""

    def __init__(
        self,
        cards: Iterable[Card],
        paths: Mapping[int, str],
        leaves: Iterable[int],
        families: Mapping[int, str] | None = None,
        keys: Mapping[int, str] | None = None,
    ):
        self.cards: dict[int, Card] = {}
        self._provisional: set[int] = set()
        self._last_stable = 1_000_000
        self.paths = dict(paths)
        self.leaf_ids = set(leaves)
        #: Leaf id -> its level-2 family key, and leaf id -> its category key.
        self.families = dict(families or {})
        self.category_keys = dict(keys or {})
        self._by_word: dict[str, set[int]] = defaultdict(set)
        #: A canonical's words: its name's and its products', with the canonicals holding each.
        self._text: dict[int, set[str]] = defaultdict(set)
        self._by_text: dict[str, set[int]] = defaultdict(set)
        self._by_leaf: dict[int, set[int]] = defaultdict(set)
        self._by_name: dict[tuple[frozenset[str], tuple[str, ...]], set[int]] = defaultdict(set)
        self._leaf_words = {
            leaf: tuple(name_words(self._leaf_name(leaf))) for leaf in self.leaf_ids
        }
        self._leaf_by_word: dict[str, set[int]] = defaultdict(set)
        for leaf, words in self._leaf_words.items():
            for word in words:
                self._leaf_by_word[word].add(leaf)
        for card in cards:
            self.add(card)

    def _leaf_name(self, leaf: int) -> str:
        return self.paths.get(leaf, "").rsplit(" › ", 1)[-1]

    def family_of(self, leaf_id: int) -> str | None:
        """The level-2 family key of a leaf, when the index knows the taxonomy."""
        return self.families.get(leaf_id)

    def category_key(self, leaf_id: int) -> str:
        """The category key of a leaf (`for_leaf` and `extract_by_rules` read it)."""
        return self.category_keys.get(leaf_id, "")

    def prompt_ids(self, shown: Iterable[int]) -> dict[int, int]:
        """Only newly allocated cards need local numbers in an offline question.

        A rollback consumes database sequence values. Number new cards in display
        order, above the live ids, so the first decision and its extended version
        share labels even when a replay allocated different database ids.
        """
        labels: dict[int, int] = {}
        if self._provisional:
            for cid in shown:
                if cid in self._provisional and cid not in labels:
                    labels[cid] = self._last_stable + len(labels) + 1
        return labels

    def resolve(self, answer: Answer, shown: Sequence[int]) -> Answer:
        """Map only a displayed answer to the current transaction's card."""
        if self._provisional and answer.decision == "ficha":
            labels = self.prompt_ids(shown)
            for cid, label in labels.items():
                if label == answer.canonical_id:
                    return replace(answer, canonical_id=cid)
            if answer.canonical_id in labels:
                raise LLMError("offline answer used an undisclosed database id")
        return answer

    def add(self, card: Card, *, provisional: bool = False) -> None:
        if provisional:
            self._provisional.add(card.id)
        else:
            self._last_stable = max(self._last_stable, card.id)
        self.cards[card.id] = card
        self._by_leaf[card.category_id].add(card.id)
        self._by_name[_name_key(card.name)].add(card.id)
        for word in card.words:
            self._by_word[word].add(card.id)
        self._learn(card.id, card.words)
        for member in card.members:
            self._learn(card.id, name_words(member.name))

    def add_member(self, canonical_id: int, member: Member) -> None:
        self.cards[canonical_id].members.append(member)
        self._learn(canonical_id, name_words(member.name))

    def _learn(self, canonical_id: int, words: Iterable[str]) -> None:
        for word in words:
            self._text[canonical_id].add(word)
            self._by_text[word].add(canonical_id)

    def _weight(self, word: str) -> float:
        """How much a word says: the fewer canonicals use it, the more."""
        return math.log(1 + len(self.cards) / (1 + len(self._by_text.get(word, ()))))

    def _scores(self, query: set[str], canonical_id: int) -> tuple[float, float]:
        """How much of the canonical's name the item's name holds, and how much of the item's
        name the canonical's words (its name's and its products') hold, by the words' weight."""
        name = set(self.cards[canonical_id].words)
        weight = self._weight
        named = math.fsum(weight(word) for word in name)
        held = math.fsum(weight(word) for word in name & query) / named if named else 0.0
        asked = math.fsum(weight(word) for word in query)
        shared = math.fsum(weight(word) for word in self._text[canonical_id] & query)
        return held, shared / asked if asked else 0.0

    def named(self, name: str) -> list[int]:
        """The canonicals of any leaf with that name: the same words and the same numbers
        («Chocolate negro 72 % cacao» is «Chocolate negro 72% cacao»)."""
        return sorted(self._by_name.get(_name_key(name), ()))

    def _fit(self, numbers: set[str], canonical_id: int) -> float:
        """Whether the canonical's percentages agree with the item's: the words leave numbers
        out, and «Chocolate negro 72% cacao» must not tie with its 85 % sibling."""
        named = _numbers(self.cards[canonical_id].name)
        if not named:
            return 0.0
        if not numbers:
            return -0.5
        return 1.0 if named & numbers else -1.0

    def same_name(self, leaf_id: int, name: str) -> int | None:
        """A canonical of that leaf with that name (a new one would break the unique key)."""
        wanted = fold(name)
        for card_id in self._by_leaf.get(leaf_id, ()):
            if fold(self.cards[card_id].name) == wanted:
                return card_id
        return None

    def candidates(self, item: EntryItem) -> list[int]:
        """The canonicals most like the item: those whose name it holds most of, interleaved
        with those whose words hold most of its name."""
        query = set(name_words(item.name))
        numbers = _numbers(item.name)
        pool: set[int] = set()
        for word in query:
            pool |= self._by_text.get(word, set())
        if item.is_bebe_spread:
            pool = {
                cid for cid in pool if self.category_key(self.cards[cid].category_id) == "mermelada"
            }
        if not pool:
            return []
        scored: list[tuple[float, float, int]] = []
        for cid in pool:
            held, shared = self._scores(query, cid)
            if held > 0 or shared >= SHARED:
                fit = FIT * self._fit(numbers, cid)
                scored.append((held + fit, shared + fit, cid))
        # Use the card id to settle ties. Neither set iteration nor database
        # row order should change the prompt between offline passes.
        by_name = [cid for *_s, cid in sorted(scored, key=lambda s: (-s[0], -s[1], s[2]))]
        by_text = [cid for *_s, cid in sorted(scored, key=lambda s: (-s[1], -s[0], s[2]))]
        ranked: list[int] = []
        for pair in zip(by_name, by_text, strict=False):
            for cid in pair:
                if cid not in ranked:
                    ranked.append(cid)
            if len(ranked) >= CANDIDATES:
                break
        return ranked[:CANDIDATES]

    def held(self, item: EntryItem, canonical_id: int) -> float:
        """How much of the canonical's name the item's name holds, by the words' weight."""
        return self._scores(set(name_words(item.name)), canonical_id)[0]

    def siblings(self, item: EntryItem, leaf_id: int) -> list[int]:
        """The canonicals of a leaf, the most like the item first."""
        query = set(name_words(item.name))
        numbers = _numbers(item.name)
        scored = sorted(
            (
                (sum(self._scores(query, cid)) + 2 * FIT * self._fit(numbers, cid), cid)
                for cid in self._by_leaf.get(leaf_id, ())
            ),
            reverse=True,
        )
        return [cid for *_s, cid in scored[:SIBLINGS]]

    def leaves_for(self, item: EntryItem, offered: Sequence[int]) -> list[int]:
        """The leaves of the offered canonicals, then those whose name the item's holds."""
        if item.is_bebe_spread:
            return [leaf for leaf in self.leaf_ids if self.category_key(leaf) == "mermelada"]
        leaves: list[int] = []
        for cid in offered:
            category = self.cards[cid].category_id
            if category not in leaves:
                leaves.append(category)
        words = name_words(f"{item.name} {item.section}")
        pool: set[int] = set()
        for word in set(words):
            pool |= self._leaf_by_word.get(word, set())
        scored = sorted(
            (
                (score, leaf)
                for leaf in pool
                if (score := name_score(self._leaf_words[leaf], words)) >= NAME_SCORE
            ),
            reverse=True,
        )
        for _score, leaf in scored:
            if len(leaves) >= LEAVES:
                break
            if leaf not in leaves:
                leaves.append(leaf)
        return leaves


# -- the model ------------------------------------------------------------------------------


def _amount(value: Decimal | None, unit: str | None, pack_count: int) -> str:
    if not value or not unit:
        return "tamaño no indicado"
    each = f"{value.normalize():f} {unit}"
    return f"{pack_count} x {each}" if pack_count > 1 else each


def _price(value: Decimal | None) -> str:
    return "sin precio" if value is None else f"{value:.2f} €"


def _product(item: EntryItem) -> dict[str, str]:
    product = {
        "cadena": item.chain,
        "nombre": item.name,
        "formato": _amount(item.quantity, item.unit, item.pack_count),
        "precio": _price(item.price),
    }
    if item.packaging and len(item.measures()) > 1:
        product["envase de la cadena"] = item.packaging
    if item.section:
        product["sección de la cadena"] = item.section
    if item.is_bebe_spread:
        product["marca"] = "Bebé"
        if "variedades" in _folded(item.name):
            product["sabor"] = "sin especificar"
    if item.flyer_ref:
        product["origen"] = "folleto (la cadena no lo vende online)"
    return product


def _short(index: CatalogIndex, canonical_id: int, item: EntryItem, label: int) -> str:
    """A canonical in one line: its name and its products most like the item."""
    card = index.cards[canonical_id]
    query = set(name_words(item.name))
    members = sorted(card.members, key=lambda m: len(query & set(name_words(m.name))), reverse=True)
    examples = " / ".join(m.name for m in members[:SIBLING_EXAMPLES])
    return f"ficha {label} «{card.name}»" + (f" (p. ej. {examples})" if examples else "")


def render(
    item: EntryItem,
    index: CatalogIndex,
    offered: Sequence[int],
    leaves: Sequence[int],
    more: Sequence[int] = (),
    leaf_id: int = 0,
) -> str:
    """The decision prompt; `more` are canonicals of leaf `leaf_id` shown in short."""
    lines = ["Producto:", json.dumps(_product(item), ensure_ascii=False), "", "Fichas parecidas:"]
    labels = index.prompt_ids([*offered, *more])
    if not offered:
        lines.append("(ninguna)")
    for cid in offered:
        card = index.cards[cid]
        lines.append(
            f"ficha {labels.get(cid, cid)} «{card.name}» (hoja {card.category_id} "
            f"«{index.paths.get(card.category_id, '')}»)"
        )
        lines.extend(
            f"  · {m.chain} | {m.name} | {_amount(m.quantity, m.unit, m.pack_count)} | "
            f"{_price(m.price)}"
            for m in card.members[:PRODUCTS_SHOWN]
        )
    if more:
        lines += ["", f"Las demás fichas de la hoja {leaf_id} «{index.paths.get(leaf_id, '')}»:"]
        lines.extend(_short(index, cid, item, labels.get(cid, cid)) for cid in more)
    lines += ["", "Hojas:"]
    lines.extend(f"hoja {leaf} «{index.paths.get(leaf, '')}»" for leaf in leaves)
    return "\n".join(lines)


def render_review(item: EntryItem, index: CatalogIndex, chosen: int, others: Sequence[int]) -> str:
    card = index.cards[chosen]
    labels = index.prompt_ids([chosen, *others])
    lines = [
        "Producto:",
        json.dumps(_product(item), ensure_ascii=False),
        "",
        f"Ficha elegida: ficha {labels.get(chosen, chosen)} «{card.name}» "
        f"(hoja «{index.paths.get(card.category_id, '')}»)",
    ]
    lines.extend(
        f"  · {m.chain} | {m.name} | {_amount(m.quantity, m.unit, m.pack_count)} | "
        f"{_price(m.price)}"
        for m in card.members[: PRODUCTS_SHOWN * 2]
    )
    lines += ["", "Otras fichas de su hoja y parecidas:"]
    lines.extend(_short(index, cid, item, labels.get(cid, cid)) for cid in others)
    if not others:
        lines.append("(ninguna)")
    return "\n".join(lines)


def render_leaves(item: EntryItem, index: CatalogIndex, leaves: Sequence[int]) -> str:
    """The leaf prompt: the product and the leaves it could hang from."""
    lines = ["Producto:", json.dumps(_product(item), ensure_ascii=False), "", "Hojas:"]
    lines.extend(f"hoja {leaf} «{index.paths.get(leaf, '')}»" for leaf in leaves)
    return "\n".join(lines)


def render_values(
    item: EntryItem,
    index: CatalogIndex,
    leaf_id: int,
    family: FamilySchema,
    characteristics: Sequence[Characteristic],
) -> str:
    """The values prompt: the product, its leaf and each characteristic's closed list."""
    product = _product(item)
    product["nombre"] = item.characteristic_label
    lines = [
        "Producto:",
        json.dumps(product, ensure_ascii=False),
        "",
        f"Hoja {leaf_id} «{index.paths.get(leaf_id, '')}»:",
        "Características:",
    ]
    for characteristic in characteristics:
        values = ", ".join(f"{value.key} ({value.name})" for value in characteristic.values)
        silent = characteristic.silent if characteristic.silent is not None else "desconocido"
        lines.append(
            f"- {characteristic.key} ({characteristic.name}): {values}. sin mención = {silent}"
        )
    return "\n".join(lines)


def values_schema(characteristics: Sequence[Characteristic]) -> dict[str, Any]:
    """The values answer as a closed object: the leaf's characteristics, each with its evidence."""
    properties = {
        characteristic.key: {"type": "array", "items": {"type": "string"}}
        for characteristic in characteristics
    }
    return {
        "type": "object",
        "properties": {
            "valores": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            }
        },
        "required": ["valores"],
        "additionalProperties": False,
    }


def ask_leaf(client: Any, model: str, prompt: str, *, effort: str) -> LeafChoice:
    return LeafChoice.from_json(
        complete(
            client,
            model,
            LEAF_SYSTEM,
            [{"role": "user", "content": prompt}],
            schema=LEAF_SCHEMA,
            max_tokens=8000,
            effort=effort,
            component="catalog_entry",
            thinking="adaptive",
        )
    )


def ask_values(
    client: Any,
    model: str,
    prompt: str,
    characteristics: Sequence[Characteristic],
    *,
    effort: str,
) -> dict[str, tuple[str, str]]:
    """Read each characteristic's value and the words of the name that state it."""
    raw = complete(
        client,
        model,
        VALUES_SYSTEM,
        [{"role": "user", "content": prompt}],
        schema=values_schema(characteristics),
        max_tokens=8000,
        effort=effort,
        component="catalog_entry",
        thinking="adaptive",
    )
    try:
        data = json.loads(raw)
        values = data["valores"]
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError("catalog entry values answer returned invalid JSON") from exc
    if not isinstance(values, Mapping):
        raise LLMError("catalog entry values answer returned invalid JSON")
    read: dict[str, tuple[str, str]] = {}
    for key, answer in values.items():
        if isinstance(answer, str):
            read[str(key)] = (answer, "")
            continue
        if not isinstance(answer, Sequence) or isinstance(answer, (str, bytes)):
            raise LLMError("catalog entry values answer returned invalid JSON")
        value = str(answer[0]) if answer else ""
        evidence = str(answer[1]) if len(answer) > 1 else ""
        read[str(key)] = (value, evidence)
    return read


@dataclass(frozen=True, slots=True)
class Review:
    same: bool
    reason: str


def ask_review(client: Any, model: str, prompt: str, *, effort: str) -> Review:
    raw = complete(
        client,
        model,
        REVIEW_SYSTEM,
        [{"role": "user", "content": prompt}],
        schema=REVIEW_SCHEMA,
        max_tokens=8000,
        effort=effort,
        component="catalog_entry",
        thinking="adaptive",
    )
    try:
        data = json.loads(raw)
        return Review(data["mismo"] == "si", str(data.get("motivo", "")))
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError("catalog entry review returned invalid JSON") from exc


def ask(client: Any, model: str, prompt: str, *, effort: str) -> Answer:
    return Answer.from_json(
        complete(
            client,
            model,
            ENTRY_SYSTEM,
            [{"role": "user", "content": prompt}],
            schema=ENTRY_SCHEMA,
            max_tokens=8000,
            effort=effort,
            component="catalog_entry",
            thinking="adaptive",
        )
    )


def fits(item: EntryItem, card: Card) -> str | None:
    """Why the item cannot be one of the canonical's products: another unit, or a price per
    unit far from theirs.

    A product whose label states both measures («10 uds. 52 g», «1000 ml 500 g», ADR 0029) is
    compared in the canonical's unit before being rejected for a unit mismatch.
    """
    units = {member.unit for member in card.members if member.unit}
    compare_unit = item.unit
    mine = item.unit_price
    if item.unit and units and item.unit not in units:
        # On ECI the count can appear only on the pack, with a weight supplied separately.
        measures = item.measures()
        shared = next(
            (u for u in sorted(units) if (total := measures.get(u)) is not None and total > 0),
            None,
        )
        if shared is None:
            return f"sold by {item.unit}, the canonical by {'/'.join(sorted(units))}"
        compare_unit = shared
        mine = item.price / measures[shared] if item.price is not None else None
    peers = [
        price
        for member in card.members
        if member.unit == compare_unit and (price := member.unit_price) is not None
    ]
    if mine is not None and peers:
        median = Decimal(statistics.median(peers))
        if median > 0 and not median / PRICE_SPREAD <= mine <= median * PRICE_SPREAD:
            return f"{mine:.2f} €/{compare_unit} against the canonical's {median:.2f}"
    return None


def _spread_problem(item: EntryItem, index: CatalogIndex, leaf: int, name: str) -> str | None:
    """Recheck extra candidates and new names, including on escalation."""
    if not item.is_bebe_spread:
        return None
    title = _folded(name)
    if index.category_key(leaf) != "mermelada" or re.search(r"\b(?:bebe|infantil)\b", title):
        return "Bebé is the brand of the spread"
    if "variedades" in _folded(item.name) and not re.fullmatch(
        r"mermeladas? 0\s*%(?:\W+(?:(?:distintas|varias) )?variedades\W*)?", title
    ):
        return "the 0% jam offer does not specify a variety"
    return None


def check(
    item: EntryItem,
    answer: Answer,
    index: CatalogIndex,
    offered: Sequence[int],
    leaves: Sequence[int],
    *,
    agreed: bool = False,
) -> str | None:
    """Why the answer cannot be applied as it is, or None. `agreed`: both models chose a new
    canonical, so an offered one that names the item does not stop it."""
    if answer.decision == "ficha":
        if answer.canonical_id not in offered:
            return f"canonical {answer.canonical_id} was not offered"
        chosen = index.cards[answer.canonical_id]
        return _spread_problem(item, index, chosen.category_id, chosen.name) or fits(item, chosen)
    if answer.decision == "nueva":
        if answer.leaf_id not in leaves:
            return f"leaf {answer.leaf_id} was not offered"
        if not answer.name or not name_words(answer.name):
            return "no name for the new canonical"
        if problem := _spread_problem(item, index, answer.leaf_id, answer.name):
            return problem
        if not agreed:
            words = set(name_words(item.name))
            numbers = _numbers(item.name)
            for cid in offered:
                card = index.cards[cid]
                if (
                    card.words
                    and set(card.words) <= words
                    and _numbers(card.name) <= numbers
                    and fits(item, card) is None
                ):
                    label = index.prompt_ids(offered).get(cid, cid)
                    return f"canonical {label} «{card.name}» {NAMES_THE_ITEM}"
        return None
    return "the model was in doubt"


#: Canonicals that share every value of an item, offered first to the «same article» judgement.
DUPLICATES_OFFERED = 6

#: Answers of `VALUES_SYSTEM` that are not a value key.
NOT_APPLICABLE_ANSWER = "no_aplica"
UNKNOWN_ANSWER = "desconocido"
#: The label of the silent value in the prompt, which models also answer literally.
UNMENTIONED_ANSWER = "sin mencion"
NEW_VALUE_PREFIX = "nuevo:"


def _folded(text: str) -> str:
    """Lower case, no accents and single spaces, the way names and forms are compared."""
    return " ".join(fold_text(text).split())


def _mentions_any_form(name: str, characteristic: Characteristic) -> bool:
    """Whether the name writes a form of any of the characteristic's values.

    The forms of the characteristic's own silent value are skipped: «Pack 6 latas» writes a form
    of «unidad o pack de unidades iguales», and that states the silence, not a contrary value.
    """
    folded = _folded(name)
    for value in characteristic.values:
        if value.key == characteristic.silent:
            continue
        for form in value.forms:
            written = _folded(form)
            if written and re.search(rf"(?<!\w){re.escape(written)}(?!\w)", folded):
                return True
    return False


def _evidence_in_name(evidence: str, name: str) -> bool:
    """Whether the folded evidence appears in the folded name at word boundaries.

    Whole words only: «al» is not in «natural».
    """
    folded_evidence = _folded(evidence)
    if not folded_evidence:
        return False
    return re.search(rf"(?<!\w){re.escape(folded_evidence)}(?!\w)", _folded(name)) is not None


def _reading(characteristic: Characteristic, name: str, answer: str, evidence: str) -> Reading:
    """Resolve one model answer against the closed list and the words of the name."""
    key = characteristic.key
    answer = answer.strip().lower()
    if answer == NOT_APPLICABLE_ANSWER:
        return Reading(key, "not_applicable")
    if answer == UNKNOWN_ANSWER or not answer or _folded(answer) == UNMENTIONED_ANSWER:
        if characteristic.silent is None or _mentions_any_form(name, characteristic):
            return Reading(key, "unknown")
        return Reading(key, "value", characteristic.silent)
    if answer.startswith(NEW_VALUE_PREFIX) or characteristic.value(answer) is None:
        return Reading(key, "unknown")
    if answer == characteristic.silent:
        # The silent value stands with no evidence only when the name says nothing about it;
        # a form written in the name means the model did not read what is there.
        if evidence and _evidence_in_name(evidence, name):
            return Reading(key, "value", answer)
        if _mentions_any_form(name, characteristic):
            return Reading(key, "unknown")
        return Reading(key, "value", answer)
    if _evidence_in_name(evidence, name):
        return Reading(key, "value", answer)
    return Reading(key, "unknown")


def resolve_readings(
    name: str,
    leaf_key: str,
    family: FamilySchema,
    rules: Mapping[str, Any],
    model_values: Mapping[str, tuple[str, str]],
) -> dict[str, Reading]:
    """Every characteristic that applies to the leaf: the rule's value or the model's reading."""
    readings: dict[str, Reading] = {}
    for characteristic in family.for_leaf(leaf_key):
        rule_value = rules.get(characteristic.key)
        if rule_value is not None:
            readings[characteristic.key] = Reading(
                characteristic.key, "value", rule_value.value, "rule"
            )
            continue
        answer, evidence = model_values.get(characteristic.key, ("", ""))
        readings[characteristic.key] = _reading(characteristic, name, answer, evidence)
    return readings


def separating_values(
    family: FamilySchema, leaf_key: str, readings: Mapping[str, Reading]
) -> tuple[dict[str, str | None], tuple[str, ...]]:
    """The values that define the item's canonical, and the separating ones still unknown."""
    values: dict[str, str | None] = {}
    unknown: list[str] = []
    for characteristic in family.for_leaf(leaf_key):
        if characteristic.role is not Role.SEPARATES:
            continue
        reading = readings[characteristic.key]
        if reading.status == "unknown":
            unknown.append(characteristic.key)
        else:
            values[characteristic.key] = reading.value
    return values, tuple(sorted(unknown))


def _name_key(name: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """A name's words and every number it prints, whatever their order and spacing."""
    numbers = re.findall(r"\d+(?:[.,]\d+)?", name)
    return frozenset(name_words(name)), tuple(sorted(n.replace(",", ".") for n in numbers))


def _numbers(name: str) -> set[str]:
    """The percentages a name prints («72 %», «0,0 %»): a variety, not a size."""
    return set(re.findall(r"\b(\d+(?:[.,]\d+)?)\s*%", name))


def decide(
    client: Any,
    item: EntryItem,
    index: CatalogIndex,
    *,
    model: str,
    escalation_model: str,
    effort: str,
    also: Sequence[int] = (),
) -> Placement:
    """Place one item: the first model's answer when the guards let it through, the stronger
    model's when they do not. `also`: canonicals to offer first (one this run created)."""
    offered = list(also) + [cid for cid in index.candidates(item) if cid not in also]
    offered = offered[:CANDIDATES]
    leaves = index.leaves_for(item, offered)
    if not leaves:
        return Placement(item, None, "", "no canonical or leaf like it")
    choice = ask(client, model, render(item, index, offered, leaves), effort=effort)
    first = index.resolve(choice, offered)
    problem = check(item, first, index, offered, leaves)
    review: Review | None = None
    if problem is None and first.decision == "ficha":
        # A second opinion, asked differently and shown where the leaf draws its lines.
        chosen = index.cards[first.canonical_id]
        others = [c for c in index.siblings(item, chosen.category_id) if c != chosen.id]
        others += [c for c in offered if c != chosen.id and c not in others][:REVIEW_OTHERS]
        review = ask_review(
            client, model, render_review(item, index, chosen.id, others), effort=effort
        )
        if review.same:
            note = f"{first.reason} (review: {review.reason})"
            return Placement(item, first, model, note, tuple(offered), tuple(leaves))
        more_leaf = chosen.category_id
        more = [c for c in others if c not in offered]
        why = (
            f"Otro catalogador respondió {choice.summary()} («{first.reason}») y un revisor "
            f"dice que no es ese artículo: «{review.reason}». Decide tú."
        )
    elif problem is None:
        # A new canonical: the stronger model makes sure its leaf holds no canonical of it.
        more_leaf = first.leaf_id
        more = [c for c in index.siblings(item, first.leaf_id) if c not in offered]
        why = (
            f"Otro catalogador propone {choice.summary()} («{first.reason}»). Una ficha nueva "
            "solo se crea si ninguna de las de arriba, entre ellas las de la hoja "
            f"{first.leaf_id}, es ya este artículo. Decide tú."
        )
    else:
        # Stopped by a guard: the leaf the first model chose, or its canonical's, in full.
        more_leaf = first.leaf_id if first.decision == "nueva" else 0
        if first.decision == "ficha" and first.canonical_id in index.cards:
            more_leaf = index.cards[first.canonical_id].category_id
        more = [c for c in index.siblings(item, more_leaf) if c not in offered]
        why = (
            f"Otro catalogador respondió {choice.summary()} («{first.reason}») y una "
            f"comprobación lo paró: {problem}. Decide tú; si la comprobación se equivoca, dilo "
            "en el motivo."
        )
    shown = offered + more
    prompt = f"{render(item, index, offered, leaves, more, more_leaf)}\n\n{why}"
    second = index.resolve(ask(client, escalation_model, prompt, effort=effort), shown)
    # Two opinions against the offered canonicals let a new one stand next to one whose name
    # the item holds: both models chose a new one, or the reviewer and the stronger model
    # refused the first one's canonical.
    agreed = second.decision == "nueva" and (
        (first.decision == "nueva" and (problem is None or problem.endswith(NAMES_THE_ITEM)))
        or (review is not None and not review.same)
    )
    again = check(item, second, index, shown, leaves, agreed=agreed)
    if again is None:
        stopped = f", stopped: {problem}" if problem else ""
        note = f"{second.reason} (first: {first.summary()}{stopped})"
        return Placement(item, second, escalation_model, note, tuple(shown), tuple(leaves))
    first_said = f"{first.summary()}, {problem}" if problem else first.summary()
    note = f"{model}: {first_said}; {escalation_model}: {second.summary()}, {again}"
    return Placement(item, None, escalation_model, note, tuple(shown), tuple(leaves))


# -- the database ---------------------------------------------------------------------------


def load_index(session: Session) -> CatalogIndex:
    """Every live canonical that holds a product, with its products and their lowest price."""
    categories = session.execute(text("select id, parent_id, name, key, level from category")).all()
    by_id = {row.id: row for row in categories}
    parents = {row.parent_id for row in categories if row.parent_id is not None}
    # A leaf an active consolidation sent to an article type is not offered (decision 0036): a
    # new product goes to the type, with its values, where the leaf's canonicals now are.
    translated = set(
        session.execute(
            text(
                "select l.old_category_id from category_consolidation_leaf l "
                "join category_consolidation k on k.id = l.consolidation_id "
                "and k.undone_at is null"
            )
        ).scalars()
    )
    # Nor are the ones a flyer's own sections left («FOLLETO ALIMENTACIÓN 23/11»): they name a
    # leaflet and not an article, and a new product sent there is lost to every line.
    leaves = [
        row.id
        for row in categories
        if row.id not in parents
        and row.id not in translated
        and not row.key.startswith(("folleto_", "revista_"))
    ]

    def path(category_id: int) -> str:
        names: list[str] = []
        current = by_id.get(category_id)
        while current is not None and len(names) < 4:
            names.append(current.name)
            current = by_id.get(current.parent_id) if current.parent_id else None
        return " › ".join(reversed(names[:3]))

    def family_of(leaf_id: int) -> str | None:
        current = by_id.get(leaf_id)
        while current is not None and current.parent_id is not None:
            current = by_id.get(current.parent_id)
            if current is not None and current.level == 2:
                return current.key
        return None

    cards: dict[int, Card] = {
        row.id: Card(row.id, row.name, row.category_id, row.base_unit)
        for row in session.execute(
            text(
                "select k.id, k.name, k.category_id, k.base_unit from canonical_product k "
                "where k.merged_into is null "
                "and exists (select 1 from chain_product p where p.canonical_id = k.id)"
            )
        )
    }
    rows = session.execute(
        text(
            "select p.canonical_id, c.code, p.name, p.base_quantity, p.base_unit, p.pack_count, "
            "min(pc.price) as price, p.is_active from chain_product p "
            "join chain c on c.id = p.chain_id "
            "left join price_current pc on pc.chain_product_id = p.id "
            "where p.canonical_id is not null "
            "group by p.id, c.code order by p.is_active desc, p.id"
        )
    )
    held: set[int] = set()
    for row in rows:
        card = cards.get(row.canonical_id)
        if card is not None:
            if row.is_active:
                held.add(card.category_id)
            card.members.append(
                Member(
                    row.code,
                    row.name,
                    row.base_quantity,
                    row.base_unit,
                    int(row.pack_count or 1),
                    row.price,
                )
            )
    # Nor is an empty leaf offered next to its namesake that holds the shelf: a new nougat filed
    # under the empty «Turrón» was lost to the line that reads the other one.
    namesakes = {frozenset(stems(by_id[leaf].name)) for leaf in leaves if leaf in held}
    leaves = [
        leaf
        for leaf in leaves
        if leaf in held or frozenset(stems(by_id[leaf].name)) not in namesakes
    ]
    paths = {row.id: path(row.id) for row in categories}
    return CatalogIndex(
        cards.values(),
        paths,
        leaves,
        families={leaf: family for leaf in leaves if (family := family_of(leaf)) is not None},
        keys={row.id: row.key for row in categories},
    )


def load_products(
    session: Session, *, chain: str | None = None, limit: int | None = None, offline: bool = False
) -> list[EntryItem]:
    """Unplaced shelf products, excluding recent decisions and the flyer's own items.

    A batch reserved for the answer book is immediately eligible offline. The paid
    pipeline respects its reservation for the same period as any unresolved item.
    """
    sql = (
        "select p.id, c.code, p.name, p.packaging, p.base_quantity, p.base_unit, p.pack_count, "
        "min(pc.price) as price, coalesce(cc.name, '') as section "
        "from chain_product p join chain c on c.id = p.chain_id "
        "left join chain_category cc on cc.id = p.chain_category_id "
        "left join price_current pc on pc.chain_product_id = p.id "
        "where p.is_active and p.canonical_id is null and p.chain_sku not like 'flyer:%' "
        "and not (p.id = any(cast(:groups as bigint[]))) "
        "and not exists (select 1 from catalog_entry e where e.chain_product_id = p.id "
        "and e.canonical_id is null and e.undone_at is null and e.item_name = p.name "
        + ("and e.model <> 'offline-queue' " if offline else "")
        + f"and e.decided_at > now() - interval '{RETRY_DAYS} days') "
        + ("and c.code = :chain " if chain else "")
        + "group by p.id, c.code, cc.name order by p.id"
        + (" limit :limit" if limit else "")
    )
    items = []
    for row in session.execute(
        text(sql),
        {
            "groups": sorted(grouped_offers(session)),
            **{key: value for key, value in (("chain", chain), ("limit", limit)) if value},
        },
    ):
        size = (row.base_quantity, row.base_unit, int(row.pack_count or 1))
        # A package assumed for a product that states no size says nothing about how its
        # canonical is sold.
        assumed = states_no_size(size, row.code, row.name, row.packaging)
        items.append(
            EntryItem(
                chain=row.code,
                name=row.name,
                quantity=None if assumed else row.base_quantity,
                unit=None if assumed else row.base_unit,
                pack_count=size[2],
                price=row.price,
                section=row.section,
                product_id=row.id,
                packaging=row.packaging,
            )
        )
    return items


def _has_identity(signature: Signature) -> bool:
    """A signature with every value `not_applicable` names no article."""
    return any(value is not None for value in signature.values.values())


def _value_names(
    lookup: Lookup, *, non_ordinary_only: bool = False, silent: bool = False
) -> list[str]:
    """The item's separating values as a shopper reads them, without what its name already says.

    A yes is named by its characteristic («sin gluten»). A value that says nothing (a no, a
    «sin especificar») is left out unless `silent` asks for everything that tells it apart.
    """
    said = f" {_folded(lookup.name)} "
    names: list[str] = []
    for key in sorted(lookup.values):
        value_key = lookup.values[key]
        characteristic = lookup.family.characteristic(key)
        value = (
            None if characteristic is None or value_key is None else characteristic.value(value_key)
        )
        if value is None or (non_ordinary_only and value.ordinary):
            continue
        if value.key in SILENT_VALUES and not silent:
            continue
        if value.key == "si":
            name = characteristic.name
        elif value.key == "no":
            name = f"no {characteristic.name}"
        else:
            name = value.name
        name = " ".join(name.replace("_", " ").lower().split())
        if f" {_folded(name)} " not in said and name not in names:
            names.append(name)
    return names


def _candidate_names(lookup: Lookup) -> list[str]:
    """The names to try for a new canonical, most specific last, without repeats.

    The model's name first; then the name with the non-ordinary values, which is what usually
    tells two articles apart; then with every value that says something, and last with all of
    them, so an article that differs from another only in what it lacks still gets its own name.
    """
    names = [lookup.name]
    for suffix in (
        _value_names(lookup, non_ordinary_only=True),
        _value_names(lookup),
        _value_names(lookup, silent=True),
    ):
        if suffix:
            names.append(f"{lookup.name} ({', '.join(suffix)})")
    return list(dict.fromkeys(names))


def _compatible(signature: Signature, values: Mapping[str, str | None]) -> bool:
    """Whether an incomplete canonical could still be the item.

    Only the characteristics known on both sides are compared; at least one must be known, or
    there is nothing to tell them apart from any other article.
    """
    known = [key for key in values if key in signature.values]
    if not known:
        return False
    return all(values[key] == signature.values[key] for key in known)


def _same_values(signed: Sequence[Signature], lookup: Lookup) -> list[Signature]:
    """The canonicals of the leaf whose complete values are those of the item."""
    return [
        signature
        for signature in signed
        if signature.complete
        and _has_identity(signature)
        and dict(signature.values) == dict(lookup.values)
    ]


def _says_more(signature: Signature, lookup: Lookup) -> bool:
    """Whether a canonical only differs from the item in what the item's name does not say.

    A value read from silence is the most likely one, not a statement: «Miel de azahar» says
    nothing of its origin, and the canonical holds one because another chain printed it.
    """
    silent = {
        characteristic.key: characteristic.silent
        for characteristic in lookup.family.for_leaf(lookup.leaf_key)
    }
    return all(
        value is None or value == silent.get(key) or signature.values.get(key) == value
        for key, value in lookup.values.items()
    )


def _values_note(readings: Mapping[str, Reading]) -> str:
    """What was read, for the record of an item that waits."""
    parts = []
    for key in sorted(readings):
        reading = readings[key]
        if reading.status == "value":
            label = reading.value or ""
        elif reading.status == "not_applicable":
            label = NOT_APPLICABLE_ANSWER
        else:
            label = UNKNOWN_ANSWER
        parts.append(f"{key}={label}")
    return "valores: " + ", ".join(parts)


#: The entry never overwrites a row that already exists, whatever its source: another reader's
#: value is as good as a person's until someone audits it.
_STORE_PRODUCT_CHARACTERISTIC = text(
    "insert into product_characteristic "
    "(chain_product_id, characteristic_id, value_key, status, source, models, schema_version, "
    "entry_run_id) values (:product_id, :characteristic_id, :value_key, :status, :source, "
    ":models, :schema_version, :entry_run_id) "
    "on conflict (chain_product_id, characteristic_id) do nothing"
)


@dataclass(slots=True)
class EntrySummary:
    run_id: uuid.UUID
    items: int = 0
    joined: int = 0
    created: int = 0
    unplaced: int = 0
    errors: list[str] = field(default_factory=list)
    lines: list[dict[str, Any]] = field(default_factory=list)

    def message(self) -> str:
        return (
            f"run {self.run_id}: {self.items} items, {self.joined} into a canonical, "
            f"{self.created} new canonicals, {self.unplaced} unplaced, {len(self.errors)} errors"
        )


class EntryAgent:
    """Decides in parallel and applies one by one, so a new canonical is seen by the next."""

    def __init__(
        self,
        client: Any,
        index: CatalogIndex,
        *,
        model: str,
        escalation_model: str,
        effort: str = "high",
        workers: int = 8,
        run_id: uuid.UUID | None = None,
        schema: Schema | None = None,
    ) -> None:
        self.client = client
        self.index = index
        self.model = model
        self.escalation_model = escalation_model
        self.effort = effort
        self.workers = workers
        self.summary = EntrySummary(run_id or uuid.uuid4())
        self._schema = schema
        self._created: list[int] = []
        #: The comparisons asked ahead for the chunk being placed (`judge_ahead`).
        self._judged: dict[tuple[EntryItem, tuple[int, ...]], Placement] = {}
        #: Leaf -> the signatures of its canonicals, read once; joins and creations update them.
        self._signatures: dict[int, list[Signature]] = {}
        #: Leaf -> canonical -> active products, for the duplicate choice.
        self._active: dict[int, dict[int, int]] = {}
        #: Family -> characteristic key -> (id, schema_version), for storing values.
        self._characteristics: dict[int, dict[str, tuple[int, int]]] = {}
        #: Leaf -> its level-2 family id, looked up once per run.
        self._family_ids: dict[int, int | None] = {}

    def load_schema(self, session: Session) -> None:
        """Read the characteristics schema once; every item of the run is placed with it."""
        if self._schema is None:
            self._schema = schema_from_db(session)

    def _family_schema(self, leaf_id: int) -> FamilySchema | None:
        if self._schema is None:
            return None
        family = self.index.family_of(leaf_id)
        return None if family is None else self._schema.families.get(family)

    def _decide(self, item: EntryItem) -> Placement:
        offered = self.index.candidates(item)
        leaves = self.index.leaves_for(item, offered)
        if not leaves:
            return Placement(item, None, "", "no canonical or leaf like it")
        if self._schema is not None and any(self._family_schema(leaf) for leaf in leaves):
            lookup = self._decide_lookup(item, offered, leaves)
            if lookup is not None:
                return lookup
        return self._compare(item, ())

    def _decide_lookup(
        self, item: EntryItem, offered: Sequence[int], leaves: Sequence[int]
    ) -> Placement | None:
        """The leaf and the values, with one model call each; None means the old path decides."""
        choice = ask_leaf(
            self.client, self.model, render_leaves(item, self.index, leaves), effort=self.effort
        )
        family = self._family_schema(choice.leaf_id)
        if choice.leaf_id not in leaves or family is None or not name_words(choice.name):
            return None
        leaf_key = self.index.category_key(choice.leaf_id)
        characteristics = family.for_leaf(leaf_key)
        if not any(characteristic.role is Role.SEPARATES for characteristic in characteristics):
            return None
        read = ask_values(
            self.client,
            self.model,
            render_values(item, self.index, choice.leaf_id, family, characteristics),
            characteristics,
            effort=self.effort,
        )
        label = item.characteristic_label
        rules = extract_by_rules(label, leaf_key, family)
        readings = resolve_readings(label, leaf_key, family, rules, read)
        values, unknown = separating_values(family, leaf_key, readings)
        return Placement(
            item,
            None,
            self.model,
            choice.reason,
            tuple(offered),
            tuple(leaves),
            lookup=Lookup(
                leaf_id=choice.leaf_id,
                leaf_key=leaf_key,
                family=family,
                name=choice.name,
                reason=choice.reason,
                readings=readings,
                values=values,
                unknown=unknown,
            ),
        )

    def decide_all(self, items: Sequence[EntryItem]) -> list[Placement | None]:
        out: list[Placement | None] = [None] * len(items)
        with ThreadPoolExecutor(max_workers=max(1, self.workers)) as pool:
            futures = {pool.submit(self._decide, item): at for at, item in enumerate(items)}
            for future, at in futures.items():
                try:
                    out[at] = future.result()
                except LLMQuotaError:
                    raise
                except LLMError as exc:
                    self.summary.errors.append(f"{items[at].name}: {exc}")
        return out

    def place(self, session: Session, placement: Placement) -> int | None:
        """Apply one decision; returns the canonical the item is in, or None."""
        self.summary.items += 1
        if placement.lookup is not None:
            return self._place_lookup(session, placement)
        return self._apply(session, placement)

    def _apply(self, session: Session, placement: Placement) -> int | None:
        """Apply an answer of the «same article» agent (families without characteristics)."""
        item = placement.item
        answer = placement.answer
        if answer is not None and answer.decision == "nueva":
            # An item of an article this run already created, or a new canonical named like
            # one the model was not shown: decided again with those first.
            # Every canonical this run created in the same leaf, whatever its name: two
            # products of one new article decided side by side name it differently
            # («Granola proteica de chocolate y avellanas», «… con extra de proteínas»).
            # And every one the search now finds for the item, in any leaf: the two granolas
            # of 11 December went to two leaves.
            found = set(self.index.candidates(item))
            near = [
                cid
                for cid in self._created
                if cid not in placement.offered
                and (
                    self.index.cards[cid].category_id == answer.leaf_id
                    or cid in found
                    or self.index.held(item, cid) >= RUN_OVERLAP
                )
            ]
            near += [
                cid
                for cid in self.index.named(answer.name)
                if cid not in placement.offered and cid not in near
            ]
            if near:
                try:
                    # This is an identity check against the newly available cards.
                    # Restarting leaf selection can return a lookup with no answer,
                    # which would silently record the leaf reason as a rejection.
                    placement = self._compare(item, tuple(near))
                except LLMQuotaError:
                    raise
                except LLMError as exc:
                    self.summary.errors.append(f"{item.name}: {exc}")
                    return None
                answer = placement.answer
        if answer is not None and answer.decision == "nueva":
            # Never two canonicals of one name: the article is the one that exists.
            twin = [cid for cid in self.index.named(answer.name) if cid in self.index.cards]
            if any(self.index.cards[cid].category_id != answer.leaf_id for cid in twin):
                placement = Placement(
                    item,
                    None,
                    placement.model,
                    f"{placement.note} (stopped: canonical {twin[0]} has that name)",
                    placement.offered,
                    placement.leaves,
                )
                answer = None
        if answer is None:
            self.summary.unplaced += 1
            self._record(session, placement, None, created=False)
            self._line(placement, None, created=False)
            return None
        created = False
        if answer.decision == "ficha":
            canonical_id = answer.canonical_id
        else:
            canonical_id = self.index.same_name(answer.leaf_id, answer.name) or 0
            if not canonical_id:
                canonical_id, created = self._create(session, item, answer)
        self._assign(session, placement, canonical_id, created)
        if created:
            self.summary.created += 1
        else:
            self.summary.joined += 1
        self._line(placement, canonical_id, created=created)
        return canonical_id

    def _place_lookup(self, session: Session, placement: Placement) -> int | None:
        """Place an item by the values of its leaf; the models judge what those do not settle."""
        lookup = placement.lookup
        if lookup is None:  # pragma: no cover - guarded by `place`
            return None
        item = placement.item
        signed, active = self._leaf_signatures(session, lookup.leaf_id)
        if item.product_id is not None:
            self._store_values(session, item, lookup)
        if lookup.unknown:
            note = f"waiting: unknown {', '.join(lookup.unknown)}; {_values_note(lookup.readings)}"
            return self._leave(session, placement, note)
        doubtful = self._doubtful(item, lookup, signed)
        if doubtful is not None:
            return self._judge(session, item, doubtful, active)
        matches = _same_values(signed, lookup)

        created = False
        if matches:
            canonical_id = matches[0].canonical_id
        else:
            name, reused, clash = self._name_for(session, lookup)
            if name is None:
                note = f"waiting: name clash {', '.join(str(cid) for cid in clash)}"
                return self._leave(session, placement, note)
            if reused is not None:
                canonical_id = reused
                self._reuse(session, lookup, canonical_id)
            else:
                answer = Answer("nueva", 0, lookup.leaf_id, name, lookup.reason)
                canonical_id, created = self._create(session, item, answer)
                if not created:
                    # In lookup mode a name must never hand back an existing canonical: that
                    # would join the item without checking its signature.
                    raise RuntimeError(
                        f"lookup reused canonical {canonical_id} by name instead of creating"
                    )
                self._remember(lookup, canonical_id)
        if not created:
            card = self.index.cards.get(canonical_id)
            if card is None:
                note = f"{placement.note} (stopped: canonical {canonical_id} not in the index)"
                return self._leave(session, placement, note)
            problem = fits(item, card)
            if problem is not None:
                return self._leave(session, placement, f"{placement.note} (stopped: {problem})")
        self._assign(session, placement, canonical_id, created)
        self._count_active(lookup.leaf_id, canonical_id, item)
        if created:
            self.summary.created += 1
        else:
            self.summary.joined += 1
        self._line(placement, canonical_id, created=created)
        return canonical_id

    def _doubtful(
        self, item: EntryItem, lookup: Lookup, signed: Sequence[Signature]
    ) -> list[Signature] | None:
        """The canonicals the models must compare the item with, or None if its values settle it."""
        matches = _same_values(signed, lookup)
        if not any(value is not None for value in lookup.values.values()):
            # The values carry no identity (all `not_applicable`).
            return matches
        if len(matches) > 1:
            # Several canonicals share every value, so something no characteristic holds tells
            # those apart («Néctar de piña y uva», «… de mango y manzana»).
            return matches
        if matches:
            # Same values, but its name says something the item's does not: «Salmón salvaje de
            # Alaska ahumado» is not the «Salmón ahumado noruego».
            return None if self._named_in(item, matches[0].canonical_id) else matches
        # A no-match is only a new article when no canonical could be the item: neither one
        # whose values are unfinished, nor one the item's name spells out whose values say
        # more than it does («Queso maasdam», read as cow's milk from another product), nor one
        # called the same whose other values say nothing new («Mango», read once as a flavour).
        could_be = [
            signature
            for signature in signed
            if (not signature.complete and _compatible(signature, lookup.values))
            or (_says_more(signature, lookup) and self._named_in(item, signature.canonical_id))
            or self._called(signature, lookup)
        ]
        return could_be or None

    def _called(self, signature: Signature, lookup: Lookup) -> bool:
        """Whether a canonical has the item's very name and no value really sets them apart.

        A difference counts when one side says something its name does not: «barbacoa» does on
        a «Pizza de jamón», «naranja» does not on a «Refresco de naranja».
        """
        card = self.index.cards.get(signature.canonical_id)
        if card is None:
            return False
        own = stems(re.sub(r"\s*\(.*\)$", "", card.name))
        if own != stems(lookup.name):
            return False

        def silent(key: str, value_key: str | None) -> bool:
            if value_key is None or value_key in SILENT_VALUES:
                return True
            characteristic = lookup.family.characteristic(key)
            value = None if characteristic is None else characteristic.value(value_key)
            return value is None or value.ordinary or stems(value.name) <= own

        return all(
            silent(key, value) and silent(key, signature.values[key])
            for key, value in lookup.values.items()
            if key in signature.values and signature.values[key] != value
        )

    def judge_ahead(self, session: Session, placements: Sequence[Placement | None]) -> None:
        """Ask side by side what `place` would otherwise ask one item at a time.

        Placing is sequential, since each item sees the canonicals the ones before it created.
        An answer is only used when those left its candidates as they were here.
        """
        self._judged.clear()
        pending: set[tuple[EntryItem, tuple[int, ...]]] = set()
        for placement in placements:
            if placement is None or placement.lookup is None or placement.lookup.unknown:
                continue
            signed, active = self._leaf_signatures(session, placement.lookup.leaf_id)
            doubtful = self._doubtful(placement.item, placement.lookup, signed)
            if doubtful is not None:
                offered = self._offered(placement.item, doubtful, active)
                pending.add((placement.item, offered))
        with ThreadPoolExecutor(max_workers=max(1, self.workers)) as pool:
            futures = {
                (item, offered): pool.submit(self._compare, item, offered)
                for item, offered in pending
            }
            for key, future in futures.items():
                try:
                    self._judged[key] = future.result()
                except LLMQuotaError:
                    raise
                except LLMError:
                    # `place` asks again and records the failure if there is one.
                    continue

    def _offered(
        self, item: EntryItem, signed: Sequence[Signature], active: Mapping[int, int]
    ) -> tuple[int, ...]:
        """The candidates in the order they are shown: the ones the item's name spells out go
        first, then the ones that hold most."""
        return tuple(
            sorted(
                (signature.canonical_id for signature in signed),
                key=lambda cid: (
                    not self._named_in(item, cid),
                    -self.index.held(item, cid),
                    -active.get(cid, 0),
                    cid,
                ),
            )[:DUPLICATES_OFFERED]
        )

    def _compare(self, item: EntryItem, offered: Sequence[int]) -> Placement:
        return decide(
            self.client,
            item,
            self.index,
            model=self.model,
            escalation_model=self.escalation_model,
            effort=self.effort,
            also=[cid for cid in offered if cid in self.index.cards],
        )

    def _named_in(self, item: EntryItem, canonical_id: int) -> bool:
        """Whether the item's name says every word of the canonical's."""
        card = self.index.cards.get(canonical_id)
        # What stands in brackets only sets apart canonicals of the same name.
        words = stems(re.sub(r"\([^()]*\)", " ", card.name)) if card is not None else frozenset()
        return bool(words) and words <= stems(item.name)

    def _judge(
        self,
        session: Session,
        item: EntryItem,
        signed: Sequence[Signature],
        active: Mapping[int, int],
    ) -> int | None:
        """Let the models compare the item with the canonicals the values alone cannot settle.

        A model failure is recorded and the run goes on with the next item.
        """
        offered = self._offered(item, signed, active)
        try:
            judged = self._judged.get((item, offered)) or self._compare(item, offered)
        except LLMQuotaError:
            raise
        except LLMError as exc:
            self.summary.errors.append(f"{item.name}: {exc}")
            return None
        if offered:
            shared = ", ".join(str(cid) for cid in sorted(offered))
            judged = replace(judged, note=f"{judged.note}; judged against: {shared}")
        return self._apply(session, judged)

    def _leave(self, session: Session, placement: Placement, note: str) -> None:
        """Record an item that waits, and stop: nothing is joined or created for it."""
        stopped = replace(placement, note=note)
        self.summary.unplaced += 1
        self._record(session, stopped, None, created=False)
        self._line(stopped, None, created=False)
        return None

    def _leaf_signatures(
        self, session: Session, leaf_id: int
    ) -> tuple[list[Signature], dict[int, int]]:
        """The leaf's canonical signatures and active product counts, read once and cached."""
        if leaf_id not in self._signatures:
            ids = list(
                session.execute(
                    text(
                        "select id from canonical_product "
                        "where category_id = :leaf and merged_into is null"
                    ),
                    {"leaf": leaf_id},
                ).scalars()
            )
            self._signatures[leaf_id] = signatures(session, canonical_ids=ids) if ids else []
            self._active[leaf_id] = (
                {
                    row.canonical_id: int(row.count)
                    for row in session.execute(
                        text(
                            "select canonical_id, count(*) as count from chain_product "
                            "where canonical_id = any(:ids) and is_active group by canonical_id"
                        ),
                        {"ids": ids},
                    )
                }
                if ids
                else {}
            )
        return self._signatures[leaf_id], self._active[leaf_id]

    def _count_active(self, leaf_id: int, canonical_id: int, item: EntryItem) -> None:
        if item.product_id is not None:
            active = self._active.setdefault(leaf_id, {})
            active[canonical_id] = active.get(canonical_id, 0) + 1

    def _remember(self, lookup: Lookup, canonical_id: int) -> None:
        """Cache the signature of a canonical this run created or reused while empty.

        A canonical with products keeps the signature its products gave it: overwriting it
        would make the next item join a canonical whose values are not the item's.
        """
        signatures_of_leaf = self._signatures.setdefault(lookup.leaf_id, [])
        if self._active.get(lookup.leaf_id, {}).get(canonical_id, 0):
            return
        if any(signature.canonical_id == canonical_id for signature in signatures_of_leaf):
            return
        ordinary = True
        for key, value_key in lookup.values.items():
            if value_key is None:
                continue
            characteristic = lookup.family.characteristic(key)
            value = None if characteristic is None else characteristic.value(value_key)
            if value is None or not value.ordinary:
                ordinary = False
                break
        signatures_of_leaf.append(
            Signature(
                canonical_id=canonical_id,
                leaf_id=lookup.leaf_id,
                values=dict(lookup.values),
                complete=True,
                mixed={},
                unknown=(),
                ordinary=ordinary,
            )
        )
        self._active.setdefault(lookup.leaf_id, {}).setdefault(canonical_id, 0)

    def _name_for(
        self, session: Session, lookup: Lookup
    ) -> tuple[str | None, int | None, list[int]]:
        """Resolve the name of a new canonical.

        Returns the first candidate name that no canonical of the leaf has, or an unmerged
        canonical with that name and no active product to reuse; when every name is taken,
        `(None, None, <the ids that took them>)`.
        """
        clash: list[int] = []
        for name in _candidate_names(lookup):
            rows = session.execute(
                text(
                    "select cp.id, cp.merged_into, "
                    "exists (select 1 from chain_product product "
                    "where product.canonical_id = cp.id and product.is_active) as has_active "
                    "from canonical_product cp "
                    "where cp.category_id = :leaf and cp.name = :name and cp.variant_key = '' "
                    "order by cp.id"
                ),
                {"leaf": lookup.leaf_id, "name": name},
            ).all()
            if not rows:
                return name, None, clash
            # A canonical this run created or already holds a signature for has an identity even
            # when no active product counts yet (a flyer item has no product): never reuse it.
            known = {
                signature.canonical_id for signature in self._signatures.get(lookup.leaf_id, ())
            }
            reusable = [
                row.id
                for row in rows
                if row.merged_into is None
                and not row.has_active
                and row.id not in self._created
                and row.id not in known
            ]
            if reusable:
                return name, int(reusable[0]), clash
            clash.extend(int(row.id) for row in rows)
        return None, None, sorted(set(clash))

    def _reuse(self, session: Session, lookup: Lookup, canonical_id: int) -> None:
        """Take an empty canonical of that name: it takes the item's values."""
        if canonical_id not in self.index.cards:
            row = session.execute(
                text("select name, category_id, base_unit from canonical_product where id = :id"),
                {"id": canonical_id},
            ).one()
            self.index.add(Card(canonical_id, row.name, row.category_id, row.base_unit))
        self._remember(lookup, canonical_id)

    def _store_values(self, session: Session, item: EntryItem, lookup: Lookup) -> None:
        """One row per applicable characteristic; an existing row is never overwritten."""
        family_id = self._family_id(session, lookup.leaf_id)
        if family_id is None:
            return
        rows = []
        for key, reading in lookup.readings.items():
            info = self._characteristic_info(session, family_id).get(key)
            if info is None:
                continue
            characteristic_id, schema_version = info
            rows.append(
                {
                    "product_id": item.product_id,
                    "characteristic_id": characteristic_id,
                    "value_key": reading.value if reading.status == "value" else None,
                    "status": reading.status,
                    "source": reading.source,
                    "models": [self.model],
                    "schema_version": schema_version,
                    "entry_run_id": self.summary.run_id,
                }
            )
        if rows:
            session.execute(_STORE_PRODUCT_CHARACTERISTIC, rows)

    def _family_id(self, session: Session, leaf_id: int) -> int | None:
        """The leaf's level-2 family, looked up once per leaf for the whole run."""
        if leaf_id not in self._family_ids:
            self._family_ids[leaf_id] = family_category_id(session, leaf_id)
        return self._family_ids[leaf_id]

    def _characteristic_info(self, session: Session, family_id: int) -> dict[str, tuple[int, int]]:
        if family_id not in self._characteristics:
            self._characteristics[family_id] = {
                row.key: (int(row.id), int(row.schema_version))
                for row in session.execute(
                    text(
                        "select id, key, schema_version from characteristic "
                        "where family_category_id = :family"
                    ),
                    {"family": family_id},
                )
            }
        return self._characteristics[family_id]

    def _create(self, session: Session, item: EntryItem, answer: Answer) -> tuple[int, bool]:
        """A new canonical, or the one of that leaf and name that holds no product yet (the
        index knows only canonicals with products); a merged one is followed to where it went.
        Returns the canonical and whether it was created."""
        found = session.execute(
            text(
                "select id, merged_into, base_unit from canonical_product "
                "where category_id = :leaf and name = :name and variant_key = ''"
            ),
            {"leaf": answer.leaf_id, "name": answer.name},
        ).first()
        if found is not None:
            canonical_id, merged_into = int(found.id), found.merged_into
            while merged_into is not None:
                canonical_id = int(merged_into)
                merged_into = session.execute(
                    text("select merged_into from canonical_product where id = :id"),
                    {"id": canonical_id},
                ).scalar_one()
            if canonical_id not in self.index.cards:
                row = session.execute(
                    text(
                        "select name, category_id, base_unit from canonical_product where id = :id"
                    ),
                    {"id": canonical_id},
                ).one()
                self.index.add(Card(canonical_id, row.name, row.category_id, row.base_unit))
            return canonical_id, False
        # A first member without a stated measure is one package (ADR 0029).
        # The shelf's default cannot supply a missing weight or volume.
        unit = item.unit or "ud"
        canonical_id = int(
            session.execute(
                text(
                    "insert into canonical_product (category_id, name, variant_key, base_unit) "
                    "values (:leaf, :name, '', :unit) returning id"
                ),
                {"leaf": answer.leaf_id, "name": answer.name, "unit": unit},
            ).scalar_one()
        )
        self.index.add(
            Card(canonical_id, answer.name, answer.leaf_id, unit),
            provisional=isinstance(self.client, AnswerBook),
        )
        self._created.append(canonical_id)
        return canonical_id, True

    def _assign(
        self, session: Session, placement: Placement, canonical_id: int, created: bool
    ) -> None:
        item = placement.item
        quantity, unit, packs = item.quantity, item.unit, item.pack_count
        if item.product_id is not None:
            moved = session.execute(
                text(
                    "update chain_product set canonical_id = :canonical, match_method = 'entry', "
                    "match_confidence = null where id = :id and canonical_id is null"
                ),
                {"canonical": canonical_id, "id": item.product_id},
            ).rowcount
            if moved:
                session.execute(
                    text(
                        "insert into product_match (chain_product_id, canonical_id, method) "
                        "values (:id, :canonical, 'entry')"
                    ),
                    {"id": item.product_id, "canonical": canonical_id},
                )
                if item.unit and item.unit != self.index.cards[canonical_id].unit:
                    # Make the accepted unit usable now, including by the next item in this run.
                    sync_comparable_sizes(session, products=[item.product_id])
                    quantity, unit, packs = session.execute(
                        text(
                            "select base_quantity, base_unit, pack_count from chain_product "
                            "where id = :id"
                        ),
                        {"id": item.product_id},
                    ).one()
        self._record(session, placement, canonical_id, created=created)
        self.index.add_member(
            canonical_id, Member(item.chain, item.name, quantity, unit, packs, item.price)
        )

    def _record(
        self, session: Session, placement: Placement, canonical_id: int | None, *, created: bool
    ) -> None:
        item = placement.item
        session.execute(
            text(
                "insert into catalog_entry (run_id, chain_product_id, flyer_ref, item_name, "
                "canonical_id, created, model, reason) values (:run, :product, :flyer, :name, "
                ":canonical, :created, :model, :reason)"
            ),
            {
                "run": self.summary.run_id,
                "product": item.product_id,
                "flyer": item.flyer_ref,
                "name": item.name,
                "canonical": canonical_id,
                "created": created,
                "model": placement.model,
                "reason": placement.note[:2000],
            },
        )

    def _line(self, placement: Placement, canonical_id: int | None, *, created: bool) -> None:
        item = placement.item
        card = self.index.cards.get(canonical_id or 0)
        self.summary.lines.append(
            {
                "chain": item.chain,
                "item": item.name,
                "product_id": item.product_id,
                "flyer_ref": item.flyer_ref,
                "canonical_id": canonical_id,
                "canonical": card.name if card else None,
                "leaf": self.index.paths.get(card.category_id, "") if card else None,
                "created": created,
                "model": placement.model,
                "note": placement.note,
            }
        )


Sessions = Callable[[], AbstractContextManager[Session]]
DAILY_PRODUCTS = "daily-products.json"


def prepare_daily_entry(
    session: Session,
    book: AnswerBook,
    *,
    model: str,
    escalation_model: str,
    effort: str,
    workers: int,
) -> tuple[int, int]:
    """Collect first questions in a new book without placing even deterministic matches."""
    items = load_products(session)
    if items:
        agent = EntryAgent(
            book,
            load_index(session),
            model=model,
            escalation_model=escalation_model,
            effort=effort,
            workers=workers,
        )
        agent.load_schema(session)
        agent.judge_ahead(session, agent.decide_all(items))
    count = book.write_missing()
    (book.folder / DAILY_PRODUCTS).write_text(
        json.dumps([item.product_id for item in items]), encoding="utf-8"
    )
    return len(items), count


def _entry_batch(
    session: Session, client: Any, *, chain: str | None, limit: int | None
) -> list[EntryItem]:
    """Replay daily books only for their original products still eligible for daily entry."""
    offline = isinstance(client, AnswerBook)
    if offline and (manifest := client.folder / DAILY_PRODUCTS).is_file():
        ids = set(json.loads(manifest.read_text(encoding="utf-8")))
        return [i for i in load_products(session, chain=chain) if i.product_id in ids][:limit]
    return load_products(session, chain=chain, limit=limit, offline=offline)


def run_entry(
    sessions: Sessions,
    client: Any,
    *,
    model: str,
    escalation_model: str,
    effort: str = "high",
    workers: int = 8,
    chain: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    chunk: int = CHUNK,
) -> EntrySummary:
    """Place the products on sale that have no canonical (decision 0034). `chunk`: how many
    are decided before they are placed; with an answer book, all of them, so that the
    questions of one run are those of the next."""
    with sessions() as session:
        index = load_index(session)
        items = _entry_batch(session, client, chain=chain, limit=limit)
        agent = EntryAgent(
            client,
            index,
            model=model,
            escalation_model=escalation_model,
            effort=effort,
            workers=workers,
        )
        # The schema decides which items are placed by lookup; read it once for the whole run.
        agent.load_schema(session)
    for start in range(0, len(items), max(1, chunk)):
        placements = agent.decide_all(items[start : start + max(1, chunk)])
        with sessions() as session:
            agent.judge_ahead(session, placements)
            for placement in placements:
                if placement is not None:
                    agent.place(session, placement)
            if dry_run:
                session.rollback()
        done = start + len(placements)
        log.info("catalog entry: %d of %d, %s", done, len(items), agent.summary.message())
    return agent.summary


def undo_entry(session: Session, run_id: uuid.UUID) -> dict[str, int]:
    """Take a run's products out of the canonicals it gave them, and drop the canonicals it
    created that hold nothing else. A flyer offer it placed is unmatched again: the next flyer
    refresh retires the product it made (its canonical stays, empty, until then)."""
    rows = session.execute(
        text(
            "select id, chain_product_id, flyer_ref, canonical_id, created from catalog_entry "
            "where run_id = :run and undone_at is null"
        ),
        {"run": run_id},
    ).all()
    # Reservations and unresolved decisions never assigned a canonical. A later
    # run may have placed the product while this record remained in the log.
    products = [
        row.chain_product_id
        for row in rows
        if row.chain_product_id is not None and row.canonical_id is not None
    ]
    released = 0
    if products:
        removed = session.execute(
            text(
                "update chain_product p set canonical_id = null, match_method = null, "
                "match_confidence = null from catalog_entry e "
                "where e.run_id = :run and e.undone_at is null and e.chain_product_id = p.id "
                "and p.canonical_id = e.canonical_id and p.match_method = 'entry' "
                "and not exists (select 1 from catalog_entry newer "
                "where newer.chain_product_id = p.id and newer.id > e.id "
                "and newer.canonical_id is not null and newer.undone_at is null) "
                "returning p.id, p.stated_quantity is not null as converted"
            ),
            {"run": run_id},
        ).all()
        released = len(removed)
        if removed:
            session.execute(
                text(
                    "delete from product_match m using catalog_entry e where e.run_id = :run "
                    "and e.undone_at is null and e.chain_product_id = m.chain_product_id "
                    "and m.chain_product_id = any(:ids) and m.canonical_id = e.canonical_id "
                    "and m.method = 'entry'"
                ),
                {"run": run_id, "ids": [row.id for row in removed]},
            )
        if converted := [row.id for row in removed if row.converted]:
            sync_comparable_sizes(session, products=converted)
    # Only the rows this run inserted go: a value that was already there (another reader's or a
    # person's) stays, whatever its source.
    session.execute(
        text("delete from product_characteristic where entry_run_id = :run and source <> 'author'"),
        {"run": run_id},
    )
    for ref in {row.flyer_ref.rsplit(":", 1)[0] for row in rows if row.flyer_ref}:
        flyer_id, page, position = (int(part) for part in ref.split(":"))
        session.execute(
            text(
                "update flyer_offer set status = 'unmatched', choices = '[]' "
                "where flyer_id = :flyer and page = :page and position = :position"
            ),
            {"flyer": flyer_id, "page": page, "position": position},
        )
    session.execute(
        text("update catalog_entry set undone_at = now() where run_id = :run"), {"run": run_id}
    )
    dropped = 0
    for canonical_id in {row.canonical_id for row in rows if row.created}:
        held = session.execute(
            text("select count(*) from chain_product where canonical_id = :id"),
            {"id": canonical_id},
        ).scalar_one()
        if held:
            continue
        try:
            with session.begin_nested():
                session.execute(
                    text("delete from canonical_product where id = :id"), {"id": canonical_id}
                )
        except Exception:  # held by something else (a link, a list): it stays, empty
            log.warning(
                "canonical %s created by run %s stays: still referenced", canonical_id, run_id
            )
            continue
        dropped += 1
    return {"released": released, "dropped": dropped}
