#!/usr/bin/env python3
"""Provision or update the two Smart Basket business dashboards in Metabase.

Idempotent script using only the Python standard library. Every card reads exclusively from
the `bi` schema (star schema, views and the read-only `bi_reader` role). Connects to Metabase
through its REST API using environment variables:

    METABASE_URL       Base URL (default: http://127.0.0.1:3000)
    METABASE_EMAIL     Admin/editor email (required unless --dry-run)
    METABASE_PASSWORD  Account password (required unless --dry-run)
    METABASE_DB_NAME   Target Metabase database name (default: Smart Basket BI)

Usage:
    python scripts/metabase_bi_dashboards.py --dry-run
    python scripts/metabase_bi_dashboards.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DASHBOARDS: list[dict[str, Any]] = [
    {
        "title": "Observatorio de Precios e Inflación en León (FR-31 a FR-34)",
        "description": (
            "Evolución del índice de la cesta de referencia, precios por unidad y sección, "
            "marca blanca frente a marca de fabricante, comparativa entre cadenas y "
            "promociones (FR-31 a FR-34) sobre el esquema bi."
        ),
        "cards": [
            {
                "name": "Índice de cesta de referencia por cadena",
                "description": (
                    "Evolución diaria del índice (base 100), coste de la cesta y cobertura "
                    "por cadena y cesta (FR-33)."
                ),
                "display": "line",
                "size_x": 18,
                "size_y": 7,
                "row": 0,
                "col": 0,
                "sql": """
SELECT
    d.date AS fecha,
    c.name AS cadena,
    b.name AS cesta,
    f.index_value AS indice,
    f.basket_cost AS coste_cesta,
    ROUND(f.coverage * 100, 2) AS cobertura_pct
FROM bi.fact_price_index_daily f
JOIN bi.dim_date d ON d.date_key = f.date_key
JOIN bi.dim_chain c ON c.chain_key = f.chain_key
JOIN bi.dim_reference_basket b ON b.basket_key = f.basket_key
ORDER BY d.date, c.name, b.name;
""".strip(),
            },
            {
                "name": "Coste actual y cobertura de la cesta básica",
                "description": (
                    "Última fecha con datos: coste, cobertura y número de productos de la "
                    "cesta básica por cadena (FR-33)."
                ),
                "display": "bar",
                "size_x": 9,
                "size_y": 6,
                "row": 7,
                "col": 0,
                "sql": """
WITH latest AS (
    SELECT chain_key, basket_key, MAX(date_key) AS last_date_key
    FROM bi.fact_price_index_daily
    GROUP BY chain_key, basket_key
)
SELECT
    c.name AS cadena,
    b.name AS cesta,
    f.basket_cost AS coste_actual,
    ROUND(f.coverage * 100, 2) AS cobertura_pct,
    f.items AS productos
FROM latest l
JOIN bi.fact_price_index_daily f
    ON f.chain_key = l.chain_key
   AND f.basket_key = l.basket_key
   AND f.date_key = l.last_date_key
JOIN bi.dim_chain c ON c.chain_key = f.chain_key
JOIN bi.dim_reference_basket b ON b.basket_key = f.basket_key
WHERE b.code = 'leon_basica'
ORDER BY f.basket_cost ASC, c.name;
""".strip(),
            },
            {
                "name": "Precio medio y mediano por unidad por sección",
                "description": (
                    "Última fecha con datos: precio medio ponderado y mediano por unidad, "
                    "sección (nivel 1) y cadena (FR-31)."
                ),
                "display": "table",
                "size_x": 9,
                "size_y": 6,
                "row": 7,
                "col": 9,
                "sql": """
WITH latest AS (
    SELECT MAX(date_key) AS last_date_key
    FROM bi.fact_price_category_daily
)
SELECT
    COALESCE(cat.level1, cat.name) AS seccion,
    c.name AS cadena,
    f.base_unit AS unidad,
    ROUND(
        SUM(f.mean_price_per_unit * f.products) / NULLIF(SUM(f.products), 0),
        4
    ) AS precio_medio_ud,
    ROUND(
        SUM(f.median_price_per_unit * f.products) / NULLIF(SUM(f.products), 0),
        4
    ) AS precio_mediano_ud,
    SUM(f.products) AS productos
FROM bi.fact_price_category_daily f
JOIN latest l ON f.date_key = l.last_date_key
JOIN bi.dim_category cat ON cat.category_key = f.category_key
JOIN bi.dim_chain c ON c.chain_key = f.chain_key
GROUP BY COALESCE(cat.level1, cat.name), c.name, f.base_unit
ORDER BY seccion, c.name, f.base_unit;
""".strip(),
            },
            {
                "name": "Evolución diaria del precio medio por sección",
                "description": (
                    "Serie diaria del precio medio por unidad (ponderado por productos) "
                    "agregada por sección (nivel 1) y unidad base (FR-31)."
                ),
                "display": "line",
                "size_x": 18,
                "size_y": 7,
                "row": 13,
                "col": 0,
                "sql": """
SELECT
    d.date AS fecha,
    COALESCE(cat.level1, cat.name) AS seccion,
    f.base_unit AS unidad,
    ROUND(
        SUM(f.mean_price_per_unit * f.products) / NULLIF(SUM(f.products), 0),
        4
    ) AS precio_medio_ud
FROM bi.fact_price_category_daily f
JOIN bi.dim_date d ON d.date_key = f.date_key
JOIN bi.dim_category cat ON cat.category_key = f.category_key
GROUP BY d.date, COALESCE(cat.level1, cat.name), f.base_unit
ORDER BY d.date, seccion, f.base_unit;
""".strip(),
            },
            {
                "name": "Marca blanca vs. marca de fabricante por cadena",
                "description": (
                    "Última fecha con datos: precio medio ponderado por unidad y número de "
                    "productos de marca blanca frente a marca de fabricante por cadena y unidad "
                    "(FR-32)."
                ),
                "display": "bar",
                "size_x": 9,
                "size_y": 6,
                "row": 20,
                "col": 0,
                "sql": """
WITH latest AS (
    SELECT MAX(date_key) AS last_date_key
    FROM bi.fact_price_category_daily
)
SELECT
    c.name AS cadena,
    CASE f.brand_type
        WHEN 'private_label' THEN 'Marca blanca'
        WHEN 'manufacturer' THEN 'Marca de fabricante'
        ELSE f.brand_type
    END AS tipo_marca,
    f.base_unit AS unidad,
    ROUND(
        SUM(f.mean_price_per_unit * f.products) / NULLIF(SUM(f.products), 0),
        4
    ) AS precio_medio_ud,
    SUM(f.products) AS productos
FROM bi.fact_price_category_daily f
JOIN latest l ON f.date_key = l.last_date_key
JOIN bi.dim_chain c ON c.chain_key = f.chain_key
WHERE f.brand_type IN ('private_label', 'manufacturer')
GROUP BY c.name, f.brand_type, f.base_unit
ORDER BY c.name, f.brand_type, f.base_unit;
""".strip(),
            },
            {
                "name": "Productos canónicos en 4 o más cadenas",
                "description": (
                    "Productos canónicos presentes en cuatro o más cadenas: precio por unidad "
                    "mínimo en la cadena más barata, medio y mínimo de la cadena más cara (FR-31)."
                ),
                "display": "table",
                "size_x": 9,
                "size_y": 6,
                "row": 20,
                "col": 9,
                "sql": """
SELECT
    canonical_name AS producto,
    variant_key AS variante,
    base_unit AS unidad,
    COUNT(DISTINCT chain_id) AS cadenas,
    ROUND(MIN(min_price_per_unit), 4) AS precio_min_ud,
    ROUND(AVG(mean_price_per_unit), 4) AS precio_medio_ud,
    ROUND(MAX(min_price_per_unit), 4) AS precio_max_cadena_ud
FROM bi.v_price_current_canonical
GROUP BY canonical_id, canonical_name, variant_key, base_unit
HAVING COUNT(DISTINCT chain_id) >= 4
ORDER BY cadenas DESC, producto;
""".strip(),
            },
            {
                "name": "Promociones por cadena y mecánica",
                "description": (
                    "Promociones por cadena y mecánica con profundidad media y máxima del "
                    "descuento y cuota de fidelización (FR-34)."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 6,
                "row": 26,
                "col": 0,
                "sql": """
SELECT
    c.name AS cadena,
    pk.name_es AS mecanica,
    SUM(f.promotions) AS promociones,
    ROUND(AVG(f.mean_depth), 2) AS profundidad_media_pct,
    ROUND(MAX(f.max_depth), 2) AS profundidad_maxima_pct,
    ROUND(AVG(f.loyalty_share) * 100, 2) AS cuota_fidelizacion_pct
FROM bi.fact_promotion_daily f
JOIN bi.dim_chain c ON c.chain_key = f.chain_key
JOIN bi.dim_promotion_kind pk ON pk.promotion_kind_key = f.promotion_kind_key
GROUP BY c.name, pk.name_es
ORDER BY c.name, promociones DESC;
""".strip(),
            },
            {
                "name": "Eventos de mercado confirmados por el vigilante",
                "description": (
                    "Últimos 30 días de subidas, bajadas y promociones confirmadas por el "
                    "vigilante (bi.v_market_event), sin la reduflación (tiene su tarjeta), "
                    "sin las incidencias de ingesta ni los atípicos de precio por unidad "
                    "(un mediano por kg frente a un precio de paquete no se compara): fecha, "
                    "cadena, sección, producto, tipo, valor anterior y actual, cambio "
                    "porcentual y cadenas corroborantes (movidas/total comprobadas)."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 7,
                "row": 32,
                "col": 0,
                "sql": """
SELECT
    detected_date AS fecha,
    chain_name AS cadena,
    category_name AS seccion,
    product_name AS producto,
    anomaly_kind AS tipo,
    COALESCE(previous_price, baseline_value) AS valor_anterior,
    COALESCE(current_price, observed_value) AS valor_actual,
    delta_pct AS cambio_pct,
    CASE
        WHEN peer_chains_moved IS NOT NULL AND peer_chains_checked IS NOT NULL
        THEN peer_chains_moved || '/' || peer_chains_checked
    END AS cadenas_corroboran
FROM bi.v_market_event
WHERE detected_date >= (now() AT TIME ZONE 'Europe/Madrid')::date - 30
  AND anomaly_kind IN ('price_spike', 'price_drop', 'promo_anomaly')
ORDER BY detected_date DESC, canonical_name, product_name;
""".strip(),
            },
            {
                "name": "Reduflación detectada",
                "description": (
                    "Eventos de reduflación confirmados (bi.v_market_event): producto, cadena, "
                    "contenido anterior y actual con unidad, precio anterior y actual y la "
                    "subida implícita del precio por unidad en porcentaje."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 7,
                "row": 39,
                "col": 0,
                "sql": """
SELECT
    detected_date AS fecha,
    product_name AS producto,
    chain_name AS cadena,
    previous_net_content AS contenido_anterior,
    current_net_content AS contenido_actual,
    base_unit AS unidad,
    previous_price AS precio_anterior,
    current_price AS precio_actual,
    ROUND(
        ((current_price / NULLIF(current_net_content, 0))
            / NULLIF(previous_price / NULLIF(previous_net_content, 0), 0) - 1) * 100,
        2
    ) AS subida_precio_unidad_pct
FROM bi.v_market_event
WHERE anomaly_kind = 'shrinkflation'
ORDER BY detected_date DESC, product_name;
""".strip(),
            },
            {
                "name": "Qué hacen los precios al acabar una oferta",
                "description": (
                    "Ofertas con fecha de fin publicada, por cadena y último día: las que "
                    "subieron un 5 % o más con la primera lectura posterior, las que siguen "
                    "abiertas y el acierto que se esperaba antes de que acabaran (FR-45). "
                    "«Anotada» es que la previsión se escribió antes del final; "
                    "«reconstruida», que se calculó después."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 7,
                "row": 46,
                "col": 0,
                "sql": """
SELECT
    chain AS cadena,
    ends_on AS ultimo_dia,
    CASE WHEN backfilled THEN 'reconstruida' ELSE 'anotada' END AS prevision,
    offers AS ofertas,
    pending AS sin_acabar,
    compared AS comparadas,
    rose AS subieron,
    ROUND(100.0 * rose / NULLIF(compared, 0), 1) AS subieron_pct,
    ROUND(100 * expected_share, 1) AS esperado_pct,
    ROUND(100 * average_change, 1) AS cambio_medio_pct,
    not_compared AS retiradas_o_sin_leer
FROM bi.v_offer_end_outcome
ORDER BY ends_on DESC, chain;
""".strip(),
            },
        ],
    },
    {
        "title": "Uso, Ahorro y Salud del Sistema (FR-28 y FR-35)",
        "description": (
            "Ahorro y uso de las recomendaciones, actividad diaria de la plataforma y salud "
            "de las ingestas por cadena (FR-28 y FR-35) sobre el esquema bi."
        ),
        "cards": [
            {
                "name": "Resumen de ahorro en recomendaciones",
                "description": (
                    "Total de recomendaciones, gasto medio, ahorro medio y acumulado, "
                    "porcentaje con ahorro y minutos medios (FR-29/FR-35). 'con_referencia' "
                    "cuenta las recomendaciones que tenían una referencia de una sola tienda "
                    "para calcular el ahorro."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 6,
                "row": 0,
                "col": 0,
                "sql": """
SELECT
    COUNT(*) AS recomendaciones,
    COUNT(savings) AS con_referencia,
    ROUND(AVG(total_cost), 2) AS gasto_medio,
    ROUND(AVG(savings), 2) AS ahorro_medio,
    ROUND(SUM(savings), 2) AS ahorro_acumulado,
    ROUND(
        100.0 * SUM(CASE WHEN savings > 0 THEN 1 ELSE 0 END) / NULLIF(COUNT(savings), 0),
        2
    ) AS pct_con_ahorro,
    ROUND(AVG(minutes), 2) AS minutos_medios
FROM bi.fact_recommendation;
""".strip(),
            },
            {
                "name": "Recomendaciones por transporte, prioridad y tiendas",
                "description": (
                    "Recomendaciones agrupadas por modo de transporte, prioridad y número "
                    "máximo de tiendas con gasto y ahorro medios (FR-35)."
                ),
                "display": "bar",
                "size_x": 9,
                "size_y": 7,
                "row": 6,
                "col": 0,
                "sql": """
SELECT
    travel_mode AS modo_transporte,
    COALESCE(priority_mode, 'sin prioridad') AS prioridad,
    max_stores AS max_tiendas,
    COUNT(*) AS recomendaciones,
    ROUND(AVG(stores), 2) AS tiendas_medias,
    ROUND(AVG(total_cost), 2) AS gasto_medio,
    ROUND(AVG(savings), 2) AS ahorro_medio
FROM bi.fact_recommendation
GROUP BY travel_mode, COALESCE(priority_mode, 'sin prioridad'), max_stores
ORDER BY recomendaciones DESC;
""".strip(),
            },
            {
                "name": "Productos más solicitados en recomendaciones",
                "description": (
                    "Productos canónicos más frecuentes en las líneas de recomendación con "
                    "cantidad y gasto acumulados (FR-35)."
                ),
                "display": "table",
                "size_x": 9,
                "size_y": 7,
                "row": 6,
                "col": 9,
                "sql": """
SELECT
    p.name AS producto,
    p.variant_key AS variante,
    p.base_unit AS unidad,
    COUNT(*) AS lineas,
    COUNT(DISTINCT l.recommendation_id) AS recomendaciones,
    ROUND(SUM(l.quantity), 2) AS cantidad_total,
    ROUND(SUM(l.line_total), 2) AS gasto_total
FROM bi.fact_recommendation_line l
JOIN bi.dim_product p ON p.product_key = l.product_key
GROUP BY p.name, p.variant_key, p.base_unit
ORDER BY lineas DESC;
""".strip(),
            },
            {
                "name": "Actividad diaria de la plataforma",
                "description": "Eventos diarios por tipo de evento (FR-35).",
                "display": "line",
                "size_x": 18,
                "size_y": 7,
                "row": 13,
                "col": 0,
                "sql": """
SELECT
    d.date AS fecha,
    f.event AS evento,
    SUM(f.events) AS eventos
FROM bi.fact_usage_daily f
JOIN bi.dim_date d ON d.date_key = f.date_key
GROUP BY d.date, f.event
ORDER BY d.date, f.event;
""".strip(),
            },
            {
                "name": "Salud y frescura de las ingestas por cadena",
                "description": (
                    "Última ejecución de ingesta por cadena y zona: estado, productos vistos, "
                    "precios cambiados, errores y horas desde la actualización (FR-28)."
                ),
                "display": "table",
                "size_x": 18,
                "size_y": 8,
                "row": 20,
                "col": 0,
                "sql": """
SELECT DISTINCT ON (chain_id, zone_id)
    chain_name AS cadena,
    COALESCE(zone_code, 'todas') AS zona,
    kind AS tipo,
    status AS estado,
    products_seen AS productos,
    prices_changed AS precios_cambiados,
    error_count AS errores,
    ROUND(age_hours, 2) AS horas_desde_actualizacion,
    started_at AS inicio,
    finished_at AS fin
FROM bi.v_ingest_run
ORDER BY chain_id, zone_id, started_at DESC NULLS LAST;
""".strip(),
            },
        ],
    },
]


class MetabaseClient:
    """Minimal Metabase REST API client using urllib.request."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session_token: str | None = None

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.session_token:
            headers["X-Metabase-Session"] = self.session_token

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Metabase API {method} {path} failed ({exc.code}): {detail}") from exc

    def login(self, email: str, password: str) -> None:
        res = self.request("POST", "/api/session", {"username": email, "password": password})
        token = res.get("id") if isinstance(res, dict) else None
        if not token:
            raise RuntimeError("Metabase login succeeded but no session token was returned.")
        self.session_token = token

    def find_database_id(self, db_name: str) -> int:
        res = self.request("GET", "/api/database")
        databases = res.get("data", res) if isinstance(res, dict) else res
        for db in databases:
            if db.get("name") == db_name:
                return int(db["id"])
        available = [db.get("name") for db in databases]
        raise RuntimeError(f"Database {db_name!r} not found in Metabase. Available: {available}")

    def upsert_card(self, db_id: int, spec: dict[str, Any], existing_by_name: dict[str, int]) -> int:
        payload = {
            "name": spec["name"],
            "description": spec["description"],
            "display": spec["display"],
            "dataset_query": {
                "type": "native",
                "native": {"query": spec["sql"]},
                "database": db_id,
            },
            "visualization_settings": {},
        }
        if spec["name"] in existing_by_name:
            card_id = existing_by_name[spec["name"]]
            updated = self.request("PUT", f"/api/card/{card_id}", payload)
            return int(updated["id"])
        created = self.request("POST", "/api/card", payload)
        return int(created["id"])

    def upsert_dashboard(
        self, title: str, description: str, card_ids: list[tuple[int, dict[str, Any]]]
    ) -> int:
        dashboards = self.request("GET", "/api/dashboard")
        existing_id: int | None = None
        for dash in dashboards:
            if not dash.get("archived") and dash.get("name") == title:
                existing_id = int(dash["id"])
                break

        if existing_id is None:
            created = self.request(
                "POST",
                "/api/dashboard",
                {"name": title, "description": description},
            )
            existing_id = int(created["id"])
        else:
            self.request(
                "PUT",
                f"/api/dashboard/{existing_id}",
                {"name": title, "description": description},
            )

        dashcards = [
            {
                "id": -(idx + 1),
                "card_id": card_id,
                "row": spec["row"],
                "col": spec["col"],
                "size_x": spec["size_x"],
                "size_y": spec["size_y"],
                "parameter_mappings": [],
                "visualization_settings": {},
            }
            for idx, (card_id, spec) in enumerate(card_ids)
        ]
        self.request("PUT", f"/api/dashboard/{existing_id}", {"dashcards": dashcards})
        return existing_id


def build_dry_run_payload(db_name: str) -> dict[str, Any]:
    """Return the dashboards, cards and layouts exactly as they would be provisioned."""
    return {
        "database": db_name,
        "dashboards": [
            {
                "title": dash["title"],
                "description": dash["description"],
                "cards": [
                    {
                        "name": card["name"],
                        "description": card["description"],
                        "display": card["display"],
                        "layout": {
                            "row": card["row"],
                            "col": card["col"],
                            "size_x": card["size_x"],
                            "size_y": card["size_y"],
                        },
                        "sql": card["sql"],
                    }
                    for card in dash["cards"]
                ],
            }
            for dash in DASHBOARDS
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision the Smart Basket business dashboards.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the dashboards and their SQL card definitions without calling Metabase.",
    )
    args = parser.parse_args(argv)

    base_url = os.environ.get("METABASE_URL", "http://127.0.0.1:3000")
    db_name = os.environ.get("METABASE_DB_NAME", "Smart Basket BI")

    if args.dry_run:
        print(json.dumps(build_dry_run_payload(db_name), indent=2, ensure_ascii=False))
        return 0

    email = os.environ.get("METABASE_EMAIL")
    password = os.environ.get("METABASE_PASSWORD")
    if not email or not password:
        print(
            "Error: METABASE_EMAIL and METABASE_PASSWORD must be set (or pass --dry-run).",
            file=sys.stderr,
        )
        return 2

    client = MetabaseClient(base_url)
    client.login(email, password)
    db_id = client.find_database_id(db_name)

    existing_cards_raw = client.request("GET", "/api/card")
    existing_by_name = {
        c["name"]: int(c["id"]) for c in existing_cards_raw if not c.get("archived") and c.get("name")
    }

    for dash in DASHBOARDS:
        card_ids: list[tuple[int, dict[str, Any]]] = []
        for spec in dash["cards"]:
            card_id = client.upsert_card(db_id, spec, existing_by_name)
            existing_by_name[spec["name"]] = card_id
            card_ids.append((card_id, spec))
        dashboard_id = client.upsert_dashboard(dash["title"], dash["description"], card_ids)
        print(
            f"Provisioned dashboard {dash['title']!r} (id={dashboard_id}) "
            f"with {len(card_ids)} cards."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
