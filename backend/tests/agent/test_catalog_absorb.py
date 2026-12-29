"""Absorbing single-chain canonicals into other chains' same product (iteration 21, Ola 2).

Runs against the disposable PostgreSQL of the merge tests, inside a rolled-back transaction.
Names and embeddings are synthetic.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_absorb import (
    AbsorbCase,
    AbsorbVerdict,
    absorb_cases,
    absorb_groups,
    judge_absorb,
)
from smart_basket.agent.catalog_merge import MergeKind, apply_merge, undo_merge
from smart_basket.llm.base import LLMError
from tests.agent.test_catalog_merge import (  # noqa: F401
    URL,
    FakeProvider,
    World,
    _seed,
    add_canonical,
    add_product,
    classes,
    engine,
    vector,
)

pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@pytest.fixture
def db(engine) -> Iterator[World]:  # noqa: F811
    """The rolled-back session of `test_catalog_merge`, seeded the same way."""
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


def second_chain(world: World) -> int:
    return world.session.execute(
        text("insert into chain (code, name) values ('dia', 'Dia') returning id")
    ).scalar_one()


def second_leaf(world: World) -> int:
    category_id = world.session.execute(
        text(
            "insert into category (key, name, level, base_unit) "
            "values ('leche_entera', 'Leche entera', 1, null) returning id"
        )
    ).scalar_one()
    world.session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) values (:id, :id, 0)"
        ),
        {"id": category_id},
    )
    world.categories["leche_entera"] = category_id
    return category_id


def move_to_chain(world: World, product_id: int, chain_id: int) -> None:
    world.session.execute(
        text("update chain_product set chain_id = :chain where id = :id"),
        {"chain": chain_id, "id": product_id},
    )


def test_cases_offer_other_chains_with_the_same_unit_best_first(db: World) -> None:
    other_chain = second_chain(db)
    second_leaf(db)
    single = add_canonical(db, "Leche — entera", embedding=vector(1.0, 0.1))
    same_chain = add_canonical(db, "Leche — entera bis", embedding=vector(1.0, 0.0))
    near = add_canonical(
        db, "Leche entera", category_key="leche_entera", embedding=vector(1.0, 0.2)
    )
    far = add_canonical(db, "Leche entera lejos", embedding=vector(1.0, 0.9))
    kilo = add_canonical(db, "Leche entera kilo", base_unit="kg", embedding=vector(1.0, 0.1))
    add_product(db, "s", "Leche entera", canonical_id=single)
    add_product(db, "sc", "Leche entera", canonical_id=same_chain)
    move_to_chain(db, add_product(db, "n", "Leche entera", canonical_id=near), other_chain)
    move_to_chain(db, add_product(db, "f", "Leche entera", canonical_id=far), other_chain)
    kilo_product = add_product(db, "k", "Leche entera", canonical_id=kilo, base_unit="kg")
    move_to_chain(db, kilo_product, other_chain)

    cases = {case.canonical_id: case for case in absorb_cases(db.session, min_cosine=0.75)}

    offered = [candidate for candidate, _ in cases[single].candidates]
    assert offered[0] == near  # another chain, another leaf, nearest
    assert same_chain not in offered  # only this chain sells it
    assert kilo not in offered  # another unit
    assert far in offered
    assert offered.index(far) > offered.index(near)


def test_cases_skip_locked_canonicals_and_weak_seeds(db: World) -> None:
    other_chain = second_chain(db)
    locked = add_canonical(db, "Leche — revisada", embedding=vector(1.0))
    weak = add_canonical(db, "Leche — lejana", embedding=vector(0.0, 1.0))
    target = add_canonical(db, "Leche", embedding=vector(1.0, 0.05))
    add_product(db, "l", "Leche", canonical_id=locked, match_method="review")
    add_product(db, "w", "Leche", canonical_id=weak)
    move_to_chain(db, add_product(db, "t", "Leche", canonical_id=target), other_chain)

    ids = {case.canonical_id for case in absorb_cases(db.session, seed_cosine=0.78)}

    assert locked not in ids
    assert weak not in ids


class _ChoiceProvider(FakeProvider):
    """Answers every case with the candidate `pick(pass, case)` returns."""

    def __init__(self, pick) -> None:
        super().__init__([])
        self.pick = pick
        self.calls = 0

    def generate_json(self, system: str, user: str, schema: object):
        self.prompts.append((system, user, schema))
        self.calls += 1
        cases = []
        for line in user.splitlines():
            if line.startswith("caso="):
                index = int(line.split(";")[0].removeprefix("caso="))
                x = int(line.split(";")[1].strip().removeprefix("X="))
                cases.append({"case": index, "choice": self.pick(self.calls, x), "reason": "r"})
        return {"cases": cases}


def test_only_unanimous_offered_choices_are_accepted(db: World) -> None:
    a, b, c = (add_canonical(db, f"Leche {name}") for name in ("a", "b", "c"))
    target, other = add_canonical(db, "Leche t"), add_canonical(db, "Leche o")
    cases = [
        AbsorbCase(a, ((target, 0.9), (other, 0.8))),
        AbsorbCase(b, ((target, 0.9), (other, 0.8))),
        AbsorbCase(c, ((target, 0.9),)),
    ]

    def pick(call: int, x: int) -> int | None:
        if x == a:
            return target  # unanimous
        if x == b:
            return target if call == 1 else other  # the passes disagree
        return 999_999  # an id never offered

    verdicts = {
        verdict.case.canonical_id: verdict
        for verdict in judge_absorb(_ChoiceProvider(pick), db.session, cases, passes=2, workers=1)
    }

    assert verdicts[a].target_canonical_id == target
    assert verdicts[b].target_canonical_id is None
    assert verdicts[b].choices == (target, other)
    assert verdicts[c].target_canonical_id is None


def test_a_failing_call_accepts_nothing(db: World) -> None:
    a, target = add_canonical(db, "Leche a"), add_canonical(db, "Leche t")

    class Failing(FakeProvider):
        def generate_json(self, system: str, user: str, schema: object):
            raise LLMError("timeout")

    verdicts = judge_absorb(Failing([]), db.session, [AbsorbCase(a, ((target, 0.9),))])

    assert verdicts[0].target_canonical_id is None
    assert verdicts[0].reasons[0].startswith("model error")


def test_groups_never_chain_or_move_a_target(db: World) -> None:
    a, b, c, d = (add_canonical(db, f"Leche {name}") for name in ("a", "b", "c", "d"))
    for canonical_id in (a, b, c, d):
        add_product(db, f"g-{canonical_id}", "Leche", canonical_id=canonical_id)

    def verdict(source: int, target: int) -> AbsorbVerdict:
        return AbsorbVerdict(AbsorbCase(source, ((target, 0.9),)), target, (target,), ("r",))

    # a -> b and b -> c: b is a target, so it stays and a joins it; c also takes d.
    groups = absorb_groups(db.session, classes(), [verdict(a, b), verdict(b, c), verdict(d, c)])

    assert [(group.target_canonical_id, group.source_canonical_ids) for group in groups] == [
        (b, (a,)),
        (c, (d,)),
    ]
    assert groups[0].kind is MergeKind.JUDGED
    assert groups[0].cross_leaf


@pytest.mark.parametrize("hidden", ["canonical", "member", "other_source"])
def test_absorption_rejects_conflicting_sugar_claims(db: World, hidden: str) -> None:
    target = add_canonical(db, "Leche sin azúcar" if hidden == "canonical" else "Leche")
    source = add_canonical(db, "Leche sin azúcares añadidos")
    add_product(db, "one", "Leche sin azúcares añadidos", canonical_id=source)
    name = "Leche sin azúcar" if hidden == "member" else "Leche"
    add_product(db, "two", name, canonical_id=target)
    sources = [source]
    if hidden == "other_source":
        sources.append(add_canonical(db, "Leche zero azúcar"))
    verdicts = [
        AbsorbVerdict(AbsorbCase(cid, ((target, 0.9),)), target, (target,), ("yes",))
        for cid in sources
    ]
    assert absorb_groups(db.session, classes(), verdicts) == []


def test_cross_leaf_absorption_moves_into_the_target_leaf_and_undoes(db: World) -> None:
    other_chain = second_chain(db)
    leaf = second_leaf(db)
    source = add_canonical(db, "Leche — entera sin azucares anadidos", variant_key="sin_azucares")
    target = add_canonical(db, "Leche entera", category_key="leche_entera")
    moved = add_product(db, "src", "Leche entera", canonical_id=source)
    move_to_chain(db, add_product(db, "tgt", "Leche entera", canonical_id=target), other_chain)
    verdict = AbsorbVerdict(AbsorbCase(source, ((target, 0.9),)), target, (target,), ("r",))
    (group,) = absorb_groups(db.session, classes(), [verdict])
    assert group.category_id == leaf

    result = apply_merge(db.session, group, run_id=None, dry_run=False)

    row = db.session.execute(
        text("select canonical_id, preference_tags from chain_product where id = :id"),
        {"id": moved},
    ).one()
    assert row.canonical_id == target
    assert "sin_azucares" in row.preference_tags  # the dropped token stays visible
    assert result.merge_id is not None

    undo_merge(db.session, result.merge_id)

    assert (
        db.session.execute(
            text("select canonical_id from chain_product where id = :id"), {"id": moved}
        ).scalar_one()
        == source
    )
