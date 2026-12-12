"""Navigation of a family: its sections, its filters and the families of a section.

A section is a view over the leaves, values and name of the canonicals of a family, and a facet
is a characteristic shown as buttons (iteration 23, decision 0035). The routes only translate
query parameters; the counts and the selection live in `smart_basket.navigation.service`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.brands import brands_for
from smart_basket.db.engine import get_session
from smart_basket.navigation.sections import FacetKind
from smart_basket.navigation.service import (
    characteristic_labels,
    default_family_rows,
    facet_counts,
    families_of_section,
    family_image,
    family_info,
    family_nav,
    section_counts,
)

router = APIRouter(tags=["navigation"])
SessionDep = Annotated[Session, Depends(get_session)]

SECTION_ERROR = "La sección no existe."
FAMILY_ERROR = "La familia no existe."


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


class FamilySummaryOut(BaseModel):
    key: str
    name: str
    count: int
    image_url: str | None


@router.get("/families", response_model=list[FamilySummaryOut])
def families(session: SessionDep, section: str) -> list[FamilySummaryOut]:
    """The families of a top-level section with their canonical count and a photo."""
    section_id = session.execute(
        text("select id from category where key = :key and level = 1"),
        {"key": section},
    ).scalar_one_or_none()
    if section_id is None:
        raise HTTPException(status_code=404, detail=SECTION_ERROR)
    brands = brands_for(session)
    summaries = []
    for info in families_of_section(session, section_id):
        rows = default_family_rows.rows(session, info.id, brands)
        if not rows:
            # A family without listable canonicals has no card, as an empty section has none.
            continue
        summaries.append(
            FamilySummaryOut(
                key=info.key,
                name=info.name,
                count=len(rows),
                image_url=family_image(rows),
            )
        )
    summaries.sort(key=lambda item: (-item.count, item.name))
    return summaries


@router.get("/families/{key}", response_model=FamilyNavOut)
def family(key: str, session: SessionDep) -> FamilyNavOut:
    """One family with its sections, its filters without a filter applied, and its photo.

    A family the navigation file does not describe is still answered: it has no sections and no
    facets, since the file is data and the code assumes no family is in it.
    """
    info = family_info(session, key)
    if info is None:
        raise HTTPException(status_code=404, detail=FAMILY_ERROR)
    rows = default_family_rows.rows(session, info.id, brands_for(session))
    nav = family_nav(key)
    return FamilyNavOut(
        key=info.key,
        name=info.name,
        section_key=info.section_key,
        section_name=info.section_name,
        count=len(rows),
        image_url=family_image(rows),
        sections=section_counts(rows, nav),
        facets=facet_counts(rows, nav, None, {}, characteristic_labels(session, info.id)),
    )
