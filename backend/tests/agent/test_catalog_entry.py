"""The catalog entry agent (decision 0034): candidates, guards, escalation, and its writes.

The pure tests build a small catalog in memory; the database tests run inside a rolled-back
transaction against a disposable PostgreSQL. Names, brands and prices are synthetic.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_entry import (
    NAMES_THE_ITEM,
    Answer,
    Card,
    CatalogIndex,
    EntryAgent,
    EntryItem,
    Member,
    Placement,
    _entry_batch,
    check,
    decide,
    fits,
    load_index,
    load_products,
    prepare_daily_entry,
    render,
    undo_entry,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.llm.answer_book import AnswerBook, MissingAnswer
from smart_basket.llm.base import LLMError
from smart_basket.matching.catalog import PROTECTED_METHODS

URL = os.environ.get("TEST_DATABASE_URL")

LEAVES = {
    10: "Platos › Pizzas › Pizza de jamón",
    11: "Platos › Pizzas › Pizza gourmet",
    12: "Platos › Sopas › Sopa de pescado",
}


def member(name: str, price: str, quantity: str = "0.4", unit: str = "kg") -> Member:
    return Member("otra", name, D(quantity), unit, 1, D(price))


def catalog() -> CatalogIndex:
    cards = [
        Card(100, "Pizza de jamón", 10, "kg", [member("Pizza jamón y queso MARCA 400 g", "3.00")]),
        Card(101, "Pizza trufada", 11, "kg", [member("Pizza trufada OTRA 400 g", "4.50")]),
        Card(
            102, "Sopa de pescado", 12, "l", [member("Sopa de pescado MARCA 1 l", "2.50", "1", "l")]
        ),
    ]
    return CatalogIndex(cards, {**LEAVES, 1: "Platos", 2: "Platos › Pizzas"}, LEAVES)


def item(name: str, price: str = "3.20", quantity: str = "0.4", unit: str = "kg") -> EntryItem:
    return EntryItem("cadena", name, D(quantity), unit, 1, D(price), product_id=1)


def answer(decision: str, canonical: int = 0, leaf: int = 0, name: str = "") -> dict[str, Any]:
    return {"decision": decision, "ficha": canonical, "hoja": leaf, "nombre": name, "motivo": "m"}


def review(same: bool) -> dict[str, Any]:
    return {"mismo": "si" if same else "no", "motivo": "r"}


class FakeClient:
    """Answers each model from its own queue and keeps the prompts."""

    def __init__(self, **answers: list[dict[str, Any]]) -> None:
        self.answers = {model: list(queue) for model, queue in answers.items()}
        self.prompts: list[tuple[str, str]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        model = request["model"]
        self.prompts.append((model, request["messages"][0]["content"]))
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(self.answers[model].pop(0)))],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_reason="end_turn",
        )


def test_the_rule_matcher_never_moves_what_the_entry_agent_placed() -> None:
    assert "entry" in PROTECTED_METHODS


@pytest.mark.parametrize(
    "label",
    [
        "Mermelada Bebe 0% Fresa",
        "Melocotón para untar Bebé sin azúcar añadido",
        "BEBE Untable 0 % fresa",
    ],
)
def test_spread_brand_is_separate_from_the_target_age(label: str) -> None:
    product = item(label, quantity="0.23")
    assert product.is_bebe_spread
    assert '"marca": "Bebé"' in render(product, catalog(), [], [])
    assert not item(label, quantity="0.4").is_bebe_spread
    assert not item(label, quantity="0.23", unit="l").is_bebe_spread


@pytest.mark.parametrize(
    "label",
    [
        "Mermelada 0% para bebé",
        "Mermelada infantil Bebé 0%",
        "Mermelada bebé 0% desde 6 meses",
        "Untable de bebé 0%",
        "Aceite bebé 0%",
        "Mermelada Bebé de fresa",
        "Mermelada 0% de fresa",
    ],
)
def test_other_products_and_explicit_age_claims_keep_normal_search(label: str) -> None:
    assert not item(label, quantity="0.23").is_bebe_spread


def test_assorted_jam_cannot_acquire_a_flavour_or_an_infant_label_on_escalation() -> None:
    leaves = {10: "Mermelada y confitura", 11: "Mermelada infantil"}
    index = CatalogIndex(
        [Card(100, "Mermelada de fresa", 10, "kg"), Card(101, "Mermelada infantil", 11, "kg")],
        leaves,
        leaves,
        keys={10: "mermelada", 11: "mermelada_infantil"},
    )
    product = item("MERMELADAS 0% “BEBE”. Distintas variedades.** 230 g", "1.85", "0.23")
    assert index.candidates(product) == [100]
    assert index.leaves_for(product, [100, 101]) == [10]
    assert '"sabor": "sin especificar"' in render(product, index, [100], [10])
    for bad in [
        Answer("ficha", 101, 0, "", ""),
        Answer("ficha", 100, 0, "", ""),
        Answer("nueva", 0, 11, "Mermelada 0%", ""),
        Answer("nueva", 0, 10, "Mermelada infantil", ""),
        Answer("nueva", 0, 10, "Mermelada de naranja", ""),
    ]:
        assert check(product, bad, index, [100, 101], [10, 11], agreed=True)
    valid = Answer("nueva", 0, 10, "Mermelada 0 % (varias variedades)", "")
    assert check(product, valid, index, [100], [10], agreed=True) is None
    client = FakeClient(haiku=[answer("ficha", 101)], opus=[answer("ficha", 100)])
    placement = decide(
        client, product, index, model="haiku", escalation_model="opus", effort="high", also=[101]
    )
    assert placement.answer is None
    assert placement.leaves == (10,)
    assert "Bebé is the brand" in placement.note
    assert "does not specify a variety" in placement.note


def test_tied_cards_always_give_the_same_offline_prompt() -> None:
    cards = [Card(32, "Pizza especial", 11, "kg"), Card(31, "Pizza especial", 10, "kg")]
    product = item("Pizza especial MARCA 400 g")
    for order in (cards, cards[::-1]):
        index = CatalogIndex(order, LEAVES, LEAVES)
        assert index.candidates(product) == [31, 32]
        assert index.leaves_for(product, index.candidates(product))[:2] == [10, 11]


def test_candidates_come_by_their_names_and_by_their_products_names() -> None:
    index = catalog()

    assert index.candidates(item("Pizza de jamón york MARCA 400 g"))[0] == 100
    assert 101 in index.candidates(item("Pizza trufada OTRA 400 g"))
    assert 102 not in index.candidates(item("Pizza de jamón york MARCA 400 g"))


def test_a_short_canonical_name_a_long_product_name_holds_comes_first() -> None:
    fruit = {20: "Fruta › Cítricos › Mandarina", 21: "Verdura › Cebolla"}
    index = CatalogIndex(
        [
            Card(200, "Mandarina", 20, "kg", [member("Mandarina 1 kg", "2.00", "1")]),
            Card(201, "Mandarina ecológica", 20, "kg", [member("Mandarina eco", "3.00", "1")]),
            Card(202, "Cebolla dulce IGP", 21, "kg", [member("Cebolla IGP", "2.00", "1")]),
            *(
                Card(300 + n, f"Cebolla {n}", 21, "kg", [member("CADENA cebolla", "1.00", "1")])
                for n in range(20)
            ),
        ],
        fruit,
        fruit,
    )

    found = index.candidates(
        item("CADENA CULTIVAMOS Mandarinas con IGP, barqueta 1 kg", "2.69", "1")
    )

    assert found[0] == 200
    assert 201 in found


def test_the_percentage_the_item_prints_brings_its_canonical_first() -> None:
    sweets = {30: "Dulces › Chocolate", 31: "Dulces › Chocolate negro"}
    others = (50, 55, 60, 65, 70, 74, 75, 80, 85, 88, 90, 92, 95, 97, 98, 99, 100)
    index = CatalogIndex(
        [
            *(
                Card(400 + n, f"Chocolate negro {p}% cacao", 30, "kg", [member("CHOC", "2", "0.1")])
                for n, p in enumerate(others)
            ),
            Card(500, "Chocolate negro 72% cacao", 30, "kg", [member("CHOC", "2", "0.1")]),
        ],
        sweets,
        sweets,
    )

    found = index.candidates(item("Chocolate negro 72% de cacao CADENA", "1.80", "0.1"))

    # The words leave the numbers out: without the percentage the 18 would tie.
    assert found[0] == 500
    assert index.named("Chocolate negro 72 % de cacao") == [500]
    assert index.named("Chocolate negro 73% cacao") == []


def test_an_answer_book_writes_down_what_it_lacks_and_answers_it_next_time(tmp_path) -> None:
    index = catalog()
    pizza = item("Pizza de jamón york MARCA 400 g")

    def run() -> Any:
        book = AnswerBook(tmp_path)
        try:
            return decide(book, pizza, index, model="haiku", escalation_model="opus", effort="high")
        except MissingAnswer:
            return book

    def answer_pending(book: AnswerBook, text: dict[str, Any]) -> None:
        assert book.write_missing() == 1
        (pending,) = [json.loads(line) for line in (tmp_path / "pending.jsonl").open()]
        assert pending["schema"]["properties"]
        with (tmp_path / "answers.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps({"key": pending["key"], "text": json.dumps(text)}) + "\n")

    answer_pending(run(), answer("ficha", 100))  # the first model's question
    answer_pending(run(), review(same=True))  # then the reviewer's
    placed = run()

    assert placed.answer.canonical_id == 100
    assert placed.model == "haiku"


def test_offline_answer_survives_reallocated_ids_only_for_the_same_question(tmp_path):
    pizza = item("Pizza trufada de alcachofa MARCA 400 g")
    book = AnswerBook(tmp_path)

    def evaluate(cid: int, name: str = "Pizza trufada de alcachofa"):
        index = catalog()
        index.add(Card(cid, name, 11, "kg", [member(name, "3.20")]), provisional=True)
        return decide(
            book, pizza, index, model="haiku", escalation_model="opus", effort="high", also=[cid]
        )

    def save(response: dict) -> str:
        ((key, pending),) = book.missing.items()
        book.answers[key] = json.dumps(response)
        book.missing.clear()
        return pending["prompt"]

    with pytest.raises(MissingAnswer):
        evaluate(500)
    prompt = save(answer("ficha", 1_000_001))
    assert "ficha 1000001 «Pizza trufada de alcachofa»" in prompt
    assert "ficha 101 «Pizza trufada»" in prompt
    with pytest.raises(MissingAnswer):
        evaluate(720)
    assert "Ficha elegida: ficha 1000001" in save(review(same=False))
    with pytest.raises(MissingAnswer):
        evaluate(890)
    assert "respondió ficha 1000001" in save(answer("ficha", 1_000_001))
    result = evaluate(950)
    assert result.answer.canonical_id == 950
    assert result.model == "opus"
    with pytest.raises(MissingAnswer):
        evaluate(960, "Pizza trufada de setas")


def test_offline_card_numbers_keep_product_text_and_permanent_ids():
    index = catalog()
    original = 1_000_001
    index.add(Card(original, "Pizza de ficha 702", 11, "kg"))
    index.add(Card(702, "Pizza de setas", 11, "kg"), provisional=True)
    index.add(Card(801, "Pizza de cuatro quesos", 11, "kg"), provisional=True)
    shown = [702, original, 801]
    prompt = render(item("Pizza ficha 702"), index, shown, [11])
    assert '"nombre": "Pizza ficha 702"' in prompt
    assert "ficha 1000001 «Pizza de ficha 702»" in prompt
    assert "ficha 1000002 «Pizza de setas»" in prompt
    assert "ficha 1000003 «Pizza de cuatro quesos»" in prompt
    assert index.resolve(Answer("ficha", original, 0, "", ""), shown).canonical_id == original
    assert index.resolve(Answer("ficha", 1_000_003, 0, "", ""), shown).canonical_id == 801
    with pytest.raises(LLMError, match="undisclosed"):
        index.resolve(Answer("ficha", 702, 0, "", ""), shown)


def test_the_leaves_offered_are_the_candidates_and_those_the_name_holds() -> None:
    index = catalog()
    pizza = item("Pizza gourmet tartufina MARCA 440 g")

    leaves = index.leaves_for(pizza, index.candidates(pizza))

    assert 11 in leaves
    assert 12 not in leaves


@pytest.mark.parametrize(
    ("given", "problem"),
    [
        (Answer("ficha", 100, 0, "", ""), None),
        (Answer("ficha", 102, 0, "", ""), "canonical 102 was not offered"),
        (Answer("nueva", 0, 11, "Pizza tartufina", ""), None),
        (Answer("nueva", 0, 12, "Pizza tartufina", ""), "leaf 12 was not offered"),
        (Answer("nueva", 0, 11, "", ""), "no name for the new canonical"),
        (Answer("duda", 0, 0, "", ""), "the model was in doubt"),
    ],
)
def test_the_guards_let_through_only_what_was_offered(given: Answer, problem: str | None) -> None:
    assert check(item("Pizza tartufina MARCA 440 g"), given, catalog(), [100, 101], [10, 11]) == (
        problem
    )


def test_a_product_sold_by_another_unit_or_far_dearer_is_not_the_canonical_s() -> None:
    index = catalog()
    by_unit = item("Pizza de jamón MARCA 6 ud", quantity="6", unit="ud")
    dearer = item("Pizza de jamón MARCA 400 g", price="40.00")

    assert "sold by ud" in str(check(by_unit, Answer("ficha", 100, 0, "", ""), index, [100], [10]))
    assert "against" in str(check(dearer, Answer("ficha", 100, 0, "", ""), index, [100], [10]))


def test_a_new_canonical_next_to_one_that_names_the_item_is_stopped_until_both_agree() -> None:
    index = catalog()
    trufada = item("Pizza trufada MARCA 400 g")
    new = Answer("nueva", 0, 11, "Pizza trufada", "")

    problem = check(trufada, new, index, [101], [11])

    assert problem is not None
    assert problem.endswith(NAMES_THE_ITEM)
    assert check(trufada, new, index, [101], [11], agreed=True) is None


def test_the_first_model_decides_when_the_guards_let_it_through() -> None:
    client = FakeClient(haiku=[answer("ficha", 100), review(same=True)])

    placed = decide(
        client,
        item("Pizza de jamón york MARCA 400 g"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )

    assert placed.answer is not None
    assert placed.answer.canonical_id == 100
    assert placed.model == "haiku"
    assert [model for model, _ in client.prompts] == ["haiku", "haiku"]
    assert "Ficha elegida: ficha 100 «Pizza de jamón»" in client.prompts[1][1]


def test_a_canonical_the_reviewer_refuses_goes_to_the_stronger_model() -> None:
    client = FakeClient(
        haiku=[answer("ficha", 101), review(same=False)],
        opus=[answer("nueva", leaf=11, name="Pizza trufada blanca")],
    )

    placed = decide(
        client,
        item("Pizza trufada blanca MARCA 400 g"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )

    # «Pizza trufada» names the item, but the reviewer and the stronger model both refused it.
    assert placed.answer is not None
    assert placed.answer.name == "Pizza trufada blanca"
    assert placed.model == "opus"
    assert "un revisor dice que no" in client.prompts[2][1]


def test_what_the_guards_stop_goes_to_the_stronger_model_told_why() -> None:
    client = FakeClient(haiku=[answer("ficha", 102)], opus=[answer("ficha", 100)])

    placed = decide(
        client,
        item("Pizza de jamón york MARCA 400 g"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )

    assert placed.answer is not None
    assert placed.answer.canonical_id == 100
    assert placed.model == "opus"
    assert "canonical 102 was not offered" in client.prompts[1][1]


def test_a_new_canonical_goes_to_the_stronger_model_with_its_leaf_s_canonicals() -> None:
    client = FakeClient(
        haiku=[answer("nueva", leaf=11, name="Pizza trufada")], opus=[answer("ficha", 101)]
    )

    placed = decide(
        client,
        item("Pizza tartufina con trufa negra MARCA 400 g"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )

    assert placed.answer is not None
    assert placed.answer.canonical_id == 101
    assert placed.model == "opus"
    assert "ficha 101 «Pizza trufada»" in client.prompts[1][1]
    assert "las de la hoja 11" in client.prompts[1][1]


def test_both_models_agreeing_on_a_new_canonical_create_it_and_a_doubt_places_nothing() -> None:
    new = answer("nueva", leaf=11, name="Pizza trufada blanca")
    agreed = decide(
        FakeClient(haiku=[new], opus=[new]),
        item("Pizza trufada blanca MARCA 400 g"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )
    doubt = decide(
        FakeClient(haiku=[answer("duda")], opus=[answer("duda")]),
        item("Pizza trufada MARCA"),
        catalog(),
        model="haiku",
        escalation_model="opus",
        effort="high",
    )

    assert agreed.answer is not None
    assert agreed.answer.name == "Pizza trufada blanca"
    assert doubt.answer is None
    assert "in doubt" in doubt.note


# -- the database ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        db = Session(bind=connection)
        yield db
        db.close()
        transaction.rollback()


def _insert(session: Session, sql: str, **values: Any) -> int:
    return int(session.execute(text(sql + " returning id"), values).scalar_one())


def _seed(session: Session) -> dict[str, int]:
    session.execute(
        text(
            "truncate catalog_entry, product_match, price_current, chain_product_zone, "
            "chain_product, canonical_product, category_closure, category, chain_category, "
            "zone, chain restart identity cascade"
        )
    )
    chain = _insert(session, "insert into chain (code, name) values ('cadena', 'Cadena')")
    root = _insert(
        session, "insert into category (key, name, level) values ('platos', 'Platos', 1)"
    )
    pizzas = _insert(
        session,
        "insert into category (key, name, level, parent_id) values ('pizzas', 'Pizzas', 2, :p)",
        p=root,
    )
    ham = _insert(
        session,
        "insert into category (key, name, level, parent_id, base_unit) "
        "values ('pizza_jamon', 'Pizza de jamón', 3, :p, 'kg')",
        p=pizzas,
    )
    gourmet = _insert(
        session,
        "insert into category (key, name, level, parent_id, base_unit) "
        "values ('pizza_gourmet', 'Pizza gourmet', 3, :p, 'kg')",
        p=pizzas,
    )
    canonical = _insert(
        session,
        "insert into canonical_product (category_id, name, base_unit) "
        "values (:c, 'Pizza de jamón', 'kg')",
        c=ham,
    )

    def product(sku: str, name: str, canonical_id: int | None = None) -> int:
        return _insert(
            session,
            "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method, "
            "base_quantity, base_unit, pack_count) values (:chain, :sku, :name, :canonical, "
            ":method, 0.4, 'kg', 1)",
            chain=chain,
            sku=sku,
            name=name,
            canonical=canonical_id,
            method="rule" if canonical_id else None,
        )

    return {
        "gourmet": gourmet,
        "canonical": canonical,
        "known": product("1", "Pizza jamón y queso MARCA 400 g", canonical),
        "york": product("2", "Pizza de jamón york OTRA 400 g"),
        "tartufina": product("3", "Pizza tartufina MARCA 440 g"),
        "tartufina2": product("4", "Pizza tartufina OTRA 400 g"),
    }


def test_a_package_assumed_for_a_product_without_a_size_does_not_say_how_it_is_sold(
    session: Session,
) -> None:
    _seed(session)
    session.execute(
        text(
            "update chain_product set name = 'Pizza de jamón york OTRA', packaging = null, "
            "base_quantity = 1, base_unit = 'ud', pack_count = 1 where name like '%york OTRA%'"
        )
    )

    york = next(entry for entry in load_products(session) if "york" in entry.name)

    assert (york.quantity, york.unit) == (None, None)


def test_only_a_new_card_uses_the_package_when_its_first_item_has_no_measure(
    session: Session,
) -> None:
    ids = _seed(session)
    session.execute(
        text(
            "update chain_product set name = 'Pizza tartufina MARCA', packaging = null, "
            "base_quantity = 1, base_unit = 'ud', pack_count = 1 where id = :id"
        ),
        {"id": ids["tartufina"]},
    )
    items = {entry.product_id: entry for entry in load_products(session)}
    agent = EntryAgent(FakeClient(), load_index(session), model="haiku", escalation_model="opus")
    new = Answer("nueva", 0, ids["gourmet"], "Pizza tartufina", "New article")
    product = items[ids["tartufina"]]
    assert product.unit is None
    created = agent.place(session, Placement(product, new, "opus", new.reason))
    assert created is not None
    assert agent.index.cards[created].unit == "ud"
    query = text("select base_unit from canonical_product where id = :id")
    assert session.execute(query, {"id": created}).scalar_one() == "ud"
    assert agent.index.cards[ids["canonical"]].unit == "kg"


def test_the_agent_joins_creates_and_shares_a_new_canonical_and_a_run_is_undone(
    session: Session,
) -> None:
    ids = _seed(session)
    index = load_index(session)
    items = load_products(session)
    by_name = {entry.name: entry for entry in items}
    new = answer("nueva", leaf=ids["gourmet"], name="Pizza tartufina")
    client = FakeClient(
        haiku=[answer("ficha", ids["canonical"]), review(same=True), new, new], opus=[new, new]
    )
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)

    placements = [
        decide(client, by_name[name], index, model="haiku", escalation_model="opus", effort="high")
        for name in (
            "Pizza de jamón york OTRA 400 g",
            "Pizza tartufina MARCA 440 g",
            "Pizza tartufina OTRA 400 g",
        )
    ]
    placed = [agent.place(session, placement) for placement in placements[:2]]
    # The second «tartufina» was decided before the first created its canonical: it is shown
    # that canonical first and asked again.
    client.answers["haiku"] += [answer("ficha", placed[1] or 0), review(same=True)]
    placed.append(agent.place(session, placements[2]))
    assert client.prompts[-2][0] == "haiku"
    assert f"ficha {placed[1]} «Pizza tartufina» (hoja" in client.prompts[-2][1]

    assert placed[0] == ids["canonical"]
    assert placed[1] == placed[2]
    assert placed[1] != ids["canonical"]
    assert agent.summary.created == 1
    assert agent.summary.joined == 2
    rows = session.execute(
        text("select id, canonical_id, match_method from chain_product where id = any(:ids)"),
        {"ids": [ids["york"], ids["tartufina"], ids["tartufina2"]]},
    ).all()
    assert {row.match_method for row in rows} == {"entry"}
    created = session.execute(
        text("select name, category_id from canonical_product where id = :id"), {"id": placed[1]}
    ).one()
    assert (created.name, created.category_id) == ("Pizza tartufina", ids["gourmet"])

    undone = undo_entry(session, agent.summary.run_id)

    assert undone == {"released": 3, "dropped": 1}
    left = session.execute(
        text("select count(*) from chain_product where canonical_id is null")
    ).scalar_one()
    assert left == 3


def test_an_empty_leaf_is_not_offered_next_to_the_namesake_that_sells(session: Session) -> None:
    ids = _seed(session)
    parent = session.execute(text("select id from category where key = 'platos'")).scalar_one()
    twin, alone = (
        _insert(
            session,
            "insert into category (key, name, level, parent_id) values (:k, :n, 2, :p)",
            k=key,
            n=name,
            p=parent,
        )
        for key, name in (("pizza_jamon_2", "Pizzas de jamón"), ("empanada", "Empanada"))
    )

    offered = load_index(session).leaf_ids

    assert ids["canonical"] in load_index(session).cards
    assert twin not in offered
    assert alone in offered


def test_daily_book_limits_replays_to_still_eligible_products(session: Session, tmp_path):
    _seed(session)
    before = load_products(session)
    assert len(before) > 1
    item = before[0]
    session.execute(
        text(
            "insert into catalog_entry (run_id, chain_product_id, item_name, created, model) "
            "values (gen_random_uuid(), :product, :name, false, 'offline-queue')"
        ),
        {"product": item.product_id, "name": item.name},
    )
    book = AnswerBook(tmp_path)
    products, questions = prepare_daily_entry(
        session, book, model="first", escalation_model="review", effort="medium", workers=1
    )
    assert products == len(before) - 1
    assert questions == len(book.missing) > 0
    assert load_products(session) == before[1:]
    session.execute(
        text("update catalog_entry set undone_at = now() where model = 'offline-queue'")
    )
    assert load_products(session) == before
    assert _entry_batch(session, AnswerBook(tmp_path), chain=None, limit=1) == before[1:2]
    assert _entry_batch(session, AnswerBook(tmp_path / "other"), chain=None, limit=None) == before
    session.execute(
        text("update chain_product set is_active = false where id = :id"),
        {"id": before[1].product_id},
    )
    assert _entry_batch(session, book, chain=None, limit=None) == before[2:]


def test_reserved_products_only_enter_the_offline_batch(session: Session) -> None:
    _seed(session)
    before = load_products(session)
    item = before[0]
    session.execute(
        text(
            "insert into catalog_entry (run_id, chain_product_id, item_name, created, model) "
            "values (gen_random_uuid(), :product, :name, false, 'offline-queue')"
        ),
        {"product": item.product_id, "name": item.name},
    )
    assert load_products(session) == before[1:]
    assert load_products(session, offline=True) == before
    session.execute(
        text("update catalog_entry set undone_at = now() where model = 'offline-queue'")
    )
    assert load_products(session) == before


def test_releasing_a_reservation_preserves_the_later_match(session: Session) -> None:
    ids = _seed(session)
    york = next(entry for entry in load_products(session) if "york" in entry.name)
    reservation = session.execute(
        text(
            "insert into catalog_entry (run_id, chain_product_id, item_name, created, model) "
            "values (gen_random_uuid(), :product, :name, false, 'offline-queue') returning run_id"
        ),
        {"product": york.product_id, "name": york.name},
    ).scalar_one()
    index = load_index(session)
    client = FakeClient(haiku=[answer("ficha", ids["canonical"]), review(same=True)])
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)
    placement = decide(client, york, index, model="haiku", escalation_model="opus", effort="high")
    assert agent.place(session, placement) == ids["canonical"]

    assert undo_entry(session, reservation) == {"released": 0, "dropped": 0}
    assert (
        session.execute(
            text(
                "select p.canonical_id from chain_product p join product_match m "
                "on m.chain_product_id = p.id and m.canonical_id = p.canonical_id "
                "where p.id = :product and m.method = 'entry'"
            ),
            {"product": york.product_id},
        ).scalar_one()
        == ids["canonical"]
    )


def test_a_product_left_out_is_recorded_and_not_asked_again_for_a_while(session: Session) -> None:
    _seed(session)
    index = load_index(session)
    york = next(entry for entry in load_products(session) if "york" in entry.name)
    client = FakeClient(haiku=[answer("duda")], opus=[answer("duda")])
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)

    placed = agent.place(
        session,
        decide(client, york, index, model="haiku", escalation_model="opus", effort="high"),
    )

    assert placed is None
    assert agent.summary.unplaced == 1
    assert york.name not in {entry.name for entry in load_products(session)}
    assert york.name not in {entry.name for entry in load_products(session, offline=True)}


def test_a_new_canonical_named_like_an_empty_one_of_its_leaf_takes_that_one(
    session: Session,
) -> None:
    ids = _seed(session)
    empty = _insert(
        session,
        "insert into canonical_product (category_id, name, base_unit) "
        "values (:c, 'Pizza tartufina', 'kg')",
        c=ids["gourmet"],
    )
    index = load_index(session)
    tartufina = next(entry for entry in load_products(session) if "MARCA 440" in entry.name)
    new = answer("nueva", leaf=ids["gourmet"], name="Pizza tartufina")
    client = FakeClient(haiku=[new], opus=[new])
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)

    placed = agent.place(
        session,
        decide(client, tartufina, index, model="haiku", escalation_model="opus", effort="high"),
    )

    assert placed == empty
    assert (agent.summary.created, agent.summary.joined) == (0, 1)


def test_a_new_canonical_named_like_one_of_another_leaf_is_asked_again_and_never_made(
    session: Session,
) -> None:
    ids = _seed(session)
    index = load_index(session)
    york = next(entry for entry in load_products(session) if "york" in entry.name)
    same = Answer("nueva", 0, ids["gourmet"], "Pizza de jamón", "m")
    unseen = Placement(york, same, "opus", "n", offered=(), leaves=(ids["gourmet"],))
    again = answer("nueva", leaf=ids["gourmet"], name="Pizza de jamón")
    client = FakeClient(haiku=[again], opus=[again])
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)

    placed = agent.place(session, unseen)

    # Shown the canonical of that name it had not seen, the model insists: nothing is made.
    assert f"ficha {ids['canonical']} «Pizza de jamón»" in client.prompts[0][1]
    assert placed is None
    assert (agent.summary.created, agent.summary.unplaced) == (0, 1)

    client.answers["haiku"] += [answer("ficha", ids["canonical"]), review(same=True)]
    assert agent.place(session, unseen) == ids["canonical"]


def test_a_second_new_canonical_in_a_leaf_is_shown_the_run_s_first_whatever_its_name(
    session: Session,
) -> None:
    ids = _seed(session)
    index = load_index(session)
    by_name = {entry.name: entry for entry in load_products(session)}
    first = answer("nueva", leaf=ids["gourmet"], name="Pizza trufada gourmet")
    second = answer("nueva", leaf=ids["gourmet"], name="Pizza con trufa")
    client = FakeClient(haiku=[first, second], opus=[first, second])
    agent = EntryAgent(client, index, model="haiku", escalation_model="opus", workers=1)
    placements = [
        decide(client, by_name[name], index, model="haiku", escalation_model="opus", effort="high")
        for name in ("Pizza tartufina MARCA 440 g", "Pizza tartufina OTRA 400 g")
    ]
    made = agent.place(session, placements[0])
    client.answers["haiku"] += [answer("ficha", made or 0), review(same=True)]

    assert agent.place(session, placements[1]) == made
    assert f"ficha {made} «Pizza trufada gourmet»" in client.prompts[-2][1]
    assert agent.summary.created == 1


def test_the_entry_agent_compares_and_writes_the_count_on_an_eci_pack(session: Session) -> None:
    ids = _seed(session)
    pid, target = ids["york"], ids["canonical"]
    session.execute(text("update chain set code = 'elcorteingles'"))
    session.execute(text("update canonical_product set name = 'Huevos', base_unit = 'ud'"))
    session.execute(
        text(
            "update chain_product set name = 'Huevos camperos estuche 6 ud', "
            "base_unit = 'ud', base_quantity = 6 where id = :id"
        ),
        {"id": ids["known"]},
    )
    session.execute(
        text(
            "update chain_product set name = 'Huevos de gallinas criadas en libertad', "
            "packaging = 'Estuche | 6 Unidades', base_quantity = 0.35 where id = :id"
        ),
        {"id": pid},
    )
    zone = _insert(
        session,
        "insert into zone (chain_id, code, name, kind) select id, 'z', 'Z', 'chain' from chain",
    )
    session.execute(
        text(
            "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
            "valid_from) values (:id, :zone, 4.20, 12, now())"
        ),
        {"id": pid, "zone": zone},
    )
    index = load_index(session)
    eggs = next(p for p in load_products(session) if p.product_id == pid)
    assert eggs.packaging == "Estuche | 6 Unidades"
    assert eggs.characteristic_label == "Huevos de gallinas criadas en libertad 6 Unidades"
    shown = json.loads(render(eggs, index, [target], []).splitlines()[1])
    assert shown["envase de la cadena"] == eggs.packaging
    assert fits(eggs, index.cards[target]) is None
    agent = EntryAgent(FakeClient(), index, model="haiku", escalation_model="opus")
    yes = Answer("ficha", target, 0, "", "Same format")
    assert agent.place(session, Placement(eggs, yes, "haiku", yes.reason)) == target

    def state():
        return session.execute(
            text(
                "select p.base_unit, p.base_quantity, p.stated_unit, p.stated_quantity, "
                "pc.price, pc.price_per_unit from chain_product p join price_current pc "
                "on pc.chain_product_id = p.id where p.id = :id"
            ),
            {"id": pid},
        ).one()

    assert state() == ("ud", 6, "kg", D("0.35"), D("4.20"), D("0.70"))
    assert index.cards[target].members[-1].unit_price == D("0.70")
    assert undo_entry(session, agent.summary.run_id) == {"released": 1, "dropped": 0}
    assert state() == ("kg", D("0.35"), None, None, D("4.20"), D("12"))


def test_undoing_an_older_assignment_does_not_remove_a_later_one(session: Session) -> None:
    ids = _seed(session)
    food = next(p for p in load_products(session) if p.product_id == ids["york"])
    entry = EntryAgent(FakeClient(), load_index(session), model="haiku", escalation_model="opus")
    target = ids["canonical"]
    answer = Answer("ficha", target, 0, "", "Reviewed")
    assert entry.place(session, Placement(food, answer, "haiku", answer.reason)) == target
    session.execute(
        text(
            "insert into catalog_entry (run_id, chain_product_id, item_name, created, model, "
            "canonical_id) values (gen_random_uuid(), :pid, :name, false, 'later', :target)"
        ),
        {"pid": food.product_id, "name": food.name, "target": target},
    )
    assert undo_entry(session, entry.summary.run_id) == {"released": 0, "dropped": 0}
    current = session.execute(
        text(
            "select p.canonical_id from chain_product p join product_match m "
            "on m.chain_product_id = p.id and m.canonical_id = p.canonical_id "
            "where p.id = :pid and m.method = 'entry'"
        ),
        {"pid": food.product_id},
    ).scalar_one()
    assert current == target


def test_characteristics_use_confirmed_contents_and_keep_the_original_title() -> None:
    vitamins = EntryItem(
        "elcorteingles", "Multivitamínico", D("0.0375"), "kg", packaging="Bote | 30 Comprimidos"
    )
    assert vitamins.characteristic_label == "Multivitamínico 30 Comprimidos"
    assert vitamins.name == "Multivitamínico"
    other = replace(vitamins, packaging="Caja | 30 Cápsulas")
    assert other.characteristic_label == "Multivitamínico 30 Cápsulas"
    assert replace(vitamins, packaging="Bote | 25 g").characteristic_label == vitamins.name
    assert replace(vitamins, unit="ud", quantity=D("6")).characteristic_label == vitamins.name
    assert replace(vitamins, chain="otra").characteristic_label == vitamins.name


def test_a_secondary_pack_count_still_has_to_pass_the_price_guard() -> None:
    card = Card(99, "Empapador para perro", 10, "ud", [member("Empapador", "6.79", "15", "ud")])
    counted = EntryItem(
        "elcorteingles",
        "Empapadores para perros 60x60 cm",
        D("0.7"),
        "kg",
        price=D("6.79"),
        packaging="Caja | 15 Unidades",
    )
    assert fits(counted, card) is None
    assert fits(replace(counted, packaging=None), card) == "sold by kg, the canonical by ud"
    assert "€/ud" in str(fits(replace(counted, price=D("100")), card))


def test_fits_uses_secondary_measure_from_name_when_units_differ() -> None:
    card = Card(
        id=99,
        name="Café en cápsulas sabor vainilla",
        category_id=10,
        unit="ud",
        members=[member("Cápsulas vainilla 10 uds", "4.20", quantity="10", unit="ud")],
    )
    # Stored by net weight (52 g) while the canonical compares by capsule count (10 uds).
    capsules = EntryItem(
        chain="alcampo",
        name="Café en cápsulas sabor vainilla 10 uds. 52 g.",
        quantity=D("0.0520"),
        unit="kg",
        pack_count=1,
        price=D("4.45"),
        section="Café",
        product_id=1,
    )
    assert fits(capsules, card) is None

    # A product with no matching measure in its name is still stopped.
    loose_kg = EntryItem(
        chain="alcampo",
        name="Café molido sabor vainilla 250 g.",
        quantity=D("0.2500"),
        unit="kg",
        pack_count=1,
        price=D("4.45"),
        section="Café",
        product_id=2,
    )
    assert fits(loose_kg, card) == "sold by kg, the canonical by ud"

    # A far-off price per capsule is still stopped even through the secondary measure.
    overpriced = EntryItem(
        chain="alcampo",
        name="Café en cápsulas sabor vainilla 10 uds. 52 g.",
        quantity=D("0.0520"),
        unit="kg",
        pack_count=1,
        price=D("40.00"),
        section="Café",
        product_id=3,
    )
    assert fits(overpriced, card) == "4.00 €/ud against the canonical's 0.42"
