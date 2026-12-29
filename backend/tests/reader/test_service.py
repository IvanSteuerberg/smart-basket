"""Reading a list against the database: what is kept, what is asked again and what is bought."""

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.llm import LLMError
from smart_basket.reader import store
from smart_basket.reader.reading import CLOSE, EXPECTED, OTHER, Article, Must
from smart_basket.reader.service import ShelfReader, _sent_back, wait_for
from smart_basket.reader.shelves import ShelfProduct, load_shelves

from .test_reading import raw

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


class Lines:
    """Reads each line as itself, and counts what it is asked."""

    name = "lines"

    def __init__(self, error=None):
        self.asked, self.error = [], error

    def generate_json(self, system, user, schema):
        self.asked.append(user)
        if self.error:
            raise self.error
        numbered = (line.split(". ", 1) for line in user.splitlines())
        return {"articles": [raw(int(number), said, names=[said]) for number, said in numbered]}


class Judge:
    """Wants what says «bueno», would take «regular» and turns down the rest."""

    name = "judge"

    def __init__(self, error=None, returned=()):
        self.asked, self.error = [], error
        self.checked, self.returned = [], list(returned)

    def generate_json(self, system, user, schema):
        if "returned" in schema["properties"]:
            self.checked.append(user)
            return {"returned": self.returned}
        self.asked.append(user)
        if self.error:
            raise self.error
        rows = user.split("PRODUCTOS:\n")[1].splitlines()
        mark = {True: "A", False: "N"}
        return {
            "marks": " ".join(
                f"{number}{'C' if 'regular' in name else mark['bueno' in name]}"
                for number, name in (row.split(". ", 1) for row in rows)
            )
        }


@pytest.fixture
def sessions() -> Iterator[object]:
    command.upgrade(alembic_config(URL), "head")
    engine = create_engine(URL)

    @contextmanager
    def scope() -> Iterator[Session]:
        with Session(engine) as session:
            yield session
            session.commit()

    def clean(session: Session) -> None:
        session.execute(text("truncate line_reading, article_reading restart identity cascade"))
        session.execute(text("truncate chain, category, brand restart identity cascade"))

    with scope() as session:
        clean(session)
        chain, zone = session.execute(
            text(
                "with c as (insert into chain (code, name) values ('una', 'Una') returning id) "
                "insert into zone (chain_id, code, name, kind) select id, 'z', 'Z', 'chain' from c "
                "returning chain_id, id"
            )
        ).one()
        category = session.execute(
            text(
                "insert into category (key, name, level) values ('gofio', 'Gofio', 1) returning id"
            )
        ).scalar_one()
        for name in ("Gofio bueno", "Gofio regular", "Gofio malo"):
            canonical = session.execute(
                text(
                    "insert into canonical_product (name, category_id, base_unit) "
                    "values (:name, :category, 'kg') returning id"
                ),
                {"name": name, "category": category},
            ).scalar_one()
            product = session.execute(
                text(
                    "insert into chain_product (chain_id, chain_sku, name, canonical_id, "
                    "base_quantity, base_unit, match_method, is_active) "
                    "values (:chain, :name, :name, :canonical, 1, 'kg', 'rule', true) returning id"
                ),
                {"chain": chain, "name": name, "canonical": canonical},
            ).scalar_one()
            for sql in (
                "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
                "values (:product, :zone, true)",
                "insert into price_current (chain_product_id, zone_id, price, valid_from) "
                "values (:product, :zone, 2, current_date)",
            ):
                session.execute(text(sql), {"product": product, "zone": zone})
    yield scope
    with scope() as session:
        clean(session)
    engine.dispose()


def reader_of(sessions, lines, judge, model="fake") -> ShelfReader:
    with sessions() as session:
        return ShelfReader(lines, judge, load_shelves(session), sessions, model)


def marks_of(sessions, line):
    with sessions() as session:
        wait_for(session, [line], 5)
        # The marks of another model serve until the new ones arrive, and are not waited for.
        for _ in range(100):
            waiting = session.execute(
                text(
                    "select 1 from article_reading where words = :words and not failed "
                    "and judged_at < asked_at"
                ),
                {"words": store.line_key(line)},
            ).first()
            if waiting is None:
                break
            time.sleep(0.05)
        found = store.marks_for(session, [line]).get(store.line_key(line))
        if found is None:
            return None
        names = dict(session.execute(text("select id, name from chain_product")).all())
        return {names[product_id]: mark for product_id, mark in found.by_product.items()}


@pytest.mark.parametrize(
    ("quantity", "unit", "packs", "size", "net", "each", "price_per_unit"),
    [
        ("0.33", "l", 12, "12 x 0,33 l", 3.96, 0.33, 10.80 / 3.96),
        ("0.052", "kg", 3, "3 x 0,052 kg", 0.156, 0.052, 10.80 / 0.156),
        ("10", "ud", 2, "2 x 10 ud", None, None, 10.80 / 20),
        ("0.4", "kg", 1, "0,4 kg", 0.4, 0.4, 27.0),
    ],
)
def test_the_price_buys_the_whole_pack(
    sessions, quantity, unit, packs, size, net, each, price_per_unit
):
    with sessions() as session:
        session.execute(
            text("update chain_product set base_quantity = :q, base_unit = :unit, pack_count = :n"),
            {"q": Decimal(quantity), "unit": unit, "n": packs},
        )
        session.execute(text("update price_current set price = 10.80"))
        product = load_shelves(session).products[0]
    assert (product.size, product.net, product.each) == (size, net, each)
    assert product.unit_price == pytest.approx(price_per_unit)
    assert product.price == Decimal("10.80")


def test_the_products_of_a_line_are_marked_and_kept(sessions) -> None:
    lines, judge = Lines(), Judge()
    reader = reader_of(sessions, lines, judge)

    (read,) = reader.read(["Gofio"])

    assert read.line == 0
    assert read.shelf_id is not None
    assert marks_of(sessions, "gofio") == {
        "Gofio bueno": EXPECTED,
        "Gofio regular": CLOSE,
        "Gofio malo": OTHER,
    }
    # The same words, however they are written, are not asked again.
    reader.read(["GOFIO  "])
    assert (len(lines.asked), len(judge.asked)) == (1, 1)


def test_what_a_label_has_to_say_is_kept_with_the_marks(sessions) -> None:
    class Demanding(Lines):
        def generate_json(self, system, user, schema):
            must = {"says": "sin trigo", "labels": ["sin trigo", "solo maiz"]}
            none = {"says": "de los de antes", "labels": ["de los de antes"]}
            answer = super().generate_json(system, user, schema)
            return {
                "articles": [{**article, "musts": [must, none]} for article in answer["articles"]]
            }

    reader_of(sessions, Demanding(), Judge()).read(["gofio"])

    marks = marks_of(sessions, "gofio")
    assert marks is not None
    assert EXPECTED not in marks.values()
    assert CLOSE in marks.values()
    with sessions() as session:
        assert store.marks_for(session, ["gofio"])["gofio"].musts == (
            Must("sin trigo", ("sin trigo", "solo maiz")),
        )


def test_what_a_line_buys_says_its_type_the_next_time(sessions) -> None:
    class Nothing(Judge):
        def generate_json(self, system, user, schema):
            return {"marks": "1N 2N 3N"}

    reader = reader_of(sessions, Lines(), Judge())
    (first,) = reader.read(["gofio"])
    marks_of(sessions, "gofio")
    assert reader.read(["gofio"])[0].shelf_id == first.shelf_id

    # Nothing on sale serves this one, so it is shown as nothing the shops have.
    reader = reader_of(sessions, Lines(), Nothing(), model="otro")
    reader.read(["gofio"])
    marks_of(sessions, "gofio")
    assert reader.read(["gofio"])[0].shelf_id is None


def test_a_marks_change_reuses_the_line_and_refreshes_once(sessions) -> None:
    lines, judge = Lines(), Judge()
    reader = reader_of(sessions, lines, judge)
    reader.read(["gofio"])
    assert marks_of(sessions, "gofio")
    with sessions() as session:
        # The previous reader used the line's version for the judgments too.
        session.execute(text("update article_reading set model = (select model from line_reading)"))
        session.execute(text("update article_mark set mark = 0"))

    reader.read(["Gofio"])
    assert marks_of(sessions, "gofio")["Gofio bueno"] == EXPECTED
    reader.read(["GOFIO"])
    assert (len(lines.asked), len(judge.asked)) == (1, 2)


@pytest.mark.parametrize("failed", [True, False])
def test_an_interrupted_refresh_keeps_old_marks_and_retries_after_the_timeout(
    sessions, failed
) -> None:
    article = Article(0, "gofio", "", ("gofio",))
    with sessions() as session:
        pid = session.execute(text("select min(id) from chain_product")).scalar_one()
        first = store.open_article(session, "gofio", article, "old")
        store.save_marks(session, first, {pid: EXPECTED})
        session.execute(text("update article_reading set judged_at = now() - interval '1 hour'"))
        assert store.open_article(session, "gofio", article, "new") == first
        if failed:
            store.save_marks(session, first, None)
        assert store.marks_for(session, ["gofio"])["gofio"].by_product == {pid: EXPECTED}
        assert store.open_article(session, "gofio", article, "new") is None
        session.execute(text("update article_reading set asked_at = now() - interval '11 minutes'"))
        assert store.open_article(session, "gofio", article, "new") == first
        store.save_marks(session, first, {pid: CLOSE})
        assert store.marks_for(session, ["gofio"])["gofio"].by_product == {pid: CLOSE}
        assert store.open_article(session, "gofio", article, "new") is None


def test_another_model_reads_everything_again(sessions) -> None:
    reader_of(sessions, Lines(), Judge()).read(["gofio"])
    marks_of(sessions, "gofio")
    lines, judge = Lines(), Judge()

    reader_of(sessions, lines, judge, model="otro").read(["gofio"])
    marks_of(sessions, "gofio")

    assert len(lines.asked) == 1


def test_a_reading_that_fails_leaves_the_line_to_the_rules(sessions) -> None:
    reader_of(sessions, Lines(), Judge(LLMError("caído"))).read(["gofio"])

    assert marks_of(sessions, "gofio") is None

    # The next time the line is asked for, it is judged again.
    reader_of(sessions, Lines(), Judge()).read(["gofio"])
    assert marks_of(sessions, "gofio") is not None


def test_a_model_that_does_not_answer_is_heard_by_who_asks(sessions) -> None:
    with pytest.raises(LLMError):
        reader_of(sessions, Lines(LLMError("caído")), Judge()).read(["gofio"])


def test_an_article_keeps_the_type_it_was_shown_as(sessions) -> None:
    reader_of(sessions, Lines(), Judge()).read(["gofio"])
    marks_of(sessions, "gofio")

    with sessions() as session:
        store.note_shown(session, {"Gofio": "gofio"})
        found = store.marks_for(session, ["gofio"])["gofio"]
        used = session.execute(text("select uses from article_reading")).scalar_one()

    assert (found.category_key, used, found.piece) == ("gofio", 2, None)
    assert Decimal(len(found.wanted)) == 2


def test_who_waits_for_the_marks_does_not_hold_the_row_they_are_written_on(sessions) -> None:
    reader = reader_of(sessions, Lines(), Judge())
    reader.read(["gofio"])
    marks_of(sessions, "gofio")

    with sessions() as waiting:
        waiting.execute(text("select 1"))
        reader.note_shown({"gofio": "gofio"})
        with sessions() as other:
            other.execute(text("set local lock_timeout = '1s'"))
            other.execute(text("update article_reading set judged_at = now()"))


def test_a_general_word_is_judged_even_when_the_model_finds_it_too_open(sessions) -> None:
    class Open(Lines):
        def generate_json(self, system, user, schema):
            answer = super().generate_json(system, user, schema)
            return {
                "articles": [{**said, "open": True, "names": []} for said in answer["articles"]]
            }

    left = reader_of(sessions, Open(), Judge()).read(["gofio"])
    bought = reader_of(sessions, Open(), Judge()).read(["gofio"], is_general=lambda text: True)

    assert [read.article.is_open for read in left + bought] == [True, False]
    assert marks_of(sessions, "gofio") is not None


def test_the_reader_looks_again_where_others_had_it(sessions) -> None:
    with sessions() as session:
        other = session.execute(
            text("insert into chain (code, name) values ('dos', 'Dos') returning id")
        ).scalar_one()
        zone = session.execute(
            text(
                "insert into zone (chain_id, code, name, kind) "
                "values (:chain, 'z2', 'Z', 'chain') returning id"
            ),
            {"chain": other},
        ).scalar_one()
        category, canonical = session.execute(
            text("select category_id, id from canonical_product where name = 'Gofio bueno'")
        ).one()
        assert category
        product = session.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, canonical_id, "
                "base_quantity, base_unit, match_method, is_active) "
                "values (:chain, 's', 'Harina tostada', :canonical, 1, 'kg', 'rule', true) "
                "returning id"
            ),
            {"chain": other, "canonical": canonical},
        ).scalar_one()
        for sql in (
            "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
            "values (:product, :zone, true)",
            "insert into price_current (chain_product_id, zone_id, price, valid_from) "
            "values (:product, :zone, 2, current_date)",
        ):
            session.execute(text(sql), {"product": product, "zone": zone})
    judge = Judge()
    reader = reader_of(sessions, Lines(), judge)
    around = [p for p in reader._shelves.products if p.name != "Harina tostada"]
    good = next(p for p in around if p.name == "Gofio bueno")

    more = reader._look_again(Article(1, "gofio", "", ()), around, {good.product_id: EXPECTED})

    assert [p.name for p in more] == ["Harina tostada"]
    # Nothing good anywhere: there is no shelf to go back to.
    assert reader._look_again(Article(1, "gofio", "", ()), around, {}) == []


def test_what_is_about_to_be_bought_is_looked_at_side_by_side(sessions) -> None:
    """The slip goes back, and what takes its place is looked at too."""
    judge = Judge(returned=[{"number": 1, "product": "Cola", "why": "no es gaseosa"}])
    reader = reader_of(sessions, Lines(), judge)
    shelf = next(iter(reader._shelves.products))
    around = [
        replace(shelf, product_id=number, name=name, chain_id=chain, unit_price=price)
        for number, name, chain, price in (
            (1, "Cola", 1, 0.1),
            (2, "Gaseosa", 1, 0.2),
            (3, "Gaseosa", 2, 0.2),
            (4, "Gaseosa", 3, 0.2),
        )
    ]
    marks = dict.fromkeys(range(1, 5), EXPECTED)

    kept = reader._checked(Article(1, "gaseosa", "", ()), marks, around)

    assert kept == {1: OTHER, 2: EXPECTED, 3: EXPECTED, 4: EXPECTED}
    # The second look has the same ones without the cola, and all have been seen.
    assert len(judge.checked) == 1


def test_the_lines_an_answer_skips_are_asked_about_again(sessions) -> None:
    """«Fuet, dos» was skipped once, and one fuet was bought."""

    class Forgetful(Lines):
        def generate_json(self, system, user, schema):
            answer = super().generate_json(system, user, schema)
            return {
                "articles": [a for a in answer["articles"] if a["line"] == 1 or len(self.asked) > 1]
            }

    lines = Forgetful()

    read = reader_of(sessions, lines, Judge()).read(["gofio", "harina"])

    assert [found.article.names for found in read] == [("gofio",), ("harina",)]
    assert lines.asked == ["1. gofio\n2. harina", "2. harina"]
    assert None not in (marks_of(sessions, "gofio"), marks_of(sessions, "harina"))


def test_what_was_judged_by_its_bare_words_is_judged_again_once_it_is_read(sessions) -> None:
    bare, known = Article(0, "gofio", "", ()), Article(0, "gofio", "Harina tostada.", ("gofio",))
    with sessions() as session:
        first = store.open_article(session, "gofio", bare, "fake")
        store.save_marks(session, first, {})
        assert store.open_article(session, "gofio", bare, "fake") is None
        assert store.open_article(session, "gofio", known, "fake") == first
        assert store.open_article(session, "gofio", known, "fake") is None


def test_a_product_sent_back_neither_empties_a_shop_nor_doubles_its_price() -> None:
    def item(number, chain, price):
        return ShelfProduct(
            product_id=number,
            chain_id=chain,
            name=f"P{number}",
            size="1 ud",
            canonical_id=number,
            article=f"P{number}",
            category_id=1,
            shelf="S",
            rank=0,
            price=Decimal(price),
            unit_price=float(price),
        )

    around = [
        item(1, 1, "1.00"),
        item(2, 1, "1.10"),
        item(3, 2, "1.00"),
        item(4, 3, "1.00"),
        item(5, 3, "2.50"),
        item(6, 4, "1.00"),
        item(7, 4, "1.00"),
    ]
    marks = dict.fromkeys(range(1, 7), EXPECTED) | {7: CLOSE}

    kept = _sent_back(marks, {1, 3, 4, 6}, around)

    # Another one there; the only one of its shop; one twice as dear; and the closest thing.
    assert (kept[1], kept[3], kept[4], kept[6]) == (OTHER, CLOSE, EXPECTED, OTHER)
