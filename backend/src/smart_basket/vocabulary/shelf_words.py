"""Where the products with a line's words are: the catalog as the dictionary of last resort.

The forms of the taxonomy say where a word leads, and they are written by hand or by an agent:
«romero» led to the dried herbs while every rosemary on sale was filed under other spices, and
«maizena», «cabrales» or «tabasco» led nowhere with dozens of products named so. The names of the
products on sale settle both: a line goes to the shelf that sells what it says when the one its
forms chose sells nothing named like it.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor import rules_es as R
from smart_basket.preprocessor.text import words

#: Words before the line's own that still leave it naming the product («Salsa tabasco», «LA
#: ASTURIANA Queso cabrales»); after one of `_INSIDE` it is a flavour or an ingredient.
_HEAD_WORDS = 4
_INSIDE = frozenset({"de", "del", "con", "sabor", "para", "al", "en", "a", "y", "sin", "tipo"})
#: Products that settle a shelf, and the share of the ones named like the line it must hold.
_LEAST_PRODUCTS = 2
#: The products that must start with a noun for a line to follow it to their shelf.
_LEAST_NOUN = 5
_LEAST_SHARE = 0.3
#: A shelf with some products named like the line gives way to one with many times more.
_REMNANT_TIMES = 5
_CROWD = 8

_PRODUCTS_SQL = text(
    "select p.name, p.chain_id, c.category_id from chain_product p "
    "join canonical_product c on c.id = p.canonical_id "
    "where p.is_active and c.category_id is not null order by p.id"
)
_CATEGORIES_SQL = text("select id, key, name, exact_only from category")
#: What is sold fresh is not replaced by its preserve when it is out of season.
_FRESH_SQL = text(
    "select closure.descendant_id from category_closure closure "
    "join category root on root.id = closure.ancestor_id "
    "where root.key in ('carne', 'fruta_verdura', 'pescado_marisco')"
)
#: Between two nouns, the first is the product: «verduras para sopa» are not a soup.
_LINKS = frozenset({"de", "del", "para"})
_CLOSURE_SQL = text(
    "select descendant_id from category_closure where ancestor_id = any(cast(:ids as bigint[]))"
)


def stem(word: str) -> str:
    """The word without its plural: «limones» and «limón», «tomates» and «tomate» are one."""
    if len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


#: What a shopper puts before the article: «mi champú» is not something called «mi».
_OWNERS = frozenset({"mi", "mis", "tu", "tus", "su", "sus", "un", "una", "unos", "unas", "algo"})


def _said(line_words: Iterable[str]) -> tuple[str, ...]:
    """The stems of the words that say something, in order and without repeats."""
    kept = (
        stem(word)
        for word in line_words
        if word not in R.CONNECTORS
        and word not in _OWNERS
        and any(char.isalpha() for char in word)
        and len(word) > 1
    )
    return tuple(dict.fromkeys(kept))


@dataclass(frozen=True, slots=True)
class Shelf:
    category_id: int
    key: str
    name: str


class ShelfWords:
    """An inverted index of the names on sale: which products carry a word, and their shelf."""

    def __init__(
        self,
        products: Iterable[tuple[str, int, int]],
        categories: Iterable[tuple[int, str, str, bool]],
        fresh: Iterable[int] = (),
    ) -> None:
        self._fresh = frozenset(fresh)
        self._shelves = {
            category_id: Shelf(category_id, key, name)
            for category_id, key, name, exact_only in categories
            if not exact_only
        }
        self._chain = array("q")
        self._category = array("q")
        self._names: list[str] = []
        self._by_word: dict[str, array[int]] = {}
        for index, (name, chain_id, category_id) in enumerate(products):
            self._names.append(name)
            self._chain.append(chain_id)
            self._category.append(category_id)
            for word in {stem(word) for word in words(name)}:
                self._by_word.setdefault(word, array("q")).append(index)

    def __len__(self) -> int:
        return len(self._names)

    def _named(self, said: Sequence[str]) -> set[int]:
        """The products whose name carries every word."""
        lists = [self._by_word.get(word) for word in said]
        if not lists or any(found is None for found in lists):
            return set()
        ordered = sorted((found for found in lists if found is not None), key=len)
        named = set(ordered[0])
        for found in ordered[1:]:
            named.intersection_update(found)
        return named

    def _is_brand(
        self, index: int, said: Sequence[str], brand_of: Callable[[str], str | None]
    ) -> bool:
        """Whether all the line says of the product is its brand."""
        brand = brand_of(self._names[index])
        return brand is not None and set(said) <= {stem(word) for word in words(brand)}

    def _shelf_of_the_noun(self, noun: str, current: Collection[int]) -> Shelf | None:
        """The shelf of the noun the line starts with, when the one it was read as sells none.

        «Pegamento de barra» is glue, not a loaf of «barra»: no loaf is called «pegamento» and
        the products that start with that word share a shelf.
        """
        found = self._by_word.get(noun, ())
        if any(self._category[index] in current for index in found):
            return None
        first: dict[int, int] = {}
        for index in found:
            name = words(self._names[index])
            if name and stem(name[0]) == noun:
                first[self._category[index]] = first.get(self._category[index], 0) + 1
        best = max(first, key=lambda key: (first[key], -key), default=None)
        if best is None or first[best] < _LEAST_NOUN or 2 * first[best] < sum(first.values()):
            return None
        return self._shelves.get(best)

    def _says_it_together(self, index: int, said: Sequence[str]) -> bool:
        """Whether the name has the line's words one after another, links aside.

        «Pan de ajo» is not the «pan rallado con ajo».
        """
        name = [stem(word) for word in words(self._names[index]) if word not in R.CONNECTORS]
        size = len(said)
        return any(tuple(name[at : at + size]) == tuple(said) for at in range(len(name)))

    def _is_head(self, index: int, said: Sequence[str], noun: str | None = None) -> bool:
        """Whether the line's words name the product itself and not a flavour of it.

        With a `noun`, it is the one that must come first.
        """
        for position, word in enumerate(words(self._names[index])):
            if stem(word) in said:
                return noun is None or stem(word) == noun
            if position + 1 >= _HEAD_WORDS or word in _INSIDE:
                return False
        return False

    def sells(self, line_words: Iterable[str], current: Collection[int]) -> bool:
        """Whether something on the `current` shelves is called what the line says.

        «Manzanas golden» leaves the rules a word they do not know, but the shelf of the apples
        does: there is nothing in the line to interpret.
        """
        line_words = tuple(line_words)
        named = [i for i in self._named(_said(line_words)) if self._category[i] in current]
        # «Pimientos rojos y verdes» are two things, though a shop has a bag with both.
        return len(named) >= (_LEAST_PRODUCTS if "y" in line_words else 1)

    def knows(self, word: str) -> bool:
        """Whether some product on sale carries the word."""
        return stem(word) in self._by_word

    def shelf_for(
        self,
        line_words: Iterable[str],
        current: Collection[int],
        *,
        explained: bool = False,
        brand_of: Callable[[str], str | None] = lambda name: None,
    ) -> Shelf | None:
        """The shelf that sells what the line says when the `current` one does not.

        `current` are the categories the line can already buy from, their descendants included;
        empty for a line nothing explained. A line that is word by word a form of its category
        (`explained`: «leche de avena») only leaves it for a crowded shelf. The name of a brand
        is not the product where the line already has a meaning: «gallo» is a fish and «pato» a
        bird, whatever the pasta and the toilet cleaner are called. None keeps the line where
        it is.
        """
        line_words = tuple(line_words)
        said = _said(line_words)
        if current and "y" in line_words:
            # «Peras y naranjas» are two things, and not a purée of both.
            return None
        if current and not explained and len(said) > 1:
            named_first = self._shelf_of_the_noun(said[0], current)
            if named_first is not None:
                return named_first
        named = self._named(said)
        if not named:
            return None
        noun = said[0] if len(said) > 1 and not _LINKS.isdisjoint(line_words[1:]) else None
        heads: dict[int, set[int]] = {}
        for index in named:
            if explained and not self._says_it_together(index, said):
                continue
            if self._is_head(index, said, noun) and not (
                current and self._is_brand(index, said, brand_of)
            ):
                heads.setdefault(self._category[index], set()).add(index)
        here = sum(len(found) for key, found in heads.items() if key in current)
        total = sum(len(found) for found in heads.values())
        best = max(heads, key=lambda key: (len(heads[key]), -key), default=None)
        if best is None or best in current or best not in self._shelves:
            return None
        if len(said) == 1 and not self._fresh.isdisjoint(current) and best not in self._fresh:
            # «Melocotones» in winter are not on sale: they are not the ones in syrup.
            return None
        found = heads[best]
        if len(found) < _LEAST_PRODUCTS or len(found) < _LEAST_SHARE * total:
            return None
        if (here or explained) and len(found) < max(_CROWD, _REMNANT_TIMES * here):
            return None
        return self._shelves[best]


def build_shelf_words(session: Session) -> ShelfWords:
    """The index of the products on sale today."""
    return ShelfWords(
        ((row.name, row.chain_id, row.category_id) for row in session.execute(_PRODUCTS_SQL)),
        (tuple(row) for row in session.execute(_CATEGORIES_SQL)),
        session.execute(_FRESH_SQL).scalars(),
    )


def with_descendants(session: Session, category_ids: Collection[int]) -> frozenset[int]:
    """The categories and everything below them."""
    if not category_ids:
        return frozenset()
    return frozenset(session.execute(_CLOSURE_SQL, {"ids": sorted(category_ids)}).scalars())
