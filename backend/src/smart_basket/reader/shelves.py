"""Every product on sale, by the words of its name: where the reader looks for a line."""

from __future__ import annotations

import math
from array import array
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor import rules_es as R
from smart_basket.preprocessor.text import words
from smart_basket.vocabulary.shelf_words import stem

#: The products of a chain the reader sees for a line, and of each article in it.
PER_CHAIN = 8
PER_ARTICLE = 2
#: And of each type: the juices do not hide the oranges of «naranjas para zumo».
PER_SHELF = 5
#: A product that says less of the line than this share of the best one is not shown.
_LEAST_SHARE = 0.45
#: When no product says this much of any of its names, nobody sells what the line asks for.
_LEAST_SAID = 0.4
#: Nor does anybody when the best says less than this: «cortina de ducha» is on no shelf of ours,
#: and the cider La Cortina is not shown as its type. The reader still looks at the products.
_LEAST_FOR_A_SHELF = 0.57
#: How the products vote the type of a line: those that say at least this share of the best one of
#: each name, and the closest ones of all, a tenth each.
_VOTES = 0.9
_VOTERS = 20
#: What it adds to be on the shelf the rules read the line as.
_ON_THEIR_SHELF = 0.25
#: Besides those, the first ones of each chain of the size the line writes or counts: the carafe
#: of five litres after the glass bottles that also say «sin gas».
OF_THE_SIZE = 2
#: A word of the type or of the article counts less than one of the product's own name.
_BESIDE_THE_NAME = 0.7

_PRODUCTS_SQL = text(
    "select p.id, p.chain_id, p.name, p.base_quantity, p.base_unit, p.pack_count, "
    "       p.canonical_id, k.name as article, k.category_id, c.name as shelf, "
    "       k.ordinary, k.particular, min(price.price) as price "
    "from chain_product p "
    "join canonical_product k on k.id = p.canonical_id "
    "join category c on c.id = k.category_id "
    "join chain_product_zone z on z.chain_product_id = p.id and z.is_available "
    "join price_current price on price.chain_product_id = p.id and price.zone_id = z.zone_id "
    "where p.is_active and p.base_quantity > 0 "
    "group by p.id, k.id, c.id order by p.id"
)


@dataclass(frozen=True, slots=True)
class ShelfProduct:
    product_id: int
    chain_id: int
    name: str
    size: str
    canonical_id: int
    article: str
    category_id: int
    shelf: str
    #: 0 the ordinary article, 1 one that says more, 2 another kind than the common one.
    rank: int
    price: Decimal
    unit_price: float
    #: Kilos or litres it brings and of each of its pieces; None for what is sold by the unit.
    net: float | None = None
    each: float | None = None


def _size(quantity: Decimal, unit: str, packs: int | None) -> str:
    shown = f"{quantity.normalize():f}".replace(".", ",")
    return (f"{packs} x " if packs and packs > 1 else "") + f"{shown} {unit}"


def _content(line_words: Iterable[str]) -> list[str]:
    """The stems that say something, in order and without repeats."""
    kept = (stem(w) for w in line_words if w not in R.CONNECTORS and w not in R.FILLERS)
    return list(dict.fromkeys(word for word in kept if word))


def _near(size: float | None, wanted: float, times: float) -> bool:
    return size is not None and wanted / times <= size <= wanted * times


@dataclass(frozen=True, slots=True)
class Look:
    """What there is around a line: the products it may mean and the type most of them are."""

    products: list[ShelfProduct]
    shelf_id: int | None = None


class Shelves:
    """An index of what is on sale by the words of its name, its article and its type."""

    def __init__(self, products: Iterable[ShelfProduct]) -> None:
        self.products = list(products)
        self.by_id = {product.product_id: product for product in self.products}
        self.chain_ids = frozenset(product.chain_id for product in self.products)
        self._own: list[set[str]] = []
        self._named: dict[str, array[int]] = {}
        self._beside: dict[str, array[int]] = {}
        for index, product in enumerate(self.products):
            own = set(_content(words(product.name)))
            self._own.append(own)
            beside = {*_content(words(product.article)), *_content(words(product.shelf))} - own
            for word in own:
                self._named.setdefault(word, array("q")).append(index)
            for word in beside:
                self._beside.setdefault(word, array("q")).append(index)

    def _weight(self, word: str) -> float:
        held = len(self._named.get(word, ())) + len(self._beside.get(word, ()))
        return math.log(1 + len(self.products) / (1 + held))

    def _scores(self, phrase: str) -> dict[int, float]:
        """What share of the phrase each product says, rare words counting more."""
        said = _content(words(phrase))
        weights = {word: self._weight(word) for word in said}
        # A word on no product counts too: «transportín de avión» is not whatever says «avión».
        total = sum(weights.values())
        scores: dict[int, float] = {}
        for word, weight in weights.items():
            for index in self._named.get(word, ()):
                scores[index] = scores.get(index, 0.0) + weight / total
            for index in self._beside.get(word, ()):
                scores[index] = scores.get(index, 0.0) + _BESIDE_THE_NAME * weight / total
        return scores

    def around(
        self,
        phrases: Sequence[str],
        shelf_ids: Collection[int] = (),
        *,
        brand: str | None = None,
        piece: Decimal | None = None,
        size: float | None = None,
    ) -> Look:
        """The products a line may mean, a few of every chain, the closest first, and their type.

        `phrases` are the line and the other names of what it asks for; `shelf_ids`, the types
        the rules read it as, whose products count as said even when no word of theirs is.
        Those of the `brand` go first. Some of about the size of the `piece` counted, or of the
        `size` the line writes, are always there: a shop that prints «33 cl» does not say «lata».
        """
        of_brand = set(_content(words(brand))) if brand else set()

        def fits(product: ShelfProduct) -> bool:
            if size is not None:
                return _near(product.net, size, 1.1) or _near(product.each, size, 1.1)
            return piece is not None and _near(product.each, float(piece), 1.6)

        best: dict[int, float] = {}
        said_by_all: dict[int, float] = {}
        votes: Counter[int] = Counter()
        for phrase in dict.fromkeys(phrases):
            scores = self._scores(phrase)
            votes += self._votes(scores)
            for index, score in scores.items():
                said_by_all[index] = said_by_all.get(index, 0.0) + score / len(phrases)
                if score > best.get(index, 0.0):
                    best[index] = score
        said = max(best.values(), default=0.0)
        if shelf_ids:
            for index, product in enumerate(self.products):
                if product.category_id in shelf_ids:
                    best[index] = best.get(index, 0.0) + _ON_THEIR_SHELF
        if not best or max(best.values()) < _LEAST_SAID:
            return Look([])
        least = _LEAST_SHARE * max(best.values())
        ranked = sorted(
            (index for index, score in best.items() if score >= least),
            key=lambda index: (
                not of_brand <= self._own[index],
                -round(best[index], 1),
                # Of all that say «coca cola», the cans first when the other names say «lata».
                -round(said_by_all.get(index, 0.0), 1),
                self.products[index].rank,
                self.products[index].unit_price,
            ),
        )
        shown: list[ShelfProduct] = []
        of_chain: dict[int, int] = {}
        of_article: dict[tuple[int, int], int] = {}
        of_shelf: dict[tuple[int, int], int] = {}
        for index in ranked:
            product = self.products[index]
            article = (product.chain_id, product.canonical_id)
            shelf = (product.chain_id, product.category_id)
            if of_shelf.get(shelf, 0) >= PER_SHELF:
                continue
            if of_chain.get(product.chain_id, 0) >= PER_CHAIN:
                continue
            if of_article.get(article, 0) >= PER_ARTICLE:
                continue
            of_chain[product.chain_id] = of_chain.get(product.chain_id, 0) + 1
            of_shelf[shelf] = of_shelf.get(shelf, 0) + 1
            of_article[article] = of_article.get(article, 0) + 1
            shown.append(product)
        sized: dict[int, int] = {}
        for index in ranked if size is not None or piece is not None else ():
            product = self.products[index]
            if fits(product) and sized.get(product.chain_id, 0) < OF_THE_SIZE:
                sized[product.chain_id] = sized.get(product.chain_id, 0) + 1
                if product not in shown:
                    shown.append(product)
        for product in shown[:_VOTERS]:
            votes[product.category_id] += 0.1
        return Look(shown, _most_voted(votes, shelf_ids) if said >= _LEAST_FOR_A_SHELF else None)

    def on_shelves(
        self,
        shelf_ids: Collection[int],
        chain_ids: Collection[int],
        phrases: Sequence[str],
        seen: Collection[int],
        *,
        brand: str | None = None,
    ) -> list[ShelfProduct]:
        """What those shops have on some types that has not been shown, the closest names first.

        Another word of the line may have filled the first look: «ladrón» is a cider before it
        is a power strip.
        """
        of_brand = set(_content(words(brand))) if brand else set()
        best: dict[int, float] = {}
        for phrase in dict.fromkeys(phrases):
            for index, score in self._scores(phrase).items():
                best[index] = max(score, best.get(index, 0.0))
        there = [
            index
            for index, product in enumerate(self.products)
            if product.category_id in shelf_ids
            and product.chain_id in chain_ids
            and product.product_id not in seen
            and of_brand <= self._own[index]
        ]
        there.sort(
            key=lambda index: (
                -round(best.get(index, 0.0), 1),
                self.products[index].rank,
                self.products[index].unit_price,
            )
        )
        shown: list[ShelfProduct] = []
        of_chain: Counter[int] = Counter()
        of_article: Counter[tuple[int, int]] = Counter()
        for index in there:
            product = self.products[index]
            article = (product.chain_id, product.canonical_id)
            if of_chain[product.chain_id] < PER_SHELF and of_article[article] < PER_ARTICLE:
                of_chain[product.chain_id] += 1
                of_article[article] += 1
                shown.append(product)
        return shown

    def _votes(self, scores: Mapping[int, float]) -> Counter[int]:
        """The types of the products that say the most of a phrase; together they add its score."""
        votes: Counter[int] = Counter()
        most = max(scores.values(), default=0.0)
        closest = [index for index, score in scores.items() if score >= _VOTES * most]
        for index in closest:
            votes[self.products[index].category_id] += most / len(closest)
        return votes


def _most_voted(votes: Counter[int], hinted: Collection[int]) -> int | None:
    ranked = votes.most_common()
    if not ranked:
        return None
    most = ranked[0][1]
    # The rules decide between types about as voted, not against what the products say.
    return next((s for s, count in ranked if s in hinted and 3 * count >= 2 * most), ranked[0][0])


def load_shelves(session: Session) -> Shelves:
    def rank(ordinary: bool | None, particular: bool) -> int:
        return 2 if particular else 0 if ordinary else 1

    products = []
    for row in session.execute(_PRODUCTS_SQL):
        # The price buys the entire pack. The quantity is that of one of its pieces.
        total = row.base_quantity * max(1, row.pack_count or 1)
        products.append(
            ShelfProduct(
                row.id,
                row.chain_id,
                row.name,
                _size(row.base_quantity, row.base_unit, row.pack_count),
                row.canonical_id,
                row.article,
                row.category_id,
                row.shelf,
                rank(row.ordinary, row.particular),
                row.price,
                float(row.price / total),
                None if row.base_unit == "ud" else float(total),
                None if row.base_unit == "ud" else float(row.base_quantity),
            )
        )
    return Shelves(products)
