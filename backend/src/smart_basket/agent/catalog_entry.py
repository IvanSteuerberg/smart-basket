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
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.flyers.matcher import fold
from smart_basket.flyers.twins import name_score, name_words
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.claude import complete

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

    @property
    def unit_price(self) -> Decimal | None:
        if self.price is None or not self.quantity or not self.unit:
            return None
        return self.price / (self.quantity * max(self.pack_count, 1))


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
class Placement:
    """What the agent decided for an item: the answer to apply, or none and why."""

    item: EntryItem
    answer: Answer | None
    model: str
    note: str
    offered: tuple[int, ...] = ()
    leaves: tuple[int, ...] = ()


class CatalogIndex:
    """The live canonicals and the leaves, searchable by an item's name."""

    def __init__(self, cards: Iterable[Card], paths: Mapping[int, str], leaves: Iterable[int]):
        self.cards: dict[int, Card] = {}
        self.paths = dict(paths)
        self.leaf_ids = set(leaves)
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

    def add(self, card: Card) -> None:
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
        named = sum(weight(word) for word in name)
        held = sum(weight(word) for word in name & query) / named if named else 0.0
        asked = sum(weight(word) for word in query)
        shared = sum(weight(word) for word in self._text[canonical_id] & query)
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
        if not pool:
            return []
        scored: list[tuple[float, float, int]] = []
        for cid in pool:
            held, shared = self._scores(query, cid)
            if held > 0 or shared >= SHARED:
                fit = FIT * self._fit(numbers, cid)
                scored.append((held + fit, shared + fit, cid))
        by_name = [cid for *_s, cid in sorted(scored, key=lambda s: (s[0], s[1]), reverse=True)]
        by_text = [cid for *_s, cid in sorted(scored, key=lambda s: (s[1], s[0]), reverse=True)]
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
    if item.section:
        product["sección de la cadena"] = item.section
    if item.flyer_ref:
        product["origen"] = "folleto (la cadena no lo vende online)"
    return product


def _short(index: CatalogIndex, canonical_id: int, item: EntryItem) -> str:
    """A canonical in one line: its name and its products most like the item."""
    card = index.cards[canonical_id]
    query = set(name_words(item.name))
    members = sorted(card.members, key=lambda m: len(query & set(name_words(m.name))), reverse=True)
    examples = " / ".join(m.name for m in members[:SIBLING_EXAMPLES])
    return f"ficha {canonical_id} «{card.name}»" + (f" (p. ej. {examples})" if examples else "")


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
    if not offered:
        lines.append("(ninguna)")
    for cid in offered:
        card = index.cards[cid]
        lines.append(
            f"ficha {cid} «{card.name}» (hoja {card.category_id} "
            f"«{index.paths.get(card.category_id, '')}»)"
        )
        lines.extend(
            f"  · {m.chain} | {m.name} | {_amount(m.quantity, m.unit, m.pack_count)} | "
            f"{_price(m.price)}"
            for m in card.members[:PRODUCTS_SHOWN]
        )
    if more:
        lines += ["", f"Las demás fichas de la hoja {leaf_id} «{index.paths.get(leaf_id, '')}»:"]
        lines.extend(_short(index, cid, item) for cid in more)
    lines += ["", "Hojas:"]
    lines.extend(f"hoja {leaf} «{index.paths.get(leaf, '')}»" for leaf in leaves)
    return "\n".join(lines)


def render_review(item: EntryItem, index: CatalogIndex, chosen: int, others: Sequence[int]) -> str:
    card = index.cards[chosen]
    lines = [
        "Producto:",
        json.dumps(_product(item), ensure_ascii=False),
        "",
        f"Ficha elegida: ficha {chosen} «{card.name}» "
        f"(hoja «{index.paths.get(card.category_id, '')}»)",
    ]
    lines.extend(
        f"  · {m.chain} | {m.name} | {_amount(m.quantity, m.unit, m.pack_count)} | "
        f"{_price(m.price)}"
        for m in card.members[: PRODUCTS_SHOWN * 2]
    )
    lines += ["", "Otras fichas de su hoja y parecidas:"]
    lines.extend(_short(index, cid, item) for cid in others)
    if not others:
        lines.append("(ninguna)")
    return "\n".join(lines)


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
    unit far from theirs."""
    units = {member.unit for member in card.members if member.unit}
    if item.unit and units and item.unit not in units:
        return f"sold by {item.unit}, the canonical by {'/'.join(sorted(units))}"
    mine = item.unit_price
    peers = [
        price
        for member in card.members
        if member.unit == item.unit and (price := member.unit_price) is not None
    ]
    if mine is not None and peers:
        median = Decimal(statistics.median(peers))
        if median > 0 and not median / PRICE_SPREAD <= mine <= median * PRICE_SPREAD:
            return f"{mine:.2f} €/{item.unit} against the canonical's {median:.2f}"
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
        return fits(item, index.cards[answer.canonical_id])
    if answer.decision == "nueva":
        if answer.leaf_id not in leaves:
            return f"leaf {answer.leaf_id} was not offered"
        if not answer.name or not name_words(answer.name):
            return "no name for the new canonical"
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
                    return f"canonical {cid} «{card.name}» {NAMES_THE_ITEM}"
        return None
    return "the model was in doubt"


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
    first = ask(client, model, render(item, index, offered, leaves), effort=effort)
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
            f"Otro catalogador respondió {first.summary()} («{first.reason}») y un revisor "
            f"dice que no es ese artículo: «{review.reason}». Decide tú."
        )
    elif problem is None:
        # A new canonical: the stronger model makes sure its leaf holds no canonical of it.
        more_leaf = first.leaf_id
        more = [c for c in index.siblings(item, first.leaf_id) if c not in offered]
        why = (
            f"Otro catalogador propone {first.summary()} («{first.reason}»). Una ficha nueva "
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
            f"Otro catalogador respondió {first.summary()} («{first.reason}») y una "
            f"comprobación lo paró: {problem}. Decide tú; si la comprobación se equivoca, dilo "
            "en el motivo."
        )
    shown = offered + more
    prompt = f"{render(item, index, offered, leaves, more, more_leaf)}\n\n{why}"
    second = ask(client, escalation_model, prompt, effort=effort)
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
    categories = session.execute(text("select id, parent_id, name from category")).all()
    by_id = {row.id: row for row in categories}
    parents = {row.parent_id for row in categories if row.parent_id is not None}

    def path(category_id: int) -> str:
        names: list[str] = []
        current = by_id.get(category_id)
        while current is not None and len(names) < 4:
            names.append(current.name)
            current = by_id.get(current.parent_id) if current.parent_id else None
        return " › ".join(reversed(names[:3]))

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
            "min(pc.price) as price from chain_product p join chain c on c.id = p.chain_id "
            "left join price_current pc on pc.chain_product_id = p.id "
            "where p.canonical_id is not null "
            "group by p.id, c.code order by p.is_active desc, p.id"
        )
    )
    for row in rows:
        card = cards.get(row.canonical_id)
        if card is not None:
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
    paths = {row.id: path(row.id) for row in categories}
    return CatalogIndex(
        cards.values(), paths, (row.id for row in categories if row.id not in parents)
    )


def load_products(
    session: Session, *, chain: str | None = None, limit: int | None = None
) -> list[EntryItem]:
    """The products on sale that have no canonical, but not the flyers' (they get theirs from
    the flyer reader)."""
    sql = (
        "select p.id, c.code, p.name, p.base_quantity, p.base_unit, p.pack_count, "
        "min(pc.price) as price, coalesce(cc.name, '') as section "
        "from chain_product p join chain c on c.id = p.chain_id "
        "left join chain_category cc on cc.id = p.chain_category_id "
        "left join price_current pc on pc.chain_product_id = p.id "
        "where p.is_active and p.canonical_id is null and p.chain_sku not like 'flyer:%' "
        "and not exists (select 1 from catalog_entry e where e.chain_product_id = p.id "
        "and e.canonical_id is null and e.undone_at is null and e.item_name = p.name "
        f"and e.decided_at > now() - interval '{RETRY_DAYS} days') "
        + ("and c.code = :chain " if chain else "")
        + "group by p.id, c.code, cc.name order by p.id"
        + (" limit :limit" if limit else "")
    )
    return [
        EntryItem(
            chain=row.code,
            name=row.name,
            quantity=row.base_quantity,
            unit=row.base_unit,
            pack_count=int(row.pack_count or 1),
            price=row.price,
            section=row.section,
            product_id=row.id,
        )
        for row in session.execute(
            text(sql), {key: value for key, value in (("chain", chain), ("limit", limit)) if value}
        )
    ]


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
    ) -> None:
        self.client = client
        self.index = index
        self.model = model
        self.escalation_model = escalation_model
        self.effort = effort
        self.workers = workers
        self.summary = EntrySummary(run_id or uuid.uuid4())
        self._created: list[int] = []

    def _decide(self, item: EntryItem, also: Sequence[int] = ()) -> Placement:
        return decide(
            self.client,
            item,
            self.index,
            model=self.model,
            escalation_model=self.escalation_model,
            effort=self.effort,
            also=also,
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
        item = placement.item
        self.summary.items += 1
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
                    placement = self._decide(item, also=near)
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
        unit = item.unit or str(
            session.execute(
                text("select coalesce(base_unit, 'ud') from category where id = :id"),
                {"id": answer.leaf_id},
            ).scalar_one()
        )
        canonical_id = int(
            session.execute(
                text(
                    "insert into canonical_product (category_id, name, variant_key, base_unit) "
                    "values (:leaf, :name, '', :unit) returning id"
                ),
                {"leaf": answer.leaf_id, "name": answer.name, "unit": unit},
            ).scalar_one()
        )
        self.index.add(Card(canonical_id, answer.name, answer.leaf_id, unit))
        self._created.append(canonical_id)
        return canonical_id, True

    def _assign(
        self, session: Session, placement: Placement, canonical_id: int, created: bool
    ) -> None:
        item = placement.item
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
        self._record(session, placement, canonical_id, created=created)
        self.index.add_member(
            canonical_id,
            Member(item.chain, item.name, item.quantity, item.unit, item.pack_count, item.price),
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
        items = load_products(session, chain=chain, limit=limit)
    agent = EntryAgent(
        client,
        index,
        model=model,
        escalation_model=escalation_model,
        effort=effort,
        workers=workers,
    )
    for start in range(0, len(items), max(1, chunk)):
        placements = agent.decide_all(items[start : start + max(1, chunk)])
        with sessions() as session:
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
    products = [row.chain_product_id for row in rows if row.chain_product_id is not None]
    released = 0
    if products:
        released = session.execute(
            text(
                "update chain_product set canonical_id = null, match_method = null, "
                "match_confidence = null where id = any(:ids) and match_method = 'entry'"
            ),
            {"ids": products},
        ).rowcount
        session.execute(
            text(
                "delete from product_match where chain_product_id = any(:ids) and method = 'entry'"
            ),
            {"ids": products},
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
