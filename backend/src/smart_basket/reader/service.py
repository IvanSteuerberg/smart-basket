"""Reads the lines of a list and has their articles judged while the shopper looks at it.

`read` answers as soon as the model says what each line asks for; the marks of the products come
later, from threads of this process, and the plan waits for them (`wait_for`). Everything is
kept, so a line somebody already wrote costs nothing and is there at once.
"""

from __future__ import annotations

import contextvars
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace

from sqlalchemy.orm import Session

from smart_basket.llm.base import LLMError, LLMProvider
from smart_basket.reader import store
from smart_basket.reader.reading import (
    CLOSE,
    EXPECTED,
    LINE_PROMPT_VERSION,
    MARKS_VERSION,
    OTHER,
    VERSION,
    Article,
    about_to_buy,
    agreed,
    as_labelled,
    check,
    judge,
    names_a_thing,
    of_the_brand,
    off_the_shelf,
    read_lines,
    settled,
    told_by_labels,
    without_the_unasked,
)
from smart_basket.reader.shelves import ShelfProduct, Shelves

logger = logging.getLogger(__name__)

#: Lines sent in one call: more calls at once answer sooner than one long answer.
LINES_PER_CALL = 5
#: Products judged in one call.
PRODUCTS_PER_CALL = 45
#: The second look goes to the shelf most of what serves the line is on, and to those with at
#: least a third as much.
_SHARE_OF_A_SHELF = 3
_POLL_SECONDS = 0.25
#: Times what is about to be bought is looked at: the second, for what replaces the returned.
_CHECKS = 2
#: How long a list waits for the lines whose words no shop says well: only what they buy, if
#: anything, tells their type.
_RARE_SECONDS = 20

#: The articles being judged, and the calls to the model of all of them.
_articles = ThreadPoolExecutor(16, thread_name_prefix="reader")
_calls = ThreadPoolExecutor(24, thread_name_prefix="reader-call")

Sessions = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class ReadArticle:
    """An article of a line and the shelf where most of what is called so stands."""

    line: int
    article: Article
    shelf_id: int | None


class ShelfReader:
    """The two models, the shelves and the sessions the background threads open."""

    def __init__(
        self,
        lines_model: LLMProvider,
        judge_model: LLMProvider,
        shelves: Shelves,
        sessions: Sessions,
        model: str,
    ) -> None:
        self._lines_model = lines_model
        self._judge_model = judge_model
        self._shelves = shelves
        self._sessions = sessions
        self._line_version = f"{model}/{LINE_PROMPT_VERSION}"
        self._marks_version = f"{self._line_version}/{MARKS_VERSION}"

    def read(
        self,
        lines: Sequence[str],
        shelves_of: Callable[[str], Collection[int]] = lambda text: (),
        known_as: Callable[[str], str | None] = lambda text: None,
        is_general: Callable[[str], bool] = lambda text: False,
    ) -> list[ReadArticle]:
        """The articles of every line, in order; their products are judged in the background.

        `shelves_of` gives the types the rules read an article as, and `known_as` what the
        catalog calls a word of the line. A general word of the catalog («fruta») is never too
        open to buy, whatever the model says: `is_general` tells which are.

        Raises `LLMError` when the model cannot be asked, and nothing is kept of the lines it did
        not answer.
        """
        with self._sessions() as session:
            known = store.saved_lines(session, lines, self._line_version)
        missing = {
            number: line
            for number, line in enumerate(lines, 1)
            if store.line_key(line) not in known
        }
        if missing:
            hints = {n: hint for n, line in missing.items() if (hint := known_as(line))}
            fresh = self._ask(missing, hints)
            with self._sessions() as session:
                for number, articles in fresh.items():
                    store.save_line(session, lines[number - 1], articles, self._line_version)
                    known[store.line_key(lines[number - 1])] = articles
        found = []
        for index, line in enumerate(lines):
            articles = known.get(store.line_key(line)) or [Article(index, line, "", ())]
            # «Platos y vasos»: what is said of both would make plates of the cups.
            both = len(articles) > 1 and len({article.means for article in articles}) == 1
            for article in articles:
                if both:
                    article = replace(article, means="")
                # One article is the line itself, in the shopper's own words.
                text = line
                if len(articles) > 1:
                    text = _own_text(article, line)
                found.append((index, replace(article, line=index, text=text), article.text))
        with self._sessions() as session:
            bought = store.bought_shelves(
                session, [article.text for _, article, _ in found], self._marks_version
            )
        read, rare = [], []
        for index, article, bare in found:
            shelf = None
            if article.is_open and (is_general(bare) or names_a_thing(article)):
                article = replace(article, is_open=False)
            if not article.is_open:
                hinted = frozenset(shelves_of(bare))
                around = self._shelves.around(
                    _without_the_amount(article, [bare, *article.names]),
                    hinted,
                    brand=article.brand,
                    piece=article.piece or None,
                    size=_size_written(article, article.text),
                )
                # What it buys says its type better than the words, once it is known.
                shelf = bought.get(store.line_key(article.text), around.shelf_id)
                self._start(article, around.products)
                if shelf is None and around.products:
                    rare.append(article.text)
            read.append(ReadArticle(index, article, shelf))
        if not rare:
            return read
        with self._sessions() as session:
            wait_for(session, rare, _RARE_SECONDS)
            bought = store.bought_shelves(session, rare, self._marks_version)
        return [
            replace(found, shelf_id=bought.get(store.line_key(found.article.text)))
            if found.shelf_id is None and not found.article.is_open
            else found
            for found in read
        ]

    def note_shown(self, shown: Mapping[str, str | None]) -> None:
        """Keeps the type shown for each article, at once.

        In the transaction of who asks, a caller that then waits for the marks would hold the
        very row they are written on, and wait until its time ran out.
        """
        with self._sessions() as session:
            store.note_shown(session, shown)

    def _ask(self, lines: Mapping[int, str], hints: Mapping[int, str]) -> dict[int, list[Article]]:
        """The articles of each line; the lines an answer skips are asked about once more.

        «Fuet, dos» was one of three lines skipped of a list, and one fuet was bought.
        """
        read = self._ask_once(lines, hints)
        skipped = {number: line for number, line in lines.items() if number not in read}
        if skipped:
            logger.warning("the reader skipped %d of %d lines", len(skipped), len(lines))
            try:
                read |= self._ask_once(skipped, hints)
            except LLMError as exc:
                logger.warning("the reader could not ask again: %s", exc)
        return read

    def _ask_once(
        self, lines: Mapping[int, str], hints: Mapping[int, str]
    ) -> dict[int, list[Article]]:
        numbers = sorted(lines)
        groups = [
            numbers[at : at + LINES_PER_CALL] for at in range(0, len(numbers), LINES_PER_CALL)
        ]
        tasks = [
            _calls.submit(
                contextvars.copy_context().run,
                read_lines,
                self._lines_model,
                {number: lines[number] for number in group},
                hints,
            )
            for group in groups
        ]
        read: dict[int, list[Article]] = {}
        for task in tasks:
            for article in task.result():
                read.setdefault(article.line, []).append(article)
        return read

    def _start(self, article: Article, around: Sequence[ShelfProduct]) -> None:
        with self._sessions() as session:
            claimed = store.open_article(session, article.text, article, self._marks_version)
        if claimed is not None:
            _articles.submit(contextvars.copy_context().run, self._judge, claimed, article, around)

    def _marks(self, article: Article, products: Sequence[ShelfProduct]) -> dict[int, int]:
        # Whole articles side by side, so the same thing gets the same mark in every shop.
        ordered = sorted(products, key=lambda p: (p.shelf, p.article, p.name))
        tasks = [
            _calls.submit(
                contextvars.copy_context().run,
                judge,
                self._judge_model,
                article.text,
                article.means,
                ordered[at : at + PRODUCTS_PER_CALL],
                counts=article.unit != "ud" or (article.quantity or 0) > 1,
            )
            for at in range(0, len(ordered), PRODUCTS_PER_CALL)
        ]
        return {product_id: mark for task in tasks for product_id, mark in task.result().items()}

    def _look_again(
        self, article: Article, around: Sequence[ShelfProduct], marks: Mapping[int, int]
    ) -> list[ShelfProduct]:
        """More of the shelves where some shops had it, for the shops that seem not to have it."""
        served, found = set(), Counter[int]()
        for product in around:
            if marks.get(product.product_id, OTHER) in (EXPECTED, VERSION):
                served.add(product.chain_id)
                found[product.category_id] += 1
        if not found:
            return []
        most = found.most_common(1)[0][1]
        return self._shelves.on_shelves(
            {shelf for shelf, count in found.items() if _SHARE_OF_A_SHELF * count >= most},
            self._shelves.chain_ids - served,
            _without_the_amount(article, [article.text, *article.names]),
            {product.product_id for product in around},
            brand=article.brand,
        )

    def _checked(
        self, article: Article, marks: Mapping[int, int], around: Sequence[ShelfProduct]
    ) -> dict[int, int]:
        """The marks once what each shop would sell has been looked at side by side.

        What takes the place of a product sent back is looked at too, next to those that stayed.
        """
        kept, seen = dict(marks), set[int]()
        for _ in range(_CHECKS):
            buying = about_to_buy(kept, around)
            if len(buying) < 2 or all(product.product_id in seen for product in buying):
                break
            try:
                found = check(self._judge_model, article.text, article.means, buying)
            except LLMError as exc:
                logger.warning("the reader could not check what it buys: %s", exc)
                break
            kept = _sent_back(kept, found - seen, around)
            seen.update(product.product_id for product in buying)
        return kept

    def _judge(self, article_id: int, article: Article, around: Sequence[ShelfProduct]) -> None:
        marks: dict[int, int] | None = {}
        try:
            marks = self._marks(article, around)
            article = replace(article, musts=told_by_labels(article, marks, around))
            marks = as_labelled(marks, article.musts, around)
            marks = of_the_brand(marks, article.brand, around)
            if more := self._look_again(article, around, marks):
                try:
                    marks |= self._marks(article, more)
                    around = [*around, *more]
                except LLMError as exc:
                    logger.warning("the reader could not look again: %s", exc)
            marks = agreed(
                settled(of_the_brand(marks, article.brand, around)), article.text, around
            )
            asked = (article.text, article.means, *article.names)
            marks = off_the_shelf(without_the_unasked(marks, asked, around), around)
            marks = as_labelled(marks, article.musts, around)
            marks = self._checked(article, marks, around)
        except LLMError as exc:
            logger.warning("the reader could not judge a line: %s", exc)
            marks = None
        except Exception:
            logger.exception("the reader failed on a line")
            marks = None
        with self._sessions() as session:
            store.save_marks(session, article_id, marks, article.musts)


def _sent_back(
    marks: Mapping[int, int], returned: Collection[int], around: Sequence[ShelfProduct]
) -> dict[int, int]:
    """The marks without the returned products, shop by shop.

    A shop is never left with nothing: its last product stays as the closest thing, and the
    shopper is told so. What would be replaced by something twice as dear stays as it was: a
    brioche bun is a smaller slip than paying double for eight buns.
    """
    kept = {**marks, **dict.fromkeys(returned, OTHER)}
    shops: dict[int, list[ShelfProduct]] = {}
    for product in around:
        shops.setdefault(product.chain_id, []).append(product)
    for products in shops.values():
        sent = [product for product in products if product.product_id in returned]
        if not sent:
            continue
        left = about_to_buy(kept, products)
        if left:
            cheapest = min(product.price for product in left)
            kept |= {p.product_id: marks[p.product_id] for p in sent if cheapest > 2 * p.price}
        elif all(kept.get(product.product_id, OTHER) == OTHER for product in products):
            kept |= {product.product_id: CLOSE for product in sent}
    return kept


#: «3 kg», when it says how much to buy.
_MEASURED = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(kilos?|kgs?|gramos?|grs?|g|litros?|lt?s?|ml|cl)\b\.?", re.IGNORECASE
)


def _without_the_amount(article: Article, phrases: Sequence[str]) -> list[str]:
    """The names to look for: «azúcar 3 kg» is not the nappies of babies of three kilos."""
    if article.unit == "ud":
        return list(phrases)
    return [_MEASURED.sub(" ", phrase).strip() or phrase for phrase in phrases]


def _size_written(article: Article, line: str) -> float | None:
    """The kilos or litres the line writes: two carafes of «5 l x2» are of five, and not of ten."""
    if article.unit == "ud" or (found := _MEASURED.search(line)) is None:
        return None
    unit = found[2].lower()
    small = 1000 if unit[0] == "g" or unit == "ml" else 100 if unit == "cl" else 1
    return float(found[1].replace(",", ".")) / small or None


def _own_text(article: Article, line: str) -> str:
    """What the list shows for one of the several articles of a line, with its amount."""
    text = article.text
    if store.line_key(text) == store.line_key(line) and article.names:
        text = article.names[0]
    if article.quantity in (None, 1) or any(char.isdigit() for char in text):
        return text
    # «Pepinos» and «pepinos 2» are read apart: only one of them counts pieces.
    amount = f"{article.quantity:f}"
    return f"{text} {amount}" if article.unit == "ud" else f"{text} {amount} {article.unit}"


def wait_for(session: Session, lines: Iterable[str], seconds: float) -> None:
    """Holds until the lines being judged are ready, `seconds` at most."""
    asked = list(lines)
    limit = time.monotonic() + seconds
    while asked and store.pending(session, asked) and time.monotonic() < limit:
        time.sleep(_POLL_SECONDS)
