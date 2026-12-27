"""The list as the reader of the shelves understands it, through the API and with a fake reader."""

import os
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from smart_basket.api import catalog as api
from smart_basket.llm import LLMError
from smart_basket.preprocessor.lexicon import GenericTerm
from smart_basket.reader.reading import Article
from smart_basket.reader.service import ReadArticle

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


class FakeReader:
    """Answers the articles written for each line, on the shelf whose key is given."""

    def __init__(self, session, *read, error=None):
        self.session, self.read_as, self.error, self.lines = session, read, error, None

    def note_shown(self, shown):
        self.shown = shown

    def read(self, lines, shelves_of, known_as, is_general):
        self.general = [is_general(line) for line in lines]
        self.lines = list(lines)
        if self.error:
            raise self.error
        ids = {
            row.key: row.id for row in self.session.execute(text("select key, id from category"))
        }
        return [
            ReadArticle(article.line, article, ids[key] if key else None)
            for article, key in self.read_as
        ]


@pytest.fixture
def interpret(client, session, monkeypatch):
    def run(body, *read, error=None):
        reader = FakeReader(session, *read, error=error)
        monkeypatch.setattr(api, "shelf_reader", lambda session: reader)
        response = client.post("/api/interpret", json={"text": body})
        assert response.status_code == 200
        return response.json(), reader

    return run


def test_the_items_keep_the_order_and_the_amounts_of_the_lines(interpret):
    body, reader = interpret(
        "espaguetis, 6\n3 aguacates",
        (Article(0, "espaguetis, 6", "", (), Decimal(6), "ud"), "espaguetis"),
        (Article(1, "3 aguacates", "", (), Decimal(3), "ud", Decimal("0.2")), "aguacate"),
    )

    # In a list of several lines a comma belongs to its line.
    assert reader.lines == ["espaguetis, 6", "3 aguacates"]
    assert [(i["line"], i["text"], i["quantity"]) for i in body["items"]] == [
        (0, "espaguetis, 6", "6"),
        (1, "3 aguacates", "3"),
    ]
    assert body["llm_used"] is True
    assert all(item["resolved"] for item in body["items"])


@pytest.mark.parametrize(
    ("line", "pieces", "expected"),
    [
        ("2 paquetes de 6 espaguetis", 12, ("2", "ud")),
        ("pack de 6 espaguetis", 6, ("6", "ud")),
        ("2 cajas de 6 botellas de agua de 1,5 l", 12, ("18", "l")),
    ],
)
def test_the_reader_and_the_rules_agree_on_explicit_packs(interpret, line, pieces, expected):
    body, _ = interpret(
        line, (Article(0, line, "", (), Decimal(pieces), "ud", Decimal(0)), "espaguetis")
    )
    (item,) = body["items"]
    assert (item["quantity"], item["unit"]) == expected


def test_the_shelf_of_the_reader_wins_over_a_word_the_rules_misread(interpret):
    body, _ = interpret(
        "rodillo quitapelos",
        (Article(0, "rodillo quitapelos", "", ("rodillo quitapelusas",)), "tinte"),
    )

    assert body["items"][0]["category_key"] == "tinte"
    assert body["items"][0]["category_name"]


def test_an_open_line_and_one_no_shop_sells_are_left_for_the_shopper(interpret):
    body, _ = interpret(
        "algo para cenar\ntransportín de avión",
        (Article(0, "algo para cenar", "", (), is_open=True), None),
        (Article(1, "transportín de avión", "", ()), None),
    )

    assert [(i["category_key"], i["resolved"]) for i in body["items"]] == [(None, False)] * 2


def test_a_brand_the_line_does_not_name_is_not_kept(interpret):
    # «orina» was read as the brand Trina.
    body, _ = interpret(
        "espaguetis gallo",
        (Article(0, "espaguetis gallo", "", ()), "espaguetis"),
    )

    assert body["items"][0]["brand"] is None


def test_the_rules_read_the_list_when_the_model_cannot(interpret):
    body, _ = interpret("2 kg de espaguetis", error=LLMError("caído"))

    assert body["items"][0]["category_key"] == "espaguetis"
    assert body["items"][0]["quantity"] == "2"


@pytest.mark.parametrize(
    ("sold_by", "kept"), [("ud", ("1", "ud")), ("l", ("30", "l")), (None, ("30", "l"))]
)
def test_what_a_bag_holds_is_not_how_much_to_buy(interpret, monkeypatch, sold_by, kept):
    prices = {"tinte": {"base_unit": sold_by, "image_url": None}} if sold_by else {}
    monkeypatch.setattr(api, "_option_prices", lambda session, keys: prices)
    body, _ = interpret(
        "bolsas de basura 30 l",
        (Article(0, "bolsas de basura 30 l", "", (), Decimal(30), "l"), "tinte"),
    )

    assert (body["items"][0]["quantity"], body["items"][0]["unit"]) == kept


@pytest.mark.parametrize(
    ("line", "said", "vague", "hint"),
    [
        ("petisuis (yogur)", "petisuis", False, "petisuis = Petit suisse"),
        # The name the line already says, a general word and one the catalog does not list.
        ("petit suisse de fresa", "petit suisse", False, None),
        ("petisuis", "petisuis", True, None),
        ("danoninos", "danoninos", False, None),
    ],
)
def test_the_reader_hears_what_the_catalog_calls_a_word(line, said, vague, hint):
    term = GenericTerm("petit_suisse", "Petit suisse", ("petit suisse", "petisuis"), vague=vague)
    preprocessor = SimpleNamespace(generic_by_key={"petit_suisse": term})
    item = SimpleNamespace(generic_key="petit_suisse", item=said)

    assert api._other_name(preprocessor, item, line) == hint


def test_a_general_word_of_the_catalog_is_not_left_for_the_shopper(interpret):
    body, reader = interpret(
        "queso\nalgo para cenar",
        (Article(0, "queso", "", (), is_open=True), None),
        (Article(1, "algo para cenar", "", (), is_open=True), None),
    )

    assert reader.general == [True, False]
    assert body["items"][0]["category_key"] is not None
    assert body["items"][1]["category_key"] is None
