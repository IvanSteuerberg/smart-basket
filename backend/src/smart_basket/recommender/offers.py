"""The offers a shelf price leaves out, read for the optimizer (decision 0007, point 6).

Ingestion stores them as `promotion` rows of one chain product in one zone: a price for the
chain's card or app, an offer that starts later, a multi-buy. The optimizer applies one per
line on the shopping date, and a card price only for the chains whose card the shopper holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.optimizer import Product, Promotion, PromotionKind, Target, TargetKind
from smart_basket.optimizer.models import LinePurchase
from smart_basket.optimizer.pricing import round_money
from smart_basket.price_quality import CHECKOUT_OFFER_SQL, FLYER_REGULAR_PRICE_SQL

PriceBasis = Literal["observed", "announced", "regular"]
_KINDS = ("promo_price", "percent_off", "nxm", "second_unit", "loyalty_price")


@dataclass(frozen=True, slots=True)
class Offers:
    """The offers of the products a recommendation may buy, by zone, and the shopper's cards.

    `labels` says how each offer reads on a line («Club Dia», «2ª UD AL 50% DTO.»);
    `card_chains` maps the chains with an offer that needs their card to their codes;
    `store_ids` holds the stores an offer is limited to (a flyer valid in some towns only).
    """

    by_zone: Mapping[int, tuple[Promotion, ...]] = field(default_factory=dict)
    labels: Mapping[int, str] = field(default_factory=dict)
    store_ids: Mapping[int, frozenset[int]] = field(default_factory=dict)
    card_chains: Mapping[int, str] = field(default_factory=dict)
    loyalty_chain_ids: frozenset[int] = frozenset()

    # When a dated shelf offer ends, its published regular price (None if unknown).
    expired: Mapping[tuple[int, int], Decimal | None] = field(default_factory=dict)
    announced: frozenset[tuple[int, int]] = frozenset()
    future: bool = False
    # A flyer-only item has no shelf presence outside its page, even at a new price.
    off_sale: frozenset[tuple[int, int]] = frozenset()
    # An announced web price already stored on the shelf needs no optimizer discount.
    included: Mapping[tuple[int, int], int] = field(default_factory=dict)
    # An ongoing discount with no end date has not been promised for a future trip.
    open_ended: frozenset[int] = frozenset()

    def basis(self, zone_id: int, line: LinePurchase) -> PriceBasis:
        """A mixed line identifies any announced offer, then any restored shelf price."""
        if self.future and any(
            (pack.promotion_id is not None and pack.promotion_id not in self.open_ended)
            or (zone_id, pack.product_id) in self.announced
            for pack in line.packs
        ):
            return "announced"
        if any((zone_id, pack.product_id) in self.expired for pack in line.packs):
            return "regular"
        return "observed"

    def shelf_price(
        self, product: Product, zone_id: int, store_id: int, chain_id: int
    ) -> Product | None:
        """Keep measured quantities, even for a cut sized to the shopper's order."""
        key = (zone_id, product.product_id)
        if key in self.off_sale:
            return None
        if key not in self.expired:
            return product
        price = self.expired[key]
        if price is not None:
            return replace(product, price=round_money(price * product.offer_scale))

        # With no known shelf price, a discount percentage or a multi-buy cannot be priced.
        # Only a self-contained, eligible price can keep the product in this particular shop.
        fixed = min(
            (
                promo
                for promo in self.for_zone(zone_id, [product.product_id], store_id)
                if promo.kind in (PromotionKind.PROMO_PRICE, PromotionKind.LOYALTY_PRICE)
                and (not promo.requires_loyalty or chain_id in self.loyalty_chain_ids)
            ),
            key=lambda p: (p.promo_price, -p.priority, p.promotion_id),
            default=None,
        )
        if fixed is None or fixed.promo_price is None:
            return None
        return replace(
            product, price=round_money(fixed.promo_price * product.offer_scale), fixed_offer=fixed
        )

    def for_zone(
        self, zone_id: int, product_ids: Iterable[int], store_id: int | None = None
    ) -> tuple[Promotion, ...]:
        """The zone's offers on the given products, in the store `store_id` when given."""
        wanted = set(product_ids)
        return tuple(
            promotion
            for promotion in self.by_zone.get(zone_id, ())
            if any(target.id in wanted for target in promotion.targets)
            and self._in_store(promotion.promotion_id, store_id)
        )

    def changed_by(self, later: Offers, today: date, day: date) -> dict[int, set[int]]:
        """The products of each zone whose offers on `day`, read from `later`, are not today's."""

        def on(offers: Offers, zone: int, when: date) -> set[tuple[int, int]]:
            return {
                (promotion.promotion_id, target.id)
                for promotion in offers.by_zone.get(zone, ())
                if promotion.is_valid_on(when)
                for target in promotion.targets
            }

        changed = {
            zone: {product for _, product in on(self, zone, today) ^ on(later, zone, day)}
            for zone in self.by_zone.keys() | later.by_zone.keys()
        }

        for zone, product in self.expired.keys() | later.expired.keys():
            if self.expired.get((zone, product), ...) != later.expired.get((zone, product), ...):
                changed.setdefault(zone, set()).add(product)
        for zone, product in self.off_sale ^ later.off_sale:
            changed.setdefault(zone, set()).add(product)
        return changed

    def _in_store(self, promotion_id: int, store_id: int | None) -> bool:
        stores = self.store_ids.get(promotion_id)
        return stores is None or store_id is None or store_id in stores


NO_OFFERS = Offers()


def load_offers(
    session: Session,
    product_ids: Iterable[int],
    zone_ids: Iterable[int],
    day: date,
    loyalty_chains: Iterable[str] = (),
    *,
    today: date,
) -> Offers:
    """The offers valid `day` on `product_ids` in `zone_ids`, with the shopper's cards.

    `loyalty_chains` are chain codes; an unknown code is ignored.
    """
    products = sorted(set(product_ids))
    zones = sorted(set(zone_ids))
    cards = sorted({code.lower() for code in loyalty_chains if code})
    loyalty_chain_ids: frozenset[int] = frozenset()
    if cards:
        loyalty_chain_ids = frozenset(
            int(chain_id)
            for chain_id in session.execute(
                text("select id from chain where lower(code) in :codes").bindparams(
                    bindparam("codes", expanding=True)
                ),
                {"codes": cards},
            ).scalars()
        )
    if not products or not zones:
        return Offers(loyalty_chain_ids=loyalty_chain_ids)
    rows = session.execute(
        text(
            "select p.id, p.chain_id, c.code as chain_code, p.kind, p.promo_price, p.percent, "
            "p.buy_n, p.pay_m, p.requires_loyalty, p.priority, lower(p.valid) as valid_from, "
            "upper(p.valid) as valid_to, p.raw_text, p.store_ids, pt.chain_product_id, "
            "pz.zone_id "
            "from promotion p "
            "join chain c on c.id = p.chain_id "
            "join promotion_target pt on pt.promotion_id = p.id "
            "join promotion_zone pz on pz.promotion_id = p.id "
            "where not p.applied_in_price and p.kind in :kinds and p.valid @> :day "
            f"and {CHECKOUT_OFFER_SQL.format(alias='p')} "
            "and pt.chain_product_id = any(cast(:products as bigint[])) and pz.zone_id in :zones "
            "order by p.id"
        ).bindparams(
            bindparam("kinds", expanding=True),
            bindparam("zones", expanding=True),
        ),
        {"kinds": list(_KINDS), "day": day, "products": products, "zones": zones},
    ).mappings()
    by_zone: dict[int, list[Promotion]] = {}
    labels: dict[int, str] = {}
    store_ids: dict[int, frozenset[int]] = {}
    card_chains: dict[int, str] = {}
    open_ended: set[int] = set()
    for row in rows:
        promotion = Promotion(
            promotion_id=row["id"],
            kind=PromotionKind(row["kind"]),
            targets=(Target(TargetKind.PRODUCT, row["chain_product_id"]),),
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            promo_price=row["promo_price"],
            percent=row["percent"],
            buy_n=row["buy_n"],
            pay_m=row["pay_m"],
            requires_loyalty=row["requires_loyalty"],
            priority=row["priority"],
            zone_ids=frozenset({row["zone_id"]}),
        )
        by_zone.setdefault(row["zone_id"], []).append(promotion)
        if row["valid_to"] is None and row["valid_from"] <= today:
            open_ended.add(row["id"])
        if row["raw_text"]:
            labels[row["id"]] = row["raw_text"]
        if row["store_ids"] is not None:
            store_ids[row["id"]] = frozenset(int(store) for store in row["store_ids"])
        if row["requires_loyalty"]:
            card_chains[row["chain_id"]] = row["chain_code"]
    expired: dict[tuple[int, int], Decimal | None] = {}
    announced: set[tuple[int, int]] = set()
    included: dict[tuple[int, int], int] = {}
    # Match the actual observation, as in ingestion.expire_offers. An old window must
    # never undo a fresh sighting of the same price after the end of that offer.
    windows = session.execute(
        text(
            f"""
            select distinct on (pz.zone_id, pt.chain_product_id)
                   pz.zone_id, pt.chain_product_id, p.reference_price,
                   p.valid @> cast(:day as date) as active, upper(p.valid) as ends,
                   ({FLYER_REGULAR_PRICE_SQL}) as regular_shelf, p.id
            from promotion p
            join promotion_target pt on pt.promotion_id = p.id
            join promotion_zone pz on pz.promotion_id = p.id
            join price_current pc on pc.zone_id = pz.zone_id
                and pc.chain_product_id = pt.chain_product_id and pc.price = p.promo_price
            where p.applied_in_price
              and pt.chain_product_id = any(cast(:products as bigint[]))
              and pz.zone_id = any(cast(:zones as bigint[]))
              and (upper_inf(p.valid) or
                   pc.last_seen_at < (upper(p.valid)::timestamp at time zone 'Europe/Madrid'))
            order by pz.zone_id, pt.chain_product_id, (p.valid @> cast(:day as date)) desc,
                     lower(p.valid) desc, p.id desc
            """
        ),
        {"day": day, "products": products, "zones": zones},
    )
    for zone, product_id, regular, active, ends, regular_shelf, promotion_id in windows:
        if regular_shelf and (ends is None or day < ends):
            # Only the separate offer is announced. Its own dates and card rules apply.
            continue
        if not active:
            expired[zone, product_id] = regular
        elif day > today and ends is not None:
            announced.add((zone, product_id))
            included[zone, product_id] = promotion_id
    # The nightly job sets availability for today. A different shopping date can be
    # outside the page even when another flyer still covers the very same store.
    off_sale: set[tuple[int, int]] = set()
    pages = session.execute(
        text(
            """
            select z.zone_id, fp.chain_product_id,
                   fp.valid @> cast(:day as date) and f.valid @> cast(:day as date)
                   and f.chain_id = item.chain_id
                   and f.applies is not false and fp.page between 1 and f.pages
            from flyer_product fp
            join flyer f on f.id = fp.flyer_id
            join chain_product item on item.id = fp.chain_product_id
            join chain_product_zone z on z.chain_product_id = fp.chain_product_id
            where fp.chain_product_id = any(cast(:products as bigint[]))
              and z.zone_id = any(cast(:zones as bigint[]))
            """
        ),
        {"day": day, "products": products, "zones": zones},
    )
    for zone, product_id, on_sale in pages:
        if not on_sale:
            off_sale.add((zone, product_id))
        elif day > today:
            announced.add((zone, product_id))
    return Offers(
        expired=expired,
        announced=frozenset(announced),
        off_sale=frozenset(off_sale),
        included=included,
        open_ended=frozenset(open_ended),
        future=day > today,
        by_zone={zone: tuple(found) for zone, found in by_zone.items()},
        labels=labels,
        store_ids=store_ids,
        card_chains=card_chains,
        loyalty_chain_ids=loyalty_chain_ids,
    )


@dataclass(frozen=True, slots=True)
class ComingOffer:
    """A price a chain has announced for a product and that has not started."""

    promotion: Promotion
    zone_id: int
    product_id: int
    #: The observed shelf price, to identify counter products sized to the order.
    price_today: Decimal
    label: str | None
    store_ids: frozenset[int] | None


def load_coming_offers(
    session: Session,
    product_ids: Iterable[int],
    zone_ids: Iterable[int],
    today: date,
    days: int,
) -> list[ComingOffer]:
    """The announced prices on `product_ids` that start within `days`, the earliest first."""
    rows = session.execute(
        text(
            "select p.id, p.kind, p.promo_price, p.requires_loyalty, p.priority, p.raw_text, "
            "p.store_ids, lower(p.valid) as valid_from, upper(p.valid) as valid_to, "
            "pt.chain_product_id, pz.zone_id, pc.price "
            "from promotion p "
            "join promotion_target pt on pt.promotion_id = p.id "
            "join promotion_zone pz on pz.promotion_id = p.id "
            "join price_current pc on pc.chain_product_id = pt.chain_product_id "
            "and pc.zone_id = pz.zone_id "
            # A promotion might beat the restored regular price but not today's discount.
            "where p.kind in ('promo_price', 'loyalty_price') "
            "and (not p.applied_in_price or (p.source = 'web' and p.kind = 'promo_price' "
            "and p.promo_price = pc.price and p.reference_price > pc.price)) "
            "and lower(p.valid) > :today and lower(p.valid) <= :horizon "
            "and pt.chain_product_id = any(cast(:products as bigint[])) "
            "and pz.zone_id = any(cast(:zones as bigint[])) "
            "order by lower(p.valid), p.id"
        ),
        {
            "today": today,
            "horizon": today + timedelta(days=min(days, (date.max - today).days)),
            "products": sorted(set(product_ids)),
            "zones": sorted(set(zone_ids)),
        },
    ).mappings()
    return [
        ComingOffer(
            promotion=Promotion(
                promotion_id=row["id"],
                kind=PromotionKind(row["kind"]),
                targets=(Target(TargetKind.PRODUCT, row["chain_product_id"]),),
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                promo_price=row["promo_price"],
                requires_loyalty=row["requires_loyalty"],
                priority=row["priority"],
                zone_ids=frozenset({row["zone_id"]}),
            ),
            zone_id=row["zone_id"],
            product_id=row["chain_product_id"],
            price_today=row["price"],
            label=row["raw_text"],
            store_ids=(
                frozenset(int(store) for store in row["store_ids"])
                if row["store_ids"] is not None
                else None
            ),
        )
        for row in rows
    ]
