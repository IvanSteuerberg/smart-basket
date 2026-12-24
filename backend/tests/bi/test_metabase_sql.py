"""Every Metabase card query runs under the read-only `bi_reader` role.

The business dashboards (`scripts/metabase_bi_dashboards.py`) and the agent telemetry
dashboard (`scripts/metabase_agent_dashboard.py`) are loaded as source files, checked for a
valid layout, and their SQL is executed against a migrated database with the `bi_reader` role.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, create_engine, text

from smart_basket.db.migrate import alembic_config

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
URL = os.environ.get("TEST_DATABASE_URL")


def _load_script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bi = _load_script("metabase_bi_dashboards")
agent = _load_script("metabase_agent_dashboard")


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["row"] < b["row"] + b["size_y"]
        and b["row"] < a["row"] + a["size_y"]
        and a["col"] < b["col"] + b["size_x"]
        and b["col"] < a["col"] + a["size_x"]
    )


def _expected_card_count() -> int:
    return sum(len(dash["cards"]) for dash in bi.DASHBOARDS) + len(agent.CARDS)


def test_dashboards_are_well_formed():
    assert [len(dash["cards"]) for dash in bi.DASHBOARDS] == [10, 5]

    titles = [dash["title"] for dash in bi.DASHBOARDS]
    assert len(titles) == len(set(titles))

    for dash in bi.DASHBOARDS:
        names = [card["name"] for card in dash["cards"]]
        assert len(names) == len(set(names)), dash["title"]
        for card in dash["cards"]:
            assert card["display"] in {"line", "bar", "table"}
            assert 0 < card["size_x"] <= 18
            assert card["size_y"] > 0
            assert card["col"] >= 0
            assert card["row"] >= 0
            assert card["col"] + card["size_x"] <= 18
            assert "public." not in card["sql"].lower()
        for index, first in enumerate(dash["cards"]):
            for second in dash["cards"][index + 1 :]:
                assert not _overlap(first, second), (first["name"], second["name"])

    for card in agent.CARDS:
        assert "public." not in card["sql"].lower()


def test_dry_run_payload_is_json_serializable():
    payload = bi.build_dry_run_payload("Smart Basket BI")
    assert payload["database"] == "Smart Basket BI"
    assert len(payload["dashboards"]) == 2
    for dash in payload["dashboards"]:
        assert dash["title"]
        assert dash["description"]
        for card in dash["cards"]:
            assert card["sql"]
            assert set(card["layout"]) == {"row", "col", "size_x", "size_y"}
    json.dumps(payload, ensure_ascii=False)


def test_main_dry_run_prints_valid_json(capsys):
    assert bi.main(["--dry-run"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [len(dash["cards"]) for dash in payload["dashboards"]] == [10, 5]

    assert agent.main(["--dry-run"]) == 0
    agent_payload = json.loads(capsys.readouterr().out)
    assert agent_payload["dashboard"]["name"]


def _execute_all_cards(conn: Connection) -> int:
    """Run every card query and force full evaluation so empty results are validated too."""
    executed = 0
    for dash in bi.DASHBOARDS:
        for card in dash["cards"]:
            conn.execute(text(card["sql"])).fetchall()
            executed += 1
    for card in agent.CARDS:
        conn.execute(text(card["sql"])).fetchall()
        executed += 1
    return executed


def _seed(conn: Connection) -> None:
    """Insert one synthetic row per table and view so every card has data to read."""
    chain_id = conn.execute(
        text("insert into public.chain (code, name) values ('demo', 'Demo') returning id")
    ).scalar_one()
    zone_id = conn.execute(
        text(
            "insert into public.zone (chain_id, kind, code) "
            "values (:chain, 'chain', 'all') returning id"
        ),
        {"chain": chain_id},
    ).scalar_one()
    category_id = conn.execute(
        text(
            "insert into public.category (key, name, level) "
            "values ('lacteos', 'Lácteos', 1) returning id"
        )
    ).scalar_one()
    canonical_id = conn.execute(
        text(
            "insert into public.canonical_product (category_id, name, variant_key, base_unit) "
            "values (:category, 'Leche entera', '', 'l') returning id"
        ),
        {"category": category_id},
    ).scalar_one()
    chain_product_id = conn.execute(
        text(
            "insert into public.chain_product "
            "(chain_id, chain_sku, name, canonical_id, match_method, base_quantity, base_unit) "
            "values (:chain, 'SKU1', 'Leche 1L', :canonical, 'rule', 1, 'l') returning id"
        ),
        {"chain": chain_id, "canonical": canonical_id},
    ).scalar_one()
    conn.execute(
        text(
            "insert into public.chain_product_zone (chain_product_id, zone_id, is_available) "
            "values (:product, :zone, true)"
        ),
        {"product": chain_product_id, "zone": zone_id},
    )
    conn.execute(
        text(
            "insert into public.price_current "
            "(chain_product_id, zone_id, price, price_per_unit, valid_from) "
            "values (:product, :zone, 1.10, 1.10, now())"
        ),
        {"product": chain_product_id, "zone": zone_id},
    )
    conn.execute(
        text(
            "insert into public.ingest_run "
            "(chain_id, zone_id, kind, started_at, finished_at, status, products_seen, "
            "prices_changed, errors) "
            "values (:chain, :zone, 'prices', now() - interval '2 hours', "
            "now() - interval '1 hour', 'succeeded', 12, 3, '[]'::jsonb)"
        ),
        {"chain": chain_id, "zone": zone_id},
    )
    watcher_run_id = conn.execute(
        text(
            "insert into public.agent_run "
            "(agent_name, status, policy_name, model_name, steps_count, total_latency_ms, "
            "finished_at) "
            "values ('watcher', 'completed', 'watcher_baseline', 'deepseek-v4.1-flash', 4, "
            "1500, now()) returning id"
        )
    ).scalar_one()
    conn.execute(
        text(
            "insert into public.price_anomaly "
            "(run_id, chain_id, zone_id, product_id, canonical_id, anomaly_kind, classification, "
            "severity, status, observed_value, baseline_value, delta_pct, summary, evidence_json, "
            "policy_name, model_name) "
            "values (:run, :chain, :zone, :product, :canonical, 'price_spike', 'market_event', "
            "'high', 'open', 1.30, 1.10, 18.18, 'Synthetic price spike', "
            "cast(:evidence as jsonb), 'watcher_baseline', 'deepseek-v4.1-flash')"
        ),
        {
            "run": watcher_run_id,
            "chain": chain_id,
            "zone": zone_id,
            "product": chain_product_id,
            "canonical": canonical_id,
            "evidence": json.dumps(
                {
                    "previous_price": "1.10",
                    "current_price": "1.30",
                    "peer_chains_moved": "2",
                    "peer_chains_checked": "4",
                }
            ),
        },
    )
    conn.execute(
        text(
            "insert into public.price_anomaly "
            "(run_id, chain_id, zone_id, product_id, canonical_id, anomaly_kind, classification, "
            "severity, status, observed_value, baseline_value, delta_pct, summary, evidence_json, "
            "policy_name, model_name) "
            "values (:run, :chain, :zone, :product, :canonical, 'shrinkflation', 'market_event', "
            "'medium', 'open', 0.9000, 1.0000, -10.00, 'Synthetic shrinkflation', "
            "cast(:evidence as jsonb), 'watcher_baseline', 'deepseek-v4.1-flash')"
        ),
        {
            "run": watcher_run_id,
            "chain": chain_id,
            "zone": zone_id,
            "product": chain_product_id,
            "canonical": canonical_id,
            "evidence": json.dumps(
                {
                    "previous_net_content": "1.0",
                    "current_net_content": "0.9",
                    "base_unit": "l",
                    "previous_price": "1.10",
                    "current_price": "1.15",
                }
            ),
        },
    )
    conn.execute(
        text(
            "insert into public.price_anomaly "
            "(run_id, chain_id, zone_id, anomaly_kind, classification, severity, status, summary, "
            "policy_name, model_name) "
            "values (:run, :chain, :zone, 'ingest_drop', 'data_error', 'medium', 'open', "
            "'Synthetic ingest drop', 'watcher_baseline', 'deepseek-v4.1-flash')"
        ),
        {"run": watcher_run_id, "chain": chain_id, "zone": zone_id},
    )

    chain_key = conn.execute(
        text(
            "insert into bi.dim_chain (chain_id, code, name) "
            "values (:id, 'demo', 'Demo') returning chain_key"
        ),
        {"id": chain_id},
    ).scalar_one()
    zone_key = conn.execute(
        text(
            "insert into bi.dim_zone (zone_id, chain_key, kind, code) "
            "values (:zone, :chain, 'chain', 'all') returning zone_key"
        ),
        {"zone": zone_id, "chain": chain_key},
    ).scalar_one()
    category_key = conn.execute(
        text(
            "insert into bi.dim_category (category_id, name, level1) "
            "values (:id, 'Lácteos', 'Lácteos') returning category_key"
        ),
        {"id": category_id},
    ).scalar_one()
    basket_key = conn.execute(
        text(
            "insert into bi.dim_reference_basket (basket_id, code, name) "
            "values (1, 'leon_basica', 'Cesta básica León') returning basket_key"
        )
    ).scalar_one()
    product_key = conn.execute(
        text(
            "insert into bi.dim_product (canonical_id, name, variant_key, base_unit, category_key) "
            "values (:canonical, 'Leche entera', '', 'l', :category) returning product_key"
        ),
        {"canonical": canonical_id, "category": category_key},
    ).scalar_one()
    date_key = conn.execute(text("select min(date_key) from bi.dim_date")).scalar_one()

    conn.execute(
        text(
            "insert into bi.fact_price_index_daily "
            "(date_key, chain_key, basket_key, index_value, basket_cost, coverage, items) "
            "values (:date, :chain, :basket, 101.50, 27.90, 0.95, 10)"
        ),
        {"date": date_key, "chain": chain_key, "basket": basket_key},
    )
    for brand_type in ("private_label", "manufacturer"):
        conn.execute(
            text(
                "insert into bi.fact_price_category_daily "
                "(date_key, category_key, chain_key, brand_type, zone_key, base_unit, "
                "mean_price_per_unit, median_price_per_unit, min_price_per_unit, "
                "max_price_per_unit, products, products_on_promotion) "
                "values (:date, :category, :chain, :brand, :zone, 'l', "
                "1.25, 1.20, 0.99, 1.60, 5, 1)"
            ),
            {
                "date": date_key,
                "category": category_key,
                "chain": chain_key,
                "brand": brand_type,
                "zone": zone_key,
            },
        )
    conn.execute(
        text(
            "insert into bi.fact_promotion_daily "
            "(date_key, chain_key, category_key, promotion_kind_key, promotions, products, "
            "mean_depth, max_depth, loyalty_share) "
            "values (:date, :chain, :category, 1, 3, 3, 15.00, 20.00, 0.50)"
        ),
        {"date": date_key, "chain": chain_key, "category": category_key},
    )
    recommendation_id = "00000000-0000-0000-0000-000000000001"
    conn.execute(
        text(
            "insert into bi.fact_recommendation "
            "(recommendation_id, date_key, engine_version, travel_mode, priority_mode, "
            "max_stores, stores, lambda, lines, missing_lines, total_cost, reference_cost, "
            "savings, minutes, data_age_hours) "
            "values (:id, :date, 'v1', 'walking', 'balanced', 2, 2, 0.5, 3, 0, "
            "20.00, 25.00, 5.00, 12.50, 1.50)"
        ),
        {"id": recommendation_id, "date": date_key},
    )
    conn.execute(
        text(
            "insert into bi.fact_recommendation_line "
            "(recommendation_id, line, part, date_key, product_key, chain_key, store_key, "
            "promotion_kind_key, quantity, unit_price, line_total) "
            "values (:id, 1, 1, :date, :product, :chain, null, 1, 2, 1.10, 2.20)"
        ),
        {
            "id": recommendation_id,
            "date": date_key,
            "product": product_key,
            "chain": chain_key,
        },
    )
    conn.execute(
        text(
            "insert into bi.fact_usage_daily (date_key, event, events) "
            "values (:date, 'recommendation', 4)"
        ),
        {"date": date_key},
    )


@pytest.fixture(scope="module")
def engine():
    cfg = alembic_config(URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.mark.db
@pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")
def test_every_card_sql_runs_as_bi_reader(engine) -> None:
    expected = _expected_card_count()
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(text("set local role bi_reader"))
            assert _execute_all_cards(conn) == expected
            conn.execute(text("reset role"))

            _seed(conn)

            conn.execute(text("set local role bi_reader"))
            assert _execute_all_cards(conn) == expected
            conn.execute(text("reset role"))
        finally:
            tx.rollback()
