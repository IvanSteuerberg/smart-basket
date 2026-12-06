"""Autonomy gate and continuous blind audit of automatic catalog assignments (I21 E4)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_agent import (
    CatalogActionKind,
    CatalogCandidate,
    CatalogObservation,
    CatalogObservationKind,
    CatalogState,
)
from smart_basket.agent.catalog_gate import (
    DEFAULT_AUTO_TAU,
    GatedCatalogPolicy,
    audit_auto_assignments,
    load_auto_tau,
)
from smart_basket.agent.core import PolicyDecision
from tests.agent.test_catalog_executors import (  # noqa: F401
    World,
    _seed,
    add_canonical,
    add_product,
    engine,
)

DAY = date(2026, 12, 6)


@pytest.fixture
def db(engine) -> Iterator[World]:  # noqa: F811
    """The rolled-back session of `test_catalog_executors`, seeded the same way."""
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        world = _seed(session)
        yield world
        session.close()
        transaction.rollback()


class _FixedPolicy:
    """A policy that always returns the same candidate key."""

    name = "fixed"

    def __init__(self, key: str) -> None:
        self.key = key

    def choose(
        self,
        state: CatalogState,
        observation: CatalogObservation,
        candidates: Sequence[CatalogCandidate],
    ) -> PolicyDecision:
        return PolicyDecision(
            action_key=self.key,
            confidence=0.5,
            raw_response='{"action_key": "x"}',
            model_name="fake",
        )


def _assign(key: str, canonical_id: int, confidence: float) -> CatalogCandidate:
    return CatalogCandidate(
        key=key,
        kind=CatalogActionKind.ASIGNAR_CANONICO,
        args={"canonical_id": canonical_id, "confidence": confidence},
        label=key,
    )


def _kind(key: str, kind: CatalogActionKind) -> CatalogCandidate:
    return CatalogCandidate(key=key, kind=kind, args={"product_id": 1}, label=key)


def _candidates(*assigns: CatalogCandidate, review: bool = True) -> tuple[CatalogCandidate, ...]:
    items = list(assigns)
    if review:
        items.append(_kind("enviar_a_revision", CatalogActionKind.ENVIAR_A_REVISION))
    items.append(_kind("no_hacer_nada", CatalogActionKind.NO_HACER_NADA))
    return tuple(items)


def _observation() -> CatalogObservation:
    return CatalogObservation(
        kind=CatalogObservationKind.UNMATCHED_PRODUCT,
        summary="Leche sin canónico",
        product_id=1,
        details={"product_name": "Leche", "candidate_canonicals": []},
    )


def _gate(tau: float = 0.85) -> GatedCatalogPolicy:
    return GatedCatalogPolicy(_FixedPolicy("asignar_canonico:0"), tau=tau)


def test_the_gate_lets_the_top1_candidate_above_tau_through() -> None:
    candidates = _candidates(
        _assign("asignar_canonico:0", 1, 0.9), _assign("asignar_canonico:1", 2, 0.8)
    )

    decision = _gate().choose(CatalogState(), _observation(), candidates)

    assert decision.action_key == "asignar_canonico:0"
    assert decision.model_name == "fake"


def test_the_gate_sends_a_non_top1_choice_to_review() -> None:
    candidates = _candidates(
        _assign("asignar_canonico:0", 1, 0.9), _assign("asignar_canonico:1", 2, 0.8)
    )
    policy = GatedCatalogPolicy(_FixedPolicy("asignar_canonico:1"), tau=0.85)

    decision = policy.choose(CatalogState(), _observation(), candidates)

    assert decision.action_key == "enviar_a_revision"
    assert decision.confidence == 1.0
    assert '"gate": "top1_mismatch"' in (decision.raw_response or "")
    assert "action_key" in (decision.raw_response or "")


def test_the_gate_sends_a_top1_below_tau_to_review() -> None:
    candidates = _candidates(_assign("asignar_canonico:0", 1, 0.8))

    decision = _gate(0.85).choose(CatalogState(), _observation(), candidates)

    assert decision.action_key == "enviar_a_revision"
    assert '"gate": "below_tau"' in (decision.raw_response or "")


@pytest.mark.parametrize(
    "key",
    ["enviar_a_revision", "no_hacer_nada"],
)
def test_the_gate_passes_other_actions_untouched(key: str) -> None:
    candidates = _candidates(_assign("asignar_canonico:0", 1, 0.9))
    policy = GatedCatalogPolicy(_FixedPolicy(key), tau=0.85)

    decision = policy.choose(CatalogState(), _observation(), candidates)

    assert decision.action_key == key
    assert decision.raw_response == '{"action_key": "x"}'


def test_the_gate_sends_to_no_op_without_a_review_candidate() -> None:
    candidates = _candidates(_assign("asignar_canonico:0", 1, 0.8), review=False)
    policy = GatedCatalogPolicy(_FixedPolicy("asignar_canonico:0"), tau=0.85)

    decision = policy.choose(CatalogState(), _observation(), candidates)

    assert decision.action_key == "no_hacer_nada"


def test_load_auto_tau_defaults_and_reads_the_stored_value(db: World) -> None:
    assert load_auto_tau(db.session) == DEFAULT_AUTO_TAU

    db.session.execute(
        text(
            "insert into agent_threshold (name, value, reason) "
            "values ('catalog_auto_tau', 0.91, 'test')"
        )
    )

    assert load_auto_tau(db.session) == pytest.approx(0.91)


class FakeAuditJudge:
    """A provider that answers the audit schema, optionally malformed a few times."""

    name = "fake"
    model = "fake-judge"

    def __init__(self, items: list[dict[str, object]], malformed: int = 0) -> None:
        self.items = items
        self.malformed = malformed
        self.users: list[str] = []

    def generate_json(self, system: str, user: str, schema: dict[str, object]) -> dict[str, object]:
        self.users.append(user)
        if self.malformed > 0:
            self.malformed -= 1
            return {"not_items": True}
        return {"items": self.items}

    def generate_text(self, prompt: str) -> str:  # pragma: no cover - unused
        return ""


def _match(
    world: World,
    sku: str,
    name: str,
    canonical_id: int,
    *,
    days_ago: int = 0,
    method: str = "embedding",
) -> int:
    """A chain product matched with `method`, and its `product_match` row."""
    product = add_product(world, sku, name, canonical_id=canonical_id, match_method=method)
    world.session.execute(
        text(
            "insert into product_match (chain_product_id, canonical_id, method, score, decided_at) "
            "values (:product, :canonical, :method, 0.9, now() - make_interval(days => :days))"
        ),
        {"product": product, "canonical": canonical_id, "method": method, "days": days_ago},
    )
    return product


def _seed_matches(world: World) -> list[int]:
    canonical = add_canonical(world, "leche", "Leche semidesnatada", embedding=None)
    return [
        _match(world, "A", "Leche A", canonical),
        _match(world, "B", "Leche B", canonical),
        _match(world, "C", "Leche C", canonical),
    ]


def test_the_audit_samples_only_recent_embedding_assignments(db: World) -> None:
    world = db
    canonical = add_canonical(world, "leche", "Leche semidesnatada", embedding=None)
    recent = [_match(world, "A", "Leche A", canonical), _match(world, "B", "Leche B", canonical)]
    _match(world, "OLD", "Leche antigua", canonical, days_ago=3)
    _match(world, "RULE", "Leche regla", canonical, method="rule")
    judge = FakeAuditJudge([{"product_id": pid, "verdict": "correct"} for pid in recent])

    result = audit_auto_assignments(world.session, judge, sample=10, window_days=1, today=DAY)

    assert result.sample_size == 2
    assert {entry["product_id"] for entry in result.details} == set(recent)
    repeat = audit_auto_assignments(
        world.session,
        FakeAuditJudge(judge.items),
        sample=10,
        window_days=1,
        dry_run=True,
        today=DAY,
    )
    assert {entry["product_id"] for entry in repeat.details} == set(recent)


def test_the_judge_never_sees_the_similarity_or_the_method(db: World) -> None:
    world = db
    _seed_matches(world)
    judge = FakeAuditJudge([])

    audit_auto_assignments(world.session, judge, sample=10, today=DAY, dry_run=True)

    user = judge.users[0]
    assert "[DATO_CATALOGO]Leche A[/DATO_CATALOGO]" in user
    assert "[DATO_CATALOGO]Leche semidesnatada[/DATO_CATALOGO]" in user
    assert "PRODUCTO:" in user
    assert "CANÓNICO:" in user
    assert "similitud" not in user
    assert "embedding" not in user
    assert "0.9" not in user


def test_the_audit_counts_a_missing_product_as_unsure(db: World) -> None:
    world = db
    products = _seed_matches(world)
    judge = FakeAuditJudge(
        [
            {"product_id": products[0], "verdict": "correct", "reason": "ok"},
            {"product_id": products[1], "verdict": "wrong", "reason": "otro sabor"},
        ]
    )

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert (result.sample_size, result.correct, result.wrong, result.unsure) == (3, 1, 1, 1)
    missing = next(entry for entry in result.details if entry["product_id"] == products[2])
    assert missing["verdict"] == "unsure"
    row = world.session.execute(
        text("select day, sample_size, correct, tau, judge_model, details from catalog_auto_audit")
    ).one()
    assert row.day == DAY
    assert (row.sample_size, row.correct, row.judge_model) == (3, 1, "fake-judge")
    assert len(row.details) == 3


def test_a_malformed_answer_is_retried_once_with_a_note(db: World) -> None:
    world = db
    products = _seed_matches(world)
    judge = FakeAuditJudge(
        [{"product_id": product, "verdict": "correct"} for product in products], malformed=1
    )

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert len(judge.users) == 2
    assert "La respuesta anterior no seguía el esquema" in judge.users[1]
    assert result.correct == 3


def test_two_malformed_answers_mark_the_whole_batch_unsure(db: World) -> None:
    world = db
    _seed_matches(world)
    judge = FakeAuditJudge([], malformed=2)

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert len(judge.users) == 2
    assert (result.correct, result.wrong, result.unsure) == (0, 0, 3)


def _seed_window(world: World, *, size: int, correct: int, tau: float = 0.85) -> None:
    world.session.execute(
        text(
            "insert into catalog_auto_audit (day, sample_size, correct, tau, judge_model, details) "
            "values (:day, :size, :correct, :tau, 'seeded', '[]')"
        ),
        {"day": DAY, "size": size, "correct": correct, "tau": tau},
    )


def test_tau_rises_when_the_window_precision_falls_below_the_target(db: World) -> None:
    world = db
    interesting = _seed_matches(world)
    _seed_window(world, size=50, correct=45)
    judge = FakeAuditJudge(
        [{"product_id": product, "verdict": "correct"} for product in interesting]
    )

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert result.tau_before == pytest.approx(0.85)
    assert result.tau_after == pytest.approx(0.87)
    assert result.window_precision < 0.98
    stored = world.session.execute(
        text("select value, reason from agent_threshold where name = 'catalog_auto_tau'")
    ).one()
    assert float(stored.value) == pytest.approx(0.87)
    assert "precision" in stored.reason
    assert "53 audited" in stored.reason


def test_tau_does_not_rise_without_enough_audits(db: World) -> None:
    world = db
    _seed_matches(world)
    judge = FakeAuditJudge([])

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert result.tau_after == pytest.approx(result.tau_before)
    count = world.session.execute(text("select count(*) from agent_threshold")).scalar_one()
    assert count == 0


def test_tau_never_exceeds_the_maximum(db: World) -> None:
    world = db
    _seed_matches(world)
    world.session.execute(
        text("insert into agent_threshold (name, value) values ('catalog_auto_tau', 0.99)")
    )
    _seed_window(world, size=50, correct=10, tau=0.99)
    judge = FakeAuditJudge([])

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert result.tau_after == pytest.approx(0.99)


def test_tau_never_falls_on_its_own(db: World) -> None:
    world = db
    interesting = _seed_matches(world)
    world.session.execute(
        text("insert into agent_threshold (name, value) values ('catalog_auto_tau', 0.85)")
    )
    _seed_window(world, size=50, correct=50)
    judge = FakeAuditJudge(
        [{"product_id": product, "verdict": "correct"} for product in interesting]
    )

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert result.window_precision >= 0.98
    assert result.tau_after == pytest.approx(0.85)


def test_dry_run_writes_nothing(db: World) -> None:
    world = db
    _seed_matches(world)
    _seed_window(world, size=50, correct=10)
    judge = FakeAuditJudge([])

    result = audit_auto_assignments(world.session, judge, sample=10, dry_run=True, today=DAY)

    assert result.dry_run is True
    audits = world.session.execute(text("select count(*) from catalog_auto_audit")).scalar_one()
    assert audits == 1  # only the seeded window row
    thresholds = world.session.execute(text("select count(*) from agent_threshold")).scalar_one()
    assert thresholds == 0
    # The dry run still reports the τ it would store, but writes neither row.
    assert result.tau_after == pytest.approx(0.87)


def test_an_empty_sample_writes_nothing(db: World) -> None:
    world = db
    judge = FakeAuditJudge([])

    result = audit_auto_assignments(world.session, judge, sample=10, today=DAY)

    assert result.sample_size == 0
    assert result.window_precision is None
    assert result.tau_after == result.tau_before
    assert world.session.execute(text("select count(*) from catalog_auto_audit")).scalar_one() == 0
    assert judge.users == []
