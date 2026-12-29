"""Migrations against a real PostgreSQL 18 with PostGIS and pgvector.

Skipped unless TEST_DATABASE_URL points at a disposable database (CI sets it). The tests
downgrade it to an empty schema, upgrade it to head and check keys, constraints, partitions,
the as-of view and the read-only BI role. Synthetic data only.
"""

import json
import os
from collections.abc import Iterator
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from smart_basket.db.migrate import alembic_config

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

#: The newest revision; every downgrade test comes back to it.
HEAD = "0045"


@pytest.fixture(scope="module")
def engine():
    cfg = alembic_config(URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine) -> Iterator[Connection]:
    """A connection whose work is always rolled back."""
    with engine.connect() as connection:
        tx = connection.begin()
        yield connection
        tx.rollback()


def scalar(conn: Connection, sql: str, **params):
    return conn.execute(text(sql), params).scalar_one()


def seed(conn: Connection) -> dict[str, int]:
    ids = {}
    ids["chain"] = scalar(
        conn, "insert into chain (code, name) values ('demo', 'Demo') returning id"
    )
    ids["zone"] = scalar(
        conn,
        "insert into zone (chain_id, kind, code) values (:c, 'chain', 'all') returning id",
        c=ids["chain"],
    )
    ids["category"] = scalar(
        conn,
        "insert into category (key, name, level) values ('lacteos', 'Lácteos', 1) returning id",
    )
    ids["canonical"] = scalar(
        conn,
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "values (:cat, 'leche', 'semidesnatada', 'l') returning id",
        cat=ids["category"],
    )
    ids["product"] = scalar(
        conn,
        "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
        "canonical_id, match_method) values (:c, 'SKU1', 'Leche semi 1 l', 1, 'l', :can, "
        "'rule') returning id",
        c=ids["chain"],
        can=ids["canonical"],
    )
    return ids


def test_upgrade_creates_both_schemas(conn):
    tables = set(
        conn.execute(
            text(
                "select table_schema || '.' || table_name from information_schema.tables "
                "where table_schema in ('public', 'bi')"
            )
        ).scalars()
    )
    for name in [
        "public.chain",
        "public.store",
        "public.canonical_product",
        "public.chain_product",
        "public.price_current",
        "public.price_history",
        "public.promotion",
        "public.promotion_target",
        "public.recommendation",
        "public.ingest_run",
        "public.match_review",
        "public.agent_run",
        "public.agent_step",
        "public.catalog_leaf_proposal",
        "public.canonical_split",
        "public.llm_usage",
        "public.canonical_merge",
        "public.variant_attribute",
        "public.catalog_auto_audit",
        "public.agent_threshold",
        "bi.dim_date",
        "bi.dim_product",
        "bi.fact_price_category_daily",
        "bi.fact_price_index_daily",
        "bi.fact_promotion_daily",
        "bi.fact_recommendation",
        "bi.fact_recommendation_line",
        "bi.fact_usage_daily",
        "bi.v_price_asof",
        "bi.v_agent_run",
        "bi.v_agent_step",
        "bi.v_catalog_leaf_proposal",
        "bi.v_catalog_agent_summary",
        "bi.v_ingest_run",
        "bi.v_price_current_canonical",
        "bi.v_catalog_split",
        "bi.v_llm_usage_daily",
        "bi.v_catalog_merge",
    ]:
        assert name in tables, name
    exts = set(conn.execute(text("select extname from pg_extension")).scalars())
    assert {"postgis", "vector", "btree_gist", "pg_trgm"} <= exts
    assert scalar(conn, "select count(*) from bi.dim_date") == 2191  # 2025-2030
    assert scalar(conn, "select day_name from bi.dim_date where date = '2026-11-03'") == "martes"


def test_price_history_is_partitioned_by_year(conn):
    ids = seed(conn)
    conn.execute(
        text(
            "insert into price_history (chain_product_id, zone_id, price, valid_from, valid_to) "
            "values (:p, :z, 1.00, '2026-05-01 10:00+02', '2026-05-03 09:00+02'), "
            "       (:p, :z, 1.10, '2031-01-02 10:00+01', '2031-01-03 10:00+01')"
        ),
        {"p": ids["product"], "z": ids["zone"]},
    )
    parts = conn.execute(
        text("select tableoid::regclass::text from price_history order by valid_from")
    ).scalars()
    assert list(parts) == ["price_history_y2026", "price_history_default"]
    assert scalar(conn, "select create_price_history_partition(2029)") == "price_history_y2029"


def test_price_interval_must_be_positive(conn):
    ids = seed(conn)
    with pytest.raises(DBAPIError, match="check"):
        conn.execute(
            text(
                "insert into price_history (chain_product_id, zone_id, price, valid_from, valid_to)"
                " values (:p, :z, 1, '2026-05-02', '2026-05-01')"
            ),
            {"p": ids["product"], "z": ids["zone"]},
        )


@pytest.mark.parametrize(
    ("columns", "ok"),
    [
        ("kind, promo_price", "'promo_price', 0.99"),
        ("kind, percent", "'percent_off', 20"),
        ("kind, buy_n, pay_m", "'nxm', 3, 2"),
        ("kind, percent", "'second_unit', 50"),
        ("kind, tiers", "'volume_tier', '[{\"min_units\": 2, \"percent\": 10}]'"),
        ("kind, promo_price, requires_loyalty", "'loyalty_price', 0.89, true"),
        ("kind, coupon_code, amount", "'coupon', 'OTONO', 0.50"),
    ],
)
def test_promotion_kinds_accept_their_parameters(conn, columns, ok):
    ids = seed(conn)
    conn.execute(
        text(
            f"insert into promotion (chain_id, valid, source, {columns}) "
            f"values (:c, '[2026-11-01,2026-11-15)', 'web', {ok})"
        ),
        {"c": ids["chain"]},
    )


@pytest.mark.parametrize(
    ("columns", "bad"),
    [
        ("kind", "'promo_price'"),
        ("kind, percent", "'promo_price', 10"),
        ("kind, buy_n, pay_m", "'nxm', 2, 2"),
        ("kind, buy_n", "'nxm', 3"),
        ("kind", "'second_unit'"),
        ("kind, tiers", "'volume_tier', '[]'"),
        ("kind, promo_price", "'loyalty_price', 0.89"),
        ("kind, coupon_code", "'coupon', 'OTONO'"),
        ("kind, percent", "'percent_off', 120"),
        ("kind, promo_price", "'bogus', 1"),
    ],
)
def test_promotion_kinds_reject_wrong_parameters(conn, columns, bad):
    ids = seed(conn)
    with pytest.raises(DBAPIError, match="check"):
        conn.execute(
            text(
                f"insert into promotion (chain_id, valid, source, {columns}) "
                f"values (:c, '[2026-11-01,2026-11-15)', 'web', {bad})"
            ),
            {"c": ids["chain"]},
        )


def test_promotion_target_has_exactly_one_target(conn):
    ids = seed(conn)
    promo = scalar(
        conn,
        "insert into promotion (chain_id, kind, percent, valid, source) "
        "values (:c, 'percent_off', 10, '[2026-11-01,)', 'web') returning id",
        c=ids["chain"],
    )
    conn.execute(
        text("insert into promotion_target (promotion_id, canonical_id) values (:p, :c)"),
        {"p": promo, "c": ids["canonical"]},
    )
    for values in ["null, null", f"{ids['product']}, {ids['canonical']}"]:
        with pytest.raises(DBAPIError, match="exactly_one"), conn.begin_nested():
            conn.execute(
                text(
                    f"insert into promotion_target (promotion_id, chain_product_id, canonical_id) "
                    f"values ({promo}, {values})"
                )
            )


def test_recommendation_ids_are_uuidv7(conn):
    rid = scalar(
        conn,
        "insert into recommendation (data_as_of, engine_version, travel_mode, "
        "max_stores, lambda, request, result, total_cost, minutes) values "
        "(now(), 'basket-engine/1.0.0', 'walk', 2, 0.15, '{}', '{}', 10, 12) "
        "returning id::text",
    )
    assert rid[14] == "7"


def test_price_asof_view_steps_through_intervals(conn):
    ids = seed(conn)
    params = {"p": ids["product"], "z": ids["zone"]}
    conn.execute(
        text(
            "insert into price_history (chain_product_id, zone_id, price, valid_from, valid_to) "
            "values (:p, :z, 1.00, '2026-03-01 10:00 Europe/Madrid', "
            "'2026-03-03 09:00 Europe/Madrid')"
        ),
        params,
    )
    conn.execute(
        text(
            "insert into price_current (chain_product_id, zone_id, price, valid_from) "
            "values (:p, :z, 1.20, '2026-03-03 09:00 Europe/Madrid')"
        ),
        params,
    )
    rows = dict(
        conn.execute(
            text(
                "select date::text, price::text from bi.v_price_asof where chain_product_id = :p "
                "and date between '2026-02-28' and '2026-03-04' order by date"
            ),
            params,
        ).all()
    )
    assert rows == {
        "2026-03-01": "1.00",
        "2026-03-02": "1.00",
        "2026-03-03": "1.20",
        "2026-03-04": "1.20",
    }


def test_bi_reader_reads_bi_only(conn):
    seed(conn)
    conn.execute(text("set local role bi_reader"))
    assert scalar(conn, "select count(*) from bi.dim_promotion_kind") == 8
    with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
        conn.execute(text("select count(*) from public.chain"))
    with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
        conn.execute(text("insert into bi.fact_usage_daily values (20261103, 'x', 1)"))
    assert scalar(conn, "select count(*) from bi.v_price_asof") >= 0
    assert scalar(conn, "select count(*) from bi.v_catalog_split") >= 0
    assert scalar(conn, "select count(*) from bi.v_llm_usage_daily") >= 0
    assert scalar(conn, "select count(*) from bi.v_catalog_merge") >= 0


def test_category_seed_columns_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = "select column_name from information_schema.columns where table_name = 'category'"
    command.downgrade(cfg, "0002")
    with engine.connect() as c:
        columns = set(c.execute(text(columns_sql)).scalars())
    assert "key" not in columns
    assert "forms" not in columns
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        columns = set(c.execute(text(columns_sql)).scalars())
        assert {"key", "base_unit", "default_quantity", "forms", "is_vague"} <= columns
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_category_seed_columns_downgrade_and_upgrade_with_rows(engine):
    cfg = alembic_config(URL)
    with engine.begin() as c:
        cat = c.execute(
            text(
                "insert into category (key, name, level, base_unit, forms, is_vague) "
                "values ('seeded', 'Seeded', 1, 'kg', array['semilla'], true) returning id"
            )
        ).scalar_one()
    command.downgrade(cfg, "0002")
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        row = c.execute(
            text("select key, forms, is_vague from category where id = :id"), {"id": cat}
        ).one()
    assert row.key == f"legacy_{cat}"
    assert row.forms == []
    assert row.is_vague is False


def test_brand_seed_columns_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = "select column_name from information_schema.columns where table_name = 'brand'"
    command.downgrade(cfg, "0003")
    with engine.connect() as c:
        columns = set(c.execute(text(columns_sql)).scalars())
    assert "aliases" not in columns
    assert "implies_category" not in columns
    assert "match_name" not in columns
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        columns = set(c.execute(text(columns_sql)).scalars())
    assert {"aliases", "implies_category", "match_name"} <= columns
    with engine.connect() as c:
        row = c.execute(
            text(
                "insert into brand (name) values ('Demo') "
                "returning aliases, implies_category, match_name, is_private_label"
            )
        ).one()
        c.rollback()
    assert row.aliases == []
    assert row.implies_category is None
    assert row.match_name is True
    assert row.is_private_label is False
    with engine.connect() as c:
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_product_image_column_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = (
        "select column_name from information_schema.columns where table_name = 'chain_product'"
    )
    command.downgrade(cfg, "0004")
    with engine.connect() as c:
        assert "image_url" not in set(c.execute(text(columns_sql)).scalars())
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert "image_url" in set(c.execute(text(columns_sql)).scalars())
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_category_options_column_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = "select column_name from information_schema.columns where table_name = 'category'"
    command.downgrade(cfg, "0005")
    with engine.connect() as c:
        assert "options" not in set(c.execute(text(columns_sql)).scalars())
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert "options" in set(c.execute(text(columns_sql)).scalars())
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_category_exact_only_column_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = "select column_name from information_schema.columns where table_name = 'category'"
    command.downgrade(cfg, "0006")
    with engine.connect() as c:
        assert "exact_only" not in set(c.execute(text(columns_sql)).scalars())
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert "exact_only" in set(c.execute(text(columns_sql)).scalars())
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_agent_trace_tables_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    tables_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name in ('agent_run', 'agent_step')"
    )
    command.downgrade(cfg, "0007")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == set()
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == {"agent_run", "agent_step"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_bi_agent_views_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    views_sql = (
        "select table_name from information_schema.views where table_schema = 'bi' "
        "and table_name in ('v_agent_run', 'v_agent_step')"
    )
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == {"v_agent_run", "v_agent_step"}
        c.execute(text("set local role bi_reader"))
        assert scalar(c, "select count(*) from bi.v_agent_run") == 0
        assert scalar(c, "select count(*) from bi.v_agent_step") == 0
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("select count(*) from public.agent_run"))
        c.rollback()
    command.downgrade(cfg, "0008")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == set()
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == {"v_agent_run", "v_agent_step"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_catalog_agent_pgvector_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    table_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name = 'catalog_leaf_proposal'"
    )
    index_sql = (
        "select indexname from pg_indexes where schemaname = 'public' "
        "and indexname in ('canonical_product_embedding_hnsw_idx', "
        "'chain_product_embedding_hnsw_idx', 'catalog_leaf_proposal_status_idx')"
    )
    embedding_type_sql = (
        "select format_type(atttypid, atttypmod) from pg_attribute "
        "where attrelid = cast(:t as regclass) and attname = 'embedding'"
    )
    expected_indexes = {
        "canonical_product_embedding_hnsw_idx",
        "chain_product_embedding_hnsw_idx",
        "catalog_leaf_proposal_status_idx",
    }

    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == {"catalog_leaf_proposal"}
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        for table in ("canonical_product", "chain_product"):
            assert scalar(c, embedding_type_sql, t=table) == "vector(768)"

    command.downgrade(cfg, "0009")
    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        for table in ("canonical_product", "chain_product"):
            assert scalar(c, embedding_type_sql, t=table) == "vector"
        assert scalar(c, "select version_num from alembic_version") == "0009"

    command.upgrade(cfg, "0010")
    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == {"catalog_leaf_proposal"}
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        for table in ("canonical_product", "chain_product"):
            assert scalar(c, embedding_type_sql, t=table) == "vector(768)"
        assert scalar(c, "select version_num from alembic_version") == "0010"


def test_bi_catalog_agent_views_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    views_sql = (
        "select table_name from information_schema.views where table_schema = 'bi' "
        "and table_name in ('v_catalog_leaf_proposal', 'v_catalog_agent_summary')"
    )
    expected = {"v_catalog_leaf_proposal", "v_catalog_agent_summary"}
    # The previous test leaves the database at 0010, where these views do not exist yet.
    command.upgrade(cfg, "0011")

    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == expected
        c.execute(text("set local role bi_reader"))
        assert scalar(c, "select count(*) from bi.v_catalog_leaf_proposal") == 0
        assert scalar(c, "select count(*) from bi.v_catalog_agent_summary") == 0
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("select count(*) from public.catalog_leaf_proposal"))
        c.rollback()

    command.downgrade(cfg, "0010")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0010"

    command.upgrade(cfg, "0012")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == expected
        assert scalar(c, "select version_num from alembic_version") == "0012"


def test_bi_ingest_and_perf_indexes_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    views_sql = (
        "select table_name from information_schema.views where table_schema = 'bi' "
        "and table_name in ('v_ingest_run', 'v_price_current_canonical')"
    )
    expected_views = {"v_ingest_run", "v_price_current_canonical"}
    index_sql = (
        "select indexname from pg_indexes where schemaname = 'public' "
        "and indexname in ('chain_product_zone_zone_avail_idx', "
        "'price_current_zone_product_idx')"
    )
    expected_indexes = {
        "chain_product_zone_zone_avail_idx",
        "price_current_zone_product_idx",
    }
    # The previous test leaves the database at 0012, where these views exist.
    command.upgrade(cfg, "head")

    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == expected_views
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        c.execute(text("set local role bi_reader"))
        assert scalar(c, "select count(*) from bi.v_ingest_run") == 0
        assert scalar(c, "select count(*) from bi.v_price_current_canonical") == 0
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("select count(*) from public.ingest_run"))
        c.rollback()

    command.downgrade(cfg, "0011")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0011"

    command.upgrade(cfg, "0012")
    with engine.connect() as c:
        assert set(c.execute(text(views_sql)).scalars()) == expected_views
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        assert scalar(c, "select version_num from alembic_version") == "0012"


def test_watcher_price_anomaly_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    table_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name = 'price_anomaly'"
    )
    index_sql = (
        "select indexname from pg_indexes where schemaname = 'public' "
        "and indexname in ('price_anomaly_open_dedupe_idx', 'price_anomaly_status_idx', "
        "'price_anomaly_chain_idx', 'price_anomaly_run_idx')"
    )
    expected_indexes = {
        "price_anomaly_open_dedupe_idx",
        "price_anomaly_status_idx",
        "price_anomaly_chain_idx",
        "price_anomaly_run_idx",
    }
    views_sql = (
        "select table_name from information_schema.views where table_schema = 'bi' "
        "and table_name in ('v_price_anomaly', 'v_watcher_summary', 'v_market_event')"
    )
    expected_views = {"v_price_anomaly", "v_watcher_summary", "v_market_event"}
    insert_sql = (
        "insert into price_anomaly (chain_id, product_id, anomaly_kind, classification, "
        "severity, summary, policy_name) "
        "values (:chain, :product, :kind, :classification, 'medium', 'Synthetic check', 'test') "
        "returning id"
    )
    # The previous test leaves the database at 0012, where these objects do not exist yet.
    command.upgrade(cfg, "head")

    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == {"price_anomaly"}
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        assert set(c.execute(text(views_sql)).scalars()) == expected_views
        c.rollback()

    with engine.connect() as c:
        ids = seed(c)
        params = {
            "chain": ids["chain"],
            "product": ids["product"],
            "kind": "price_spike",
            "classification": "needs_review",
        }
        first = c.execute(text(insert_sql), params).scalar_one()
        duplicate = pytest.raises(IntegrityError, match="price_anomaly_open_dedupe_idx")
        with duplicate, c.begin_nested():
            c.execute(text(insert_sql), params)
        c.execute(
            text(
                "update price_anomaly set status = 'resolved', resolved_at = now() where id = :id"
            ),
            {"id": first},
        )
        c.execute(text(insert_sql), params)

        null_params = dict(params, kind="ingest_drop", product=None)
        c.execute(text(insert_sql), null_params)
        with duplicate, c.begin_nested():
            c.execute(text(insert_sql), null_params)

        with pytest.raises(IntegrityError), c.begin_nested():
            c.execute(text(insert_sql), dict(params, kind="promo_anomaly", classification="bogus"))

        c.execute(text("set local role bi_reader"))
        assert scalar(c, "select count(*) from bi.v_price_anomaly") > 0
        assert scalar(c, "select count(*) from bi.v_watcher_summary") == 0
        assert scalar(c, "select count(*) from bi.v_market_event") == 0
        with pytest.raises(DBAPIError, match="permission denied"), c.begin_nested():
            c.execute(text("select count(*) from public.price_anomaly"))
        c.rollback()

    command.downgrade(cfg, "0012")
    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert set(c.execute(text(views_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0012"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(table_sql)).scalars()) == {"price_anomaly"}
        assert set(c.execute(text(index_sql)).scalars()) == expected_indexes
        assert set(c.execute(text(views_sql)).scalars()) == expected_views
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_market_event_view_exposes_confirmed_events(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    insert_sql = (
        "insert into price_anomaly (chain_id, product_id, canonical_id, anomaly_kind, "
        "classification, status, severity, observed_value, baseline_value, delta_pct, "
        "summary, evidence_json, policy_name) "
        "values (:chain, :product, :canonical, :kind, :classification, :status, 'high', "
        ":observed, :baseline, :delta, 'Synthetic event', cast(:evidence as jsonb), 'test') "
        "returning id"
    )
    with engine.connect() as c:
        ids = seed(c)
        chain_category = scalar(
            c,
            "insert into chain_category (chain_id, code, name, category_id) "
            "values (:chain, 'lac', 'Lácteos de la cadena', :category) returning id",
            chain=ids["chain"],
            category=ids["category"],
        )
        fallback_product = scalar(
            c,
            "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
            "chain_category_id) "
            "values (:chain, 'SKU2', 'Yogur natural', 1, 'kg', :cc) returning id",
            chain=ids["chain"],
            cc=chain_category,
        )

        def insert(**overrides) -> int:
            params = {
                "chain": ids["chain"],
                "product": ids["product"],
                "canonical": ids["canonical"],
                "kind": "price_spike",
                "classification": "market_event",
                "status": "open",
                "observed": 1.30,
                "baseline": 1.10,
                "delta": 18.18,
                "evidence": json.dumps(
                    {
                        "previous_price": "1.10",
                        "current_price": "1.30",
                        "peer_chains_moved": "2",
                        "peer_chains_checked": "4",
                    }
                ),
            }
            params.update(overrides)
            return c.execute(text(insert_sql), params).scalar_one()

        spike = insert()
        shrinkflation = insert(
            product=fallback_product,
            canonical=None,
            kind="shrinkflation",
            status="resolved",
            observed=0.9,
            baseline=1.0,
            delta=-10.0,
            evidence=json.dumps(
                {
                    "previous_net_content": "1.0",
                    "current_net_content": "0.9",
                    "base_unit": "kg",
                    "previous_price": "1.10",
                    "current_price": "1.15",
                }
            ),
        )
        non_numeric = insert(
            product=fallback_product,
            canonical=None,
            kind="unit_price_outlier",
            evidence=json.dumps(
                {
                    "previous_price": "n/a",
                    "peer_chains_moved": "many",
                    "peer_chains_checked": "5",
                    "current_price": "-1",
                }
            ),
        )
        overflow = insert(
            product=fallback_product,
            canonical=None,
            kind="price_drop",
            evidence=json.dumps({"peer_chains_moved": "99999999999", "peer_chains_checked": "-3"}),
        )
        # Excluded from the view: a data error, a dismissed market event and an ingest incident
        # even when it was classified as a market event (it is not market information).
        insert(product=None, canonical=None, kind="ingest_drop", classification="data_error")
        insert(product=fallback_product, canonical=None, kind="price_drop", status="dismissed")
        ingest_market = insert(
            product=fallback_product,
            canonical=None,
            kind="ingest_drop",
            classification="market_event",
        )

        rows = {
            row.id: row
            for row in c.execute(
                text(
                    "select id, status, chain_code, product_name, canonical_name, category_name, "
                    "previous_price, current_price, previous_net_content, current_net_content, "
                    "base_unit, peer_chains_moved, peer_chains_checked "
                    "from bi.v_market_event"
                )
            )
        }

        assert set(rows) == {spike, shrinkflation, non_numeric, overflow}
        assert ingest_market not in rows
        assert rows[spike].status == "open"
        assert rows[spike].chain_code == "demo"
        assert rows[spike].product_name == "Leche semi 1 l"
        assert rows[spike].canonical_name == "leche"
        assert rows[spike].category_name == "Lácteos"
        assert rows[spike].previous_price == Decimal("1.10")
        assert rows[spike].current_price == Decimal("1.30")
        assert rows[spike].previous_net_content is None
        assert rows[spike].peer_chains_moved == 2
        assert rows[spike].peer_chains_checked == 4

        assert rows[shrinkflation].status == "resolved"
        assert rows[shrinkflation].canonical_name is None
        assert rows[shrinkflation].category_name == "Lácteos"
        assert rows[shrinkflation].previous_net_content == Decimal("1.0")
        assert rows[shrinkflation].current_net_content == Decimal("0.9")
        assert rows[shrinkflation].base_unit == "kg"
        assert rows[shrinkflation].previous_price == Decimal("1.10")
        assert rows[shrinkflation].current_price == Decimal("1.15")

        # Non-numeric evidence values are null instead of breaking the view.
        assert rows[non_numeric].previous_price is None
        assert rows[non_numeric].peer_chains_moved is None
        assert rows[non_numeric].peer_chains_checked == 5
        assert rows[overflow].peer_chains_moved is None
        assert rows[overflow].peer_chains_checked is None

        c.execute(text("set local role bi_reader"))
        assert scalar(c, "select count(*) from bi.v_market_event") == 4
        c.rollback()


def test_canonical_split_and_llm_usage_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    tables_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name in ('canonical_split', 'llm_usage')"
    )
    views_sql = (
        "select table_name from information_schema.views where table_schema = 'bi' "
        "and table_name in ('v_catalog_split', 'v_llm_usage_daily')"
    )
    columns_sql = (
        "select count(*) from information_schema.columns where column_name = 'embedding_model' "
        "and table_name in ('canonical_product', 'chain_product')"
    )
    expected_tables = {"canonical_split", "llm_usage"}
    expected_views = {"v_catalog_split", "v_llm_usage_daily"}

    with engine.begin() as c:
        ids = seed(c)
        c.execute(
            text(
                "insert into canonical_split (source_canonical_id, kind, children, reason) "
                "values (:canonical, 'unit', '[]'::jsonb, 'synthetic')"
            ),
            {"canonical": ids["canonical"]},
        )
        c.execute(
            text(
                "insert into llm_usage (component, provider, model) "
                "values ('test', 'test', 'migration-check')"
            )
        )

    command.downgrade(cfg, "0014")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == set()
        assert set(c.execute(text(views_sql)).scalars()) == set()
        assert scalar(c, columns_sql) == 0
        assert scalar(c, "select version_num from alembic_version") == "0014"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected_tables
        assert set(c.execute(text(views_sql)).scalars()) == expected_views
        assert scalar(c, columns_sql) == 2
        assert scalar(c, "select count(*) from canonical_split") == 0
        assert scalar(c, "select count(*) from llm_usage") == 0
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_embedding_model_backfill(engine):
    cfg = alembic_config(URL)
    command.downgrade(cfg, "0014")
    with engine.begin() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) "
            "values ('backfill', 'Backfill', 1) returning id",
        )
        chain = scalar(
            c, "insert into chain (code, name) values ('backfill', 'Backfill') returning id"
        )
        with_embedding = c.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit, "
                "embedding) values (:cat, 'con embedding', 'a', 'l', "
                "array_fill(0.1::real, array[768])::vector) returning id"
            ),
            {"cat": category},
        ).scalar_one()
        without_embedding = c.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:cat, 'sin embedding', 'b', 'l') returning id"
            ),
            {"cat": category},
        ).scalar_one()
        product_with = c.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit, "
                "embedding) values (:chain, 'SKU-EMB', 'Con embedding', 1, 'l', "
                "array_fill(0.1::real, array[768])::vector) returning id"
            ),
            {"chain": chain},
        ).scalar_one()
        product_without = c.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit) "
                "values (:chain, 'SKU-NOEMB', 'Sin embedding', 1, 'l') returning id"
            ),
            {"chain": chain},
        ).scalar_one()

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        models = dict(
            c.execute(
                text("select id, embedding_model from canonical_product where id in (:a, :b)"),
                {"a": with_embedding, "b": without_embedding},
            ).all()
        )
        product_models = dict(
            c.execute(
                text("select id, embedding_model from chain_product where id in (:a, :b)"),
                {"a": product_with, "b": product_without},
            ).all()
        )
    assert models[with_embedding] == "gemini-embedding-001"
    assert models[without_embedding] is None
    assert product_models[product_with] == "gemini-embedding-001"
    assert product_models[product_without] is None


def test_openai_reservations_compete_for_one_balance(engine, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from smart_basket.db import session_scope
    from smart_basket.llm import openai_budget as budget
    from smart_basket.llm.base import LLMQuotaError

    monkeypatch.setattr(budget, "session_scope", lambda: session_scope(URL))

    def reserve():
        try:
            budget.adjust(Decimal("3"), Decimal("2.50"))
        except LLMQuotaError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reserve) for _ in range(2)]
        assert sum(f.result() for f in futures) == 1
    budget.adjust(Decimal("3"), Decimal("-2.50"), Decimal("0.04"))
    with engine.connect() as c:
        assert c.execute(text("select spent_usd, reserved_usd from openai_budget")).one() == (
            Decimal("0.04"),
            Decimal(0),
        )


def test_llm_usage_daily_view_estimates_cost(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    insert_sql = (
        "insert into llm_usage (component, provider, model, input_tokens, "
        "cached_input_tokens, output_tokens, error) "
        "values ('catalog', 'deepseek', :model, :input, :cached, :output, :error)"
    )
    tokens = {"input": 1_000_000, "cached": 200_000, "output": 100_000}
    with engine.begin() as c:
        c.execute(text(insert_sql), dict(tokens, model="deepseek-flash", error=None))
        c.execute(text(insert_sql), dict(tokens, model="deepseek-flash", error="rate limited"))
        c.execute(text(insert_sql), dict(tokens, model="unknown-model", error=None))
        c.execute(text(insert_sql), dict(tokens, model="claude-haiku-5-5", error=None))
        c.execute(
            text(
                "insert into llm_usage (component, provider, model, input_tokens, "
                "cached_input_tokens, output_tokens, thinking_tokens) values "
                "('recommender', 'openai', 'gpt-6.1-terra', 1000000, 200000, 90000, 10000), "
                "('watcher', 'openai', 'gpt-6-luna', 1000000, 200000, 90000, 10000)"
            )
        )

    with engine.connect() as c:
        rows = {
            row.model: row
            for row in c.execute(
                text("select model, calls, errors, estimated_cost_usd from bi.v_llm_usage_daily")
            )
        }

    assert rows["deepseek-flash"].calls == 2
    assert rows["deepseek-flash"].errors == 1
    # Two equal rows: 2 * (0.8 * 0.30 + 0.2 * 0.006 + 0.1 * 1.20) = 0.7224.
    assert rows["deepseek-flash"].estimated_cost_usd == Decimal("0.7224")
    assert rows["unknown-model"].calls == 1
    assert rows["unknown-model"].errors == 0
    assert rows["unknown-model"].estimated_cost_usd is None
    # 0.8 * 0.10 + 0.2 * 0.01 + 0.1 * 0.50 = 0.132 (migration 0021).
    assert rows["claude-haiku-5-5"].estimated_cost_usd == Decimal("0.1320")
    # One million input tokens triggers the long rates, including on cached input.
    assert rows["gpt-6.1-terra"].estimated_cost_usd == Decimal("2.37")
    assert rows["gpt-6-luna"].estimated_cost_usd == Decimal("0.239")


def test_claude_price_downgrades_with_its_migration(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    insert_sql = (
        "insert into llm_usage (component, provider, model, input_tokens, output_tokens) "
        "values ('recommender', 'anthropic', 'claude-haiku-5-5', 1000000, 0)"
    )
    priced = (
        "select count(*) from bi.v_llm_usage_daily "
        "where model = 'claude-haiku-5-5' and estimated_cost_usd is not null"
    )
    with engine.begin() as c:
        c.execute(text(insert_sql))
        before = scalar(c, priced)
    command.downgrade(cfg, "0020")
    with engine.connect() as c:
        after = scalar(c, priced)
    command.upgrade(cfg, "head")
    assert before >= 1
    assert after == 0


def test_catalog_split_view_counts_products(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    children = [
        {"canonical_id": 1, "created": True, "product_ids": [1, 2]},
        {"canonical_id": 2, "created": True, "product_ids": [3, 4, 5]},
        {"canonical_id": 3, "created": True, "product_ids": None},
    ]
    with engine.connect() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) values ('split', 'Split', 1) returning id",
        )
        canonical = scalar(
            c,
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:cat, 'con separación', 'a', 'l') returning id",
            cat=category,
        )
        split = c.execute(
            text(
                "insert into canonical_split (source_canonical_id, kind, children) "
                "values (:canonical, 'segment', cast(:children as jsonb)) returning id"
            ),
            {"canonical": canonical, "children": json.dumps(children)},
        ).scalar_one()
        row = c.execute(
            text(
                "select children_count, products_moved, active from bi.v_catalog_split "
                "where id = :id"
            ),
            {"id": split},
        ).one()
        assert row.children_count == 3
        assert row.products_moved == 5
        assert row.active is True
        c.execute(text("set local role bi_reader"))
        assert (
            scalar(c, "select products_moved from bi.v_catalog_split where id = :id", id=split) == 5
        )
        c.rollback()


def test_canonical_merge_tables_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    tables_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name in ('canonical_merge', 'variant_attribute', 'catalog_auto_audit', "
        "'agent_threshold')"
    )
    columns_sql = (
        "select table_name || '.' || column_name from information_schema.columns "
        "where (table_name = 'chain_product' and column_name = 'preference_tags') "
        "or (table_name = 'canonical_product' and column_name = 'name_embedding')"
    )
    index_sql = (
        "select indexname from pg_indexes where schemaname = 'public' "
        "and indexname = 'canonical_product_name_trgm_idx'"
    )
    expected_tables = {
        "canonical_merge",
        "variant_attribute",
        "catalog_auto_audit",
        "agent_threshold",
    }
    expected_columns = {"chain_product.preference_tags", "canonical_product.name_embedding"}

    with engine.begin() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) values ('merge', 'Merge', 1) returning id",
        )
        canonical = scalar(
            c,
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:cat, 'con fusión', 'a', 'l') returning id",
            cat=category,
        )
        c.execute(
            text(
                "insert into canonical_merge (target_canonical_id, kind, sources, reason) "
                "values (:canonical, 'key', '[]'::jsonb, 'synthetic')"
            ),
            {"canonical": canonical},
        )
        c.execute(
            text(
                "insert into variant_attribute (token, class, source) "
                "values ('sabor:chocolate', 'identity', 'rule')"
            )
        )
        c.execute(
            text(
                "insert into catalog_auto_audit (day, sample_size, correct, tau, judge_model) "
                "values ('2026-12-06', 4, 3, 0.7500, 'judge')"
            )
        )
        c.execute(
            text(
                "insert into agent_threshold (name, value, reason) "
                "values ('catalog_auto', 0.7500, 'synthetic')"
            )
        )

    command.downgrade(cfg, "0015")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == set()
        assert set(c.execute(text(columns_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert scalar(c, "select count(*) from pg_extension where extname = 'pg_trgm'") == 0
        assert scalar(c, "select version_num from alembic_version") == "0015"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected_tables
        assert set(c.execute(text(columns_sql)).scalars()) == expected_columns
        assert set(c.execute(text(index_sql)).scalars()) == {"canonical_product_name_trgm_idx"}
        assert scalar(c, "select count(*) from pg_extension where extname = 'pg_trgm'") == 1
        assert scalar(c, "select count(*) from canonical_merge") == 0
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_canonical_regroup_tables_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    tables_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name in ('canonical_regroup', 'canonical_regroup_move', "
        "'canonical_regroup_canonical')"
    )
    index_sql = (
        "select indexname from pg_indexes where schemaname = 'public' "
        "and indexname = 'canonical_regroup_move_product_idx'"
    )
    expected_tables = {
        "canonical_regroup",
        "canonical_regroup_move",
        "canonical_regroup_canonical",
    }

    with engine.begin() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) values ('regroup', 'Regroup', 1) returning id",
        )
        source = scalar(
            c,
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:cat, 'origen', '', 'l') returning id",
            cat=category,
        )
        target = scalar(
            c,
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:cat, 'destino', '', 'l') returning id",
            cat=category,
        )
        chain = scalar(
            c, "insert into chain (code, name) values ('regroup_chain', 'Regroup') returning id"
        )
        product = scalar(
            c,
            "insert into chain_product (chain_id, chain_sku, name) "
            "values (:chain, 'regroup-1', 'producto') returning id",
            chain=chain,
        )
        regroup = scalar(
            c,
            "insert into canonical_regroup (source) values ('fixture.json#sha256:abc') "
            "returning id",
        )
        c.execute(
            text(
                "insert into canonical_regroup_move "
                "  (regroup_id, chain_product_id, from_canonical_id, to_canonical_id) "
                "values (:regroup, :product, :source, :target)"
            ),
            {"regroup": regroup, "product": product, "source": source, "target": target},
        )
        c.execute(
            text(
                "insert into canonical_regroup_canonical (regroup_id, canonical_id, action) "
                "values (:regroup, :canonical, 'created')"
            ),
            {"regroup": regroup, "canonical": target},
        )

    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected_tables
        assert set(c.execute(text(index_sql)).scalars()) == {"canonical_regroup_move_product_idx"}
        row = c.execute(
            text(
                "select products_moved, canonicals_created, active "
                "from bi.v_catalog_regroup where id = :id"
            ),
            {"id": regroup},
        ).one()
        assert (row.products_moved, row.canonicals_created, row.active) == (1, 1, True)
        assert (
            scalar(
                c,
                "select count(*) from information_schema.role_table_grants "
                "where table_name = 'v_catalog_regroup' and grantee = 'bi_reader' "
                "and privilege_type = 'SELECT'",
            )
            == 1
        )

    command.downgrade(cfg, "0016")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0016"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected_tables
        assert set(c.execute(text(index_sql)).scalars()) == {"canonical_regroup_move_product_idx"}
        assert scalar(c, "select count(*) from canonical_regroup") == 0
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_search_indexes_answer_the_folded_name_search_and_downgrade(engine):
    from smart_basket.api.products import _fold_sql

    cfg = alembic_config(URL)
    index_sql = (
        "select indexname from pg_indexes "
        "where schemaname = 'public' and indexname like '%_folded_name_trgm_idx'"
    )
    indexes = {
        "chain_product": "chain_product_folded_name_trgm_idx",
        "canonical_product": "canonical_product_folded_name_trgm_idx",
    }
    # A new index over rows that other tests updated in place stays out of the plans until they
    # are vacuumed.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        for table in indexes:
            c.execute(text(f"vacuum full {table}"))
    with engine.connect() as c:
        assert set(c.execute(text(index_sql)).scalars()) == set(indexes.values())
        # The planner only uses an index whose expression is the one the search folds names
        # with; the tables are empty here, so every scan but the bitmap one a trigram index gives
        # is taken out of the choice.
        for scan in ("seqscan", "indexscan", "indexonlyscan"):
            c.execute(text(f"set local enable_{scan} = off"))
        for table, index in indexes.items():
            plan = "\n".join(
                c.execute(
                    text(f"explain select 1 from {table} cp where {_fold_sql('cp.name')} ~ 'leche'")
                ).scalars()
            )
            assert index in plan

    command.downgrade(cfg, "0017")
    with engine.connect() as c:
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0017"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(index_sql)).scalars()) == set(indexes.values())
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_stated_sizes_downgrade_restores_the_size_the_chain_states(engine):
    cfg = alembic_config(URL)
    columns_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'chain_product' and column_name in "
        "('stated_quantity', 'stated_unit', 'stated_pack_count', 'measures')"
    )
    clean = (
        "truncate price_current, chain_product_zone, chain_product, canonical_product, "
        "category_closure, category, chain_category, zone, chain restart identity cascade"
    )
    with engine.begin() as c:
        c.execute(text(clean))
        ids = seed(c)
        # Compared by weight in its canonical while the chain states its volume.
        c.execute(
            text(
                "update chain_product set base_quantity = 0.43, base_unit = 'kg', pack_count = 1, "
                "stated_quantity = 0.45, stated_unit = 'l', stated_pack_count = 1 where id = :p"
            ),
            {"p": ids["product"]},
        )
        c.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
                "valid_from) values (:p, :z, 2.15, 5.0000, '2026-05-01 10:00+02')"
            ),
            {"p": ids["product"], "z": ids["zone"]},
        )
    try:
        with engine.connect() as c:
            assert len(c.execute(text(columns_sql)).all()) == 4
            # A stated size is kept only next to the size the product is compared by.
            with pytest.raises(IntegrityError):
                c.execute(
                    text(
                        "update chain_product set base_quantity = null, base_unit = null "
                        "where id = :p"
                    ),
                    {"p": ids["product"]},
                )
            c.rollback()
            with pytest.raises(IntegrityError):
                c.execute(
                    text("update chain_product set stated_unit = null where id = :p"),
                    {"p": ids["product"]},
                )
            c.rollback()

        command.downgrade(cfg, "0018")
        with engine.connect() as c:
            assert c.execute(text(columns_sql)).all() == []
            row = c.execute(
                text(
                    "select p.base_quantity, p.base_unit, p.pack_count, pc.price_per_unit "
                    "from chain_product p join price_current pc on pc.chain_product_id = p.id "
                    "where p.id = :p"
                ),
                {"p": ids["product"]},
            ).one()
            assert tuple(row) == (Decimal("0.4500"), "l", 1, Decimal("4.7778"))
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            c.execute(text(clean))
    with engine.connect() as c:
        assert len(c.execute(text(columns_sql)).all()) == 4
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_name_embedding_backfill(engine):
    cfg = alembic_config(URL)
    command.downgrade(cfg, "0015")
    with engine.begin() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) "
            "values ('backfill16', 'Backfill 16', 1) returning id",
        )
        chain = scalar(
            c, "insert into chain (code, name) values ('backfill16', 'Backfill 16') returning id"
        )
        with_embedding = c.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit, "
                "embedding) values (:cat, 'con embedding', 'a', 'l', "
                "array_fill(0.1::real, array[768])::vector) returning id"
            ),
            {"cat": category},
        ).scalar_one()
        without_embedding = c.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:cat, 'sin embedding', 'b', 'l') returning id"
            ),
            {"cat": category},
        ).scalar_one()
        product = c.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, base_quantity, base_unit) "
                "values (:chain, 'SKU-16', 'Sin preferencias', 1, 'l') returning id"
            ),
            {"chain": chain},
        ).scalar_one()

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        rows = {
            row.id: row
            for row in c.execute(
                text(
                    "select id, embedding::text as embedding, "
                    "name_embedding::text as name_embedding "
                    "from canonical_product where id in (:a, :b)"
                ),
                {"a": with_embedding, "b": without_embedding},
            )
        }
        tags = scalar(c, "select preference_tags from chain_product where id = :id", id=product)
        assert scalar(c, "select version_num from alembic_version") == HEAD
    assert rows[with_embedding].name_embedding == rows[with_embedding].embedding
    assert rows[with_embedding].name_embedding is not None
    assert rows[without_embedding].name_embedding is None
    assert tags == []


def test_catalog_merge_view_counts_products(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    sources = [
        {"canonical_id": 1, "product_ids": [1, 2]},
        {"canonical_id": 2, "product_ids": [3, 4, 5]},
    ]
    with engine.connect() as c:
        category = scalar(
            c,
            "insert into category (key, name, level) "
            "values ('mergeview', 'Merge View', 1) returning id",
        )
        canonical = scalar(
            c,
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:cat, 'con fusión vista', 'a', 'l') returning id",
            cat=category,
        )
        merge = c.execute(
            text(
                "insert into canonical_merge (target_canonical_id, kind, sources) "
                "values (:canonical, 'judged', cast(:sources as jsonb)) returning id"
            ),
            {"canonical": canonical, "sources": json.dumps(sources)},
        ).scalar_one()
        row = c.execute(
            text(
                "select sources_count, products_moved, active from bi.v_catalog_merge "
                "where id = :id"
            ),
            {"id": merge},
        ).one()
        assert row.sources_count == 2
        assert row.products_moved == 5
        assert row.active is True
        c.execute(text("set local role bi_reader"))
        assert (
            scalar(c, "select products_moved from bi.v_catalog_merge where id = :id", id=merge) == 5
        )
        c.rollback()


def test_variant_attribute_rejects_unknown_class(conn):
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(
            text(
                "insert into variant_attribute (token, class, source) "
                "values ('marca:demo', 'brand', 'rule')"
            )
        )


def test_trigram_similarity_available(conn):
    assert scalar(conn, "select similarity('yogur natural', 'yogur natural azucarado') > 0.3")


def test_downgrade_and_upgrade_again(engine):
    cfg = alembic_config(URL)
    command.downgrade(cfg, "base")
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.chain') is null")
        assert scalar(c, "select to_regnamespace('bi') is null")
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_canonical_category_link_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.canonical_category_link') is not null")
        assert scalar(
            c, "select to_regclass('public.canonical_category_link_category_idx') is not null"
        )
    command.downgrade(cfg, "0019")
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.canonical_category_link') is null")
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.canonical_category_link') is not null")
        assert scalar(c, "select version_num from alembic_version") == HEAD


@pytest.mark.parametrize(
    ("store_format", "expected"),
    [
        ("Planet", "hypermarket"),
        ("Express", "convenience"),
        ("Supercor", "convenience"),
        ("department_store", "department_store"),
        ("supermarket", "supermarket"),
        (None, "supermarket"),
    ],
)
def test_store_formats_fall_into_classes(conn, store_format, expected):
    assert scalar(conn, "select store_format_class(:f)", f=store_format) == expected


def test_a_second_unit_offer_may_name_its_group_but_not_a_paid_count(conn):
    ids = seed(conn)

    def insert(buy_n, pay_m):
        return conn.execute(
            text(
                "insert into promotion (chain_id, kind, percent, buy_n, pay_m, valid, source) "
                "values (:c, 'second_unit', 15, :n, :m, daterange('2026-12-01', null), 'flyer')"
            ),
            {"c": ids["chain"], "n": buy_n, "m": pay_m},
        )

    with conn.begin_nested():
        insert(3, None)
    with pytest.raises(IntegrityError), conn.begin_nested():
        insert(3, 2)


def test_flyer_offers_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    command.downgrade(cfg, "0021")
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.flyer') is null")
        assert not scalar(
            c,
            "select exists (select 1 from information_schema.columns "
            "where table_name = 'promotion' and column_name = 'flyer_id')",
        )
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, "select to_regclass('public.flyer_offer') is not null")
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_characteristics_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    tables_sql = (
        "select table_name from information_schema.tables where table_schema = 'public' "
        "and table_name in ('characteristic', 'characteristic_value', 'product_characteristic')"
    )
    expected = {"characteristic", "characteristic_value", "product_characteristic"}

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected

    command.downgrade(cfg, "0024")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0024"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(tables_sql)).scalars()) == expected
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_canonical_ordinary_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'canonical_product' and column_name = 'ordinary'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"ordinary"}

    command.downgrade(cfg, "0025")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0025"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"ordinary"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_canonical_unusual_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'canonical_product' and column_name = 'unusual'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"unusual"}

    command.downgrade(cfg, "0027")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0027"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"unusual"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_characteristic_silent_and_entry_run_column_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    silent_column_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'characteristic' and column_name = 'silent'"
    )
    entry_run_column_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'product_characteristic' and column_name = 'entry_run_id'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(silent_column_sql)).scalars()) == {"silent"}
        assert set(c.execute(text(entry_run_column_sql)).scalars()) == {"entry_run_id"}

    command.downgrade(cfg, "0026")
    with engine.connect() as c:
        assert set(c.execute(text(silent_column_sql)).scalars()) == set()
        assert set(c.execute(text(entry_run_column_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0026"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(silent_column_sql)).scalars()) == {"silent"}
        assert set(c.execute(text(entry_run_column_sql)).scalars()) == {"entry_run_id"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_recommendation_offer_link_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    on_delete_sql = (
        "select confdeltype from pg_constraint "
        "where conname = 'recommendation_item_promotion_id_fkey'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, on_delete_sql) == "n"

    command.downgrade(cfg, "0028")
    with engine.connect() as c:
        assert scalar(c, on_delete_sql) == "a"
        assert scalar(c, "select version_num from alembic_version") == "0028"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, on_delete_sql) == "n"
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_offer_history_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    column_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'price_current' and column_name = 'announced_previous_price'"
    )
    index_sql = (
        "select indexname from pg_indexes "
        "where tablename = 'promotion' and indexname = 'promotion_price_window_lookup_idx'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(column_sql)).scalars()) == {"announced_previous_price"}
        assert set(c.execute(text(index_sql)).scalars()) == {"promotion_price_window_lookup_idx"}
        assert scalar(c, "select version_num from alembic_version") == HEAD

    command.downgrade(cfg, "0029")
    with engine.connect() as c:
        assert set(c.execute(text(column_sql)).scalars()) == set()
        assert set(c.execute(text(index_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0029"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(column_sql)).scalars()) == {"announced_previous_price"}
        assert set(c.execute(text(index_sql)).scalars()) == {"promotion_price_window_lookup_idx"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_canonical_facets_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    columns_sql = (
        "select column_name from information_schema.columns "
        "where table_name = 'canonical_product' and column_name = 'facets'"
    )

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"facets"}

    command.downgrade(cfg, "0030")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == set()
        assert scalar(c, "select version_num from alembic_version") == "0030"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert set(c.execute(text(columns_sql)).scalars()) == {"facets"}
        assert scalar(c, "select version_num from alembic_version") == HEAD


CONSOLIDATION_TABLES = {
    "category_consolidation",
    "category_consolidation_leaf",
    "category_consolidation_canonical",
    "category_consolidation_value",
    "category_consolidation_link",
}


def _consolidation_tables(c: Connection) -> set[str]:
    return set(
        c.execute(
            text(
                "select table_name from information_schema.tables "
                "where table_schema = 'public' and table_name = any(:names)"
            ),
            {"names": sorted(CONSOLIDATION_TABLES)},
        ).scalars()
    )


def _pc_columns(c: Connection) -> set[str]:
    return set(
        c.execute(
            text(
                "select column_name from information_schema.columns "
                "where table_name = 'product_characteristic' and column_name = 'consolidation_id'"
            )
        ).scalars()
    )


def _source_check(c: Connection) -> str:
    return scalar(
        c,
        "select pg_get_constraintdef(oid) from pg_constraint "
        "where conname = 'product_characteristic_source_check'",
    )


def test_category_consolidation_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert _consolidation_tables(c) == CONSOLIDATION_TABLES
        assert _pc_columns(c) == {"consolidation_id"}
        assert "leaf_migration" in _source_check(c)

    command.downgrade(cfg, "0031")
    with engine.connect() as c:
        assert _consolidation_tables(c) == set()
        assert _pc_columns(c) == set()
        assert "leaf_migration" not in _source_check(c)
        assert scalar(c, "select version_num from alembic_version") == "0031"

    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert _consolidation_tables(c) == CONSOLIDATION_TABLES
        assert scalar(c, "select version_num from alembic_version") == HEAD


def _consolidation_world(conn: Connection) -> dict[str, int]:
    ids = seed(conn)
    ids["family"] = scalar(
        conn,
        "insert into category (key, name, level, parent_id) "
        "values ('quesos_mig', 'Quesos', 2, :parent) returning id",
        parent=ids["category"],
    )
    ids["leaf"] = scalar(
        conn,
        "insert into category (key, name, level, parent_id) "
        "values ('queso_gouda_mig', 'Queso gouda', 3, :parent) returning id",
        parent=ids["family"],
    )
    ids["type"] = scalar(
        conn,
        "insert into category (key, name, level, parent_id) "
        "values ('queso_mig', 'Queso', 3, :parent) returning id",
        parent=ids["family"],
    )
    ids["characteristic"] = scalar(
        conn,
        "insert into characteristic (family_category_id, key, name, role, schema_version) "
        "values (:family, 'variedad', 'Variedad', 'separates', 1) returning id",
        family=ids["family"],
    )
    conn.execute(
        text(
            "insert into characteristic_value (characteristic_id, key, name) "
            "values (:c, 'gouda', 'Gouda')"
        ),
        {"c": ids["characteristic"]},
    )
    ids["consolidation"] = scalar(
        conn,
        "insert into category_consolidation (family_category_id, source, mapping) "
        "values (:family, 'fixture', '{}'::jsonb) returning id",
        family=ids["family"],
    )
    return ids


def test_a_leaf_migration_value_records_its_consolidation(conn):
    ids = _consolidation_world(conn)

    conn.execute(
        text(
            "insert into product_characteristic (chain_product_id, characteristic_id, value_key, "
            "  status, source, schema_version, consolidation_id) "
            "values (:p, :c, 'gouda', 'value', 'leaf_migration', 1, :k)"
        ),
        {"p": ids["product"], "c": ids["characteristic"], "k": ids["consolidation"]},
    )

    assert (
        scalar(
            conn,
            "select consolidation_id from product_characteristic where chain_product_id = :p",
            p=ids["product"],
        )
        == ids["consolidation"]
    )
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(
            text(
                "insert into product_characteristic (chain_product_id, characteristic_id, "
                "  value_key, status, source, schema_version) "
                "values (:p, :c, 'gouda', 'value', 'guess', 1)"
            ),
            {"p": ids["product"], "c": ids["characteristic"]},
        )


def test_a_family_has_at_most_one_active_consolidation(conn):
    ids = _consolidation_world(conn)

    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(
            text(
                "insert into category_consolidation (family_category_id, source, mapping) "
                "values (:family, 'again', '{}'::jsonb)"
            ),
            {"family": ids["family"]},
        )
    conn.execute(
        text("update category_consolidation set undone_at = now() where id = :id"),
        {"id": ids["consolidation"]},
    )
    conn.execute(
        text(
            "insert into category_consolidation (family_category_id, source, mapping) "
            "values (:family, 'again', '{}'::jsonb)"
        ),
        {"family": ids["family"]},
    )


def test_a_consolidated_leaf_goes_to_another_category(conn):
    ids = _consolidation_world(conn)

    conn.execute(
        text(
            "insert into category_consolidation_leaf "
            "  (consolidation_id, old_category_id, new_category_id, implied_values) "
            "values (:k, :old, :new, cast(:implied as jsonb))"
        ),
        {
            "k": ids["consolidation"],
            "old": ids["leaf"],
            "new": ids["type"],
            "implied": json.dumps({"variedad": "gouda"}),
        },
    )
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(
            text(
                "insert into category_consolidation_leaf "
                "  (consolidation_id, old_category_id, new_category_id) "
                "values (:k, :type, :type)"
            ),
            {"k": ids["consolidation"], "type": ids["type"]},
        )


def test_downgrade_refuses_while_a_consolidation_is_active(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")
    with engine.begin() as c:
        family = scalar(
            c,
            "insert into category (key, name, level) "
            "values ('guard_family_mig', 'Guarda', 2) returning id",
        )
        consolidation = scalar(
            c,
            "insert into category_consolidation (family_category_id, source, mapping) "
            "values (:family, 'guard', '{}'::jsonb) returning id",
            family=family,
        )
    try:
        with pytest.raises(DBAPIError, match="active category consolidations"):
            command.downgrade(cfg, "0031")
        with engine.connect() as c:
            # The later migrations were taken back before 0032 refused.
            assert scalar(c, "select version_num from alembic_version") == "0032"
            assert _consolidation_tables(c) == CONSOLIDATION_TABLES
    finally:
        with engine.begin() as c:
            c.execute(
                text("delete from category_consolidation where id = :id"), {"id": consolidation}
            )
            c.execute(text("delete from category where id = :id"), {"id": family})

    command.downgrade(cfg, "0031")
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert scalar(c, "select version_num from alembic_version") == HEAD


def test_article_musts_downgrade_and_upgrade(engine):
    cfg = alembic_config(URL)
    command.upgrade(cfg, "head")

    def has_it() -> bool:
        with engine.connect() as c:
            return scalar(
                c,
                "select exists (select 1 from information_schema.columns "
                "where table_name = 'article_reading' and column_name = 'musts')",
            )

    assert has_it()
    command.downgrade(cfg, "0043")
    assert not has_it()
    command.upgrade(cfg, "head")
    assert has_it()
