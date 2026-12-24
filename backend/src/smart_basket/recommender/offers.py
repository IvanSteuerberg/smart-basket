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

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.optimizer import Promotion, PromotionKind, Target, TargetKind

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

    def with_coming(self, coming: Iterable[ComingOffer]) -> Offers:
        """These offers and the announced ones, to plan for the day those have started."""
        by_zone = {zone: list(found) for zone, found in self.by_zone.items()}
        labels, store_ids = dict(self.labels), dict(self.store_ids)
        for offer in coming:
            by_zone.setdefault(offer.zone_id, []).append(offer.promotion)
            if offer.label:
                labels[offer.promotion.promotion_id] = offer.label
            if offer.store_ids is not None:
                store_ids[offer.promotion.promotion_id] = offer.store_ids
        return replace(
            self,
            by_zone={zone: tuple(found) for zone, found in by_zone.items()},
            labels=labels,
            store_ids=store_ids,
        )

    def changed_by(self, later: Offers, today: date, day: date) -> dict[int, set[int]]:
        """The products of each zone whose offers on `day`, read from `later`, are not today's."""
        changed: dict[int, set[int]] = {}
        for zone in self.by_zone.keys() | later.by_zone.keys():
            now = {p.promotion_id: p for p in self.by_zone.get(zone, ()) if p.is_valid_on(today)}
            then = {p.promotion_id: p for p in later.by_zone.get(zone, ()) if p.is_valid_on(day)}
            changed[zone] = {
                target.id
                for promotion_id in now.keys() ^ then.keys()
                for target in (now.get(promotion_id) or then[promotion_id]).targets
            }
        return changed

    def _in_store(self, promotion_id: int, store_id: int | None) -> bool:
        stores = self.store_ids.get(promotion_id)
        return stores is None or store_id is None or store_id in stores


NO_OFFERS = Offers()


def load_offers(
    session: Session,
    product_ids: Iterable[int],
    zone_ids: Iterable[int],
    today: date,
    loyalty_chains: Iterable[str] = (),
) -> Offers:
    """The offers valid `today` on `product_ids` in `zone_ids`, with the shopper's cards.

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
            "where not p.applied_in_price and p.kind in :kinds and p.valid @> :today "
            "and pt.chain_product_id = any(cast(:products as bigint[])) and pz.zone_id in :zones "
            "order by p.id"
        ).bindparams(
            bindparam("kinds", expanding=True),
            bindparam("zones", expanding=True),
        ),
        {"kinds": list(_KINDS), "today": today, "products": products, "zones": zones},
    ).mappings()
    by_zone: dict[int, list[Promotion]] = {}
    labels: dict[int, str] = {}
    store_ids: dict[int, frozenset[int]] = {}
    card_chains: dict[int, str] = {}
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
        if row["raw_text"]:
            labels[row["id"]] = row["raw_text"]
        if row["store_ids"] is not None:
            store_ids[row["id"]] = frozenset(int(store) for store in row["store_ids"])
        if row["requires_loyalty"]:
            card_chains[row["chain_id"]] = row["chain_code"]
    return Offers(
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
    #: The shelf price today, to leave out what the offer would not make cheaper.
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
            "where p.kind in ('promo_price', 'loyalty_price') and p.promo_price < pc.price "
            "and lower(p.valid) > :today and lower(p.valid) <= :horizon "
            "and pt.chain_product_id = any(cast(:products as bigint[])) "
            "and pz.zone_id = any(cast(:zones as bigint[])) "
            "order by lower(p.valid), p.id"
        ),
        {
            "today": today,
            "horizon": today + timedelta(days=days),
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


def offers_ending_before(
    session: Session, product_ids: Iterable[int], today: date, day: date
) -> set[int]:
    """The products whose shelf price `today` is an offer that is over by `day`."""
    return {
        int(product_id)
        for product_id in session.execute(
            text(
                "select distinct pt.chain_product_id from promotion p "
                "join promotion_target pt on pt.promotion_id = p.id "
                "where p.applied_in_price and upper(p.valid) <= :day "
                "and p.valid @> cast(:today as date) "
                "and pt.chain_product_id = any(cast(:products as bigint[]))"
            ),
            {"today": today, "day": day, "products": sorted(set(product_ids))},
        ).scalars()
    }
