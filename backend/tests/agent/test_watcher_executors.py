"""DB executors, runner and BI summary of the price watcher (ADR 0022, iteration 19 E1b).

Every test runs inside a transaction that is rolled back, against a disposable PostgreSQL with
PostGIS and pgvector. The detector and the model policies are stubs in this delivery, so the
tests pass their own synthetic observations and a `ScriptedPolicy`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.agent import trace, watcher_executors
from smart_basket.agent.core import PolicyDecision, ScriptedPolicy
from smart_basket.agent.watcher_agent import (
    WATCHER_AGENT_NAME,
    WatcherActionKind,
    WatcherCandidate,
    WatcherObservation,
    WatcherObservationKind,
    WatcherSeverity,
    WatcherState,
)
from smart_basket.agent.watcher_executors import (
    build_db_watcher_executors,
    run_watcher_agent,
)
from smart_basket.config import Settings
from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]


@dataclass
class World:
    """The rolled-back session plus the ids of the synthetic catalog."""

    session: Session
    chain_id: int
    zone_id: int
    canonical_id: int
    product_ids: tuple[int, int]


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def world(engine) -> Iterator[World]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection)
        seeded = _seed(session)
        yield seeded
        session.close()
        transaction.rollback()


def _settings(**overrides: Any) -> Settings:
    """Hermetic settings: ignore any `.env` file so defaults are stable in the test DB."""
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def _seed(session: Session) -> World:
    session.execute(
        text(
            "truncate price_anomaly, agent_step, agent_run, chain_product, canonical_product, "
            "category_closure, category, chain_category, brand, zone, chain restart identity "
            "cascade"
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
            "values ('fruta', 'Fruta', 3, 'kg') returning id"
        )
    ).scalar_one()
    canonical_id = session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:category, 'Manzana', '', 'kg') returning id"
        ),
        {"category": category_id},
    ).scalar_one()
    product_a = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method) "
            "values (:chain, 'A1', 'Manzana', :canonical, 'rule') returning id"
        ),
        {"chain": chain_id, "canonical": canonical_id},
    ).scalar_one()
    product_b = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'B1', 'Leche') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    return World(session, chain_id, zone_id, canonical_id, (product_a, product_b))


def _observation(
    world: World,
    *,
    kind: WatcherObservationKind = WatcherObservationKind.PRICE_SPIKE,
    severity: WatcherSeverity = WatcherSeverity.MEDIUM,
    product: int = 0,
    product_id: int | None = None,
    summary: str = "Anomalía de precio",
    chain_code: str = "mercadona",
    chain_id: int | None = None,
    details: dict[str, Any] | None = None,
) -> WatcherObservation:
    return WatcherObservation(
        kind=kind,
        summary=summary,
        chain_code=chain_code,
        severity=severity,
        chain_id=world.chain_id if chain_id is None else chain_id,
        zone_id=world.zone_id,
        product_id=world.product_ids[product] if product_id is None else product_id,
        canonical_id=world.canonical_id,
        observed_value=Decimal("9.99"),
        baseline_value=Decimal("5.00"),
        delta_pct=Decimal("99.80"),
        product_name="Manzana",
        canonical_name="Manzana",
        details=(
            {"previous_price": "5.00", "current_price": "9.99"} if details is None else details
        ),
    )


def _run(
    world: World,
    actions: list[str],
    observations: list[WatcherObservation],
    *,
    settings: Settings | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    return run_watcher_agent(
        world.session,
        policy=ScriptedPolicy(actions),
        settings=settings if settings is not None else _settings(),
        observations=observations,
        **kwargs,
    )


def test_each_classification_writes_its_row_with_the_right_status(world):
    observations = [
        _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0),
        _observation(world, kind=WatcherObservationKind.PRICE_DROP, product=1),
        _observation(
            world,
            kind=WatcherObservationKind.SHRINKFLATION,
            severity=WatcherSeverity.LOW,
            product=0,
        ),
        _observation(
            world,
            kind=WatcherObservationKind.UNIT_PRICE_OUTLIER,
            product=1,
            details={"peer_count": 2},
        ),
    ]

    summary = _run(
        world,
        ["registrar_alerta", "marcar_error_dato", "marcar_falso_positivo", "escalar_revision"],
        observations,
    )

    assert summary["written"] == 4
    assert summary["refreshed"] == 0
    assert summary["steps"] == 4
    assert summary["by_classification"] == {
        "market_event": 1,
        "data_error": 1,
        "false_positive": 1,
        "needs_review": 1,
    }
    rows = {
        row.classification: row.status
        for row in world.session.execute(
            text("select classification, status from price_anomaly where run_id = :run"),
            {"run": summary["run_id"]},
        ).all()
    }
    assert rows == {
        "market_event": "open",
        "data_error": "open",
        "false_positive": "dismissed",
        "needs_review": "open",
    }


def test_evidence_json_keeps_every_detail_as_a_string(world):
    observation = _observation(
        world,
        details={"previous_price": "5.00", "current_price": "9.99", "format_note": "por unidad"},
    )

    summary = _run(world, ["registrar_alerta"], [observation])

    evidence = world.session.execute(
        text("select evidence_json from price_anomaly where run_id = :run"),
        {"run": summary["run_id"]},
    ).scalar_one()
    assert evidence["previous_price"] == "5.00"
    assert evidence["format_note"] == "por unidad"
    assert evidence["product_name"] == "Manzana"
    assert all(isinstance(value, str) for value in evidence.values())


def test_no_hacer_nada_writes_no_anomaly(world):
    summary = _run(world, ["no_hacer_nada"], [_observation(world)])

    assert summary["run_id"] is not None
    assert summary["written"] == 0
    assert summary["by_classification"] == {}
    assert world.session.execute(text("select count(*) from price_anomaly")).scalar_one() == 0


def test_a_forged_forbidden_proposal_is_rejected_without_writing(world):
    observation = WatcherObservation(
        kind=WatcherObservationKind.INGEST_DROP,
        summary="El catálogo deja de ingerir",
        chain_code="mercadona",
        severity=WatcherSeverity.CRITICAL,
        chain_id=world.chain_id,
        product_id=world.product_ids[0],
        details={"previous_active_products": 1200, "current_active_products": 40},
    )
    candidate = WatcherCandidate(
        key=WatcherActionKind.MARCAR_FALSO_POSITIVO.value,
        kind=WatcherActionKind.MARCAR_FALSO_POSITIVO,
        args={"observation": observation.to_dict()},
        label="Marcar como falso positivo",
    )
    executors = build_db_watcher_executors(world.session, run_id=None, policy_name="test")
    executor = executors[WatcherActionKind.MARCAR_FALSO_POSITIVO]

    proposal = executor.propose(WatcherState(), candidate)
    problem = executor.validate(WatcherState(), proposal)

    assert problem is not None
    assert WatcherActionKind.MARCAR_FALSO_POSITIVO.value in problem
    assert world.session.execute(text("select count(*) from price_anomaly")).scalar_one() == 0


def test_a_forbidden_key_through_the_policy_falls_back_without_dismissing(world):
    observation = WatcherObservation(
        kind=WatcherObservationKind.INGEST_DROP,
        summary="El catálogo deja de ingerir",
        chain_code="mercadona",
        severity=WatcherSeverity.CRITICAL,
        chain_id=world.chain_id,
        product_id=world.product_ids[0],
        details={"previous_active_products": 1200, "current_active_products": 40},
    )

    summary = _run(world, ["marcar_falso_positivo"] * 3, [observation])

    rows = world.session.execute(text("select status, classification from price_anomaly")).all()
    assert [(row.status, row.classification) for row in rows] == [("open", "market_event")]
    run = trace.get_run(world.session, summary["run_id"])
    step = run.steps[0]
    assert step.used_default is True
    assert step.retries == 2
    assert step.error is not None
    assert WatcherActionKind.MARCAR_FALSO_POSITIVO.value in step.error


def test_a_second_run_refreshes_the_open_anomaly_instead_of_duplicating(world):
    first = _run(world, ["registrar_alerta"], [_observation(world, summary="sube")])
    assert (first["written"], first["refreshed"]) == (1, 0)
    world.session.execute(text("update price_anomaly set last_seen_at = now() - interval '1 hour'"))
    before = world.session.execute(text("select last_seen_at from price_anomaly")).scalar_one()

    second = _run(world, ["registrar_alerta"], [_observation(world, summary="sube otra vez")])

    assert (second["written"], second["refreshed"]) == (0, 1)
    rows = world.session.execute(
        text("select summary, last_seen_at, run_id from price_anomaly")
    ).all()
    assert len(rows) == 1
    assert rows[0].summary == "sube otra vez"
    assert rows[0].last_seen_at > before
    assert rows[0].run_id == second["run_id"]


def test_an_open_anomaly_becomes_dismissed_and_stays_single(world):
    observation = _observation(world, kind=WatcherObservationKind.SHRINKFLATION)
    _run(world, ["registrar_alerta"], [observation])

    dismissed = _run(world, ["marcar_falso_positivo"], [observation])

    rows = world.session.execute(text("select status, classification from price_anomaly")).all()
    assert [(row.status, row.classification) for row in rows] == [("dismissed", "false_positive")]
    assert dismissed["written"] == 0
    assert dismissed["refreshed"] == 1

    repeated = _run(world, ["marcar_falso_positivo"], [observation])
    rows = world.session.execute(text("select status from price_anomaly")).all()
    assert len(rows) == 1
    assert rows[0].status == "dismissed"
    assert (repeated["written"], repeated["refreshed"]) == (0, 1)


def test_a_false_positive_after_a_new_open_row_keeps_a_single_dismissed_row(world):
    observation = _observation(world, kind=WatcherObservationKind.SHRINKFLATION)
    _run(world, ["marcar_falso_positivo"], [observation])
    _run(world, ["registrar_alerta"], [observation])

    again = _run(world, ["marcar_falso_positivo"], [observation])

    rows = world.session.execute(
        text("select status, resolved_at from price_anomaly order by status")
    ).all()
    assert [row.status for row in rows] == ["dismissed", "resolved"]
    assert rows[1].resolved_at is not None
    assert (again["written"], again["refreshed"]) == (0, 1)


def test_a_failing_detector_aborts_the_run_without_resolving(world, monkeypatch):
    observation = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE)
    _run(world, ["registrar_alerta"], [observation])

    def broken(*args: Any, **kwargs: Any) -> list[Any]:
        raise RuntimeError("detector failed")

    monkeypatch.setattr(watcher_executors, "collect_watcher_observations", broken)
    with pytest.raises(RuntimeError):
        run_watcher_agent(
            world.session, policy=ScriptedPolicy(["registrar_alerta"]), settings=_settings()
        )

    statuses = world.session.execute(text("select status from price_anomaly")).scalars().all()
    assert statuses == ["open"]


def test_auto_resolution_closes_only_the_missing_open_anomaly(world, monkeypatch):
    settings = _settings(watcher_max_observations=10)
    spike = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    drop = _observation(world, kind=WatcherObservationKind.PRICE_DROP, product=1)
    monkeypatch.setattr(
        watcher_executors, "collect_watcher_observations", lambda *a, **k: [spike, drop]
    )
    first = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy(["registrar_alerta", "escalar_revision"]),
        settings=settings,
    )
    assert first["written"] == 2
    assert first["resolved"] == 0

    monkeypatch.setattr(watcher_executors, "collect_watcher_observations", lambda *a, **k: [spike])
    second = run_watcher_agent(
        world.session, policy=ScriptedPolicy(["registrar_alerta"]), settings=settings
    )

    assert second["resolved"] == 1
    rows = {
        row.anomaly_kind: row
        for row in world.session.execute(
            text("select anomaly_kind, status, resolved_at from price_anomaly")
        ).all()
    }
    assert rows["price_drop"].status == "resolved"
    assert rows["price_drop"].resolved_at is not None
    assert rows["price_spike"].status == "open"


def test_passing_observations_resolves_nothing(world):
    settings = _settings(watcher_max_observations=10)
    spike = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    drop = _observation(world, kind=WatcherObservationKind.PRICE_DROP, product=1)
    _run(world, ["registrar_alerta", "registrar_alerta"], [spike, drop], settings=settings)

    # Observations passed in are never a sweep, so nothing is resolved.
    _run(world, ["registrar_alerta"], [spike], settings=settings)
    assert (
        world.session.execute(
            text("select count(*) from price_anomaly where status = 'resolved'")
        ).scalar_one()
        == 0
    )


def test_a_full_sweep_classifies_the_limit_and_resolves_against_every_detected_key(
    world, monkeypatch
):
    settings = _settings(watcher_max_observations=2)
    spike = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    drop = _observation(world, kind=WatcherObservationKind.PRICE_DROP, product=1)
    beyond = _observation(world, kind=WatcherObservationKind.PROMO_ANOMALY, product=0)
    gone = _observation(world, kind=WatcherObservationKind.SHRINKFLATION, product=1)
    _run(world, ["registrar_alerta", "registrar_alerta"], [beyond, gone], settings=settings)

    # The sweep detects three anomalies but the harness only classifies the first two.
    monkeypatch.setattr(
        watcher_executors,
        "collect_watcher_observations",
        lambda *a, **k: [spike, drop, beyond],
    )
    summary = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy(["registrar_alerta", "registrar_alerta"]),
        settings=settings,
    )

    assert summary["detected"] == 3
    assert summary["observations"] == 2
    assert summary["written"] == 2
    rows = {
        row.anomaly_kind: row
        for row in world.session.execute(
            text("select anomaly_kind, status from price_anomaly")
        ).all()
    }
    # Still detected counts as still firing, classified or not.
    assert rows["promo_anomaly"].status == "open"
    assert rows["price_spike"].status == "open"
    assert rows["price_drop"].status == "open"
    # Its key disappeared from the sweep.
    assert rows["shrinkflation"].status == "resolved"


def test_auto_resolution_respects_the_chain_filter(world, monkeypatch):
    settings = _settings(watcher_max_observations=10)
    other_chain_id = world.session.execute(
        text("insert into chain (code, name) values ('otracadena', 'Otra') returning id")
    ).scalar_one()
    other_product = world.session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'C1', 'Leche') returning id"
        ),
        {"chain": other_chain_id},
    ).scalar_one()
    spike = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    foreign = _observation(
        world,
        kind=WatcherObservationKind.PRICE_SPIKE,
        chain_code="otracadena",
        chain_id=other_chain_id,
        product_id=other_product,
    )
    _run(world, ["registrar_alerta"], [spike], settings=settings)
    _run(world, ["registrar_alerta"], [foreign], settings=settings)

    monkeypatch.setattr(watcher_executors, "collect_watcher_observations", lambda *a, **k: [spike])
    first = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy(["registrar_alerta"]),
        settings=settings,
        chain_code="mercadona",
    )
    assert first["resolved"] == 0

    monkeypatch.setattr(watcher_executors, "collect_watcher_observations", lambda *a, **k: [])
    second = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy([]),
        settings=settings,
        chain_code="mercadona",
    )
    assert second["resolved"] == 1
    statuses = dict(world.session.execute(text("select chain_id, status from price_anomaly")).all())
    assert statuses[world.chain_id] == "resolved"
    assert statuses[other_chain_id] == "open"


def test_dry_run_writes_neither_run_nor_anomaly(world):
    summary = _run(world, ["registrar_alerta"], [_observation(world)], dry_run=True)

    assert summary["run_id"] is None
    assert summary["dry_run"] is True
    assert summary["written"] == 0
    assert summary["by_classification"] == {"market_event": 1}
    assert world.session.execute(text("select count(*) from price_anomaly")).scalar_one() == 0
    assert world.session.execute(text("select count(*) from agent_run")).scalar_one() == 0


def test_the_run_summary_carries_the_promo_ended_counter(world, monkeypatch):
    def collector(*args: Any, **kwargs: Any) -> list[Any]:
        kwargs["stats"]["promo_ended"] = 2
        return []

    monkeypatch.setattr(watcher_executors, "collect_watcher_observations", collector)

    summary = run_watcher_agent(world.session, policy=ScriptedPolicy([]), settings=_settings())

    assert summary["promo_ended"] == 2


def test_a_real_run_records_the_trace_and_joins_confidence_and_model(world):
    decision = PolicyDecision(
        action_key=WatcherActionKind.REGISTRAR_ALERTA.value,
        confidence=0.9,
        model_name="fake-model",
    )
    summary = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy([decision]),
        settings=_settings(),
        observations=[_observation(world)],
    )

    run = trace.get_run(world.session, summary["run_id"])
    assert run.agent_name == WATCHER_AGENT_NAME
    assert run.model_name == "fake-model"
    assert len(run.steps) == 1
    assert run.steps[0].chosen_action == WatcherActionKind.REGISTRAR_ALERTA.value
    assert run.steps[0].confidence == pytest.approx(0.9)
    anomaly = world.session.execute(
        text("select confidence, model_name from price_anomaly where run_id = :run"),
        {"run": summary["run_id"]},
    ).one()
    assert anomaly.confidence == pytest.approx(0.9)
    assert anomaly.model_name == "fake-model"


def test_bi_summary_counts_and_escalation_rate(world):
    settings = _settings()
    alert = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    review = _observation(world, kind=WatcherObservationKind.PRICE_DROP, product=1)
    mixed = _run(
        world, ["registrar_alerta", "escalar_revision"], [alert, review], settings=settings
    )
    row = world.session.execute(
        text(
            "select anomalies_count, market_event_count, needs_review_count, escalation_rate "
            "from bi.v_watcher_summary where run_id = :run"
        ),
        {"run": mixed["run_id"]},
    ).one()
    assert row.anomalies_count == 2
    assert row.market_event_count == 1
    assert row.needs_review_count == 1
    assert float(row.escalation_rate) == pytest.approx(0.5)

    empty = _run(world, [], [], settings=settings)
    row = world.session.execute(
        text(
            "select anomalies_count, escalation_rate from bi.v_watcher_summary where run_id = :run"
        ),
        {"run": empty["run_id"]},
    ).one()
    assert row.anomalies_count == 0
    assert row.escalation_rate is None

    review_only = _run(
        world,
        ["escalar_revision", "escalar_revision"],
        [
            _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0),
            _observation(world, kind=WatcherObservationKind.SHRINKFLATION, product=1),
        ],
        settings=settings,
    )
    row = world.session.execute(
        text("select escalation_rate from bi.v_watcher_summary where run_id = :run"),
        {"run": review_only["run_id"]},
    ).one()
    assert float(row.escalation_rate) == pytest.approx(1.0)


def test_bi_summary_counts_stay_with_the_run_that_produced_the_steps(world):
    observation = _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0)
    first = _run(world, ["registrar_alerta"], [observation])
    query = text(
        "select anomalies_count, market_event_count, needs_review_count, escalation_rate "
        "from bi.v_watcher_summary where run_id = :run"
    )
    before = world.session.execute(query, {"run": first["run_id"]}).one()
    assert before.anomalies_count == 1
    assert before.market_event_count == 1

    # The second sweep refreshes the same open row and moves its `run_id` to the new run.
    second = _run(world, ["escalar_revision"], [observation])
    after = world.session.execute(query, {"run": first["run_id"]}).one()
    assert after.anomalies_count == 1
    assert after.market_event_count == 1
    assert after.needs_review_count == 0
    assert float(after.escalation_rate) == pytest.approx(0.0)

    second_row = world.session.execute(query, {"run": second["run_id"]}).one()
    assert second_row.anomalies_count == 1
    assert second_row.market_event_count == 0
    assert second_row.needs_review_count == 1


def test_a_rule_decided_anomaly_keeps_no_model_name(world):
    bypassable = _observation(
        world, kind=WatcherObservationKind.INGEST_DROP, severity=WatcherSeverity.CRITICAL
    )
    forbidden = PolicyDecision(
        action_key=WatcherActionKind.MARCAR_FALSO_POSITIVO.value,
        confidence=0.9,
        model_name="fake-model",
    )
    summary = run_watcher_agent(
        world.session,
        policy=ScriptedPolicy(
            [
                PolicyDecision(
                    action_key=WatcherActionKind.REGISTRAR_ALERTA.value,
                    confidence=0.9,
                    model_name="fake-model",
                ),
                forbidden,
                forbidden,
                forbidden,
            ]
        ),
        settings=_settings(),
        observations=[
            _observation(world, kind=WatcherObservationKind.PRICE_SPIKE, product=0),
            bypassable,
        ],
    )

    rows = {
        row.anomaly_kind: row
        for row in world.session.execute(
            text("select anomaly_kind, classification, model_name from price_anomaly")
        ).all()
    }
    # The model classified the price spike; the rules overrode the forbidden dismissal.
    assert rows["price_spike"].model_name == "fake-model"
    assert rows["ingest_drop"].classification == "market_event"
    assert rows["ingest_drop"].model_name is None
    assert trace.get_run(world.session, summary["run_id"]).model_name == "fake-model"


def test_bounded_sweep_advances_without_erasing_decisions(world, monkeypatch):
    known = _observation(world, product=0)
    fresh = _observation(world, product=1)
    _run(world, ["registrar_alerta"], [known])
    candidates = [known, fresh]
    monkeypatch.setattr(
        watcher_executors, "collect_watcher_observations", lambda *a, **k: candidates
    )
    settings = _settings(watcher_max_observations=1)
    fallback = watcher_executors.DefaultWatcherPolicy()
    result = run_watcher_agent(world.session, policy=fallback, settings=settings)
    assert result["written"] == 1
    assert result["detected"] == 2
    assert run_watcher_agent(world.session, policy=fallback, settings=settings)["observations"] == 0
    candidates[0] = _observation(world, product=0, details={"peer_count": 25})
    assert run_watcher_agent(world.session, policy=fallback, settings=settings)["observations"] == 0
    assert (
        world.session.scalar(
            text("select count(*) from price_anomaly where classification='market_event'")
        )
        == 1
    )
    candidates[0] = _observation(world, product=0, severity=WatcherSeverity.HIGH)
    assert run_watcher_agent(world.session, policy=fallback, settings=settings)["refreshed"] == 1


def test_sweep_uses_db_precision_and_handles_changed_dismissals(world):
    original = replace(_observation(world), baseline_value=Decimal("5.00555"))
    _run(world, ["marcar_falso_positivo"], [original])
    batch = watcher_executors._review_batch
    assert batch(world.session, [original], 1, rules_only=True) == []
    changed = replace(original, observed_value=Decimal("10.55"))
    assert batch(world.session, [changed], 1, rules_only=False) == [changed]
    _run(world, ["marcar_falso_positivo"], [changed])
    assert batch(world.session, [changed], 1, rules_only=False) == []


def test_changed_critical_observation_precedes_new_low_risk(world):
    original = _observation(world)
    _run(world, ["escalar_revision"], [original])
    low = _observation(world, product=1, severity=WatcherSeverity.LOW)
    critical = replace(original, severity=WatcherSeverity.CRITICAL)
    assert watcher_executors._review_batch(world.session, [low, critical], 1, rules_only=True) == [
        critical
    ]


def test_review_batch_prioritizes_unseen_high_risk_and_rotates_reviews(world):
    first = _observation(world, product=0)
    high = _observation(world, product=1, severity=WatcherSeverity.HIGH)
    batch = watcher_executors._review_batch
    assert batch(world.session, [first, high], 1, rules_only=True) == [high]
    _run(world, ["escalar_revision", "escalar_revision"], [first, high])
    world.session.execute(
        text("update price_anomaly set last_seen_at=now()-interval '2 days' where product_id=:id"),
        {"id": high.product_id},
    )
    assert batch(world.session, [first, high], 1, rules_only=False) == [high]
    assert batch(world.session, [first, high], 0, rules_only=False) == []
