"""Recommendation endpoint (FR-13): the list, the origin and the preferences in, a basket out."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from smart_basket.api.reader import wait_for_reading
from smart_basket.api.validation import RowId, StorableText
from smart_basket.config import get_settings
from smart_basket.db import get_session
from smart_basket.navigation.sections import UnknownNavSection, parse_view_values
from smart_basket.optimizer import BaseUnit, PriorityMode, Unit
from smart_basket.optimizer.models import UNIT_TO_BASE
from smart_basket.recommender import NoCandidateStores, RecommendationQuery
from smart_basket.recommender.catalog import Item, UnknownProduct, variant_keys
from smart_basket.recommender.service import (
    BasketCalculationError,
    ChoiceRequired,
    RecommendationResponse,
    recommend_with_basket,
)
from smart_basket.routing import GeoPoint, RoutingEngine, RoutingError, TravelMode, ValhallaClient

router = APIRouter(tags=["recommendations"])
logger = logging.getLogger(__name__)

NO_STORES = "No hay tiendas con precios cerca de este punto."
ROUTING_FAILED = "No se ha podido calcular la ruta. Inténtalo de nuevo en unos minutos."
BASKET_FAILED = "No se ha podido calcular la cesta con esta lista."


#: The most a line may ask for, in the base unit. The mixes of packs that cover a quantity grow
#: with its square, so half a ton of rice would keep the server busy for minutes.
MAX_QUANTITY = {BaseUnit.UD: 1000, BaseUnit.KG: 100, BaseUnit.L: 100}


class ItemRequest(BaseModel):
    #: As long as the text of a whole list at most.
    text: StorableText = Field(min_length=1, max_length=2000)
    #: Exactly one of a generic `category_key` and a concrete `product_id`.
    category_key: StorableText | None = Field(default=None, min_length=1)
    product_id: RowId | None = None
    #: The canonical of the catalog card a generic line was added from: any product of it.
    canonical_id: RowId | None = None
    accept: Literal["exact", "equivalent", "any"] = "equivalent"
    #: Variant keys of `variants_es.json`; when absent they are read from `text`.
    variants: list[str] | None = None
    #: Navigation view of a level-2 family (decision 0035): the family, one of its sections
    #: and `characteristic:value` pairs. The line takes the cheapest canonical of that view.
    family: StorableText | None = Field(default=None, min_length=1)
    nav: StorableText | None = Field(default=None, min_length=1)
    values: list[StorableText] | None = None
    quantity: Decimal = Field(gt=0)
    unit: Unit
    brand: StorableText | None = None
    private_label_ok: bool = True

    @model_validator(mode="after")
    def _check_line(self) -> ItemRequest:
        if (self.category_key is None) == (self.product_id is None):
            raise ValueError("exactly one of category_key and product_id is required")
        if self.category_key is not None and self.accept == "exact":
            raise ValueError("a generic category line only accepts equivalent products")
        if self.product_id is not None and self.accept == "any":
            raise ValueError("a concrete product line cannot accept any product")
        if self.canonical_id is not None and (
            self.product_id is not None or self.family is not None
        ):
            raise ValueError("a card's canonical goes on a plain generic line")
        if self.product_id is not None and self.unit is not Unit.UD:
            raise ValueError("a concrete product line counts units")
        base, factor = UNIT_TO_BASE[self.unit]
        if self.quantity * factor > MAX_QUANTITY[base]:
            raise ValueError("La cantidad es demasiado grande.")
        if self.variants is not None:
            unknown = sorted(set(self.variants) - variant_keys())
            if unknown:
                raise ValueError(f"unknown variant key {unknown[0]!r}")
        if (self.nav is not None or self.values is not None) and self.family is None:
            raise ValueError("a navigation view needs a family")
        if self.family is not None:
            if self.category_key != self.family:
                raise ValueError("a navigation view needs its family as the category key")
            if self.product_id is not None:
                raise ValueError("a navigation view cannot name a concrete product")
            if self.accept not in ("equivalent", "any"):
                raise ValueError("a navigation view only accepts equivalent products")
            parse_view_values(self.values or ())
        return self


class OriginRequest(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class RecommendationRequest(BaseModel):
    items: list[ItemRequest] = Field(min_length=1)
    origin: OriginRequest
    mode: TravelMode
    max_stores: int = Field(ge=1, le=3)
    priority_mode: PriorityMode = PriorityMode.BALANCED
    return_to_origin: bool = True
    degraded: bool = False
    chains: list[StorableText] | None = None
    #: Chain codes whose card or app the shopper holds («Mis tarjetas»).
    loyalty_chains: list[StorableText] | None = None


def get_routing_engine() -> Iterator[RoutingEngine]:
    settings = get_settings()
    client = ValhallaClient(settings.valhalla_url, timeout=settings.routing_timeout_seconds)
    try:
        yield client
    finally:
        client.close()


def get_today() -> date:
    """Today in the application timezone; replaced in tests to pin the shopping date."""
    return datetime.now(ZoneInfo(get_settings().timezone)).date()


@router.post("/recommendations", response_model=RecommendationResponse)
def create_recommendation(
    request: RecommendationRequest,
    session: Annotated[Session, Depends(get_session)],
    routing: Annotated[RoutingEngine, Depends(get_routing_engine)],
    today: Annotated[date, Depends(get_today)],
    trial: Annotated[bool, Header(alias="X-Smart-Basket-Trial")] = False,
) -> RecommendationResponse:
    """What to buy and where. A trial (tests, quality checks) is answered but not stored, so the
    use and savings of the dashboards stay those of real lists."""
    wait_for_reading(session, [item.text for item in request.items if item.product_id is None])
    query = RecommendationQuery(
        items=tuple(
            Item(
                text=item.text,
                category_key=item.category_key,
                product_id=item.product_id,
                canonical_id=item.canonical_id,
                accept=item.accept,
                variants=tuple(item.variants) if item.variants is not None else None,
                family=item.family,
                nav=item.nav,
                values=(tuple(sorted(item.values)) if item.values is not None else None),
                quantity=item.quantity,
                unit=item.unit,
                brand=item.brand,
                private_label_ok=item.private_label_ok,
            )
            for item in request.items
        ),
        origin=GeoPoint(request.origin.lat, request.origin.lon),
        mode=request.mode,
        max_stores=request.max_stores,
        priority_mode=request.priority_mode,
        return_to_origin=request.return_to_origin,
        degraded=request.degraded,
        chains=tuple(request.chains or ()),
        loyalty_chains=tuple(request.loyalty_chains or ()),
        payload=request.model_dump(mode="json"),
    )
    try:
        return recommend_with_basket(
            session, query, routing, today, get_settings(), persist=not trial
        )[0]
    except ChoiceRequired as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": exc.code,
                "line_id": exc.line_id,
                "category_key": exc.category_key,
                "message": exc.message,
            },
        ) from None
    except UnknownProduct:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Producto desconocido."
        ) from None
    except NoCandidateStores:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=NO_STORES
        ) from None
    except RoutingError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=ROUTING_FAILED
        ) from None
    except BasketCalculationError as exc:
        # The message describes the basket, never the origin.
        logger.warning("basket calculation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=BASKET_FAILED
        ) from None
    except UnknownNavSection as exc:
        # A navigation view that names a family or a section the sections file does not have.
        # Any other ValueError is a calculation bug and keeps its 500.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from None
