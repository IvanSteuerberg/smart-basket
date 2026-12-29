"""BI facts ETL against a real PostgreSQL (FR-29, FR-31 to FR-35).

Skipped unless TEST_DATABASE_URL points at a disposable database. A small synthetic world of two
chains over two days is committed, refreshed twice, and compared with exact expected numbers.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from smart_basket.bi import __main__ as bi_cli
from smart_basket.bi.facts import refresh_bi, repair_missing_recommendations
from smart_basket.db.migrate import alembic_config
from smart_basket.worker import jobs

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

D1 = date(2026, 3, 10)
D2 = date(2026, 3, 11)
K1 = 20260310
K2 = 20260311

TRUNCATE = """
truncate bi.fact_price_category_daily, bi.fact_price_index_daily, bi.fact_promotion_daily,
         bi.fact_recommendation, bi.fact_recommendation_line, bi.fact_usage_daily,
         bi.dim_chain, bi.dim_zone, bi.dim_store, bi.dim_category, bi.dim_brand,
         bi.dim_product, bi.dim_reference_basket,
         public.chain, public.category, public.brand, public.reference_basket,
         public.recommendation, public.agent_run, public.not_found_report, public.ingest_run
restart identity cascade
"""

FACT_TABLES = (
    "bi.fact_price_category_daily",
    "bi.fact_price_index_daily",
    "bi.fact_promotion_daily",
    "bi.fact_recommendation",
    "bi.fact_recommendation_line",
    "bi.fact_usage_daily",
)

R1 = "00000000-0000-7000-8000-000000000001"
R2 = "00000000-0000-7000-8000-000000000002"


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        session.execute(text(TRUNCATE))
        session.commit()
        yield session
        session.rollback()


def scalar(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def run(session: Session, sql: str, **params) -> None:
    session.execute(text(sql), params)


def rows(session: Session, sql: str) -> list[tuple]:
    return [tuple(row) for row in session.execute(text(sql)).all()]


def seed_world(session: Session) -> dict[str, int]:
    """Two chains; `Leche` and `Arroz` leaves; every chain product has `brand_id` NULL."""
    ids: dict[str, int] = {}
    for key, code in (("c1", "mercadona"), ("c2", "carrefour")):
        ids[key] = scalar(
            session, "insert into chain (code, name) values (:c, :c) returning id", c=code
        )
        ids["z" + key[1]] = scalar(
            session,
            "insert into zone (chain_id, kind, code) values (:c, 'chain', 'all') returning id",
            c=ids[key],
        )
        ids["s" + key[1]] = scalar(
            session,
            "insert into store (chain_id, zone_id, name, geom) values (:c, :z, :c, "
            "st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography) returning id",
            c=ids[key],
            z=ids["z" + key[1]],
        )

    def category(key: str, name: str, level: int, parent: int | None, unit: str | None) -> int:
        return scalar(
            session,
            "insert into category (key, name, level, parent_id, base_unit) "
            "values (:k, :n, :l, :p, :u) returning id",
            k=key,
            n=name,
            l=level,
            p=parent,
            u=unit,
        )

    ids["lacteos"] = category("tst_lacteos", "Lácteos", 1, None, None)
    ids["leche"] = category("tst_leche", "Leche", 2, ids["lacteos"], "l")
    ids["despensa"] = category("tst_despensa", "Despensa", 1, None, None)
    ids["arroz"] = category("tst_arroz", "Arroz", 2, ids["despensa"], "kg")
    for ancestor, descendant, depth in (
        ("lacteos", "lacteos", 0),
        ("leche", "leche", 0),
        ("lacteos", "leche", 1),
        ("despensa", "despensa", 0),
        ("arroz", "arroz", 0),
        ("despensa", "arroz", 1),
    ):
        run(
            session,
            "insert into category_closure values (:a, :d, :depth)",
            a=ids[ancestor],
            d=ids[descendant],
            depth=depth,
        )

    run(
        session,
        "insert into brand (name, is_private_label, owner_chain_id) values ('Hacendado', true, :c)",
        c=ids["c1"],
    )
    run(session, "insert into brand (name) values ('Pascual')")

    for key, category_id, name, unit in (
        ("leche", ids["leche"], "Leche", "l"),
        ("arroz", ids["arroz"], "Arroz", "kg"),
    ):
        ids["can_" + key] = scalar(
            session,
            "insert into canonical_product (category_id, name, base_unit) "
            "values (:c, :n, :u) returning id",
            c=category_id,
            n=name,
            u=unit,
        )

    for key, chain, canonical, name, unit in (
        ("p1", "c1", "leche", "Leche entera Hacendado 1 l", "l"),
        ("p2", "c1", "leche", "Leche Pascual entera 1 l", "l"),
        ("p3", "c1", "arroz", "Arroz redondo 1 kg", "kg"),
        ("p4", "c2", "leche", "Leche Pascual 1 l", "l"),
    ):
        ids[key] = scalar(
            session,
            "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
            "canonical_id, match_method) values (:c, :sku, :n, 1, :u, :can, 'rule') returning id",
            c=ids[chain],
            sku=key,
            n=name,
            u=unit,
            can=ids["can_" + canonical],
        )
    return ids


def seed_prices(session: Session, ids: dict[str, int]) -> None:
    def current(product: str, zone: str, price: str, since: str) -> None:
        run(
            session,
            "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
            "valid_from) values (:p, :z, :price, :price, :since)",
            p=ids[product],
            z=ids[zone],
            price=Decimal(price),
            since=since,
        )

    # p1 costs 1.00 on day 1 and 1.20 from day 2 on; the others do not change.
    run(
        session,
        "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
        "valid_from, valid_to) values (:p, :z, 1.00, 1.00, '2026-03-09T12:00Z', "
        "'2026-03-11T10:00Z')",
        p=ids["p1"],
        z=ids["z1"],
    )
    current("p1", "z1", "1.20", "2026-03-11T10:00Z")
    current("p2", "z1", "1.50", "2026-03-09T12:00Z")
    current("p3", "z1", "2.00", "2026-03-09T12:00Z")
    current("p4", "z2", "1.40", "2026-03-09T12:00Z")


def seed_promotions(session: Session, ids: dict[str, int]) -> None:
    def promotion(chain: str, kind: str, columns: str, values: str, valid: str, target: str, key):
        promotion_id = scalar(
            session,
            f"insert into promotion (chain_id, kind, {columns}, valid, source) "
            f"values (:c, :kind, {values}, '{valid}'::daterange, 'web') returning id",
            c=ids[chain],
            kind=kind,
        )
        run(
            session,
            f"insert into promotion_target (promotion_id, {target}) values (:p, :t)",
            p=promotion_id,
            t=ids[key],
        )

    promotion(
        "c1", "percent_off", "percent", "20", "[2026-03-10,2026-03-12)", "canonical_id", "can_leche"
    )
    promotion(
        "c1", "nxm", "buy_n, pay_m", "3, 2", "[2026-03-10,2026-03-11)", "chain_product_id", "p3"
    )
    promotion(
        "c2",
        "loyalty_price",
        "promo_price, reference_price, requires_loyalty",
        "1.12, 1.40, true",
        "[2026-03-10,2026-03-12)",
        "category_id",
        "lacteos",
    )


def seed_basket(session: Session, ids: dict[str, int]) -> None:
    basket = scalar(
        session, "insert into reference_basket (code, name) values ('tst', 'Test') returning id"
    )
    for canonical, quantity in (("can_leche", 2), ("can_arroz", 1)):
        run(
            session,
            "insert into reference_basket_item (basket_id, canonical_id, quantity, weight) "
            "values (:b, :c, :q, 1)",
            b=basket,
            c=ids[canonical],
            q=quantity,
        )


def seed_usage(session: Session, ids: dict[str, int]) -> None:
    def recommendation(rid, created, as_of, request, result, total, reference, savings):
        run(
            session,
            "insert into recommendation (id, created_at, data_as_of, engine_version, "
            "travel_mode, priority_mode, max_stores, lambda, request, result, total_cost, "
            "reference_cost, savings, minutes) values (:id, :created, :as_of, 'v1', 'walk', "
            "'balanced', 2, 1, cast(:request as jsonb), cast(:result as jsonb), :total, "
            ":reference, :savings, 10)",
            id=rid,
            created=created,
            as_of=as_of,
            request=request,
            result=result,
            total=Decimal(total),
            reference=None if reference is None else Decimal(reference),
            savings=None if savings is None else Decimal(savings),
        )

    recommendation(
        R1,
        "2026-03-10T10:00Z",
        "2026-03-10T08:00Z",
        '{"items": [{}, {}]}',
        '{"stores": [{}], "missing": []}',
        "5.00",
        "6.00",
        "1.00",
    )
    recommendation(
        R2,
        "2026-03-11T09:00Z",
        "2026-03-11T03:30Z",
        '{"items": [{}, {}, {}]}',
        '{"stores": [{}, {}], "missing": [{}]}',
        "7.00",
        None,
        None,
    )
    promo_a = scalar(session, "select id from promotion where kind = 'percent_off'")
    promo_c = scalar(session, "select id from promotion where kind = 'loyalty_price'")
    for rid, line, product, store, quantity, unit, total, promo, canonical in (
        (R1, 1, "p1", "s1", 2, "1.00", "2.00", promo_a, "can_leche"),
        (R1, 2, "p3", "s1", 1, "2.00", "2.00", None, "can_arroz"),
        (R2, 1, "p4", "s2", 1, "1.40", "1.40", promo_c, "can_leche"),
    ):
        run(
            session,
            "insert into recommendation_item (recommendation_id, line, canonical_id, "
            "chain_product_id, store_id, quantity, unit_price, line_total, promotion_id) "
            "values (:r, :line, :can, :p, :s, :q, :u, :t, :promo)",
            r=rid,
            line=line,
            can=ids[canonical],
            p=ids[product],
            s=ids[store],
            q=quantity,
            u=Decimal(unit),
            t=Decimal(total),
            promo=promo,
        )
    for chain, status, started, finished in (
        ("c1", "succeeded", "2026-03-10T05:00Z", "2026-03-10T06:00Z"),
        ("c1", "failed", "2026-03-11T05:00Z", "2026-03-11T06:00Z"),
    ):
        run(
            session,
            "insert into ingest_run (chain_id, status, started_at, finished_at) "
            "values (:c, :s, :a, :b)",
            c=ids[chain],
            s=status,
            a=started,
            b=finished,
        )
    run(
        session,
        "insert into agent_run (agent_name, status, policy_name, updated_at, finished_at) "
        "values ('a', 'completed', 'p', '2026-03-10T12:00Z', '2026-03-10T12:00Z')",
    )
    run(
        session,
        "insert into agent_run (agent_name, status, policy_name, updated_at) "
        "values ('a', 'waiting_shopper', 'p', '2026-03-11T12:00Z')",
    )
    run(
        session,
        "insert into not_found_report (store_id, chain_product_id, reported_at) "
        "values (:s, :p, '2026-03-11T12:00Z')",
        s=ids["s1"],
        p=ids["p1"],
    )


@pytest.fixture
def world(session: Session) -> dict[str, int]:
    ids = seed_world(session)
    seed_prices(session, ids)
    seed_promotions(session, ids)
    seed_basket(session, ids)
    seed_usage(session, ids)
    session.commit()
    return ids


def refresh(session: Session, **kwargs):
    return refresh_bi(
        session, start_date=D1, end_date=D2, seed_baskets=True, validate=True, **kwargs
    )


def snapshot(session: Session) -> dict[str, list[tuple]]:
    return {
        table: rows(session, f"select * from {table} t order by t::text") for table in FACT_TABLES
    }


def test_facts_have_the_expected_numbers(session, world):
    report = refresh(session)
    assert report.validation_issues == ()
    assert report.facts.price_category_rows == 8
    assert report.facts.price_index_rows == 4
    assert report.facts.promotion_rows == 5
    assert report.facts.recommendation_rows == 2
    assert report.facts.recommendation_line_rows == 3
    assert report.facts.usage_rows == 7

    price = rows(
        session,
        "select f.date_key, c.code, f.brand_type, cat.name, f.base_unit, f.mean_price_per_unit, "
        "f.median_price_per_unit, f.min_price_per_unit, f.max_price_per_unit, f.products, "
        "f.products_on_promotion from bi.fact_price_category_daily f "
        "join bi.dim_chain c using (chain_key) join bi.dim_category cat using (category_key) "
        "order by 1, 2, 3, 4",
    )
    one = Decimal
    assert price == [
        (
            K1,
            "carrefour",
            "manufacturer",
            "Leche",
            "l",
            one("1.4"),
            one("1.4"),
            one("1.4"),
            one("1.4"),
            1,
            1,
        ),
        (
            K1,
            "mercadona",
            "manufacturer",
            "Leche",
            "l",
            one("1.5"),
            one("1.5"),
            one("1.5"),
            one("1.5"),
            1,
            1,
        ),
        (
            K1,
            "mercadona",
            "private_label",
            "Leche",
            "l",
            one("1"),
            one("1"),
            one("1"),
            one("1"),
            1,
            1,
        ),
        (K1, "mercadona", "unknown", "Arroz", "kg", one("2"), one("2"), one("2"), one("2"), 1, 1),
        (
            K2,
            "carrefour",
            "manufacturer",
            "Leche",
            "l",
            one("1.4"),
            one("1.4"),
            one("1.4"),
            one("1.4"),
            1,
            1,
        ),
        (
            K2,
            "mercadona",
            "manufacturer",
            "Leche",
            "l",
            one("1.5"),
            one("1.5"),
            one("1.5"),
            one("1.5"),
            1,
            1,
        ),
        (
            K2,
            "mercadona",
            "private_label",
            "Leche",
            "l",
            one("1.2"),
            one("1.2"),
            one("1.2"),
            one("1.2"),
            1,
            1,
        ),
        (K2, "mercadona", "unknown", "Arroz", "kg", one("2"), one("2"), one("2"), one("2"), 1, 0),
    ]

    index = rows(
        session,
        "select f.date_key, c.code, f.index_value, f.basket_cost, f.coverage, f.items "
        "from bi.fact_price_index_daily f join bi.dim_chain c using (chain_key) order by 1, 2",
    )
    assert index == [
        (K1, "carrefour", one("100"), one("2.8"), one("0.5"), 1),
        (K1, "mercadona", one("100"), one("4"), one("1"), 2),
        (K2, "carrefour", one("100"), one("2.8"), one("0.5"), 1),
        (K2, "mercadona", one("110"), one("4.4"), one("1"), 2),
    ]

    promotions = rows(
        session,
        "select f.date_key, c.code, cat.name, k.kind, f.promotions, f.products, f.mean_depth, "
        "f.max_depth, f.loyalty_share from bi.fact_promotion_daily f "
        "join bi.dim_chain c using (chain_key) join bi.dim_category cat using (category_key) "
        "join bi.dim_promotion_kind k using (promotion_kind_key) order by 1, 2, 3",
    )
    assert promotions == [
        (K1, "carrefour", "Leche", "loyalty_price", 1, 1, one("20"), one("20"), one("1")),
        (K1, "mercadona", "Arroz", "nxm", 1, 1, one("33.33"), one("33.33"), one("0")),
        (K1, "mercadona", "Leche", "percent_off", 1, 2, one("20"), one("20"), one("0")),
        (K2, "carrefour", "Leche", "loyalty_price", 1, 1, one("20"), one("20"), one("1")),
        (K2, "mercadona", "Leche", "percent_off", 1, 2, one("20"), one("20"), one("0")),
    ]

    recommendations = rows(
        session,
        "select recommendation_id::text, date_key, stores, lines, missing_lines, total_cost, "
        "reference_cost, savings, data_age_hours from bi.fact_recommendation order by 1",
    )
    assert recommendations == [
        (R1, K1, 1, 2, 0, one("5"), one("6"), one("1"), one("2")),
        (R2, K2, 2, 3, 1, one("7"), None, None, one("5.5")),
    ]
    lines = rows(
        session,
        "select recommendation_id::text, line, date_key, promotion_kind_key, line_total "
        "from bi.fact_recommendation_line order by 1, 2",
    )
    assert lines == [(R1, 1, K1, 2, one("2")), (R1, 2, K1, 0, one("2")), (R2, 1, K2, 6, one("1.4"))]

    usage = rows(session, "select date_key, event, events from bi.fact_usage_daily order by 1, 2")
    assert usage == [
        (K1, "agent_run_completed", 1),
        (K1, "ingest_succeeded", 1),
        (K1, "recommendation_created", 1),
        (K2, "agent_run_waiting", 1),
        (K2, "ingest_failed", 1),
        (K2, "not_found_reported", 1),
        (K2, "recommendation_created", 1),
    ]


def test_older_missing_recommendations_are_repaired_once(session, world):
    refresh(session)
    before = snapshot(session)
    session.execute(text("delete from bi.fact_recommendation where date_key=:k"), {"k": K1})
    session.execute(text("delete from bi.fact_usage_daily where date_key=:k"), {"k": K1})
    assert repair_missing_recommendations(session, D1) == []
    assert repair_missing_recommendations(session, D2) == [D1]
    assert snapshot(session) == before
    assert repair_missing_recommendations(session, D2) == []


def test_refresh_twice_is_idempotent(session, world):
    refresh(session)
    session.commit()
    first = snapshot(session)
    assert all(first.values())
    refresh(session)
    session.commit()
    assert snapshot(session) == first


def test_partial_refresh_keeps_the_index_base(session, world):
    refresh(session)
    session.commit()
    before = snapshot(session)
    # Recomputing only day 2 must still use day 1 as the base of the index.
    refresh_bi(session, start_date=D2, end_date=D2)
    session.commit()
    assert snapshot(session) == before


def test_worker_job_runs(session, world, monkeypatch):
    @contextmanager
    def scope():
        yield session

    monkeypatch.setattr(jobs, "session_scope", scope)
    jobs.refresh_bi()  # logs instead of raising even when the window has no data
    assert scalar(session, "select count(*) from bi.dim_chain") == 2


def test_worker_job_swallows_errors(monkeypatch, caplog):
    @contextmanager
    def broken():
        raise RuntimeError("database down")
        yield

    monkeypatch.setattr(jobs, "session_scope", broken)
    jobs.refresh_bi()
    assert "refresh_bi failed" in caplog.text


def test_cli_runs_and_validates(session, world, monkeypatch, capsys):
    @contextmanager
    def scope():
        yield session

    monkeypatch.setattr(bi_cli, "session_scope", scope)
    code = bi_cli.main(
        ["--start", "2026-03-10", "--end", "2026-03-11", "--seed-baskets", "--validate"]
    )
    assert code == 0
    assert "validation: ok" in capsys.readouterr().out
    assert bi_cli.main(["--days", "2", "--seed-baskets", "--validate"]) == 0
