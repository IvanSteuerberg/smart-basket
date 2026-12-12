"""Navigation of a family: its sections and its one-tap filters (iteration 23, decision 0031).

Models only, no routes yet. A section is a view over the leaves, values and name of the
canonicals of a family, and a facet is a characteristic shown as buttons.
"""

from __future__ import annotations

from pydantic import BaseModel

from smart_basket.navigation.sections import FacetKind


class NavSectionOut(BaseModel):
    key: str
    name: str
    count: int
    image_url: str | None


class FacetValueOut(BaseModel):
    key: str
    label: str
    count: int


class FacetOut(BaseModel):
    key: str
    label: str
    kind: FacetKind
    values: list[FacetValueOut]


class BrandCountOut(BaseModel):
    name: str
    count: int


class FamilyNavOut(BaseModel):
    key: str
    name: str
    section_key: str
    section_name: str
    count: int
    image_url: str | None
    sections: list[NavSectionOut]
    facets: list[FacetOut]
