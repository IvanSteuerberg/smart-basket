"""Shared BI contracts for the dimensions, facts and dashboard deliveries (FR-28, FR-31 to FR-35).

The report dataclasses are the frozen values the refresh commands hand back to the CLI and the
worker; the Pydantic models validate the reference basket seed file. Money stays in `Decimal`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReferenceBasketItemSpec(BaseModel):
    """One line of a reference basket: a taxonomy leaf and the quantity a household buys."""

    model_config = ConfigDict(extra="forbid")

    category_key: str = Field(min_length=1)
    variant_key: str = ""
    quantity: Decimal = Field(gt=0)
    weight: Decimal = Field(gt=0)


class ReferenceBasketSpec(BaseModel):
    """One named reference basket, e.g. the weekly basic basket of León."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    name: str = Field(min_length=1)
    items: list[ReferenceBasketItemSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_items(self) -> ReferenceBasketSpec:
        seen: set[tuple[str, str]] = set()
        for item in self.items:
            key = (item.category_key, item.variant_key)
            if key in seen:
                raise ValueError(f"duplicate basket item: {key!r}")
            seen.add(key)
        return self


class ReferenceBasketsFile(BaseModel):
    """`reference_baskets_es.json`: the baskets the facts layer seeds for the dashboards."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    baskets: list[ReferenceBasketSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_baskets(self) -> ReferenceBasketsFile:
        seen: set[str] = set()
        for basket in self.baskets:
            if basket.code in seen:
                raise ValueError(f"duplicate basket code: {basket.code!r}")
            seen.add(basket.code)
        return self


@dataclass(frozen=True, slots=True)
class DimensionsReport:
    """Row counts after refreshing the BI dimension tables."""

    chains: int
    zones: int
    stores: int
    categories: int
    brands: int
    products: int
    reference_baskets: int
    holidays_marked: int


@dataclass(frozen=True, slots=True)
class FactsReport:
    """Row counts after refreshing the BI fact tables for a date range."""

    start_date: date
    end_date: date
    price_category_rows: int
    price_index_rows: int
    promotion_rows: int
    recommendation_rows: int
    recommendation_line_rows: int
    usage_rows: int


@dataclass(frozen=True, slots=True)
class BIValidationIssue:
    """One consistency check that failed while refreshing the BI layer."""

    check: str
    detail: str
    expected: str
    actual: str


@dataclass(frozen=True, slots=True)
class RefreshReport:
    """The full outcome of a BI refresh, returned by the CLI and the worker."""

    dimensions: DimensionsReport
    facts: FactsReport
    baskets_seeded: int = 0
    validation_issues: tuple[BIValidationIssue, ...] = ()
