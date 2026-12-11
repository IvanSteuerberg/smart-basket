"""Canonical merges by identity key and by model judge, reversible (iteration 21 E2).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
pgvector and pg_trgm. Names and embeddings are synthetic.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import catalog_cli
from smart_basket.agent.catalog_merge import (
    MergeCandidate,
    MergeGroup,
    MergeKind,
    MergeVerdict,
    apply_merge,
    drops_model_classified_tokens,
    follow_merges,
    judge_candidates,
    judged_candidates,
    plan_key_merges,
    undo_merge,
    undo_merge_run,
)
from smart_basket.db.migrate import alembic_config
from smart_basket.matching.attributes import (
    Attribute,
    AttributeClass,
    AttributeClasses,
    AttributeSource,
)
from smart_basket.matching.embeddings import EMBEDDING_DIMENSIONS

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


def vector(*coordinates: float) -> list[float]:
    """A 768-dimension vector with the given leading coordinates and zeros elsewhere."""
    assert len(coordinates) <= EMBEDDING_DIMENSIONS
    return [*coordinates, *([0.0] * (EMBEDDING_DIMENSIONS - len(coordinates)))]


def classes() -> AttributeClasses:
    """The attribute classes the tests plan with, built by hand (E1 not needed)."""
    return AttributeClasses(
        [
            Attribute("integral", AttributeClass.IDENTITY, AttributeSource.AUTHOR),
            Attribute("sabor:fresa", AttributeClass.IDENTITY, AttributeSource.AUTHOR),
            Attribute("gama_oro", AttributeClass.PREFERENCE, AttributeSource.AUTHOR),
            Attribute("mini", AttributeClass.SIZE, AttributeSource.AUTHOR),
        ]
    )


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic catalog."""

    session: Session
    chain_id: int
    zone_id: int
    categories: dict[str, int]
    chain_categories: dict[str, int]


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Iterator[World]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


def add_canonical(
    world: World,
    name: str,
    *,
    category_key: str = "hogar",
    base_unit: str = "l",
    variant_key: str = "",
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
    merged_into: int | None = None,
) -> int:
    return world.session.execute(
        text(
            "insert into canonical_product "
            "  (category_id, name, variant_key, base_unit, embedding, embedding_model, "
            "   merged_into) "
            "values (:category, :name, :variant, :unit, cast(:vec as vector), :model, :merged) "
            "returning id"
        ),
        {
            "category": world.categories[category_key],
            "name": name,
            "variant": variant_key,
            "unit": base_unit,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
            "merged": merged_into,
        },
    ).scalar_one()


def add_product(
    world: World,
    sku: str,
    name: str,
    *,
    canonical_id: int | None = None,
    match_method: str | None = None,
    base_quantity: Decimal | None = Decimal("1"),
    base_unit: str | None = "l",
    pack_count: int = 1,
    embedding: Sequence[float] | None = None,
    embedding_model: str | None = None,
) -> int:
    if canonical_id is not None and match_method is None:
        match_method = "rule"
    return world.session.execute(
        text(
            "insert into chain_product "
            "  (chain_id, chain_sku, name, chain_category_id, canonical_id, match_method, "
            "   base_quantity, base_unit, pack_count, embedding, embedding_model) "
            "values (:chain, :sku, :name, :category, :canonical, :method, :quantity, :unit, "
            "        :pack, cast(:vec as vector), :model) returning id"
        ),
        {
            "chain": world.chain_id,
            "sku": sku,
            "name": name,
            "category": world.chain_categories["hogar"],
            "canonical": canonical_id,
            "method": match_method,
            "quantity": base_quantity,
            "unit": base_unit,
            "pack": pack_count,
            "vec": None if embedding is None else _literal(embedding),
            "model": embedding_model,
        },
    ).scalar_one()


def set_attribute(world: World, token: str, cls: AttributeClass) -> None:
    world.session.execute(
        text(
            "insert into variant_attribute (token, class, source) "
            "values (:token, :class, 'author') "
            "on conflict (token) do update set class = excluded.class"
        ),
        {"token": token, "class": cls.value},
    )


def canonical_row(session: Session, canonical_id: int):
    return session.execute(
        text(
            "select id, category_id, name, variant_key, base_unit, embedding::text as embedding, "
            "  embedding_model, merged_into from canonical_product where id = :id"
        ),
        {"id": canonical_id},
    ).one()


def product_rows(session: Session, product_ids: Sequence[int]) -> dict[int, object]:
    rows = session.execute(
        text("select id, canonical_id, preference_tags from chain_product where id = any(:ids)"),
        {"ids": list(product_ids)},
    ).all()
    return {row.id: row for row in rows}


def _literal(embedding: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in embedding) + "]"


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate canonical_merge, canonical_split, variant_attribute, agent_step, "
            "agent_run, price_current, chain_product_zone, chain_product, canonical_product, "
            "category_closure, category, chain_category, zone, chain restart identity cascade"
        )
    )
    chain_id = session.execute(
        text("insert into chain (code, name) values ('mercadona', 'Mercadona') returning id")
    ).scalar_one()
    zone_id = session.execute(
        text(
            "insert into zone (chain_id, kind, code, name) "
            "values (:chain, 'chain', 'z1', 'Zona 1') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    category_id = session.execute(
        text(
            "insert into category (key, name, level, base_unit) "
            "values ('hogar', 'Leche', 1, null) returning id"
        )
    ).scalar_one()
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) values (:id, :id, 0)"
        ),
        {"id": category_id},
    )
    chain_category_id = session.execute(
        text(
            "insert into chain_category (chain_id, code, name, category_id) "
            "values (:chain, '1', 'Leche', :category) returning id"
        ),
        {"chain": chain_id, "category": category_id},
    ).scalar_one()
    return World(
        session=session,
        chain_id=chain_id,
        zone_id=zone_id,
        categories={"hogar": category_id},
        chain_categories={"hogar": chain_category_id},
    )


def test_plans_one_key_group_with_the_identity_canonical_as_target(db: World) -> None:
    plain = add_canonical(db, "Leche — integral", variant_key="integral")
    mini = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    range_ = add_canonical(db, "Leche — gama oro integral", variant_key="gama_oro|integral")
    for canonical_id in (plain, mini, range_):
        add_product(db, f"p-{canonical_id}", "Leche integral", canonical_id=canonical_id)

    groups = plan_key_merges(db.session, classes())

    assert len(groups) == 1
    group = groups[0]
    assert group.kind is MergeKind.KEY
    assert group.target_canonical_id == plain
    assert set(group.source_canonical_ids) == {mini, range_}


def test_groups_by_the_unit_the_products_are_sold_in(db: World) -> None:
    per_litre = add_canonical(db, "Napolitana — crema", variant_key="crema")
    stale = add_canonical(db, "Napolitana — crema mini", variant_key="crema|mini")
    add_product(db, "u-1", "Napolitana de crema", canonical_id=per_litre)
    add_product(db, "u-2", "Napolitana de crema", canonical_id=stale, base_unit="kg")

    groups = plan_key_merges(db.session, classes())

    stale_group = next(g for g in groups if stale in g.source_canonical_ids)
    assert stale_group.base_unit == "kg"
    assert per_litre not in (*stale_group.source_canonical_ids, stale_group.target_canonical_id)


def test_a_group_dropping_a_model_classified_token_is_flagged(db: World) -> None:
    plain = add_canonical(db, "Leche — integral", variant_key="integral")
    by_model = add_canonical(db, "Leche — integral confort", variant_key="confort|integral")
    by_author = add_canonical(db, "Leche — gama oro integral", variant_key="gama_oro|integral")
    for canonical_id in (plain, by_model, by_author):
        add_product(db, f"m-{canonical_id}", "Leche integral", canonical_id=canonical_id)
    model_classes = AttributeClasses(
        [
            Attribute("integral", AttributeClass.IDENTITY, AttributeSource.AUTHOR),
            Attribute("gama_oro", AttributeClass.PREFERENCE, AttributeSource.AUTHOR),
            Attribute("confort", AttributeClass.PREFERENCE, AttributeSource.LLM, model="m"),
        ]
    )
    group = plan_key_merges(db.session, model_classes)[0]
    author_only = MergeGroup(
        group.category_id,
        group.base_unit,
        group.identity_key,
        group.kind,
        (by_author,),
        plain,
        "test",
    )

    assert drops_model_classified_tokens(db.session, model_classes, group)
    assert not drops_model_classified_tokens(db.session, model_classes, author_only)


def test_plans_a_lone_canonical_that_still_has_non_identity_tokens(db: World) -> None:
    lone = add_canonical(db, "Leche — mini fresa", variant_key="mini|sabor:fresa")
    add_product(db, "lone", "Leche fresa", canonical_id=lone)

    groups = plan_key_merges(db.session, classes())

    assert len(groups) == 1
    assert groups[0].target_canonical_id is None
    assert groups[0].source_canonical_ids == (lone,)
    assert groups[0].identity_key == "sabor:fresa"


def test_never_groups_different_units_or_leaves(db: World) -> None:
    litre = add_canonical(db, "Leche — integral", variant_key="integral", base_unit="l")
    preference = add_canonical(
        db, "Leche — gama oro integral", variant_key="gama_oro|integral", base_unit="l"
    )
    kilo = add_canonical(db, "Leche (kg) — integral", variant_key="integral", base_unit="kg")
    other_category = db.session.execute(
        text(
            "insert into category (key, name, level, base_unit) "
            "values ('bebidas', 'Bebidas', 1, null) returning id"
        )
    ).scalar_one()
    db.session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) values (:id, :id, 0)"
        ),
        {"id": other_category},
    )
    db.categories["bebidas"] = other_category
    other_leaf = add_canonical(
        db,
        "Bebidas — integral",
        variant_key="integral",
        category_key="bebidas",
        base_unit="l",
    )
    for canonical_id in (litre, preference, other_leaf):
        add_product(db, f"u-{canonical_id}", "Refresco integral", canonical_id=canonical_id)
    add_product(db, f"u-{kilo}", "Leche integral en polvo", canonical_id=kilo, base_unit="kg")

    groups = plan_key_merges(db.session, classes())

    assert len(groups) == 1
    assert groups[0].target_canonical_id == litre
    assert set(groups[0].source_canonical_ids) == {preference}


def test_applies_a_merge_and_moves_products_with_preference_tags(db: World) -> None:
    set_attribute(db, "gama_oro", AttributeClass.PREFERENCE)
    set_attribute(db, "mini", AttributeClass.SIZE)
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    preference = add_canonical(db, "Leche — gama oro integral", variant_key="gama_oro|integral")
    size = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    target_product = add_product(db, "t", "Leche integral", canonical_id=target)
    preference_product = add_product(db, "p", "Leche gama oro", canonical_id=preference)
    size_product = add_product(db, "s", "Leche mini", canonical_id=size)
    group = plan_key_merges(db.session, classes())[0]

    result = apply_merge(db.session, group, run_id=None, dry_run=False)

    assert result.merge_id is not None
    assert result.target_created is False
    assert result.moved_products == 2
    moved = product_rows(db.session, (target_product, preference_product, size_product))
    assert moved[preference_product].canonical_id == target
    assert moved[size_product].canonical_id == target
    assert moved[preference_product].preference_tags == ["gama_oro"]
    assert moved[size_product].preference_tags == []
    assert canonical_row(db.session, preference).merged_into == target
    assert canonical_row(db.session, size).merged_into == target
    merge = db.session.execute(
        text("select target_canonical_id, kind, sources, target_created from canonical_merge")
    ).one()
    assert merge.target_canonical_id == target
    assert merge.kind == "key"
    assert merge.target_created is False
    assert {source["canonical_id"]: source["product_ids"] for source in merge.sources} == {
        preference: [preference_product],
        size: [size_product],
    }


def test_creates_the_identity_canonical_with_the_mean_embedding(db: World) -> None:
    set_attribute(db, "gama_oro", AttributeClass.PREFERENCE)
    set_attribute(db, "mini", AttributeClass.SIZE)
    first = add_canonical(
        db,
        "Leche — integral mini",
        variant_key="integral|mini",
        embedding=vector(1.0),
        embedding_model="fake",
    )
    second = add_canonical(
        db,
        "Leche — gama oro integral",
        variant_key="gama_oro|integral",
        embedding=vector(0.0),
        embedding_model="fake",
    )
    add_product(
        db,
        "a",
        "Leche integral mini",
        canonical_id=first,
        embedding=vector(1.0),
        embedding_model="fake",
    )
    add_product(
        db,
        "b",
        "Leche gama oro",
        canonical_id=second,
        embedding=vector(0.0),
        embedding_model="fake",
    )
    group = plan_key_merges(db.session, classes())[0]
    assert group.target_canonical_id is None

    result = apply_merge(db.session, group, run_id=None, dry_run=False)

    assert result.target_created is True
    created = canonical_row(db.session, result.target_canonical_id)
    assert created.variant_key == "integral"
    assert created.name == "Leche — integral"
    assert created.base_unit == "l"
    assert created.embedding_model == "fake"
    assert "0.5" in created.embedding
    assert result.moved_products == 2


def test_dry_run_reports_without_writing(db: World) -> None:
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    product = add_product(db, "only", "Leche mini", canonical_id=source)
    group = plan_key_merges(db.session, classes())[0]

    result = apply_merge(db.session, group, run_id=None, dry_run=True)

    assert result.merge_id is None
    assert result.target_canonical_id == target
    assert result.moved_products == 1
    assert canonical_row(db.session, source).merged_into is None
    assert product_rows(db.session, (product,))[product].canonical_id == source
    assert db.session.execute(text("select count(*) from canonical_merge")).scalar_one() == 0


def test_undo_returns_products_and_restores_the_sources(db: World) -> None:
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    product = add_product(db, "undo", "Leche mini", canonical_id=source)
    group = plan_key_merges(db.session, classes())[0]
    result = apply_merge(db.session, group, run_id=None, dry_run=False)

    undone = undo_merge(db.session, result.merge_id)

    assert undone.products_returned == 1
    assert undone.canonicals_restored == (source,)
    assert undone.target_retired is False
    assert product_rows(db.session, (product,))[product].canonical_id == source
    assert canonical_row(db.session, source).merged_into is None
    assert canonical_row(db.session, target).merged_into is None
    assert (
        db.session.execute(
            text("select undone_at from canonical_merge where id = :id"),
            {"id": result.merge_id},
        ).scalar_one()
        is not None
    )


def test_undo_retires_a_created_target_left_empty(db: World) -> None:
    set_attribute(db, "gama_oro", AttributeClass.PREFERENCE)
    first = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    second = add_canonical(db, "Leche — gama oro integral", variant_key="gama_oro|integral")
    product = add_product(db, "created", "Leche integral mini", canonical_id=first)
    group = plan_key_merges(db.session, classes())[0]
    result = apply_merge(db.session, group, run_id=None, dry_run=False)

    undone = undo_merge(db.session, result.merge_id)

    assert undone.target_retired is True
    assert product_rows(db.session, (product,))[product].canonical_id == first
    assert canonical_row(db.session, result.target_canonical_id).merged_into == first
    assert canonical_row(db.session, first).merged_into is None
    assert canonical_row(db.session, second).merged_into is None


def test_undo_refuses_a_target_merged_into_another(db: World) -> None:
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    add_product(db, "negative", "Leche mini", canonical_id=source)
    result = apply_merge(
        db.session, plan_key_merges(db.session, classes())[0], run_id=None, dry_run=False
    )
    other = add_canonical(db, "Leche — integral cero", variant_key="integral|zero")
    db.session.execute(
        text("update canonical_product set merged_into = :other where id = :target"),
        {"other": other, "target": target},
    )

    with pytest.raises(ValueError, match="merged into"):
        undo_merge(db.session, result.merge_id)


def test_undo_refuses_a_split_of_the_target_created_after_the_merge(db: World) -> None:
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    add_product(db, "split", "Leche mini", canonical_id=source)
    result = apply_merge(
        db.session, plan_key_merges(db.session, classes())[0], run_id=None, dry_run=False
    )
    db.session.execute(
        text(
            "insert into canonical_split "
            "  (source_canonical_id, kind, children, created_at) "
            "values (:source, 'unit', '[]'::jsonb, now() + interval '1 second')"
        ),
        {"source": target},
    )

    with pytest.raises(ValueError, match="active split"):
        undo_merge(db.session, result.merge_id)


def test_undo_run_reverses_every_merge_newest_first(db: World) -> None:
    from smart_basket.agent import trace

    run_id = trace.create_run(db.session, agent_name="catalog_merge", policy_name="identity_key")
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    add_product(db, "run", "Leche mini", canonical_id=source)
    result = apply_merge(
        db.session, plan_key_merges(db.session, classes())[0], run_id=run_id, dry_run=False
    )

    undone = undo_merge_run(db.session, run_id)

    assert [item.merge_id for item in undone] == [result.merge_id]
    assert undone[0].products_returned == 1
    assert canonical_row(db.session, target).merged_into is None


def test_judged_candidates_filter_by_embedding_trigram_and_guards(db: World) -> None:
    first = add_canonical(
        db,
        "Bebida A",
        variant_key="desnatada",
        embedding=vector(1.0),
        embedding_model="fake",
    )
    second = add_canonical(
        db,
        "Bebida A pack",
        variant_key="entera",
        embedding=vector(1.0),
        embedding_model="fake",
    )
    same_identity = add_canonical(
        db,
        "Bebida A dup",
        variant_key="desnatada",
        embedding=vector(1.0),
        embedding_model="fake",
    )
    reviewed = add_canonical(
        db,
        "Bebida A extra",
        variant_key="entera",
        embedding=vector(1.0),
        embedding_model="fake",
    )
    for index, canonical_id in enumerate((first, second, same_identity)):
        add_product(db, f"j-{index}", "Bebida A", canonical_id=canonical_id)
    add_product(db, "j-review", "Bebida A extra", canonical_id=reviewed, match_method="review")

    candidates = judged_candidates(db.session, classes())

    pairs = {(item.canonical_id, item.other_canonical_id) for item in candidates}
    assert (first, second) in pairs
    assert (first, same_identity) not in pairs
    # A reviewed canonical can be a target of an unlocked one, never paired with another locked.
    assert (first, reviewed) in pairs
    candidate = next(item for item in candidates if item.other_canonical_id == second)
    assert candidate.cosine == pytest.approx(1.0)
    assert candidate.trigram >= 0.4


class FakeProvider:
    """An `LLMProvider` that replays canned JSON answers and records its prompts."""

    name = "fake"
    model = "fake-model"

    def __init__(self, answers: list[object]) -> None:
        self.answers = list(answers)
        self.prompts: list[tuple[str, str, object]] = []

    def generate_json(self, system: str, user: str, schema: object):
        self.prompts.append((system, user, schema))
        return self.answers.pop(0)


def test_judge_accepts_rejects_fills_missing_and_retries(db: World) -> None:
    ids = [
        add_canonical(
            db,
            f"Bebida {index}",
            variant_key=variant,
            embedding=vector(1.0),
            embedding_model="fake",
        )
        for index, variant in enumerate(("desnatada", "entera", "desnatada", "entera"))
    ]
    for index, canonical_id in enumerate(ids):
        add_product(db, f"judge-{index}", "Bebida", canonical_id=canonical_id)
    candidates = [
        MergeCandidate(ids[0], ids[1], db.categories["hogar"], "l", 1.0, 0.8),
        MergeCandidate(ids[1], ids[2], db.categories["hogar"], "l", 1.0, 0.8),
        MergeCandidate(ids[0], ids[3], db.categories["hogar"], "l", 1.0, 0.8),
    ]
    provider = FakeProvider(
        [
            {},  # invalid: one corrective retry
            {
                "verdicts": [
                    {"pair": 0, "same_product": True, "reason": "same product"},
                    {"pair": 1, "same_product": False, "reason": "differ"},
                ]
            },
        ]
    )

    verdicts = judge_candidates(provider, db.session, candidates)

    assert len(provider.prompts) == 2
    assert [verdict.same_product for verdict in verdicts] == [True, False, False]
    assert verdicts[2].reason == "missing verdict"
    assert "[DATO_CATALOGO]" in provider.prompts[0][1]


def test_judged_components_target_the_canonical_with_most_products(db: World) -> None:
    ids = [
        add_canonical(db, f"Bebida {index}", variant_key=variant)
        for index, variant in enumerate(("desnatada", "entera", "desnatada"))
    ]
    add_product(db, "c-0", "Bebida", canonical_id=ids[0])
    for index in range(2):
        add_product(db, f"c-1-{index}", "Bebida", canonical_id=ids[1])
    add_product(db, "c-2", "Bebida", canonical_id=ids[2])
    candidates = [
        MergeCandidate(ids[0], ids[1], db.categories["hogar"], "l", 1.0, 0.8),
        MergeCandidate(ids[1], ids[2], db.categories["hogar"], "l", 1.0, 0.8),
    ]
    verdicts = [MergeVerdict(candidate, True, "same") for candidate in candidates]

    groups = catalog_cli._judged_groups(db.session, classes(), verdicts)

    assert len(groups) == 1
    assert groups[0].kind is MergeKind.JUDGED
    assert groups[0].target_canonical_id == ids[1]
    assert set(groups[0].source_canonical_ids) == {ids[0], ids[2]}


def test_judged_components_never_merge_by_transitivity(db: World) -> None:
    ids = [
        add_canonical(db, f"Bebida {index}", variant_key=variant)
        for index, variant in enumerate(("desnatada", "entera", "semidesnatada"))
    ]
    add_product(db, "t-0", "Bebida", canonical_id=ids[0])
    add_product(db, "t-1", "Bebida", canonical_id=ids[1])
    for index in range(2):
        add_product(db, f"t-2-{index}", "Bebida", canonical_id=ids[2])
    candidates = [
        MergeCandidate(ids[0], ids[1], db.categories["hogar"], "l", 1.0, 0.8),
        MergeCandidate(ids[1], ids[2], db.categories["hogar"], "l", 1.0, 0.8),
    ]
    verdicts = [MergeVerdict(candidate, True, "same") for candidate in candidates]

    groups = catalog_cli._judged_groups(db.session, classes(), verdicts)

    assert len(groups) == 1
    assert groups[0].target_canonical_id == ids[2]
    assert groups[0].source_canonical_ids == (ids[1],)


def test_judged_groups_use_the_unit_the_products_are_sold_in(db: World) -> None:
    # The stored unit says litres, but every product is sold by the kilo: the group must carry
    # the kilo, or applying it fails with "another base unit".
    ids = [add_canonical(db, f"Queso {index}", base_unit="l") for index in range(2)]
    add_product(db, "u-0", "Queso", canonical_id=ids[0], base_unit="kg")
    for index in range(2):
        add_product(db, f"u-1-{index}", "Queso", canonical_id=ids[1], base_unit="kg")
    candidate = MergeCandidate(ids[0], ids[1], db.categories["hogar"], "kg", 1.0, 0.8)

    (group,) = catalog_cli._judged_groups(
        db.session, classes(), [MergeVerdict(candidate, True, "s")]
    )
    result = apply_merge(db.session, group, run_id=None, dry_run=True)

    assert group.base_unit == "kg"
    assert result.moved_products == 1


def test_merge_keys_cli_dry_run_writes_the_report(
    db: World, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    add_product(db, "cli", "Leche integral", canonical_id=source)
    report = tmp_path / "merge.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))
    monkeypatch.setattr(catalog_cli, "load_attribute_classes", lambda session: classes())

    code = catalog_cli.main(["merge-keys", "--dry-run", "--report", str(report)])

    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["groups"][0]["target_canonical_id"] == base
    assert payload["groups"][0]["moved_products"] == 1


def test_merge_keys_cli_skips_rejected_groups(
    db: World, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    add_product(db, "cli-skip", "Leche integral", canonical_id=source)
    rejected = tmp_path / "rejected.json"
    rejected.write_text(json.dumps([[db.categories["hogar"], "integral"]]), encoding="utf-8")
    report = tmp_path / "merge.json"
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))
    monkeypatch.setattr(catalog_cli, "load_attribute_classes", lambda session: classes())

    code = catalog_cli.main(
        ["merge-keys", "--dry-run", "--skip-groups", str(rejected), "--report", str(report)]
    )

    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert all(group["identity_key"] != "integral" for group in payload["groups"])


def test_undo_merge_cli_restores_products(db: World, monkeypatch: pytest.MonkeyPatch) -> None:
    target = add_canonical(db, "Leche — integral", variant_key="integral")
    source = add_canonical(db, "Leche — integral mini", variant_key="integral|mini")
    product = add_product(db, "cli-undo", "Leche mini", canonical_id=source)
    result = apply_merge(
        db.session, plan_key_merges(db.session, classes())[0], run_id=None, dry_run=False
    )
    monkeypatch.setattr(catalog_cli, "session_scope", lambda: contextlib.nullcontext(db.session))

    args = argparse.Namespace(merge_id=result.merge_id, run_id=None)
    code = catalog_cli._undo_merge(args)

    assert code == 0
    assert product_rows(db.session, (product,))[product].canonical_id == source
    assert canonical_row(db.session, target).merged_into is None


def test_judged_candidates_never_pair_two_locked_canonicals(db: World) -> None:
    ids = [
        add_canonical(
            db,
            f"Bebida B {index}",
            variant_key=variant,
            embedding=vector(1.0),
            embedding_model="fake",
        )
        for index, variant in enumerate(("desnatada", "entera"))
    ]
    add_product(db, "lock-0", "Bebida B", canonical_id=ids[0], match_method="review")
    add_product(db, "lock-1", "Bebida B", canonical_id=ids[1], match_method="ean")

    assert judged_candidates(db.session, classes()) == []


def test_judged_components_never_move_a_locked_canonical(db: World) -> None:
    ids = [
        add_canonical(db, f"Bebida C {index}", variant_key=variant)
        for index, variant in enumerate(("desnatada", "entera", "semi"))
    ]
    add_product(db, "lk-0", "Bebida", canonical_id=ids[0], match_method="review")
    for index in range(3):
        add_product(db, f"lk-1-{index}", "Bebida", canonical_id=ids[1])
    add_product(db, "lk-2", "Bebida", canonical_id=ids[2])
    candidates = [
        MergeCandidate(ids[0], ids[1], db.categories["hogar"], "l", 1.0, 0.8),
        MergeCandidate(ids[0], ids[2], db.categories["hogar"], "l", 1.0, 0.8),
    ]
    verdicts = [MergeVerdict(candidate, True, "same") for candidate in candidates]

    groups = catalog_cli._judged_groups(db.session, classes(), verdicts)

    assert [group.target_canonical_id for group in groups] == [ids[0]]
    assert set(groups[0].source_canonical_ids) == {ids[1], ids[2]}


def test_judge_rejects_a_batch_whose_call_fails(db: World) -> None:
    from smart_basket.llm.base import LLMError

    ids = [
        add_canonical(db, f"Bebida D {index}", variant_key=variant)
        for index, variant in enumerate(("desnatada", "entera"))
    ]

    class FailingProvider(FakeProvider):
        def generate_json(self, system: str, user: str, schema: object):
            raise LLMError("timeout")

    candidates = [MergeCandidate(ids[0], ids[1], db.categories["hogar"], "l", 1.0, 0.8)]

    verdicts = judge_candidates(FailingProvider([]), db.session, candidates)

    assert [verdict.same_product for verdict in verdicts] == [False]
    assert verdicts[0].reason.startswith("model error")


def test_products_back_on_sale_on_a_retired_canonical_follow_its_merges(db):
    live = add_canonical(db, "Lejía")
    middle = add_canonical(db, "Lejía normal", merged_into=live)
    first = add_canonical(db, "Lejía clásica", merged_into=middle)
    back = add_product(db, "b1", "Lejía clásica 2 l", canonical_id=first)
    gone = add_product(db, "b2", "Lejía clásica 4 l", canonical_id=first)
    db.session.execute(
        text("update chain_product set is_active = false where id = :id"), {"id": gone}
    )

    assert follow_merges(db.session) == 1

    rows = product_rows(db.session, [back, gone])
    assert rows[back].canonical_id == live
    assert rows[gone].canonical_id == first
    assert follow_merges(db.session) == 0
