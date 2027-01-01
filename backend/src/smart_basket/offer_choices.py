"""Named options of reviewed flyers, scoped to a single priced pack and issue.

A retailer may sell one pack in several flavours under the same listing. Such a listing
has no canonical of its own. Only an explicit selection on one shopping line can use a
reviewed equivalent. Neither the gallery nor a label supplied by the shopper is proof.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.photos import ALDI_HOST, PhotoUrl, local_photo_key, variant_photos
from smart_basket.seed import DEFAULT_DATA_DIR


class CanonicalOut(BaseModel):
    id: int
    name: str
    category_key: str
    category_name: str
    exact_only: bool


class VarietyChoice(BaseModel):
    key: str
    label: str
    name: str
    image_url: PhotoUrl
    canonical: CanonicalOut | None
    pack_count: int | None = None


class ReviewedOption(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=90)
    name: str = Field(min_length=1, max_length=200)
    photo: str | None = None
    # Retailer-hosted image, never downloaded by the app (decision 0037).
    aldi_asset: str | None = None
    pack_count: int | None = Field(default=None, gt=0, le=10000, strict=True)
    # Name, category key and variant key together identify a card across catalog restores.
    card: tuple[str, str, str] | None = None
    # Opt in to a differently indexed card only for a reviewed pack sold by weight.
    # The line still compares declared kilograms on both sides (ADR 0029).
    card_unit: Literal["l", "ud"] | None = None


class ReviewedOffer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    chain: str
    sku: str
    zone: str
    url: str | None = None
    title: str
    packaging: str | None = None
    unit: Literal["kg", "l", "ud"]
    quantity: Decimal = Field(gt=0)
    count: int = Field(gt=0)
    price: Decimal = Field(gt=0)
    # A future flyer is ingested first at its regular price. The next crawl
    # applies its printed discount to the very same pack and date window.
    advertised_price: Decimal | None = Field(default=None, gt=0)
    start: date
    end: date  # exclusive, as in promotion.valid
    source: Literal["web", "flyer", "catalog"]
    cover: str | None = None
    options: tuple[ReviewedOption, ...] = Field(min_length=2, max_length=16)

    @model_validator(mode="after")
    def unique_options(self) -> ReviewedOffer:
        labels = {option.label.casefold() for option in self.options}
        names = {option.name.casefold() for option in self.options}
        if self.end <= self.start or len(labels) != len(self.options) or len(names) != len(labels):
            raise ValueError("invalid offer window or repeated variety")
        for option in self.options:
            if option.card_unit and (
                not option.card or self.unit != "kg" or self.source != "flyer" or not self.url
            ):
                raise ValueError("a different card unit requires a reviewed flyer pack in kg")
        assets = [o.aldi_asset for o in self.options if o.aldi_asset is not None]
        if assets:
            # Aldi names each image with the item number, without the two
            # trailing SKU digits. The link must identify this exact item.
            pattern = (
                rf"https://{re.escape(ALDI_HOST)}/dam/(?:[A-Za-z0-9_-]+/)*"
                rf"{re.escape(self.sku[:-2])}(?:_[A-Za-z0-9._-]+)?\.png"
            )
            if (
                self.chain != "aldi"
                or not re.fullmatch(r"[0-9]+00", self.sku)
                or len(set(assets)) != len(assets)
                or any(o.photo is not None for o in self.options)
                or not all(re.fullmatch(pattern, url) for url in [self.cover or "", *assets])
            ):
                raise ValueError("Aldi options require a unique image and the exact pack cover")
        if self.advertised_price is not None and (
            self.source != "flyer" or self.advertised_price >= self.price or not self.url
        ):
            raise ValueError("the advertised price requires this exact flyer and a lower amount")
        # A quantity belongs to each choice only when the parent represents a single
        # sale unit. Keep such assortments exact until comparable peers are verified.
        counts = {o.pack_count for o in self.options}
        if counts != {None} and (
            None in counts
            or len(counts) < 2
            or self.unit != "ud"
            or self.quantity != 1
            or self.count != 1
            or any(o.card is not None for o in self.options)
        ):
            raise ValueError("mixed counts require exact choices for a single sale unit")
        if self.source == "catalog" and (
            not self.url or not self.cover or any(o.card is not None for o in self.options)
        ):
            raise ValueError(
                "undiscounted assortments require the exact listing, cover and choices"
            )
        return self

    def _same_issue(self, row: Mapping[str, Any]) -> bool:
        if row["source"] != self.source:
            return False
        if self.source == "catalog":
            return (
                row["image_url"] == self.cover
                and row["start"] is not None
                and self.start <= row["start"] < self.end
            )
        # A flyer without a printed start uses the latest observation as its lower
        # bound. An overnight refresh of this same issue must keep the selection.
        return row["end"] == self.end and (
            row["start"] == self.start
            or (
                self.chain == "eleclerc"
                and self.url is not None
                and row["start"] is not None
                and self.start < row["start"] < self.end
            )
        )

    def matches(self, row: Mapping[str, Any]) -> bool:
        return (
            row["chain_code"] == self.chain
            and row["chain_sku"] == self.sku
            and row["name"] == self.title
            and row["packaging"] == self.packaging
            and row["base_unit"] == self.unit
            and row["base_quantity"] == self.quantity
            and row["pack_count"] == self.count
            and (
                row["price"] == self.price
                or (self.advertised_price is not None and row["price"] == self.advertised_price)
            )
            and row["zone"] == self.zone
            and (not self.url or row["url"] == self.url)
            and self._same_issue(row)
        )

    def key(self, option: ReviewedOption) -> str:
        # Updating a photo or the order of the options must not invalidate a saved selection.
        identity = [
            self.chain,
            self.sku,
            self.zone,
            self.start,
            self.end,
            self.title,
            self.quantity,
            self.unit,
            self.count,
            option.label,
            option.name,
        ]
        if self.source == "catalog":
            identity.extend((self.source, self.url, self.cover))
        if option.pack_count is not None:
            identity.append(option.pack_count)
        return hashlib.sha256(json.dumps(identity, default=str).encode()).hexdigest()[:32]


@cache
def reviews() -> dict[tuple[str, str], list[ReviewedOffer]]:
    path = DEFAULT_DATA_DIR / "offer_choices_es.json"
    by_sku: dict[tuple[str, str], list[ReviewedOffer]] = {}
    for offer in TypeAdapter(list[ReviewedOffer]).validate_json(path.read_bytes()):
        group = by_sku.setdefault((offer.chain, offer.sku), [])
        if any(
            other.zone == offer.zone and other.start < offer.end and offer.start < other.end
            for other in group
        ):
            raise ValueError(f"overlapping reviews for {offer.sku}")
        group.append(offer)
    return by_sku


_CardKey = tuple[str, str, str, str, str | None]


def _cards(session: Session, offers: Sequence[ReviewedOffer]) -> dict[_CardKey, CanonicalOut]:
    """Fail closed to the exact pack if a reviewed card has changed, merged or disappeared."""
    names = {o.card[0] for offer in offers for o in offer.options if o.card}
    cards: dict[_CardKey, CanonicalOut] = {}
    if names:
        rows = session.execute(
            text("""
            select cp.id, cp.name, cp.variant_key, cp.base_unit,
                   c.key as category_key, c.name as category_name, c.exact_only,
                   cp.base_unit in ('l', 'ud') and exists (
                       select 1 from chain_product p
                       join chain_product_zone z on z.chain_product_id = p.id and z.is_available
                       join price_current pc
                         on pc.chain_product_id = p.id and pc.zone_id = z.zone_id
                       where p.canonical_id = cp.id and p.is_active
                         and ((p.base_unit = 'kg' and p.base_quantity > 0)
                              or (p.measures->>'kg')::numeric > 0)
                   ) as has_mass
            from canonical_product cp join category c on c.id = cp.category_id
            where cp.name = any(:names) and cp.merged_into is null and not c.exact_only
              and exists (select 1 from chain_product p
                          where p.canonical_id = cp.id and p.is_active)
            """),
            {"names": sorted(names)},
        ).mappings()
        for row in rows:
            key = row["name"], row["category_key"], row["variant_key"]
            card = CanonicalOut.model_validate(row)
            cards[(*key, row["base_unit"], None)] = card
            if row["has_mass"]:
                cards[(*key, "kg", row["base_unit"])] = card
    return cards


# Only the price already on the shelf anchors the group. Checkout and loyalty offers
# remain the responsibility of the usual pricing engine, including any store limits.
_ACTIVE = """
    select distinct p.id, p.name, p.url, ch.code as chain_code, p.chain_sku, p.packaging,
           p.base_quantity, p.base_unit, p.pack_count, p.image_url, z.code as zone,
           pc.zone_id, pc.price, lower(pr.valid) as start, upper(pr.valid) as end, pr.source
    from chain_product p
    join chain ch on ch.id = p.chain_id
    join chain_product_zone pz on pz.chain_product_id = p.id and pz.is_available
    join zone z on z.id = pz.zone_id and z.chain_id = p.chain_id
    join price_current pc on pc.chain_product_id = p.id and pc.zone_id = pz.zone_id
    join promotion_target pt on pt.chain_product_id = p.id
    join promotion pr on pr.id = pt.promotion_id and pr.chain_id = p.chain_id
    join promotion_zone oz on oz.promotion_id = pr.id and oz.zone_id = pc.zone_id
    where p.is_active and p.canonical_id is null
      and pr.applied_in_price and not pr.requires_loyalty
      and pr.kind = 'promo_price' and pr.promo_price = pc.price and pr.store_ids is null
"""


# A short-lived listing may have an explicit sale window and no promotion.
# The same shelf identity and its latest observation must match the reviewed
# issue. This adds neither a discount nor an expiry to the underlying article.
_ORDINARY = """
    select p.id, p.name, p.url, ch.code as chain_code, p.chain_sku, p.packaging,
           p.base_quantity, p.base_unit, p.pack_count, p.image_url, z.code as zone,
           pc.zone_id, pc.price, (pc.last_seen_at at time zone 'Europe/Madrid')::date as start,
           null::date as end, 'catalog' as source
    from chain_product p
    join chain ch on ch.id = p.chain_id
    join chain_product_zone pz on pz.chain_product_id = p.id and pz.is_available
    join zone z on z.id = pz.zone_id and z.chain_id = p.chain_id
    join price_current pc on pc.chain_product_id = p.id and pc.zone_id = pz.zone_id
    where p.is_active and p.canonical_id is null and p.chain_sku = any(:ordinary)
      and not exists (
          select 1 from promotion_target pt join promotion pr on pr.id = pt.promotion_id
          join promotion_zone oz on oz.promotion_id = pr.id and oz.zone_id = pc.zone_id
          where pt.chain_product_id = p.id and pr.chain_id = p.chain_id and pr.applied_in_price
            and pr.valid @> (pc.last_seen_at at time zone 'Europe/Madrid')::date
      )
"""


def _matched(
    session: Session, product_ids: Sequence[int] | None = None, day: date | None = None
) -> list[tuple[Mapping[str, Any], ReviewedOffer]]:
    index = reviews()
    ordinary = sorted(
        {
            offer.sku
            for group in index.values()
            for offer in group
            if offer.source == "catalog" and (day is None or offer.start <= day < offer.end)
        }
    )
    params: dict[str, Any] = {"skus": sorted({sku for _, sku in index}), "ordinary": ordinary}
    scope = " and p.chain_sku = any(:skus)"
    if product_ids is not None:
        params["ids"] = list(product_ids)
        scope += " and p.id = any(:ids)"
    sql = _ACTIVE + scope
    if day is not None:
        sql += " and pr.valid @> cast(:day as date)"
        params["day"] = day
    if ordinary:
        sql += " union all " + _ORDINARY + scope
    rows = session.execute(text(sql), params).mappings()
    return [
        (row, offer)
        for row in rows
        for offer in index.get((row["chain_code"], row["chain_sku"]), ())
        if (day is None or offer.start <= day < offer.end) and offer.matches(row)
    ]


def grouped_offers(session: Session) -> dict[int, ReviewedOffer]:
    """Report even announced groups so the entry agent cannot assign one flavour to all."""
    return {row["id"]: offer for row, offer in _matched(session)}


def active_choices(
    session: Session, product_ids: Sequence[int], day: date
) -> dict[tuple[int, int], list[VarietyChoice]]:
    """One lookup for all selections on a list, without writes or a fabricated SKU."""
    if not product_ids:
        return {}
    found = _matched(session, product_ids, day)
    cards = _cards(session, [offer for _, offer in found])
    result = {}
    for row, offer in found:
        photos = {
            photo.label: photo.image_url for photo in variant_photos(get_settings().data_dir, row)
        }
        # A reviewed single cover has no gallery. Bind it to a choice by the
        # exact content address, so an unrelated replacement is never inherited.
        if local_photo_key(row["image_url"] or "") is not None:
            photos[row["image_url"]] = row["image_url"]
        # A changed cover invalidates the association with an alternate
        # image. An otherwise identical priced selection remains usable.
        if offer.chain == "aldi" and offer.cover == row["image_url"]:
            photos.update(
                {choice.label: choice.aldi_asset for choice in offer.options if choice.aldi_asset}
            )
        result[row["id"], row["zone_id"]] = [
            VarietyChoice(
                key=offer.key(option),
                label=option.label,
                name=option.name,
                image_url=photos.get(option.photo or option.label),
                pack_count=option.pack_count,
                canonical=(
                    cards.get((*option.card, offer.unit, option.card_unit)) if option.card else None
                ),
            )
            for option in offer.options
        ]
    return result


def detail_choices(
    session: Session, product: Mapping[str, Any], today: date
) -> list[VarietyChoice]:
    if (product["chain_code"], product["chain_sku"]) not in reviews():
        return []
    choices = active_choices(session, [product["id"]], today)
    return choices.get((product["id"], product["zone_id"]), [])
