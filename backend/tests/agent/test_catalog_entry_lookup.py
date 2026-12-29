"""The entry agent places by lookup (decision 0031, E4).

The leaf is chosen by a model, the values of its characteristics are read by rules and a model,
and the canonical is the one with those values or a new one made with them. These tests run
against a disposable PostgreSQL and seed a tiny schema with the real seeder.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_entry import (
    ENTRY_SYSTEM,
    LEAF_SYSTEM,
    VALUES_SYSTEM,
    Answer,
    EntryAgent,
    EntryItem,
    Placement,
    load_index,
    resolve_readings,
    undo_entry,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.characteristics import parse_schema, schema_from_db, seed_schema

URL = os.environ.get("TEST_DATABASE_URL")

SCHEMA = {
    "version": 3,
    "families": [
        {
            "family": "pizzas",
            "characteristics": [
                {
                    "key": "sabor",
                    "name": "Sabor",
                    "role": "separates",
                    "silent": "natural",
                    "values": [
                        {
                            "key": "natural",
                            "name": "Natural",
                            "forms": ["natural"],
                            "ordinary": True,
                        },
                        {"key": "barbacoa", "name": "Barbacoa", "forms": ["barbacoa"]},
                        {"key": "trufa", "name": "Trufa", "forms": ["trufa", "trufada"]},
                    ],
                },
                {
                    "key": "masa",
                    "name": "Masa",
                    "role": "filter",
                    "plain": "any",
                    "values": [
                        {"key": "fina", "name": "Fina", "forms": ["fina"]},
                        {"key": "gruesa", "name": "Gruesa", "forms": ["gruesa"]},
                    ],
                },
                {
                    "key": "aroma",
                    "name": "Aroma",
                    "role": "separates",
                    "leaves": ["pizza_especial"],
                    "values": [
                        {"key": "ajo", "name": "Ajo", "forms": ["ajo"], "ordinary": True},
                        {"key": "albahaca", "name": "Albahaca", "forms": ["albahaca"]},
                    ],
                },
                {
                    "key": "formato",
                    "name": "Formato",
                    "role": "price",
                    "silent": "pack_unidades",
                    "values": [
                        {
                            "key": "pack_unidades",
                            "name": "Unidad o pack de unidades iguales",
                            "forms": ["pack", "lata", "latas"],
                        },
                        {"key": "bote", "name": "Bote", "forms": ["bote"]},
                    ],
                },
            ],
        }
    ],
}


def leaf(leaf_id: int, name: str, reason: str = "m") -> dict[str, Any]:
    return {"hoja": leaf_id, "nombre": name, "motivo": reason}


def values(**given: tuple[str, str]) -> dict[str, Any]:
    return {"valores": {key: list(answer) for key, answer in given.items()}}


def joins(canonical_id: int) -> dict[str, Any]:
    """The «same article» judge says the item is this canonical."""
    return {"decision": "ficha", "ficha": canonical_id, "hoja": 0, "nombre": "", "motivo": "m"}


class FakeClient:
    """Answers each model from its own queue and keeps every prompt and system text.

    An answer may be a raw string, to make a provider return invalid JSON on purpose.
    """

    def __init__(self, **answers: list[Any]) -> None:
        self.answers = {model: list(queue) for model, queue in answers.items()}
        self.prompts: list[tuple[str, str, str | None]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        model = request["model"]
        self.prompts.append((model, request["messages"][0]["content"], request.get("system")))
        answer = self.answers[model].pop(0)
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_reason="end_turn",
        )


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


def _seed(session: Session) -> dict[str, Any]:
    session.execute(
        text(
            "truncate catalog_entry, product_match, product_characteristic, characteristic_value, "
            "characteristic, price_current, chain_product_zone, chain_product, "
            "canonical_product, category_closure, category, chain_category, zone, chain "
            "restart identity cascade"
        )
    )
    chain = _insert(session, "insert into chain (code, name) values ('cadena', 'Cadena')")
    root = _insert(
        session, "insert into category (key, name, level) values ('varios', 'Varios', 1)"
    )
    pizzas = _insert(
        session,
        "insert into category (key, name, level, parent_id) values ('pizzas', 'Pizzas', 2, :p)",
        p=root,
    )
    drinks = _insert(
        session,
        "insert into category (key, name, level, parent_id) values ('bebidas', 'Bebidas', 2, :p)",
        p=root,
    )

    def leaf_category(key: str, name: str, family: int) -> int:
        return _insert(
            session,
            "insert into category (key, name, level, parent_id, base_unit) "
            "values (:key, :name, 3, :p, 'kg')",
            key=key,
            name=name,
            p=family,
        )

    ham = leaf_category("pizza_jamon", "Pizza de jamón", pizzas)
    gourmet = leaf_category("pizza_gourmet", "Pizza gourmet", pizzas)
    special = leaf_category("pizza_especial", "Pizza especial", pizzas)
    cola = leaf_category("refresco_cola", "Refresco de cola", drinks)
    seed_schema(session, parse_schema(SCHEMA))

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

    known = product("1", "Pizza jamón y queso MARCA 400 g", canonical)
    _set_value(session, known, "sabor", "natural", source="agreed")
    _set_value(session, known, "masa", "gruesa", source="agreed")
    return {
        "chain": chain,
        "pizza_jamon": ham,
        "pizza_gourmet": gourmet,
        "pizza_especial": special,
        "refresco_cola": cola,
        "canonical": canonical,
        "known": known,
        "product": product,
    }


def _set_value(
    session: Session,
    product_id: int,
    characteristic_key: str,
    value_key: str | None,
    *,
    status: str = "value",
    source: str = "agreed",
) -> None:
    characteristic_id, schema_version = session.execute(
        text("select id, schema_version from characteristic where key = :key"),
        {"key": characteristic_key},
    ).one()
    session.execute(
        text(
            "insert into product_characteristic "
            "(chain_product_id, characteristic_id, value_key, status, source, models, "
            "schema_version) values (:product, :characteristic, :value, :status, :source, "
            "'{}', :schema_version)"
        ),
        {
            "product": product_id,
            "characteristic": characteristic_id,
            "value": value_key,
            "status": status,
            "source": source,
            "schema_version": schema_version,
        },
    )


def _item(product_id: int, name: str, price: str = "3.20") -> EntryItem:
    return EntryItem("cadena", name, D("0.4"), "kg", 1, D(price), product_id=product_id)


def _new_canonical(session: Session, leaf_id: int, name: str) -> int:
    return _insert(
        session,
        "insert into canonical_product (category_id, name, base_unit) values (:leaf, :name, 'kg')",
        leaf=leaf_id,
        name=name,
    )


def _agent(client: FakeClient, index, schema) -> EntryAgent:
    return EntryAgent(
        client,
        index,
        model="haiku",
        escalation_model="opus",
        workers=1,
        schema=schema,
    )


def _systems(client: FakeClient) -> list[str | None]:
    return [system for _model, _prompt, system in client.prompts]


def _placement(agent: EntryAgent, item: EntryItem):
    (placement,) = agent.decide_all([item])
    assert placement is not None
    return placement


def _stored(session: Session, product_id: int) -> dict[str, tuple[str, str | None, str]]:
    rows = session.execute(
        text(
            "select ch.key, pc.status, pc.value_key, pc.source "
            "from product_characteristic pc "
            "join characteristic ch on ch.id = pc.characteristic_id "
            "where pc.chain_product_id = :product"
        ),
        {"product": product_id},
    ).all()
    return {row.key: (row.status, row.value_key, row.source) for row in rows}


def test_an_item_with_a_matching_signature_joins_without_asking_same_article(
    session: Session,
) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza de jamón margarita CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza de jamón margarita CADENA 400 g"))

    assert placement.lookup is not None
    assert agent.place(session, placement) == ids["canonical"]
    assert (agent.summary.joined, agent.summary.created) == (1, 0)
    assert _systems(client) == [LEAF_SYSTEM, VALUES_SYSTEM]


def test_an_item_without_a_matching_signature_creates_and_the_next_one_joins(
    session: Session,
) -> None:
    ids = _seed(session)
    first = ids["product"]("10", "Pizza barbacoa MARCA 400 g")
    second = ids["product"]("11", "Pizza barbacoa OTRA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_gourmet"], "Pizza barbacoa"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
            leaf(ids["pizza_gourmet"], "Pizza barbacoa"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placements = agent.decide_all(
        [
            _item(first, "Pizza barbacoa MARCA 400 g"),
            _item(second, "Pizza barbacoa OTRA 400 g"),
        ]
    )

    made = agent.place(session, placements[0])
    joined = agent.place(session, placements[1])

    assert made is not None
    assert made != ids["canonical"]
    assert joined == made
    assert (agent.summary.created, agent.summary.joined) == (1, 1)
    created = session.execute(
        text("select name, category_id from canonical_product where id = :id"), {"id": made}
    ).one()
    assert (created.name, created.category_id) == ("Pizza barbacoa", ids["pizza_gourmet"])


def test_an_unknown_separating_value_leaves_the_item_waiting(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza especial CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza especial"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial CADENA 400 g"))

    assert agent.place(session, placement) is None
    assert agent.summary.unplaced == 1
    row = session.execute(
        text("select canonical_id, reason from catalog_entry where chain_product_id = :id"),
        {"id": product},
    ).one()
    assert row.canonical_id is None
    assert "waiting: unknown sabor" in row.reason
    assert _stored(session, product)["sabor"] == ("unknown", None, "agreed")


def test_a_value_whose_evidence_is_not_in_the_name_is_unknown(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza de jamón margarita CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("fina", "integral")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza de jamón margarita CADENA 400 g"))

    assert agent.place(session, placement) == ids["canonical"]
    assert _stored(session, product)["masa"] == ("unknown", None, "agreed")


def test_the_silent_value_stands_only_when_the_name_says_nothing(session: Session) -> None:
    ids = _seed(session)
    stands = ids["product"]("10", "Pizza de jamón margarita CADENA 400 g")
    written = ids["product"]("11", "Pizza de jamón barbacoa con trufa CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
            leaf(ids["pizza_gourmet"], "Pizza con trufa"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placements = agent.decide_all(
        [
            _item(stands, "Pizza de jamón margarita CADENA 400 g"),
            _item(written, "Pizza de jamón barbacoa con trufa CADENA 400 g"),
        ]
    )

    assert agent.place(session, placements[0]) == ids["canonical"]
    assert agent.place(session, placements[1]) is None
    assert agent.summary.unplaced == 1
    row = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": written}
    ).one()
    assert "waiting: unknown sabor" in row.reason


def test_silence_under_a_characteristic_without_a_silent_value_is_unknown(
    session: Session,
) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza especial CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial CADENA 400 g"))

    assert agent.place(session, placement) is None
    row = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).one()
    assert "waiting: unknown aroma" in row.reason


def test_a_rule_value_wins_over_a_different_model_value(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza barbacoa CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_gourmet"], "Pizza barbacoa"),
            values(sabor=("trufa", "trufa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza barbacoa CADENA 400 g"))

    assert agent.place(session, placement) is not None
    assert _stored(session, product)["sabor"] == ("value", "barbacoa", "rule")


def test_a_different_filter_value_does_not_prevent_the_join(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza de jamón margarita masa fina CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("fina", "fina")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza de jamón margarita masa fina CADENA 400 g"))

    assert agent.place(session, placement) == ids["canonical"]
    assert _stored(session, product)["masa"] == ("value", "fina", "rule")


def test_a_leaf_of_a_family_without_a_schema_follows_the_old_path(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Refresco de cola CADENA 1 l")
    new = {
        "decision": "nueva",
        "ficha": 0,
        "hoja": ids["refresco_cola"],
        "nombre": "Refresco de cola",
        "motivo": "m",
    }
    client = FakeClient(haiku=[new], opus=[new])
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Refresco de cola CADENA 1 l"))

    assert placement.lookup is None
    assert placement.answer is not None
    assert placement.answer.decision == "nueva"
    assert ENTRY_SYSTEM in _systems(client)
    assert LEAF_SYSTEM not in _systems(client)


def test_values_are_stored_with_their_sources_and_undo_takes_them_away(
    session: Session,
) -> None:
    ids = _seed(session)
    product = ids["product"]("10", "Pizza de jamón margarita masa fina CADENA 400 g")
    _set_value(session, product, "sabor", "trufa", source="author")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("fina", "fina")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza de jamón margarita masa fina CADENA 400 g"))

    assert agent.place(session, placement) == ids["canonical"]
    stored = _stored(session, product)
    # A person's value is never replaced; the rule value and the model's are written with them.
    assert stored["sabor"] == ("value", "trufa", "author")
    assert stored["masa"] == ("value", "fina", "rule")

    undone = undo_entry(session, agent.summary.run_id)

    assert undone["released"] == 1
    assert (
        session.execute(
            text("select canonical_id from chain_product where id = :id"), {"id": product}
        ).scalar_one()
        is None
    )
    # The model's and the rule's rows go with the placement; the person's stays.
    assert _stored(session, product) == {"sabor": ("value", "trufa", "author")}


def test_canonicals_that_share_every_value_are_judged_by_the_name(session: Session) -> None:
    ids = _seed(session)
    second = _new_canonical(session, ids["pizza_jamon"], "Pizza de jamón de Aragón")
    for sku, name in (("20", "Pizza jamón A"), ("21", "Pizza jamón B")):
        held = ids["product"](sku, name, second)
        _set_value(session, held, "sabor", "natural")
    product = ids["product"]("22", "Pizza margarita CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
            {
                "decision": "ficha",
                "ficha": ids["canonical"],
                "hoja": 0,
                "nombre": "",
                "motivo": "m",
            },
            {"mismo": "si", "motivo": "r"},
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza margarita CADENA 400 g"))

    # The largest of the two does not win by its size: the judge names the article.
    assert agent.place(session, placement) == ids["canonical"]
    assert agent.summary.joined == 1
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    duplicates = ", ".join(str(cid) for cid in sorted((ids["canonical"], second)))
    assert f"judged against: {duplicates}" in reason
    judged = client.prompts[2][1]
    assert f"{ids['canonical']}" in judged
    assert f"{second}" in judged


def test_a_same_name_with_a_different_signature_gets_a_suffixed_name(
    session: Session,
) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza barbacoa OTRA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza de jamón"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza barbacoa OTRA 400 g"))

    placed = agent.place(session, placement)

    assert placed is not None
    assert placed != ids["canonical"]
    assert agent.summary.created == 1
    created = session.execute(
        text("select name, category_id from canonical_product where id = :id"), {"id": placed}
    ).one()
    assert (created.name, created.category_id) == (
        "Pizza de jamón (barbacoa)",
        ids["pizza_jamon"],
    )


@pytest.mark.parametrize("kind", ["incomplete", "merged", "products"])
def test_a_same_name_canonical_never_receives_the_item(session: Session, kind: str) -> None:
    ids = _seed(session)
    blocking = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    if kind == "merged":
        target = _new_canonical(session, ids["pizza_especial"], "Pizza especial vieja")
        session.execute(
            text("update canonical_product set merged_into = :target where id = :id"),
            {"target": target, "id": blocking},
        )
    else:
        held = ids["product"](f"blocking-{kind}", "Pizza especial antigua", blocking)
        if kind == "incomplete":
            _set_value(session, held, "sabor", "barbacoa")
            _set_value(session, held, "aroma", None, status="unknown")
        else:
            _set_value(session, held, "sabor", "natural")
            _set_value(session, held, "aroma", "ajo")
    product = ids["product"](f"item-{kind}", "Pizza especial albahaca CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("albahaca", "albahaca")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial albahaca CADENA 400 g"))

    placed = agent.place(session, placement)

    assert placed is not None
    assert placed != blocking
    assert (
        session.execute(
            text("select canonical_id from chain_product where id = :id"), {"id": product}
        ).scalar_one()
        == placed
    )


def test_when_every_candidate_name_is_taken_the_item_waits(session: Session) -> None:
    ids = _seed(session)
    taken = {}
    for name, sku in (
        ("Pizza especial", "b1"),
        ("Pizza especial (albahaca)", "b2"),
        ("Pizza especial (albahaca, natural)", "b3"),
    ):
        canonical = _new_canonical(session, ids["pizza_especial"], name)
        held = ids["product"](sku, "Pizza especial antigua", canonical)
        _set_value(session, held, "sabor", "natural")
        _set_value(session, held, "aroma", "ajo")
        taken[name] = canonical
    product = ids["product"]("clash", "Pizza especial albahaca CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("albahaca", "albahaca")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial albahaca CADENA 400 g"))

    assert agent.place(session, placement) is None
    assert agent.summary.unplaced == 1
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    assert "waiting: name clash" in reason
    for canonical_id in taken.values():
        assert str(canonical_id) in reason


def test_a_new_card_recheck_cannot_be_mistaken_for_an_unresolved_lookup(session: Session) -> None:
    ids = _seed(session)
    first = ids["product"]("20", "Pizza de jamón barbacoa MARCA 400 g")
    second = ids["product"]("21", "Pizza de jamón barbacoa OTRA 400 g")
    client = FakeClient(haiku=[])
    agent = _agent(client, load_index(session), schema_from_db(session))
    answer = Answer("nueva", 0, ids["pizza_jamon"], "Pizza de jamón barbacoa", "new")
    # Two name-based decisions were made before either product was placed.
    a = Placement(_item(first, "Pizza de jamón barbacoa MARCA 400 g"), answer, "opus", "new")
    b = Placement(_item(second, "Pizza de jamón barbacoa OTRA 400 g"), answer, "opus", "new")
    made = agent.place(session, a)
    assert made is not None
    client.answers["haiku"] += [
        {"decision": "ficha", "ficha": made, "hoja": 0, "nombre": "", "motivo": "same"},
        {"mismo": "si", "motivo": "reviewed"},
    ]

    assert agent.place(session, b) == made
    assert _systems(client)[0] == ENTRY_SYSTEM
    assert f"ficha {made} «Pizza de jamón barbacoa»" in client.prompts[0][1]
    assert (agent.summary.created, agent.summary.joined, agent.summary.unplaced) == (1, 1, 0)


def test_after_a_name_clash_the_next_item_joins_the_new_canonical(session: Session) -> None:
    ids = _seed(session)
    first = ids["product"]("20", "Pizza de jamón barbacoa MARCA 400 g")
    second = ids["product"]("21", "Pizza de jamón barbacoa OTRA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza de jamón"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
            leaf(ids["pizza_jamon"], "Pizza de jamón"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placements = agent.decide_all(
        [
            _item(first, "Pizza de jamón barbacoa MARCA 400 g"),
            _item(second, "Pizza de jamón barbacoa OTRA 400 g"),
        ]
    )

    made = agent.place(session, placements[0])
    joined = agent.place(session, placements[1])

    assert made is not None
    assert made != ids["canonical"]
    assert joined == made
    assert (agent.summary.created, agent.summary.joined) == (1, 1)


def test_a_canonical_a_flyer_item_created_is_not_reused_for_other_values(
    session: Session,
) -> None:
    # A flyer item has no product, so its new canonical holds no active product yet; a later
    # item with the same name and other values must still get a canonical of its own.
    ids = _seed(session)
    first = EntryItem(
        "cadena", "Pizza barbacoa CADENA 400 g", D("0.4"), "kg", 1, D("3.20"), flyer_ref="1:1:1:1"
    )
    second = EntryItem(
        "cadena", "Pizza trufada CADENA 400 g", D("0.4"), "kg", 1, D("3.40"), flyer_ref="1:1:1:2"
    )
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza de prueba"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
            leaf(ids["pizza_jamon"], "Pizza de prueba"),
            values(sabor=("trufa", "trufada"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placements = agent.decide_all([first, second])

    made = agent.place(session, placements[0])
    other = agent.place(session, placements[1])

    assert made is not None
    assert other is not None
    assert other != made
    assert agent.summary.created == 2


def test_an_unfinished_canonical_that_could_be_the_item_is_judged(session: Session) -> None:
    ids = _seed(session)
    incomplete = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    held = ids["product"]("holder", "Pizza especial antigua", incomplete)
    _set_value(session, held, "sabor", "natural")
    _set_value(session, held, "aroma", None, status="unknown")
    product = ids["product"]("item", "Pizza especial albahaca CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("albahaca", "albahaca")),
            joins(incomplete),
            {"mismo": "si", "motivo": "r"},
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial albahaca CADENA 400 g"))

    assert agent.place(session, placement) == incomplete
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    assert f"judged against: {incomplete}" in reason


def test_a_canonical_of_the_same_name_is_judged_when_the_values_say_nothing_new(
    session: Session,
) -> None:
    # «Pizza especial de ajo» read with garlic as an aroma is no other article than the one whose
    # products nobody read that aroma on.
    ids = _seed(session)
    twin = _new_canonical(session, ids["pizza_especial"], "Pizza especial de ajo")
    held = ids["product"]("holder", "Pizza especial de ajo antigua", twin)
    _set_value(session, held, "sabor", "natural")
    _set_value(session, held, "aroma", None, status="not_applicable")
    product = ids["product"]("item", "Pizza especial de ajo CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial de ajo"),
            values(sabor=("natural", ""), aroma=("ajo", "ajo")),
            joins(twin),
            {"mismo": "si", "motivo": "r"},
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial de ajo CADENA 400 g"))

    assert agent.place(session, placement) == twin
    assert agent.summary.created == 0


def test_the_comparisons_asked_ahead_are_not_asked_again(session: Session) -> None:
    ids = _seed(session)
    incomplete = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    held = ids["product"]("holder", "Pizza especial antigua", incomplete)
    _set_value(session, held, "sabor", "natural")
    _set_value(session, held, "aroma", None, status="unknown")
    product = ids["product"]("item", "Pizza especial albahaca CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("albahaca", "albahaca")),
            joins(incomplete),
            {"mismo": "si", "motivo": "r"},
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial albahaca CADENA 400 g"))

    agent.judge_ahead(session, [placement, None])
    asked = len(client.prompts)
    assert agent.place(session, placement) == incomplete
    assert len(client.prompts) == asked


def test_a_leaflet_section_is_not_a_leaf_to_place_in(session: Session) -> None:
    ids = _seed(session)
    leaflet = session.execute(
        text(
            "insert into category (key, name, level, parent_id) "
            "select 'folleto_alimentacion_23_11', 'FOLLETO', 3, parent_id "
            "from category where id = :leaf returning id"
        ),
        {"leaf": ids["pizza_especial"]},
    ).scalar_one()
    offered = load_index(session).leaf_ids
    assert ids["pizza_especial"] in offered
    assert leaflet not in offered


def test_an_incompatible_incomplete_canonical_does_not_block(session: Session) -> None:
    ids = _seed(session)
    incomplete = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    held = ids["product"]("holder", "Pizza especial antigua", incomplete)
    _set_value(session, held, "sabor", "barbacoa")
    _set_value(session, held, "aroma", None, status="unknown")
    product = ids["product"]("item", "Pizza especial albahaca CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("albahaca", "albahaca")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial albahaca CADENA 400 g"))

    placed = agent.place(session, placement)

    assert placed is not None
    assert placed != incomplete
    assert agent.summary.created == 1


def test_the_fits_guard_stops_a_join(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza de jamón margarita CADENA 1 l")
    item = EntryItem(
        "cadena",
        "Pizza de jamón margarita CADENA 1 l",
        D("1"),
        "l",
        1,
        D("3.20"),
        product_id=product,
    )
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, item)

    assert agent.place(session, placement) is None
    assert agent.summary.unplaced == 1
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    assert "stopped: sold by l" in reason


def test_all_not_applicable_values_follow_decide_and_a_model_error_is_recorded(
    session: Session,
) -> None:
    ids = _seed(session)
    broken = ids["product"]("20", "Pizza margarita CADENA 400 g")
    good = ids["product"]("21", "Pizza de jamón OTRA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("no_aplica", ""), masa=("desconocido", "")),
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
            "this is not JSON",
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placements = agent.decide_all(
        [
            _item(broken, "Pizza margarita CADENA 400 g"),
            _item(good, "Pizza de jamón OTRA 400 g"),
        ]
    )

    assert agent.place(session, placements[0]) is None
    assert len(agent.summary.errors) == 1
    assert "Pizza margarita CADENA 400 g" in agent.summary.errors[0]
    # The run goes on with the next item.
    assert agent.place(session, placements[1]) == ids["canonical"]
    assert agent.summary.joined == 1


@pytest.mark.parametrize("answer", ["nuevo:pesto", "pesto"])
def test_an_answer_outside_the_closed_list_is_unknown(session: Session, answer: str) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza margarita CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=(answer, answer), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza margarita CADENA 400 g"))

    assert agent.place(session, placement) is None
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    assert "waiting: unknown sabor" in reason
    assert _stored(session, product)["sabor"] == ("unknown", None, "agreed")


def test_a_not_applicable_reading_matches_none_in_a_signature(session: Session) -> None:
    ids = _seed(session)
    canonical = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    held = ids["product"]("holder", "Pizza especial antigua", canonical)
    _set_value(session, held, "sabor", "natural")
    _set_value(session, held, "aroma", None, status="not_applicable")
    product = ids["product"]("item", "Pizza especial CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("no_aplica", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza especial CADENA 400 g"))

    assert agent.place(session, placement) == canonical
    assert agent.summary.joined == 1


def test_evidence_with_accents_and_capitals_matches_the_folded_name(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza barbacoa y trufa CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_gourmet"], "Pizza con trufa"),
            values(sabor=("trufa", "TRUFÁ"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza barbacoa y trufa CADENA 400 g"))

    assert agent.place(session, placement) is not None
    assert _stored(session, product)["sabor"] == ("value", "trufa", "agreed")


def test_a_fragment_does_not_match_inside_a_word(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza natural y trufa CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_gourmet"], "Pizza con trufa"),
            values(sabor=("barbacoa", "al"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza natural y trufa CADENA 400 g"))

    assert agent.place(session, placement) is None
    reason = session.execute(
        text("select reason from catalog_entry where chain_product_id = :id"), {"id": product}
    ).scalar_one()
    assert "waiting: unknown sabor" in reason


def test_the_silent_pack_value_keeps_its_value_without_evidence(session: Session) -> None:
    _seed(session)
    family = schema_from_db(session).families["pizzas"]

    readings = resolve_readings(
        "Pizza margarita Pack 6 latas CADENA 400 g",
        "pizza_jamon",
        family,
        {},
        {
            "sabor": ("natural", ""),
            "masa": ("desconocido", ""),
            "formato": ("pack_unidades", ""),
        },
    )

    assert (readings["formato"].status, readings["formato"].value) == ("value", "pack_unidades")


def test_a_flyer_item_stores_no_product_characteristic_row(session: Session) -> None:
    ids = _seed(session)
    item = EntryItem(
        "cadena",
        "Pizza de jamón margarita CADENA 400 g",
        D("0.4"),
        "kg",
        1,
        D("3.20"),
        flyer_ref="1:1:1:1",
    )
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, item)

    assert agent.place(session, placement) == ids["canonical"]
    stored = session.execute(
        text("select count(*) from product_characteristic where entry_run_id = :run"),
        {"run": agent.summary.run_id},
    ).scalar_one()
    assert stored == 0


def test_undo_keeps_a_row_that_existed_before_the_run(session: Session) -> None:
    ids = _seed(session)
    product = ids["product"]("20", "Pizza barbacoa MARCA 400 g")
    _set_value(session, product, "sabor", "natural", source="agreed")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_gourmet"], "Pizza barbacoa"),
            values(sabor=("barbacoa", "barbacoa"), masa=("desconocido", "")),
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placement = _placement(agent, _item(product, "Pizza barbacoa MARCA 400 g"))

    assert agent.place(session, placement) is not None
    # The run's insert did not overwrite the row that was already there.
    assert _stored(session, product)["sabor"] == ("value", "natural", "agreed")

    undo_entry(session, agent.summary.run_id)

    # Only the run's own rows go.
    assert _stored(session, product) == {"sabor": ("value", "natural", "agreed")}


def test_the_words_sin_mencion_are_read_as_silence(session: Session) -> None:
    # The prompt says «sin mención = natural» and models answer the label itself.
    _seed(session)
    family = schema_from_db(session).families["pizzas"]
    readings = resolve_readings(
        "Pizza margarita CADENA 400 g",
        "pizza_jamon",
        family,
        {},
        {"sabor": ("sin mención", ""), "masa": ("Sin mención", "")},
    )
    silent = {c.key: c.silent for c in family.for_leaf("pizza_jamon")}
    assert readings["sabor"].value == silent["sabor"]
    assert readings["sabor"].status == "value"


def test_equal_values_do_not_join_an_item_the_canonical_s_name_contradicts(
    session: Session,
) -> None:
    # «Salmón ahumado noruego» is not «Salmón salvaje de Alaska ahumado», whatever the values.
    ids = _seed(session)
    product = ids["product"]("20", "Pizza margarita CADENA 400 g")
    new = {
        "decision": "nueva",
        "ficha": 0,
        "hoja": ids["pizza_jamon"],
        "nombre": "Pizza margarita",
        "motivo": "no lleva jamón",
    }
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_jamon"], "Pizza margarita"),
            values(sabor=("natural", ""), masa=("desconocido", "")),
            new,
        ],
        opus=[new],
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placed = agent.place(session, _placement(agent, _item(product, "Pizza margarita CADENA 400 g")))
    assert placed not in (None, ids["canonical"])
    assert str(ids["canonical"]) in client.prompts[2][1]


def test_a_canonical_that_says_more_than_the_item_is_judged_and_not_duplicated(
    session: Session,
) -> None:
    # «Miel de azahar» exists with the origin another chain printed; the new one is silent.
    ids = _seed(session)
    fuller = _new_canonical(session, ids["pizza_especial"], "Pizza especial")
    held = ids["product"]("holder", "Pizza especial antigua", fuller)
    _set_value(session, held, "sabor", "barbacoa")
    _set_value(session, held, "aroma", "ajo")
    product = ids["product"]("item", "Pizza especial CADENA 400 g")
    client = FakeClient(
        haiku=[
            leaf(ids["pizza_especial"], "Pizza especial"),
            values(sabor=("natural", ""), aroma=("no_aplica", "")),
            joins(fuller),
            {"mismo": "si", "motivo": "r"},
        ]
    )
    agent = _agent(client, load_index(session), schema_from_db(session))
    placed = agent.place(session, _placement(agent, _item(product, "Pizza especial CADENA 400 g")))
    assert placed == fuller
    assert agent.summary.created == 0
