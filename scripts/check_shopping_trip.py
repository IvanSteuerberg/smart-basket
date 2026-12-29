"""Time a synthetic list in a fresh process, then repeat it and replace one item.

Run from backend/ with the local database and Valhalla configured, using
`uv run python ../scripts/check_shopping_trip.py`. Add --preload to time the API's
background initialization separately. Use --large --runs 20 to measure a 30-line list.
No LLM, catalog export or BI writes.
"""

import argparse
import os
from decimal import Decimal
from math import ceil
from statistics import median
from time import perf_counter
from urllib.parse import urlparse

from sqlalchemy import text

from smart_basket.api.catalog import InterpretRequest, interpret
from smart_basket.api.recommendations import (
    RecommendationRequest,
    create_recommendation,
    get_routing_engine,
    get_today,
)
from smart_basket.api.warmup import warm_list_reader
from smart_basket.config import get_settings
from smart_basket.db.engine import session_scope
from smart_basket.recommender.service import RecommendationResponse

LIST = "2 litros de leche semidesnatada\n1 kg de arroz redondo\n500 g de yogur natural"
LARGE_LIST = (
    LIST
    + """
1 kg de garbanzos
1 kg de lentejas
500 g de espaguetis
500 g de macarrones
1 kg de harina de trigo
1 kg de azúcar blanco
1 kg de sal fina
500 g de café molido
1 litro de aceite de oliva virgen extra
1 litro de aceite de girasol
1 litro de vinagre de vino
500 g de tomate frito
1 litro de zumo de naranja
2 litros de agua mineral
1 kg de patatas
1 kg de cebollas
1 kg de zanahorias
1 kg de manzanas
1 kg de plátanos
1 kg de naranjas
2 lechugas
12 huevos
250 g de mantequilla
500 g de pan de molde
200 g de queso rallado
4 latas de atún
200 g de chocolate negro"""
)


def check_plan(plan: RecommendationResponse, size: int) -> None:
    """Every requested line appears exactly once, and the displayed amounts add up."""
    represented = [item.line_id for item in plan.missing]
    for store in plan.stores:
        represented.extend(line.line_id for line in store.lines)
        if sum(Decimal(line.cost) for line in store.lines) != Decimal(store.subtotal):
            raise RuntimeError("The line costs do not add up to the store subtotal")
    if sorted(represented) != list(range(size)):
        raise RuntimeError("A requested line is missing or represented more than once")
    if sum(Decimal(store.subtotal) for store in plan.stores) != Decimal(plan.total_cost):
        raise RuntimeError("The store subtotals do not add up to the basket total")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preload", action="store_true", help="Prepare list indexes first")
    parser.add_argument("--mode", choices=("car", "walk"), default="car")
    parser.add_argument("--priority", choices=("time", "savings", "balanced"), default="balanced")
    parser.add_argument("--large", action="store_true", help="Use 30 lines instead of three")
    parser.add_argument("--runs", type=int, default=2, help="Number of plans, including the first")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    shopping_list = LARGE_LIST if args.large else LIST
    os.environ.update(
        LINE_READER="false", LLM_PROVIDER="none", PGOPTIONS="-cdefault_transaction_read_only=on"
    )
    get_settings.cache_clear()
    settings = get_settings()
    if urlparse(settings.valhalla_url).hostname not in {"routing", "localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("The benchmark expects the local routing service")
    today = get_today()
    engine = get_routing_engine()
    routing = next(engine)
    try:
        with session_scope() as session:
            session.execute(text("set transaction isolation level repeatable read"))
            if session.scalar(text("show transaction_read_only")) != "on":
                raise RuntimeError("A read-only database session is required")
            if args.preload:
                start = perf_counter()
                warm_list_reader(session)
                print(f"preload: {perf_counter() - start:.3f}s")
            totals = []
            baseline = None
            for attempt in range(1, args.runs + 1):
                start = perf_counter()
                parsed = interpret(InterpretRequest(text=shopping_list), session, None)
                read = perf_counter()
                if len(parsed.items) != len(shopping_list.splitlines()):
                    raise RuntimeError("The number of interpreted items changed")
                if not all(row.category_key and not row.exact_only for row in parsed.items):
                    raise RuntimeError("Interpretation needs a choice before calculating the trip")
                request = RecommendationRequest(
                    items=[
                        {
                            "text": row.text,
                            "category_key": row.category_key,
                            "quantity": row.quantity,
                            "unit": row.unit,
                            "brand": row.brand,
                            "accept": "any" if row.generic else "equivalent",
                        }
                        for row in parsed.items
                    ],
                    origin={"lat": 42.5987, "lon": -5.5671},
                    mode=args.mode,
                    priority_mode=args.priority,
                    max_stores=2,
                    shopping_date=today,
                    degraded=parsed.degraded,
                )
                plan = create_recommendation(request, session, routing, today, trial=True)
                end = perf_counter()
                totals.append(end - start)
                check_plan(plan, len(request.items))
                snapshot = plan.model_dump(
                    include={"shopping_date", "stores", "total_cost", "minutes", "missing"}
                )
                if baseline is not None and snapshot != baseline:
                    raise RuntimeError(f"Result changed for the same request on run {attempt}")
                baseline = snapshot
                print(
                    f"{attempt}/{args.runs}: read {read - start:.3f}s, plan {end - read:.3f}s, "
                    f"total {end - start:.3f}s, {len(plan.stores)} stops, "
                    f"{len(plan.missing)} missing",
                    flush=True,
                )
            if len(totals) >= 20:
                p95 = sorted(totals)[ceil(0.95 * len(totals)) - 1]
                print(f"local rules only: median {median(totals):.3f}s, p95 {p95:.3f}s")
            if not plan.stores:
                raise RuntimeError("No line was bought")
            store = plan.stores[0]
            line = store.lines[0]
            change = {
                "line_id": line.line_id,
                "store_id": store.store_id,
                "route_store_ids": [shop.store_id for shop in plan.stores],
                "kept_lines": [
                    {"line_id": x.line_id, "store_id": shop.store_id, "product_ids": x.product_ids}
                    for shop in plan.stores
                    for x in shop.lines
                    if x.line_id != line.line_id
                ],
            }
            other = RecommendationRequest.model_validate(
                {
                    **request.model_dump(),
                    "replacement": change,
                    "excluded_products": [
                        {"store_id": store.store_id, "product_id": line.product_id}
                    ],
                }
            )
            start = perf_counter()
            new = create_recommendation(other, session, routing, today, trial=True)
            print(f"replacement: {perf_counter() - start:.3f}s, {len(new.missing)} missing")
            check_plan(new, len(request.items))
            retained = {
                x.line_id: (shop.store_id, x.product_ids) for shop in new.stores for x in shop.lines
            }
            for kept in change["kept_lines"]:
                if retained.get(kept["line_id"]) != (kept["store_id"], kept["product_ids"]):
                    raise RuntimeError("A confirmed line changed during replacement")
            for shop in new.stores:
                assert shop.store_id in change["route_store_ids"]
                if shop.store_id == store.store_id:
                    assert all(line.product_id not in x.product_ids for x in shop.lines)
    finally:
        engine.close()


if __name__ == "__main__":
    main()
