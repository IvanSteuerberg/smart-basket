"""Recommendation pipeline: candidates, catalog, optimizer, route and persistence.

The requested leaf category acts as the provisional canonical product until real matching
arrives (iteration 12); every price, quantity and total is a `Decimal` outside the response.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.config import Settings
from smart_basket.loyalty import LOYALTY_PROGRAMS
from smart_basket.offer_choices import active_choices
from smart_basket.optimizer import (
    ENGINE_VERSION,
    LAMBDA_PRESETS,
    BaseUnit,
    BasketRequest,
    BasketResult,
    LinePurchase,
    MissingLine,
    MissingReason,
    OptimizerConfig,
    PricingContext,
    PriorityMode,
    Product,
    Purchases,
    Store,
    StorePurchase,
    TravelTimes,
    cover_line,
    optimize,
)
from smart_basket.optimizer.models import UNIT_TO_BASE, ShelfReplacement
from smart_basket.photos import PhotoUrl
from smart_basket.recommender.candidates import CandidateStore, candidate_stores, other_chain_zones
from smart_basket.recommender.catalog import (
    CatalogEntry,
    CategoryInfo,
    Item,
    build_catalog,
    fetch_catalog_rows,
    load_categories,
    load_product_headers,
    with_live_canonicals,
    with_marks,
)
from smart_basket.recommender.explanation import cents, decimal_text, explain
from smart_basket.recommender.offers import (
    NO_OFFERS,
    ComingOffer,
    Offers,
    PriceBasis,
    load_coming_offers,
    load_offers,
)
from smart_basket.routing.base import (
    GeoPoint,
    RoutingEngine,
    RoutingError,
    StoreLocation,
    TravelMode,
)

#: Side of the anonymity cell the origin is rounded to, in degrees (about 500 m).
ORIGIN_CELL = Decimal("0.005")
CENT = Decimal("0.01")


class _Observations:
    """Compare only prices actually used in the two plans, including hidden alternatives."""

    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self.seen = {(row["product_id"], row["zone_id"]): row["last_seen_at"] for row in rows}

    def verified(self, shop: CandidateStore, line: LinePurchase) -> bool:
        return all(
            self.seen.get((pack.product_id, shop.zone_id)) is not None for pack in line.packs
        )

    def comparable(self, plan: BasketResult, shops: Sequence[CandidateStore]) -> bool:
        by_id = {shop.store_id: shop for shop in shops}
        return all(
            self.verified(by_id[store.store_id], line)
            for store in plan.stores
            for line in store.lines
        )


class NoCandidateStores(Exception):
    """No store with current prices is close enough to the origin."""


class CoverageLost(Exception):
    """A proposed change would drop a line from the shopper's current basket."""


class BasketCalculationError(Exception):
    """The optimizer rejected the basket built for this list."""


class InconsistentResult(RuntimeError):
    """The optimizer returned a store that is not among the candidates: an internal error."""


class ChoiceRequired(Exception):
    """A generic line names a category where the shopper must pick the product first.

    `code` tells why: `VAGUE_LINE` (too vague to buy) or `EXACT_ONLY` (shades, where only a
    concrete product can be bought).
    """

    def __init__(self, code: str, line_id: int, category_key: str, message: str) -> None:
        self.code = code
        self.line_id = line_id
        self.category_key = category_key
        self.message = message
        super().__init__(message)


class PackDetail(BaseModel):
    """One reference of a mixed line. Quantity and price cover all its packs."""

    product_id: int
    product_name: str
    image_url: PhotoUrl
    packs: int
    quantity_bought: str
    cost: str


class LineResponse(BaseModel):
    line_id: int
    text: str
    product_id: int
    variety_key: str | None = Field(default=None, exclude_if=lambda value: value is None)
    canonical_id: int | None
    brand: str | None
    image_url: PhotoUrl
    product_name: str
    #: The actual category of every selected pack. Mixed categories have no single label.
    category_name: str | None = None
    #: The product has shades: it is never swapped for another one of its canonical product.
    exact_only: bool
    packs: int
    quantity_bought: str
    #: A comparable target excludes inferred weights for requests such as «one chicken».
    quantity_requested: str | None = None
    base_unit: BaseUnit | None = None
    cost: str
    #: Oldest observation of the packs in this shop. Older saved plans lack the field.
    price_seen_at: str | None = None
    price_basis: PriceBasis = "observed"
    product_ids: list[int] = Field(default_factory=list)
    product_names: list[str] = Field(default_factory=list)
    #: A combined count alone cannot tell the shopper how many of each product to pick.
    pack_details: list[PackDetail] = Field(default_factory=list)
    #: The offer the cost includes beyond the shelf price («loyalty_price», «second_unit»…)
    #: and how it reads («Club Dia», «2ª UD AL 50% DTO.»); None without one.
    offer_kind: str | None = None
    offer: str | None = None
    #: What the line says and the name of the product does not («finos»): the closest one of a
    #: shop that sells none said so. None when the product is what was asked.
    lacks: str | None = None


class StoreResponse(BaseModel):
    opening_status: Literal["open", "unknown"] = "unknown"
    opening_hours: list[str] = Field(default_factory=list)
    store_id: int
    name: str
    chain: str
    address: str | None
    lat: float
    lon: float
    position: int
    lines: list[LineResponse]
    subtotal: str


class StopResponse(BaseModel):
    store_id: int
    name: str
    cost: str
    extra_minutes: str
    exceeds_max_stores: bool


class MissingResponse(BaseModel):
    line_id: int
    text: str
    reason: Literal["not_available", "separate_stop", "unreachable"]
    stop: StopResponse | None = None


class LineSaving(BaseModel):
    line_id: int
    savings: str


class QuantityChange(BaseModel):
    """Actual contents taken home, not the requested amount or the number of packs."""

    line_id: int
    current: str
    alternative: str
    base_unit: BaseUnit
    alternative_unit: BaseUnit | None = Field(default=None, exclude_if=lambda unit: unit is None)


class PlanComparison(BaseModel):
    quantity_changes: list[QuantityChange] = Field(default_factory=list, exclude_if=lambda v: not v)


class FlexSavings(PlanComparison):
    total: str
    lines: list[LineSaving]


class CheaperPlan(PlanComparison):
    """A cheaper plan with more minutes, for the shopper to choose.

    It is the plan of the «ahorro» priority: asking again with that priority gives it.
    """

    store_names: list[str]
    total_cost: str
    minutes: str
    #: What it saves against the plan shown, and the minutes it adds (never negative).
    savings: str
    extra_minutes: str


class CardSaving(PlanComparison):
    """What the plan would save with a chain's card or app the shopper has not marked."""

    chain: str
    program: str
    savings: str
    #: The price that needs checking first can belong to a shop outside the shown plan.
    price_seen_at: str | None = None


class ComingItem(BaseModel):
    """A line of the list with an announced offer behind the saving of waiting."""

    line_id: int
    product_id: int
    product_name: str
    chain: str
    price: str
    ends_on: date | None


class WaitSaving(PlanComparison):
    """What the same list would save from the day some announced offers start (FR-44)."""

    starts_on: date
    total_cost: str
    savings: str
    items: list[ComingItem]


class RecommendationResponse(BaseModel):
    #: Carry the pack-level check to the agent without changing the public response.
    price_zones_verified: bool = Field(default=True, exclude=True)
    shopping_date: date | None = None
    preview_key: str | None = None
    id: str
    data_as_of: str | None
    engine_version: str
    stores: list[StoreResponse]
    total_cost: str
    #: Cost of buying the covered lines at one single store (FR-17); None when no single store
    #: covers at least the same lines as the basket.
    reference_cost: str | None = None
    reference_quantity_changes: list[QuantityChange] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    #: What the split saves against `reference_cost`, never negative (FR-29); None with it.
    savings: str | None = None
    minutes: str
    missing: list[MissingResponse]
    flex_savings: FlexSavings | None = None
    #: The plan the «ahorro» priority would give, when it saves enough over this one.
    cheaper: CheaperPlan | None = None
    #: Cards the shopper has not marked that would make this list cheaper, best first.
    card_savings: list[CardSaving] = []
    #: What waiting for an offer a chain has already announced would save; None when too little.
    wait: WaitSaving | None = None
    route: list[list[float]]
    explanation: str
    degraded: bool


@dataclass(frozen=True, slots=True)
class RecommendationQuery:
    """A recommendation request, independent of the HTTP models."""

    items: tuple[Item, ...]
    origin: GeoPoint
    mode: TravelMode
    max_stores: int
    priority_mode: PriorityMode
    return_to_origin: bool
    degraded: bool
    #: Original request body, stored anonymously with the recommendation.
    payload: dict[str, Any]
    #: Chain codes to consider; empty means every chain.
    chains: tuple[str, ...] = ()
    #: Chain codes that must all appear in the chosen plan (e.g. an explicitly picked alternative).
    required_chains: tuple[str, ...] = ()
    #: Other valid plans the optimizer may return next to the winner (ADR 0022, `near_tie`).
    #: Zero keeps the result byte-identical to the pre-alternatives pipeline.
    max_alternatives: int = 0
    #: Chain codes whose card or app the shopper holds: their member prices apply.
    loyalty_chains: tuple[str, ...] = ()
    shopping_date: date | None = None
    dietary_rules: tuple[str, ...] = ()
    excluded_products: tuple[tuple[int, int], ...] = ()
    replacement: ShelfReplacement | None = None


def _candidates(
    session: Session, query: RecommendationQuery, day: date, settings: Settings
) -> list[CandidateStore]:
    return candidate_stores(
        session,
        query.origin,
        query.mode,
        settings,
        frozenset(query.chains),
        shopping_date=day,
        excluded_products=query.excluded_products,
        route_store_ids=query.replacement.route_store_ids if query.replacement else (),
    )


def recommend(
    session: Session,
    query: RecommendationQuery,
    routing: RoutingEngine,
    today: date,
    settings: Settings,
) -> RecommendationResponse:
    """Run the pipeline and store the recommendation; returns the response body."""
    response, _ = recommend_with_basket(session, query, routing, today, settings)
    return response


def recommend_with_basket(
    session: Session,
    query: RecommendationQuery,
    routing: RoutingEngine,
    today: date,
    settings: Settings,
    *,
    persist: bool = True,
    expected_plan: str | None = None,
    required_line_ids: frozenset[int] = frozenset(),
) -> tuple[RecommendationResponse, BasketResult]:
    """Run the pipeline and return both the response body and the optimizer result.

    The agent (ADR 0022) needs `BasketResult.alternatives` and the objective figures, which the
    HTTP response does not expose. Pass `persist=False` for internal agent comparisons and
    re-optimizations so they do not inflate the `recommendation` BI table.
    """
    query = replace(query, items=with_marks(session, with_live_canonicals(session, query.items)))
    categories = load_categories(
        session, {item.category_key for item in query.items if item.category_key is not None}
    )
    _reject_vague_lines(query, categories)
    day = query.shopping_date or today
    candidates = _candidates(session, query, day, settings)
    if not candidates:
        raise NoCandidateStores
    zone_ids = {c.zone_id for c in candidates}
    # What a line means does not depend on the shops within reach or the chains left out: «10
    # salchichas» weighs the same and «nuggets» is never a chicken breast because the only
    # chain chosen has none. The optimizer still buys in the candidates' zones alone.
    meaning_zone_ids = zone_ids | other_chain_zones(session, {c.chain_id for c in candidates})
    # The catalog rows are fetched once: the exact lines' canonicals are included so the flex
    # savings (which accept equivalents of the chosen products) can reuse the same rows.
    headers = load_product_headers(
        session,
        sorted({item.product_id for item in query.items if item.product_id is not None}),
        items=query.items,
        day=day,
    )
    prefetched_rows = fetch_catalog_rows(
        session,
        query.items,
        categories,
        meaning_zone_ids,
        headers=headers,
        include_exact_canonicals=True,
        dietary_rules=query.dietary_rules,
    )
    entries = build_catalog(
        session,
        query.items,
        categories,
        zone_ids,
        prefetched_rows=prefetched_rows,
        prefetched_headers=headers,
    )
    lines = tuple(entry.line for entry in entries if entry.line is not None)
    # The rows hold the equivalents of the exact lines too, so the flex savings share them.
    offers = load_offers(
        session,
        {row["product_id"] for row in prefetched_rows},
        zone_ids,
        day,
        query.loyalty_chains,
        today=today,
    )

    travel = None
    # What each line costs in each store, shared by every plan computed for these entries.
    purchases: Purchases = {}
    if lines:
        # The session stays open during the Valhalla calls (a second connection would be
        # needed otherwise); acceptable for the MVP, where a recommendation is short.
        travel = routing.travel_times(
            query.origin,
            [StoreLocation(c.store_id, _point(c)) for c in candidates],
            query.mode,
        )
        required_chain_ids = _required_chain_ids(session, query.required_chains)
        basket = _optimize(
            query,
            entries,
            candidates,
            travel,
            day,
            offers=offers,
            required_chain_ids=required_chain_ids,
            purchases=purchases,
        )
    else:
        basket = _nothing_to_buy(query)
    if required_line_ids:
        # A manual swap must keep every line the previous plan could buy. Check
        # before computing comparisons or writing the recommendation to history.
        covered = {int(line.line_id) for store in basket.stores for line in store.lines}
        if not required_line_ids.issubset(covered):
            raise CoverageLost
    observations = _Observations(prefetched_rows)
    verified = observations.comparable(basket, candidates)
    # Keep the requested plan and all its offers visible. Only the comparisons need
    # a confirmed delivery zone on both sides, including the agent's Pareto choices.
    if basket.alternatives:
        basket = replace(
            basket,
            alternatives=tuple(
                option
                for option in basket.alternatives
                if verified and observations.comparable(option.plan, candidates)
            ),
        )
    flex_savings = (
        _flex_savings(
            session,
            query,
            entries,
            categories,
            candidates,
            travel,
            day,
            basket,
            observations=observations,
            offers=offers,
            prefetched_rows=prefetched_rows,
            prefetched_headers=headers,
        )
        if verified and travel is not None
        else None
    )
    reference_cost, savings, reference_changes = (
        _reference_savings(
            query, entries, candidates, travel, day, basket, observations, offers, purchases
        )
        if verified
        else (None, None, [])
    )
    cheaper = (
        _cheaper_plan(
            query, entries, candidates, travel, day, basket, observations, offers, purchases
        )
        if verified and travel is not None
        else None
    )
    card_savings = (
        _card_savings(
            query, entries, candidates, travel, day, basket, observations, offers, purchases
        )
        if verified and travel is not None
        else []
    )
    wait = (
        _wait_saving(
            session,
            query,
            entries,
            candidates,
            travel,
            day,
            basket,
            offers,
            purchases,
            observations=observations,
            today=today,
            settings=settings,
            routing=routing,
            catalog_zones=meaning_zone_ids,
            selected_choices={
                (pid, header["variety_zone"]): header["variety_key"]
                for pid, header in headers.items()
                if header.get("variety_key")
            },
        )
        if verified and travel is not None and persist
        else None
    )
    route = _route(routing, query, candidates, basket)
    stores_by_id = {c.store_id: c for c in candidates}
    names = {pid: name for entry in entries for pid, name in entry.product_names.items()}
    canonicals = {
        pid: canonical for entry in entries for pid, canonical in entry.product_canonicals.items()
    }
    brands = {pid: brand for entry in entries for pid, brand in entry.product_brands.items()}
    images = {pid: image for entry in entries for pid, image in entry.product_images.items()}
    texts = {str(entry.item_index): entry.text for entry in entries}
    # By line too: the same product can be near for one and just what another asks for.
    lacks = {
        (str(entry.item_index), pid): said
        for entry in entries
        for pid, said in entry.product_lacks.items()
    }
    exact_only_lines = {str(entry.item_index) for entry in entries if entry.exact_only}
    names_by_id = {c.store_id: c.name for c in candidates}
    addresses_by_id = {c.store_id: c.address for c in candidates}
    seen = observations.seen
    product_categories = {r["product_id"]: r.get("category_name") for r in prefetched_rows}
    product_categories.update(
        {
            pid: h["category_name"]
            for pid, h in headers.items()
            if h.get("variety_key") and h.get("category_name")
        }
    )
    line_times = {
        (store.store_id, line.line_id): min(
            seen[pack.product_id, stores_by_id[store.store_id].zone_id] for pack in line.packs
        )
        for store in basket.stores
        for line in store.lines
        if line.packs
    }
    data_as_of = min(line_times.values(), default=None)
    extra = tuple(
        MissingLine(str(entry.item_index), MissingReason.NOT_AVAILABLE)
        for entry in entries
        if entry.line is None
    )
    missing = tuple(sorted((*basket.missing, *extra), key=lambda line: int(line.line_id)))

    recommendation_id = session.execute(text("select uuidv7()")).scalar_one()
    response = RecommendationResponse(
        price_zones_verified=verified,
        shopping_date=day,
        id=str(recommendation_id),
        data_as_of=_iso(data_as_of) if data_as_of else None,
        engine_version=basket.engine_version,
        stores=[
            _store(
                sp,
                stores_by_id,
                names,
                texts,
                canonicals,
                brands,
                images,
                exact_only_lines,
                offers,
                lacks,
                line_times,
                product_categories,
                query.items,
            )
            for sp in basket.stores
        ],
        total_cost=_money(basket.total_cost) if basket.stores else "0",
        reference_cost=_money(reference_cost) if reference_cost is not None else None,
        reference_quantity_changes=reference_changes,
        savings=_money(savings) if savings is not None else None,
        minutes=_quantity(basket.minutes) if basket.stores else "0",
        missing=[_missing_line(line, stores_by_id, texts) for line in missing],
        flex_savings=flex_savings,
        cheaper=cheaper,
        card_savings=card_savings,
        wait=wait,
        route=[[lat, lon] for lat, lon in route],
        explanation=explain(
            basket,
            names_by_id,
            texts,
            extra,
            addresses_by_id,
            incompatible_sizes=frozenset(
                str(entry.item_index) for entry in entries if entry.incompatible_sizes
            ),
        ),
        degraded=query.degraded,
    )
    if not persist or expected_plan is not None:
        # A preview never writes to the BI tables. If a price, pack or stop changed since
        # the shopper saw it, return the updated preview for a new confirmation instead.
        summary = response.model_dump_json(
            include={"shopping_date", "stores", "total_cost", "minutes", "missing"}
        )
        response.preview_key = hashlib.sha256(summary.encode()).hexdigest()
    if persist and (expected_plan is None or response.preview_key == expected_plan):
        _persist(
            session,
            recommendation_id,
            query,
            basket,
            data_as_of or _latest_nearby_price(session, candidates),
            response,
            reference_cost=reference_cost,
            savings=savings,
        )
    return response, basket


#: A cheaper plan is offered only when it saves at least this much: below it, the minutes it
#: adds are not worth a second look.
CHEAPER_MIN_SAVINGS = Decimal("0.50")
#: Nobody waits longer than this for their shopping.
WAIT_DAYS = 7


@dataclass(frozen=True, slots=True)
class StorePrice:
    """What a line costs in one store, with the products that cover it there."""

    chain_id: int
    store_name: str
    cost: Decimal
    comparable_cost: Decimal
    product_names: tuple[str, ...]


def line_prices(
    session: Session, query: RecommendationQuery, today: date, settings: Settings
) -> list[StorePrice]:
    """The single line of `query` priced in the stores within reach, cheapest chain first.

    It buys as the plan does (same products, packs and offers), so the answer to «where is it
    cheaper?» never contradicts the plan. Each chain appears once, with its cheapest store.
    """
    query = replace(query, items=with_marks(session, with_live_canonicals(session, query.items)))
    categories = load_categories(
        session, {item.category_key for item in query.items if item.category_key is not None}
    )
    _reject_vague_lines(query, categories)
    day = query.shopping_date or today
    candidates = _candidates(session, query, day, settings)
    if not candidates:
        raise NoCandidateStores
    zone_ids = {c.zone_id for c in candidates}
    meaning_zone_ids = zone_ids | other_chain_zones(session, {c.chain_id for c in candidates})
    headers = load_product_headers(
        session,
        sorted({item.product_id for item in query.items if item.product_id is not None}),
        items=query.items,
        day=day,
    )
    rows = fetch_catalog_rows(
        session,
        query.items,
        categories,
        meaning_zone_ids,
        headers=headers,
        dietary_rules=query.dietary_rules,
    )
    entries = build_catalog(
        session,
        query.items,
        categories,
        zone_ids,
        prefetched_headers=headers,
        prefetched_rows=rows,
    )
    observations = _Observations(rows)
    line = next((entry.line for entry in entries if entry.line is not None), None)
    if line is None:
        return []
    names = {pid: name for entry in entries for pid, name in entry.product_names.items()}
    offers = load_offers(session, set(names), zone_ids, day, query.loyalty_chains, today=today)
    context = PricingContext(shopping_date=day, loyalty_chain_ids=offers.loyalty_chain_ids)
    shops = {c.store_id: c for c in candidates}
    cheapest: dict[int, StorePrice] = {}
    for store in _stores(candidates, entries, offers):
        option = cover_line(line, store, context, OptimizerConfig())
        if option is None or not observations.verified(shops[store.store_id], option):
            continue
        price = StorePrice(
            chain_id=store.chain_id,
            store_name=shops[store.store_id].name,
            cost=option.cost,
            comparable_cost=option.comparable_cost,
            product_names=tuple(
                dict.fromkeys(names.get(pack.product_id, "") for pack in option.packs)
            ),
        )
        kept = cheapest.get(store.chain_id)
        if kept is None or price.comparable_cost < kept.comparable_cost:
            cheapest[store.chain_id] = price
    return sorted(cheapest.values(), key=lambda price: (price.comparable_cost, price.store_name))


def _quantity_changes(basket: BasketResult, plan: BasketResult) -> list[QuantityChange]:
    """Compare the same bought lines across plans, including multi-pack combinations."""

    def amounts(result: BasketResult) -> dict[int, tuple[Decimal, BaseUnit]]:
        totals: dict[int, tuple[Decimal, BaseUnit]] = {}
        for store in result.stores:
            for line in store.lines:
                index = int(line.line_id)
                previous, unit = totals.get(index, (Decimal(0), line.base_unit))
                totals[index] = (previous + line.quantity_bought, unit)
        return totals

    current, alternative = amounts(basket), amounts(plan)
    changes = []
    for index in sorted(current.keys() & alternative.keys()):
        amount, unit = current[index]
        other, other_unit = alternative[index]
        if amount != other or unit != other_unit:
            changes.append(
                QuantityChange(
                    line_id=index,
                    current=_quantity(amount),
                    alternative=_quantity(other),
                    base_unit=unit,
                    alternative_unit=other_unit if unit != other_unit else None,
                )
            )
    return changes


def _cheaper_plan(
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    travel: TravelTimes,
    today: date,
    basket: BasketResult,
    observations: _Observations,
    offers: Offers = NO_OFFERS,
    purchases: Purchases | None = None,
) -> CheaperPlan | None:
    """The plan of the «ahorro» priority, when cheaper and covering the same lines.

    The balanced and fast priorities price each minute (9 and 24 EUR/h): a plan that visits
    two stores a walk away can lose to one nearby store that costs a euro more. The shopper
    sees that plan with what it saves and the minutes it adds, and chooses. Nothing is offered
    under the «ahorro» priority itself, for a plan with chains the shopper picked, or when
    the cheaper plan leaves out a line the basket buys or saves less than
    `CHEAPER_MIN_SAVINGS`.
    """
    if query.priority_mode is PriorityMode.SAVINGS or query.required_chains or not basket.stores:
        return None
    savings_query = replace(query, priority_mode=PriorityMode.SAVINGS)
    plan = _optimize(
        savings_query,
        entries,
        candidates,
        travel,
        today,
        offers=offers,
        max_alternatives=0,
        purchases=purchases,
    )
    if not plan.stores or not observations.comparable(plan, candidates):
        return None
    bought = {line.line_id for store in basket.stores for line in store.lines}
    plan_bought = {line.line_id for store in plan.stores for line in store.lines}
    savings = cents(basket.total_cost) - cents(plan.total_cost)
    if not bought <= plan_bought or savings < CHEAPER_MIN_SAVINGS:
        return None
    by_id = {c.store_id: c for c in candidates}
    return CheaperPlan(
        quantity_changes=_quantity_changes(basket, plan),
        store_names=[by_id[store.store_id].name for store in plan.stores],
        total_cost=_money(plan.total_cost),
        minutes=_quantity(plan.minutes),
        savings=_money(savings),
        extra_minutes=_quantity(max(Decimal(0), plan.minutes - basket.minutes)),
    )


def _card_savings(
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    travel: TravelTimes,
    today: date,
    basket: BasketResult,
    observations: _Observations,
    offers: Offers,
    purchases: Purchases | None = None,
) -> list[CardSaving]:
    """What each card the shopper has not marked would save on this list, best first.

    For every nearby chain with a member price or a multi-buy for members among the list's
    products, the plan is computed again as if the shopper held that card. It is shown when it
    covers the bought lines and saves at least `CHEAPER_MIN_SAVINGS`, like the cheaper plan.
    """
    if not basket.stores:
        return []
    nearby = {c.chain_id for c in candidates}
    zones = {c.store_id: c.zone_id for c in candidates}
    bought = {line.line_id for store in basket.stores for line in store.lines}
    found: list[tuple[Decimal, CardSaving]] = []
    for chain_id, code in sorted(offers.card_chains.items()):
        if chain_id in offers.loyalty_chain_ids or chain_id not in nearby:
            continue
        with_card = replace(offers, loyalty_chain_ids=offers.loyalty_chain_ids | {chain_id})
        plan = _optimize(
            query,
            entries,
            candidates,
            travel,
            today,
            offers=with_card,
            max_alternatives=0,
            purchases=purchases,
        )
        plan_bought = {line.line_id for store in plan.stores for line in store.lines}
        saved = cents(basket.total_cost) - cents(plan.total_cost)
        if (
            bought <= plan_bought
            and saved >= CHEAPER_MIN_SAVINGS
            and observations.comparable(plan, candidates)
        ):
            program = LOYALTY_PROGRAMS.get(code, code)
            oldest = min(
                observations.seen[pack.product_id, zones[store.store_id]]
                for compared in (basket, plan)
                for store in compared.stores
                for line in store.lines
                for pack in line.packs
            )
            saving = CardSaving(
                chain=code,
                program=program,
                savings=_money(saved),
                price_seen_at=_iso(oldest),
                quantity_changes=_quantity_changes(basket, plan),
            )
            found.append((saved, saving))
    found.sort(key=lambda pair: (-pair[0], pair[1].chain))
    return [saving for _, saving in found]


def _still_true(
    purchases: Purchases,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    changed: Mapping[int, set[int]],
) -> Purchases:
    """The purchases of today that hold on another day: no product of the line changes its offers.

    A few announced offers touch a few lines, and pricing the rest again gives the same answer.
    """
    moved = {
        (entry.line.line_id, zone_id)
        for entry in entries
        if entry.line is not None
        for zone_id, products in entry.products_by_zone.items()
        if any(product.product_id in changed.get(zone_id, ()) for product in products)
    }
    zone_of = {c.store_id: c.zone_id for c in candidates}
    return {
        place: option
        for place, option in purchases.items()
        if (place[0], zone_of[place[1]]) not in moved
    }


def _wait_saving(
    session: Session,
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    travel: TravelTimes,
    shopping_date: date,
    basket: BasketResult,
    offers: Offers,
    purchases: Purchases,
    *,
    observations: _Observations,
    today: date,
    settings: Settings,
    routing: RoutingEngine,
    catalog_zones: set[int],
    selected_choices: Mapping[tuple[int, int], str],
) -> WaitSaving | None:
    """What the list would cost from the day an announced offer starts, when it saves enough.

    The whole plan is computed again for that day, so the trip to another store counts too.
    Use the same opening, shelf price and offer rules as selecting that date directly.
    """
    if not basket.stores or query.required_chains or query.replacement:
        return None
    sold = {
        (zone_id, product.product_id): product
        for entry in entries
        for zone_id, products in entry.products_by_zone.items()
        for product in products
    }
    coming = [
        offer
        for offer in load_coming_offers(
            session, {pid for _, pid in sold}, {zone for zone, _ in sold}, shopping_date, WAIT_DAYS
        )
        # A counter product is sized to the order, so the price of its offer is not its price.
        if (product := sold.get((offer.zone_id, offer.product_id))) is not None
        and product.price == offer.price_today
        and (
            not offer.promotion.requires_loyalty
            or any(
                c.zone_id == offer.zone_id and c.chain_id in offers.loyalty_chain_ids
                for c in candidates
            )
        )
    ]
    if not coming or not _beats_a_line(entries, basket, coming):
        return None
    bought = {line.line_id for store in basket.stores for line in store.lines}
    announced = {offer.promotion.promotion_id: offer.promotion for offer in coming}
    names = {pid: name for entry in entries for pid, name in entry.product_names.items()}
    best: tuple[Decimal, WaitSaving] | None = None
    for day in sorted({offer.promotion.valid_from for offer in coming}):
        # A reviewed variety can expire while its parent SKU remains on the shelf.
        # Reuse the projected entries only if a fresh query would keep each choice.
        if selected_choices:
            choices = active_choices(session, [pid for pid, _ in selected_choices], day)
            if any(
                not any(option.key == key for option in choices.get(place, ()))
                for place, key in selected_choices.items()
            ):
                continue
        shops = _candidates(session, query, day, settings)
        # Do not quote a partial comparison if a newly open shop needs an unloaded zone.
        if not shops or any(shop.zone_id not in catalog_zones for shop in shops):
            continue
        times = travel
        if [c.store_id for c in shops] != [c.store_id for c in candidates]:
            try:
                times = routing.travel_times(
                    query.origin, [StoreLocation(c.store_id, _point(c)) for c in shops], query.mode
                )
            except RoutingError:
                # The optional comparison must not invalidate the requested route.
                continue
        later = load_offers(
            session,
            {pid for _, pid in sold},
            {c.zone_id for c in shops},
            day,
            query.loyalty_chains,
            today=today,
        )
        plan = _optimize(
            query,
            entries,
            shops,
            times,
            day,
            offers=later,
            max_alternatives=0,
            purchases=_still_true(
                purchases, entries, candidates, offers.changed_by(later, shopping_date, day)
            ),
        )
        saved = cents(basket.total_cost) - cents(plan.total_cost)
        covered = bought <= {line.line_id for store in plan.stores for line in store.lines}
        if (
            not covered
            or saved < CHEAPER_MIN_SAVINGS
            or (best is not None and saved <= best[0])
            or not observations.comparable(plan, shops)
        ):
            continue
        # A published price already on the shelf has no optimizer promotion ID.
        # Count it only when this shop's zone actually used that exact window.
        by_id = {c.store_id: c for c in shops}
        items = []
        for store in plan.stores:
            shop = by_id[store.store_id]
            for line in store.lines:
                for pack in line.packs:
                    key = (shop.zone_id, pack.product_id)
                    applied = pack.promotion_id or later.included.get(key)
                    if applied is None or applied not in announced:
                        continue
                    promotion = announced[applied]
                    items.append(
                        ComingItem(
                            line_id=int(line.line_id),
                            product_id=pack.product_id,
                            product_name=names[pack.product_id],
                            chain=shop.chain,
                            price=_money(promotion.promo_price or Decimal(0)),
                            ends_on=(
                                promotion.valid_to - timedelta(days=1)
                                if promotion.valid_to
                                else None
                            ),
                        )
                    )
        if items:
            best = (
                saved,
                WaitSaving(
                    quantity_changes=_quantity_changes(basket, plan),
                    starts_on=day,
                    total_cost=_money(plan.total_cost),
                    savings=_money(saved),
                    items=items,
                ),
            )
    return best[1] if best else None


def _beats_a_line(
    entries: tuple[CatalogEntry, ...], basket: BasketResult, coming: list[ComingOffer]
) -> bool:
    """Whether an announced price is lower, by weight or piece, than what some line pays today.

    Most lists have none, and then the plan is not computed again.
    """
    paid = {
        line.line_id: line.cost / line.quantity_bought
        for store in basket.stores
        for line in store.lines
        if line.quantity_bought
    }
    prices: dict[tuple[int, int], Decimal] = {}
    for offer in coming:
        if (price := offer.promotion.promo_price) is not None:
            key = (offer.zone_id, offer.product_id)
            prices[key] = min(price, prices.get(key, price))
    return any(
        (price := prices.get((zone_id, product.product_id))) is not None
        and price / product.net_quantity < paid[entry.line.line_id]
        for entry in entries
        if entry.line is not None and entry.line.line_id in paid
        for zone_id, products in entry.products_by_zone.items()
        for product in products
    )


def _reference_savings(
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    travel: TravelTimes | None,
    today: date,
    basket: BasketResult,
    observations: _Observations,
    offers: Offers = NO_OFFERS,
    purchases: Purchases | None = None,
) -> tuple[Decimal | None, Decimal | None, list[QuantityChange]]:
    """Cost of the cheapest single store covering the basket's exact bought lines and the saving.

    FR-17 compares the basket with "buying the whole list at the cheapest single nearby store":
    we optimize only over the exact line set covered by `basket`, reusing the same candidate
    stores (already filtered by `query.chains`), catalog rows and travel times (no extra DB or
    Valhalla calls). `required_chains` is intentionally omitted because a single store cannot
    satisfy a multi-chain pick. When no single store covers every bought line of `basket`, both
    figures are None so savings are never overstated by comparing different coverages.
    """
    if not basket.stores or travel is None:
        return None, None, []
    if len(basket.stores) == 1:
        # The plan already buys everything in one store. The stores are ranked by the price of the
        # same quantity, so another one may cost more at the till and that is not a saving.
        return cents(basket.total_cost), Decimal("0.00"), []
    bought_ids = {line.line_id for store in basket.stores for line in store.lines}
    if not bought_ids:
        return None, None, []
    bought_entries = tuple(
        entry for entry in entries if entry.line is not None and entry.line.line_id in bought_ids
    )
    try:
        request = BasketRequest(
            lines=tuple(entry.line for entry in bought_entries if entry.line is not None),
            stores=_stores(candidates, bought_entries, offers),
            travel_times=travel,
            shopping_date=today,
            max_stores=1,
            lambda_per_minute=Decimal(0),
            return_to_origin=query.return_to_origin,
            loyalty_chain_ids=offers.loyalty_chain_ids,
        )
        # Without the lines left out the stores hold fewer products, so nothing is shared then.
        whole = len(bought_entries) == sum(entry.line is not None for entry in entries)
        # A replacement pins products; the unrestricted comparison must reprice them.
        reference = optimize(
            request, purchases=purchases if whole and not query.replacement else None
        )
    except ValueError as exc:
        raise BasketCalculationError(str(exc)) from exc
    if (
        not reference.stores
        or reference.missing
        or not observations.comparable(reference, candidates)
    ):
        return None, None, []
    reference_cost = cents(reference.total_cost)
    basket_cost = cents(basket.total_cost)
    savings = max(Decimal("0.00"), reference_cost - basket_cost)
    return reference_cost, savings, _quantity_changes(basket, reference)


def _reject_vague_lines(query: RecommendationQuery, categories: Mapping[str, CategoryInfo]) -> None:
    """A vague or exact-only category must be narrowed by the shopper before any calculation."""
    for index, item in enumerate(query.items):
        # A navigation view already names the canonicals: the shopper is not asked to narrow it.
        if item.category_key is None or item.family is not None or item.canonical_id is not None:
            continue
        category = categories.get(item.category_key)
        if category is None:
            continue
        # A line that accepts any canonical of the category ("yogur") is not a question: the
        # shopper already said the general product. Without `any`, the pause stays as before.
        if category.is_vague and item.accept != "any":
            message = f"Elige qué {category.name.lower()} quieres antes de calcular la cesta."
            raise ChoiceRequired("VAGUE_LINE", index, item.category_key, message)
        if category.exact_only:
            message = (
                f"Elige el producto concreto: en «{category.name.lower()}» "
                "los tonos no se cambian uno por otro."
            )
            raise ChoiceRequired("EXACT_ONLY", index, item.category_key, message)


def _flex_savings(
    session: Session,
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    categories: Mapping[str, CategoryInfo],
    candidates: list[CandidateStore],
    travel: TravelTimes,
    today: date,
    basket: BasketResult,
    *,
    observations: _Observations,
    offers: Offers = NO_OFFERS,
    prefetched_rows: Sequence[Mapping[str, Any]] | None = None,
    prefetched_headers: Mapping[int, Mapping[str, Any]] | None = None,
) -> FlexSavings | None:
    """What the exact lines would save if their equivalent products were accepted."""
    exact = {entry.item_index for entry in entries if entry.exact}
    if not exact:
        return None
    flexible_items = tuple(
        replace(item, accept="equivalent") if entry.exact else item
        for item, entry in zip(query.items, entries, strict=True)
    )
    flexible_entries = build_catalog(
        session,
        flexible_items,
        categories,
        {c.zone_id for c in candidates},
        prefetched_rows=prefetched_rows,
        prefetched_headers=prefetched_headers,
    )
    flexible = _optimize(
        query, flexible_entries, candidates, travel, today, offers=offers, max_alternatives=0
    )
    total = basket.total_cost - flexible.total_cost
    if total <= 0 or not observations.comparable(flexible, candidates):
        return None
    current_costs = _line_costs(basket)
    flexible_costs = _line_costs(flexible)
    if not current_costs.keys() <= flexible_costs.keys():
        return None
    lines = [
        LineSaving(
            line_id=index,
            savings=_money(
                current_costs.get(index, Decimal(0)) - flexible_costs.get(index, Decimal(0))
            ),
        )
        for index in sorted(exact)
        if current_costs.get(index, Decimal(0)) > flexible_costs.get(index, Decimal(0))
    ]
    return FlexSavings(
        total=_money(total), lines=lines, quantity_changes=_quantity_changes(basket, flexible)
    )


def _line_costs(basket: BasketResult) -> dict[int, Decimal]:
    """Cost of each bought line, summed over the stores of the basket."""
    costs: dict[int, Decimal] = {}
    for purchase in basket.stores:
        for line in purchase.lines:
            index = int(line.line_id)
            costs[index] = costs.get(index, Decimal(0)) + line.cost
    return costs


def _required_chain_ids(session: Session, codes: tuple[str, ...]) -> frozenset[int]:
    """Chain ids for explicitly required chain codes; empty means no requirement."""
    wanted = sorted({code.lower() for code in codes if code})
    if not wanted:
        return frozenset()
    rows = session.execute(
        text("select id from chain where lower(code) in :codes").bindparams(
            bindparam("codes", expanding=True)
        ),
        {"codes": wanted},
    ).scalars()
    return frozenset(int(cid) for cid in rows)


def _optimize(
    query: RecommendationQuery,
    entries: tuple[CatalogEntry, ...],
    candidates: list[CandidateStore],
    travel: TravelTimes,
    today: date,
    *,
    offers: Offers = NO_OFFERS,
    max_alternatives: int | None = None,
    required_chain_ids: frozenset[int] = frozenset(),
    purchases: Purchases | None = None,
) -> BasketResult:
    """Build the optimizer input and run it; a rejected input is a client-side error.

    `max_alternatives` defaults to the query's own value; callers that must stay on the single
    winning plan (flex savings) pass zero explicitly.
    """
    alternatives = query.max_alternatives if max_alternatives is None else max_alternatives
    try:
        request = BasketRequest(
            lines=tuple(entry.line for entry in entries if entry.line is not None),
            stores=_stores(candidates, entries, offers),
            travel_times=travel,
            shopping_date=today,
            max_stores=query.max_stores,
            priority_mode=query.priority_mode,
            return_to_origin=query.return_to_origin,
            required_chain_ids=required_chain_ids,
            replacement=query.replacement,
            loyalty_chain_ids=offers.loyalty_chain_ids,
        )
        return optimize(request, max_alternatives=alternatives, purchases=purchases)
    except ValueError as exc:
        raise BasketCalculationError(str(exc)) from exc


def _nothing_to_buy(query: RecommendationQuery) -> BasketResult:
    """An empty result when no item resolved to a line: the optimizer is not called."""
    return BasketResult(
        engine_version=ENGINE_VERSION,
        stores=(),
        total_cost=Decimal(0),
        comparable_cost=Decimal(0),
        minutes=Decimal(0),
        lambda_per_minute=LAMBDA_PRESETS[query.priority_mode],
        coverage_margin=Decimal("3.00"),
        objective=Decimal(0),
        priority_mode=query.priority_mode,
        max_stores=query.max_stores,
        return_to_origin=query.return_to_origin,
        missing=(),
    )


def _point(store: CandidateStore) -> GeoPoint:
    return GeoPoint(store.latitude, store.longitude)


def _stores(
    candidates: list[CandidateStore],
    entries: tuple[CatalogEntry, ...],
    offers: Offers = NO_OFFERS,
) -> tuple[Store, ...]:
    """One optimizer store per candidate, with the products its zone sells for every line
    and the offers on them. A product a flyer added is only in the flyer's stores."""
    by_zone: dict[int, dict[tuple[int, int], Product]] = {}
    for entry in entries:
        for zone_id, products in entry.products_by_zone.items():
            bucket = by_zone.setdefault(zone_id, {})
            for product in products:
                bucket.setdefault((product.product_id, product.canonical_id), product)
    stores = []
    for c in candidates:
        sold = tuple(
            priced
            for p in by_zone.get(c.zone_id, {}).values()
            if p.sold_in(c.store_id) and p.product_id not in c.excluded_product_ids
            if (priced := offers.shelf_price(p, c.zone_id, c.store_id, c.chain_id)) is not None
        )
        stores.append(
            Store(
                store_id=c.store_id,
                chain_id=c.chain_id,
                zone_id=c.zone_id,
                products=sold,
                promotions=offers.for_zone(c.zone_id, (p.product_id for p in sold), c.store_id),
            )
        )
    return tuple(stores)


def _route(
    routing: RoutingEngine,
    query: RecommendationQuery,
    candidates: list[CandidateStore],
    basket: BasketResult,
) -> list[tuple[float, float]]:
    """Geometry from the origin through the chosen stores, back home when asked."""
    if not basket.stores:
        return []
    points = {c.store_id: _point(c) for c in candidates}
    nodes = [query.origin, *(points[s.store_id] for s in basket.stores)]
    if query.return_to_origin:
        nodes.append(query.origin)
    return routing.route_shape(nodes, query.mode)


def _store(
    purchase: StorePurchase,
    stores: Mapping[int, CandidateStore],
    names: dict[int, str],
    texts: dict[str, str],
    canonicals: dict[int, int | None],
    brands: dict[int, str | None],
    images: dict[int, str | None],
    exact_only_lines: set[str],
    offers: Offers,
    lacks: Mapping[tuple[str, int], str],
    line_times: Mapping[tuple[int, str], datetime],
    product_categories: Mapping[int, str | None],
    items: Sequence[Item],
) -> StoreResponse:
    store = stores.get(purchase.store_id)
    if store is None:
        raise InconsistentResult(f"store {purchase.store_id} is not among the candidates")
    return StoreResponse(
        store_id=store.store_id,
        name=store.name,
        chain=store.chain,
        address=store.address,
        lat=store.latitude,
        lon=store.longitude,
        position=purchase.position,
        opening_status=store.opening_status,
        opening_hours=list(store.opening_hours),
        lines=[
            _line(
                line,
                names,
                texts,
                canonicals,
                brands,
                images,
                exact_only_lines,
                offers.labels,
                offers.basis(store.zone_id, line),
                lacks,
                line_times.get((store.store_id, line.line_id)),
                product_categories,
                items[int(line.line_id)],
            )
            for line in purchase.lines
        ],
        subtotal=_money(purchase.subtotal),
    )


def _line(
    purchase: LinePurchase,
    names: dict[int, str],
    texts: dict[str, str],
    canonicals: dict[int, int | None],
    brands: dict[int, str | None],
    images: dict[int, str | None],
    exact_only_lines: set[str],
    offer_labels: Mapping[int, str],
    price_basis: PriceBasis,
    lacks: Mapping[tuple[str, int], str],
    price_seen_at: datetime | None,
    product_categories: Mapping[int, str | None],
    item: Item,
) -> LineResponse:
    if not purchase.packs:
        raise InconsistentResult(f"line {purchase.line_id} was bought without a product")
    product_ids = list(dict.fromkeys(pack.product_id for pack in purchase.packs))
    product_names = [names.get(pid) or texts[purchase.line_id] for pid in product_ids]
    categories = {product_categories.get(pid) for pid in product_ids}
    product_id = product_ids[0]
    offered = next((pack for pack in purchase.packs if pack.promotion_id is not None), None)
    requested = purchase.quantity_requested
    if item.product_id is None:
        # A specific product has a known pack size. For generic lines only compare
        # quantities the shopper stated, never a default size inferred by the reader.
        unit, factor = UNIT_TO_BASE[item.unit]
        if unit != purchase.base_unit or item.quantity * factor != requested:
            requested = None
    return LineResponse(
        line_id=int(purchase.line_id),
        text=texts[purchase.line_id],
        product_id=product_id,
        variety_key=item.variety_key if product_id == item.product_id else None,
        canonical_id=canonicals.get(product_id),
        brand=brands.get(product_id),
        image_url=images.get(product_id),
        product_name=" + ".join(dict.fromkeys(product_names)),
        category_name=categories.pop() if len(categories) == 1 else None,
        exact_only=purchase.line_id in exact_only_lines,
        packs=sum(pack.packs for pack in purchase.packs),
        quantity_bought=_quantity(purchase.quantity_bought),
        quantity_requested=_quantity(requested) if requested is not None else None,
        base_unit=purchase.base_unit,
        cost=_money(purchase.cost),
        product_ids=product_ids,
        product_names=product_names,
        pack_details=[
            PackDetail(
                product_id=pack.product_id,
                product_name=names.get(pack.product_id) or texts[purchase.line_id],
                image_url=images.get(pack.product_id),
                packs=pack.packs,
                quantity_bought=_quantity(pack.quantity),
                cost=_money(pack.cost),
            )
            for pack in purchase.packs
        ]
        if len(product_ids) > 1
        else [],
        price_basis=price_basis,
        price_seen_at=_iso(price_seen_at) if price_seen_at else None,
        offer_kind=offered.promotion_kind.value
        if offered is not None and offered.promotion_kind is not None
        else None,
        offer=offer_labels.get(offered.promotion_id)
        if offered is not None and offered.promotion_id is not None
        else None,
        lacks=next(
            (
                lacks[purchase.line_id, pack.product_id]
                for pack in purchase.packs
                if (purchase.line_id, pack.product_id) in lacks
            ),
            None,
        ),
    )


def _missing_line(
    line: MissingLine, stores: Mapping[int, CandidateStore], texts: dict[str, str]
) -> MissingResponse:
    stop = None
    if line.reason is MissingReason.SEPARATE_STOP and line.stop is not None:
        separate = line.stop
        store = stores.get(separate.store_id)
        if store is None:
            raise InconsistentResult(f"store {separate.store_id} is not among the candidates")
        stop = StopResponse(
            store_id=separate.store_id,
            name=store.name,
            cost=_money(separate.purchase.cost),
            # Reordering the route may recover a fraction of a minute.
            extra_minutes=_quantity(max(Decimal(0), separate.extra_minutes)),
            exceeds_max_stores=separate.exceeds_max_stores,
        )
    return MissingResponse(
        line_id=int(line.line_id), text=texts[line.line_id], reason=line.reason.value, stop=stop
    )


def _latest_nearby_price(session: Session, candidates: list[CandidateStore]) -> datetime:
    """Date an empty recommendation for BI only. No prices are shown to the shopper."""
    seen = session.execute(
        text("select max(last_seen_at) from price_current where zone_id = any(:zones)"),
        {"zones": sorted({c.zone_id for c in candidates})},
    ).scalar_one()
    return seen or datetime.now(UTC)


def _persist(
    session: Session,
    recommendation_id: Any,
    query: RecommendationQuery,
    basket: BasketResult,
    data_as_of: datetime,
    response: RecommendationResponse,
    *,
    reference_cost: Decimal | None = None,
    savings: Decimal | None = None,
) -> None:
    """Store the recommendation and its items anonymously (rounded origin, NFR-06)."""
    # The exact origin is never stored: the request keeps the rounded cell and the result
    # drops the route, which starts and ends at the origin.
    request_body = dict(query.payload)
    request_body["origin"] = _origin_cell(query.origin)
    result_body = response.model_dump(mode="json")
    result_body.pop("route", None)
    canonicals = {
        line.product_id: line.canonical_id for store in response.stores for line in store.lines
    }
    session.execute(
        text(
            "insert into recommendation (id, data_as_of, engine_version, origin_cell, "
            "travel_mode, priority_mode, max_stores, lambda, request, result, total_cost, "
            "reference_cost, savings, minutes) values (:id, :data_as_of, :engine, :cell, :mode, "
            ":priority, :max_stores, :lambda, cast(:request as jsonb), cast(:result as jsonb), "
            ":total, :reference_cost, :savings, :minutes)"
        ),
        {
            "id": recommendation_id,
            "data_as_of": data_as_of,
            "engine": basket.engine_version,
            "cell": _origin_cell(query.origin),
            "mode": query.mode.value,
            "priority": query.priority_mode.value,
            "max_stores": query.max_stores,
            "lambda": basket.lambda_per_minute,
            "request": json.dumps(request_body, ensure_ascii=False),
            "result": json.dumps(result_body, ensure_ascii=False),
            "total": cents(basket.total_cost),
            "reference_cost": reference_cost,
            "savings": savings,
            "minutes": basket.minutes,
        },
    )
    for purchase in basket.stores:
        for line in purchase.lines:
            for part, pack in enumerate(line.packs, start=1):
                session.execute(
                    text(
                        "insert into recommendation_item (recommendation_id, line, part, "
                        "canonical_id, chain_product_id, store_id, quantity, unit_price, "
                        "line_total, promotion_id) values (:id, :line, :part, :canonical, "
                        ":product, :store, :quantity, :unit_price, :line_total, :promotion)"
                    ),
                    {
                        "id": recommendation_id,
                        "line": int(line.line_id),
                        "part": part,
                        "canonical": canonicals.get(pack.product_id),
                        "product": pack.product_id,
                        "store": purchase.store_id,
                        "quantity": pack.quantity,
                        "unit_price": (pack.cost / pack.packs).quantize(
                            CENT, rounding=ROUND_HALF_UP
                        ),
                        "line_total": pack.cost,
                        "promotion": pack.promotion_id,
                    },
                )


def _origin_cell(origin: GeoPoint) -> str:
    """Cell of about 500 m the origin is rounded to, never the exact point."""
    lat = (Decimal(str(origin.latitude)) / ORIGIN_CELL).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    lon = (Decimal(str(origin.longitude)) / ORIGIN_CELL).quantize(
        Decimal(1), rounding=ROUND_HALF_UP
    )
    return f"{lat * ORIGIN_CELL:.3f},{lon * ORIGIN_CELL:.3f}"


def _money(value: Decimal) -> str:
    """Two decimals with a dot, as the API contract shows money."""
    return f"{cents(value):.2f}"


def _quantity(value: Decimal) -> str:
    """Decimal without trailing zeros as a string ("2.0000" -> "2")."""
    return decimal_text(value)


def _iso(value: datetime) -> str:
    """UTC timestamp with `Z`, as the API contract shows it."""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
