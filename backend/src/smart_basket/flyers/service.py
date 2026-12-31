"""Keep the flyer offers of Carrefour and Alcampo current: list, scope, read, match, promote.

Run daily after the catalog crawl (the matcher compares flyer prices with fresh shelf prices).
Each step keeps what it decided before: a flyer's scope is decided once, a page is read again
only when its picture changes, an offer is matched again only when its reading changes. The
promotions of a flyer are rebuilt from the stored decisions on every run, so a shelf price
that drops below the flyer price ends that offer at once.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_entry import ENTRY_VERSION, EntryAgent, EntryItem, load_index
from smart_basket.config import Settings
from smart_basket.db import session_scope
from smart_basket.flyers.matcher import (
    MATCHER_VERSION,
    Choice,
    ShopProduct,
    brand_in_name,
    candidates,
    choose,
    parse_sizes,
    shop_products,
)
from smart_basket.flyers.radarsuper import FlyerRef, RadarSuperFlyers
from smart_basket.flyers.reader import (
    READER_VERSION,
    SCOPE_VERSION,
    STORE_FORMATS,
    FlyerOffer,
    Terms,
    center_covers,
    promotion_terms,
    read_page,
    read_scope,
    saved_for_later,
    scope_centers,
    town_listed,
)
from smart_basket.flyers.twins import (
    Twin,
    canonical_variety_name,
    choose_twins,
    groups,
    offer_measure,
    twins_from_rows,
    wants_twin,
)
from smart_basket.ingestion.http import Fetcher
from smart_basket.ingestion.quality import extract_dietary_tags
from smart_basket.ingestion.sizes import product_measures
from smart_basket.ingestion.store import FLYER_SKU
from smart_basket.llm.answer_book import AnswerBook
from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.claude import claude_client
from smart_basket.llm.openai import openai_provider
from smart_basket.llm.usage import install_db_usage_sink
from smart_basket.stores.places import fold_words

log = logging.getLogger(__name__)

SOURCE = "radarsuper"
#: A flyer that starts within this many days is read ahead, so its offers are there on day one.
LOOKAHEAD_DAYS = 7
#: Flyers that ended this many days ago are deleted with their promotions.
KEEP_ENDED_DAYS = 30
SKIPPED_MECHANICS = frozenset({"card_accumulate", "other"})
#: «El kg», «, el kilo», «el litro»: the basis of a price by weight, not a size.
_PER_KILO = re.compile(r"[,.;]?\s*\bel\s+(?:kg|kilo|l|litro)\b\.?", re.IGNORECASE)
#: A note after a size that ties it to a price per kilo or to a footnote: «(kg 9,92€)», «(1)».
_SIZE_NOTE = re.compile(r"\s*\((?:\d|kg\b|l\b|litro|kilo)[^)]*\)", re.IGNORECASE)
#: A Christmas hamper, a gift case or a toiletry bag: one price for a set no list asks for.
GIFT_SET = re.compile(
    r"^\s*(?:lote|cesta|estuche|neceser|ba[uú]l)\b|^\s*estrella\s+\d|\(lote\b", re.IGNORECASE
)

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class FlyerSummary:
    flyers: int = 0
    applying: int = 0
    pages_read: int = 0
    pages_kept: int = 0
    offers_matched: int = 0
    offers_unmatched: int = 0
    offers_skipped: int = 0
    offers_kept: int = 0
    promotions: int = 0
    #: Products added to the chain from offers only other chains' products carry.
    flyer_products: int = 0
    #: Offers no chain sells online that the catalog entry agent placed (decision 0034).
    offers_entered: int = 0
    removed: int = 0
    errors: list[str] = field(default_factory=list)

    def message(self) -> str:
        return (
            f"{self.flyers} flyers ({self.applying} for these stores), pages read "
            f"{self.pages_read} (kept {self.pages_kept}), offers matched {self.offers_matched}, "
            f"unmatched {self.offers_unmatched}, entered {self.offers_entered}, skipped "
            f"{self.offers_skipped} (kept "
            f"{self.offers_kept}), promotions {self.promotions}, flyer products "
            f"{self.flyer_products}, old flyers removed "
            f"{self.removed}, errors {len(self.errors)}"
        )


@dataclass(frozen=True, slots=True)
class ShopStore:
    id: int
    zone_id: int
    format_class: str
    municipality: str | None
    address: str | None = None


@dataclass(frozen=True, slots=True)
class ChainScope:
    code: str
    chain_id: int
    stores: tuple[ShopStore, ...]

    @property
    def zone_ids(self) -> tuple[int, ...]:
        return tuple(sorted({store.zone_id for store in self.stores}))


@dataclass(frozen=True, slots=True)
class StoredFlyer:
    """A flyer as stored: `applies` is the flyer's own judgement (a grocery flyer valid in
    this country), `store_ids` the stores of ours it covers."""

    id: int
    applies: bool | None
    store_formats: tuple[str, ...]
    centers: tuple[str, ...]
    centers_rule: str | None
    valid_from: date
    valid_until: date
    store_ids: tuple[int, ...] = ()
    #: The flyer says the card's discounts are saved as balance, not taken off at the till.
    card_accumulates: bool = False
    #: The model and prompt version that decided the scope.
    scoped_by: str | None = None
    #: An unread page may contain a card's deferred-credit conditions.
    pages_complete: bool = True


def stores_for(flyer: StoredFlyer, stores: Sequence[ShopStore]) -> tuple[int, ...]:
    """The stores a flyer covers: of its formats and, when it lists centers, among (or not
    among) them, by town and, when a center names streets, by street.

    A store of unknown town or street is left out of a flyer whose list needs it: its offers
    might not be there.
    """
    found = []
    for store in stores:
        if store.format_class not in flyer.store_formats:
            continue
        listed = any(
            center_covers(center, store.municipality, store.address) for center in flyer.centers
        )
        if flyer.centers_rule == "only" and not listed:
            continue
        if flyer.centers_rule == "except" and (
            store.municipality is None
            or listed
            or (store.address is None and town_listed(store.municipality, flyer.centers))
        ):
            continue
        found.append(store.id)
    return tuple(sorted(found))


def _chain_scope(session: Session, code: str) -> ChainScope | None:
    chain_id = session.execute(
        text("select id from chain where code = :code"), {"code": code}
    ).scalar_one_or_none()
    if chain_id is None:
        return None
    rows = session.execute(
        text(
            "select id, zone_id, store_format_class(format) as format_class, municipality, "
            "address from store where chain_id = :chain and is_active order by id"
        ),
        {"chain": chain_id},
    ).all()
    return ChainScope(
        code=code,
        chain_id=int(chain_id),
        stores=tuple(
            ShopStore(
                int(row.id), int(row.zone_id), str(row.format_class), row.municipality, row.address
            )
            for row in rows
        ),
    )


def mend_choices(session: Session, flyer_id: int) -> int:
    """Kept decisions whose canonical changed since: they follow a merge, and those of a deleted
    canonical are dropped, so the entry agent places the offer again. Returns the offers changed.

    A decision outlives the catalog it was taken in, and one that names a missing canonical would
    take the whole flyer down when its product is written.
    """
    rows = session.execute(
        text(
            "select id, choices from flyer_offer where flyer_id = :id and exists ("
            "select 1 from jsonb_array_elements(choices) c left join canonical_product k "
            "on k.id = (c->>'canonical_id')::bigint where c ? 'canonical_id' "
            "and (k.id is null or k.merged_into is not null))"
        ),
        {"id": flyer_id},
    ).all()
    for row in rows:
        choices = []
        for choice in row.choices:
            if "canonical_id" in choice:
                kept = _surviving(session, int(choice["canonical_id"]))
                if kept is None:
                    continue
                choice = {**choice, "canonical_id": kept}
            choices.append(choice)
        session.execute(
            text(
                "update flyer_offer set choices = cast(:choices as jsonb), status = case "
                "when :kept then status else 'unmatched' end, note = case when :kept then note "
                "else replace(note, 'entry v', 'canonical gone, was entered by v') end "
                "where id = :id"
            ),
            {"choices": json.dumps(choices), "kept": bool(choices), "id": row.id},
        )
    return len(rows)


def _surviving(session: Session, canonical_id: int) -> int | None:
    """The canonical a merged one ended in, itself when it was not merged, None when deleted."""
    seen: set[int] = set()
    while canonical_id not in seen:
        seen.add(canonical_id)
        row = session.execute(
            text("select merged_into from canonical_product where id = :id"), {"id": canonical_id}
        ).one_or_none()
        if row is None:
            return None
        if row.merged_into is None:
            return canonical_id
        canonical_id = int(row.merged_into)
    return None


def _upsert_flyer(session: Session, scope: ChainScope, ref: FlyerRef) -> StoredFlyer:
    row = session.execute(
        text(
            "insert into flyer (chain_id, source, slug, title, valid, pages) "
            "values (:chain, :source, :slug, :title, daterange(:v_from, :v_until, '[]'), :pages) "
            "on conflict (chain_id, source, slug) do update set title = excluded.title, "
            "applies = case when flyer.valid = excluded.valid and flyer.pages = excluded.pages "
            "then flyer.applies end, valid = excluded.valid, pages = excluded.pages "
            "returning id, applies, store_formats, centers, centers_rule, card_accumulates, "
            "scoped_by, "
            "lower(valid) as v_from, upper(valid) - 1 as v_until"
        ),
        {
            "chain": scope.chain_id,
            "source": SOURCE,
            "slug": ref.slug,
            "title": ref.title,
            "v_from": ref.valid_from,
            "v_until": ref.valid_until,
            "pages": ref.pages,
        },
    ).one()
    return StoredFlyer(
        id=int(row.id),
        applies=row.applies,
        store_formats=tuple(row.store_formats or ()),
        centers=tuple(row.centers or ()),
        centers_rule=row.centers_rule,
        valid_from=row.v_from,
        valid_until=row.v_until,
        card_accumulates=bool(row.card_accumulates),
        scoped_by=row.scoped_by,
    )


def _sha(picture: bytes) -> str:
    return hashlib.sha256(picture).hexdigest()


def _iso(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


_COUPON_REDEMPTION = re.compile(r"\bcup[oó]n\b.{0,60}(?:canje|pr[oó]xima compra)", re.I)


def _align_cover_year(readings: dict[int, dict[str, Any]], flyer: StoredFlyer, pages: int) -> None:
    """Resolve the inferred year on a New Year cover only with an exact dated back page."""
    if pages < 2 or flyer.valid_from.year == flyer.valid_until.year:
        return
    front, back = readings.get(1), readings.get(pages)
    if not front or not back:
        return
    for key, expected in (("valid_from", flyer.valid_from), ("valid_until", flyer.valid_until)):
        cover = _iso(front.get(key))
        if _iso(back.get(key)) != expected or cover is None:
            return
        bound = expected.year, expected.month, expected.day
        if (cover.year + 1, cover.month, cover.day) != bound:
            return
    # Keep the original reading in storage for later checks.
    readings[1] = {**front, "valid_from": back["valid_from"], "valid_until": back["valid_until"]}


def page_validity(reading: Mapping[str, Any], flyer: StoredFlyer) -> tuple[date, date] | None:
    """Missing dates inherit the flyer's bounds. A disjoint printed window never applies."""
    start = _iso(reading.get("valid_from")) or flyer.valid_from
    end = _iso(reading.get("valid_until")) or flyer.valid_until
    if start == flyer.valid_until + timedelta(days=1) and end >= start:
        # A coupon earned during this campaign can be redeemed only after it ends.
        texts = [reading.get("notes")]
        texts.extend(offer.get("label") for offer in reading.get("offers") or ())
        if any(_COUPON_REDEMPTION.search(label or "") for label in texts):
            return flyer.valid_from, flyer.valid_until
    start = max(start, flyer.valid_from)
    end = min(end, flyer.valid_until)
    if end < start:
        return None
    return start, end


def _current_offer(
    row: Any, readings: Mapping[int, Mapping[str, Any]], flyer: StoredFlyer, today: date
) -> tuple[date, date] | None:
    """A stored choice belongs to the exact offer read at this position, not its successor."""
    reading = readings.get(int(row.page))
    if reading is None:
        return None
    offers = reading.get("offers") or ()
    if not 0 <= row.position < len(offers) or offers[row.position] != row.offer:
        return None
    if not flyer.pages_complete and row.offer.get("requires_card"):
        return None
    valid = page_validity(reading, flyer)
    return valid if valid is not None and valid[1] >= today else None


def offer_label(terms: Terms, offer: FlyerOffer) -> str:
    """How the offer reads on a basket line: the printed mechanic, or one written from it."""
    printed = (offer.label or "").strip()
    match terms.kind:
        case "nxm":
            return printed or f"{terms.buy_n}x{terms.pay_m}"
        case "second_unit":
            return printed or f"{terms.buy_n or 2}ª unidad -{terms.percent:g}%"
        case "percent_off":
            return printed or f"-{terms.percent:g}%"
        case "loyalty_price":
            return (
                printed if offer.mechanic.startswith("card") and printed else "Precio con tarjeta"
            )
        case _:
            return "Precio de folleto"


def _load_products(session: Session, scope: ChainScope) -> list[ShopProduct]:
    if not scope.zone_ids:
        return []
    rows = (
        session.execute(
            text(
                "select p.id, p.name, p.base_quantity, p.base_unit, p.pack_count, "
                "min(pc.price) as price from chain_product p "
                "join price_current pc on pc.chain_product_id = p.id "
                "where p.chain_id = :chain and p.is_active and pc.zone_id in :zones "
                f"and p.chain_sku not like '{FLYER_SKU}%' "
                "group by p.id"
            ).bindparams(bindparam("zones", expanding=True)),
            {"chain": scope.chain_id, "zones": list(scope.zone_ids)},
        )
        .mappings()
        .all()
    )
    return shop_products(rows)


def _load_twins(session: Session, scope: ChainScope) -> list[Twin]:
    """The products on sale in a live canonical, with their lowest price: the other chains'
    are the twins, and the chain's own (`own`) let the model see an item the chain already
    sells under another name."""
    rows = (
        session.execute(
            text(
                "select p.id, c.code as chain, p.name, p.canonical_id, p.base_quantity, "
                "p.base_unit, p.pack_count, min(pc.price) as price, "
                "p.chain_id = :chain as own, k.name as canonical_name from chain_product p "
                "join chain c on c.id = p.chain_id "
                "join canonical_product k on k.id = p.canonical_id and k.merged_into is null "
                "join chain_product_zone z on z.chain_product_id = p.id and z.is_available "
                "join price_current pc on pc.chain_product_id = p.id and pc.zone_id = z.zone_id "
                "where p.is_active "
                f"and p.chain_sku not like '{FLYER_SKU}%' "
                "group by p.id, c.code, k.name"
            ),
            {"chain": scope.chain_id},
        )
        .mappings()
        .all()
    )
    return twins_from_rows(rows)


# These Carrefour Extra panels print one price and one size for both pictured
# alternatives. A cross-chain twin names only the first flavour in each pair.
_CARREFOUR_SHARED_RANGES = {
    ("Empanada cochinita pibil o carne al pastor Carrefour Extra", "160 g"): (
        "Cochinita pibil o carne al pastor"
    ),
    ("Chocolate blanco con galleta al cacao o coco y limón Carrefour Extra", "120 g"): (
        "Con galleta al cacao o coco y limón"
    ),
}


def flyer_product_name(
    offer: FlyerOffer, index: int, variety_name: str = "", *, single_choice: bool = False
) -> str:
    """The product as the flyer prints it: name, brand, variant and size, each once; an item
    priced by the kilo or litre ends «al peso» in place of «El kg». An offer of several
    varieties makes one product per variety, named by the twin model («Paté de perdiz
    Carrefour Extra»). A verified shared range with only one choice keeps its full title."""
    option = offer.options[index]
    if (
        single_choice
        and offer.brand == "Carrefour Extra"
        and offer.own_brand
        and offer.covers_range
        and len(offer.options) == 1
        and offer.size
        and option.variant
        and _CARREFOUR_SHARED_RANGES.get((offer.product, offer.size)) == option.variant
    ):
        variety_name = ""
    variant = None if variety_name else option.variant
    size = offer.size
    if size:
        # «Saquitos de marisco 150 g (1) o 200 g (2)», «130 g (kg 9,92€) / 75 g (kg 17,20€)»:
        # the sizes without the notes that tie them to a price per kilo.
        size = _SIZE_NOTE.sub("", size).strip() or None
    own = parse_sizes(option.variant)
    if own and size:
        # An option that prints its own size takes only that one of the offer's sizes.
        mine = [part for part in re.split(r"\s+(?:o|/)\s+", size) if parse_sizes(part) == own]
        size = mine[0] if mine else size
        if variant:
            size = None
    by_weight = offer.price_per in ("kg", "l")
    if by_weight and size:
        size = _PER_KILO.sub("", size).strip(" ,.;") or None
    parts = [variety_name or offer.product]
    for extra in (offer.brand, variant, size, "al peso" if by_weight else None):
        if not extra:
            continue
        known = set(fold_words(" ".join(parts)))
        words = extra.split()
        while words and set(fold_words(words[0])) <= known:
            # What the name already says is not printed again («Saquitos de marisco …»).
            words.pop(0)
        if words and not set(fold_words(" ".join(words))) <= known:
            parts.append(" ".join(words))
    return " ".join(part.strip() for part in parts if part and part.strip())


def _item_key(
    offer: FlyerOffer, choice: Mapping[str, Any], *, deferred: bool
) -> tuple[Any, ...] | None:
    """What makes two twin choices of one flyer the same product: the canonical, the size and
    the price (a cover and its section name one item in other words)."""
    index = int(choice.get("option") or 0)
    if not 0 <= index < len(offer.options):
        return None
    option = offer.options[index]
    price = offer.flyer_price(option, deferred=deferred)
    measure = offer_measure(offer, option)
    if price is None or measure is None:
        return None
    return (int(choice["canonical_id"]), price, measure.unit, measure.total)


class FlyerRefresher:
    """One refresh of the flyer offers; `client` is an Anthropic SDK client."""

    def __init__(
        self,
        session_factory: SessionFactory,
        settings: Settings,
        client: Any,
        source: RadarSuperFlyers,
        today: date,
        *,
        rescope: bool = False,
        rematch: bool = False,
    ) -> None:
        self._sessions = session_factory
        self._settings = settings
        self._client = client
        self._source = source
        self._today = today
        self._rescope = rescope
        self._rematch = rematch
        self._model = settings.flyer_model
        self._reader = f"{settings.flyer_model}+r{READER_VERSION}"
        self._matcher = f"{settings.flyer_model}+m{MATCHER_VERSION}"
        self._scoper = f"{settings.flyer_scope_model}+s{SCOPE_VERSION}"
        self._twins: dict[int, list[Twin]] = {}
        self._entry: EntryAgent | None = None
        self.summary = FlyerSummary()

    def _twins_for(self, scope: ChainScope) -> list[Twin]:
        if scope.chain_id not in self._twins:
            with self._sessions() as session:
                self._twins[scope.chain_id] = _load_twins(session, scope)
        return self._twins[scope.chain_id]

    # -- entry point ----------------------------------------------------------------------

    def run(self, chains: Sequence[str], only: str | None = None) -> FlyerSummary:
        with ThreadPoolExecutor(max_workers=max(1, self._settings.flyer_workers)) as pool:
            for code in chains:
                try:
                    self._chain(pool, code, only)
                except LLMQuotaError:
                    raise
                except Exception as exc:  # one chain's failure leaves the other's offers
                    log.exception("flyers of %s failed", code)
                    self.summary.errors.append(f"{code}: {exc}")
        with self._sessions() as session:
            self.summary.removed = int(
                session.execute(
                    text("delete from flyer where upper(valid) < :cutoff"),
                    {"cutoff": self._today - timedelta(days=KEEP_ENDED_DAYS)},
                ).rowcount
                or 0
            )
            sync_flyer_products(session, self._today)
        return self.summary

    def _chain(self, pool: ThreadPoolExecutor, code: str, only: str | None) -> None:
        with self._sessions() as session:
            scope = _chain_scope(session, code)
        if scope is None or not scope.zone_ids:
            self.summary.errors.append(f"{code}: no chain or no stores")
            return
        refs = self._source.index(code, self._settings.flyer_province, self._today)
        refs = [
            ref
            for ref in refs
            if ref.valid_until >= self._today
            and ref.valid_from <= self._today + timedelta(days=LOOKAHEAD_DAYS)
            and (only is None or ref.slug == only)
        ]
        with self._sessions() as session:
            products = _load_products(session, scope)
        for ref in refs:
            self.summary.flyers += 1
            try:
                self._flyer(pool, scope, ref, products)
            except LLMQuotaError:
                raise
            except Exception as exc:
                log.exception("flyer %s/%s failed", code, ref.slug)
                self.summary.errors.append(f"{code}/{ref.slug}: {exc}")

    # -- one flyer ------------------------------------------------------------------------

    def _flyer(
        self,
        pool: ThreadPoolExecutor,
        scope: ChainScope,
        ref: FlyerRef,
        products: Sequence[ShopProduct],
    ) -> None:
        with self._sessions() as session:
            flyer = _upsert_flyer(session, scope, ref)
        pictures: dict[int, tuple[str, bytes]] = {}
        if flyer.applies is None or flyer.scoped_by != self._scoper or self._rescope:
            flyer = self._decide_scope(scope, ref, flyer, pictures)
        store_ids = stores_for(flyer, scope.stores) if flyer.applies else ()
        flyer = replace(flyer, store_ids=store_ids)
        with self._sessions() as session:
            session.execute(
                text("update flyer set store_ids = :stores where id = :id"),
                {"stores": list(store_ids), "id": flyer.id},
            )
            if not store_ids:
                session.execute(
                    text("delete from promotion where flyer_id = :id"), {"id": flyer.id}
                )
                retire_flyer_products(session, flyer.id)
        if not store_ids:
            return
        self.summary.applying += 1
        readings = self._read_pages(pool, scope, ref, flyer, pictures)
        flyer = replace(flyer, pages_complete=len(readings) == ref.pages)
        with self._sessions() as session:
            mend_choices(session, flyer.id)
        self._match_offers(pool, scope, flyer, products, readings)
        self._enter_offers(scope, flyer, readings)
        self._promote(scope, flyer, products, readings)

    def _entry_agent(self) -> EntryAgent:
        if self._entry is None:
            with self._sessions() as session:
                index = load_index(session)
            answers = self._settings.catalog_entry_answers
            self._entry = EntryAgent(
                AnswerBook(answers) if answers is not None else self._client,
                index,
                model=self._settings.catalog_entry_model,
                escalation_model=self._settings.catalog_entry_escalation_model,
                effort=self._settings.catalog_entry_effort,
                workers=self._settings.catalog_entry_workers,
            )
        return self._entry

    def _card_accumulates(
        self, scope: ChainScope, flyer: StoredFlyer, readings: Mapping[int, Mapping[str, Any]]
    ) -> bool:
        # A legal note on any page may cover the whole flyer or the chain's card scheme.
        return (
            not flyer.pages_complete
            or scope.code in chains_setting(self._settings.flyer_card_balance_chains)
            or flyer.card_accumulates
            or any(bool(reading.get("card_accumulates")) for reading in readings.values())
        )

    def _enter_offers(
        self, scope: ChainScope, flyer: StoredFlyer, readings: Mapping[int, Mapping[str, Any]]
    ) -> None:
        """Offers whose item no chain sells online, placed in the catalog by the entry agent
        (decision 0034): in the canonical of the same item, or in a new one. Each offer is
        tried once per agent version; the product is then made like a twin's."""
        if not self._settings.catalog_entry_enabled:
            return
        marker = f"entry v{ENTRY_VERSION}:"
        with self._sessions() as session:
            rows = session.execute(
                text(
                    "select page, position, offer, note from flyer_offer where flyer_id = :id "
                    "and status = 'unmatched' order by page, position"
                ),
                {"id": flyer.id},
            ).all()
        accumulates = self._card_accumulates(scope, flyer, readings)
        items: list[EntryItem] = []
        for row in rows:
            if marker in (row.note or ""):
                continue
            if _current_offer(row, readings, flyer, self._today) is None:
                continue
            reading = readings[int(row.page)]
            offer = FlyerOffer.from_reading(row.offer)
            deferred = (accumulates and offer.requires_card) or saved_for_later(
                offer, reading.get("notes")
            )
            for index, option in enumerate(offer.options):
                price = offer.flyer_price(option, deferred=deferred)
                measure = offer_measure(offer, option)
                if price is None or measure is None:
                    continue
                items.append(
                    EntryItem(
                        chain=scope.code,
                        name=flyer_product_name(offer, index),
                        quantity=measure.quantity,
                        unit=measure.unit,
                        pack_count=measure.pack_count,
                        price=price,
                        flyer_ref=f"{flyer.id}:{row.page}:{row.position}:{index}",
                    )
                )
        if not items:
            return
        agent = self._entry_agent()
        placements = agent.decide_all(items)
        if isinstance(agent.client, AnswerBook):
            agent.client.write_missing(keep=True)
        # An offer one of whose options failed is tried again whole next time.
        failed = {
            tuple(int(part) for part in item.flyer_ref.split(":")[1:3])
            for item, placement in zip(items, placements, strict=True)
            if placement is None
        }
        picked: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
        notes: dict[tuple[int, int], list[str]] = defaultdict(list)
        with self._sessions() as session:
            for placement in placements:
                if placement is None:
                    continue  # a model error: tried again next time
                _flyer, page, position, index = (
                    int(part) for part in placement.item.flyer_ref.split(":")
                )
                if (page, position) in failed:
                    continue
                canonical_id = agent.place(session, placement)
                key = (page, position)
                if canonical_id:
                    picked[key].append(
                        {"canonical_id": canonical_id, "option": index, "twin_id": 0, "name": ""}
                    )
                outcome = placement.answer.summary() if placement.answer else "unplaced"
                notes[key].append(f"o{index} {outcome}: {placement.note}")
            for key, lines in notes.items():
                choices = picked.get(key, [])
                session.execute(
                    text(
                        "update flyer_offer set status = :status, "
                        "choices = cast(:choices as jsonb), "
                        "note = coalesce(note, '') || :note "
                        "where flyer_id = :id and page = :page and position = :position"
                    ),
                    {
                        "status": "matched" if choices else "unmatched",
                        "choices": json.dumps(choices),
                        "note": f" || {marker} " + " | ".join(lines),
                        "id": flyer.id,
                        "page": key[0],
                        "position": key[1],
                    },
                )
                if choices:
                    self.summary.offers_entered += 1
        self.summary.errors.extend(f"{scope.code} entry: {error}" for error in agent.summary.errors)
        agent.summary.errors.clear()

    def _picture(self, scope: ChainScope, ref: FlyerRef, number: int) -> tuple[str, bytes] | None:
        page = self._source.page(scope.code, ref.slug, number, self._today)
        if page.image_url is None:
            self.summary.errors.append(f"{scope.code}/{ref.slug} p{number}: no picture")
            return None
        return page.image_url, self._source.picture(page.image_url)

    def _decide_scope(
        self,
        scope: ChainScope,
        ref: FlyerRef,
        flyer: StoredFlyer,
        pictures: dict[int, tuple[str, bytes]],
    ) -> StoredFlyer:
        for number in sorted({1, ref.pages}):
            found = self._picture(scope, ref, number)
            if found is not None:
                pictures[number] = found
        if 1 not in pictures:
            return flyer
        last = pictures.get(ref.pages) if ref.pages > 1 else None
        towns = sorted({store.municipality for store in scope.stores if store.municipality})
        answer = read_scope(
            self._client,
            self._settings.flyer_scope_model,
            title=ref.title,
            cover=pictures[1][1],
            last=last[1] if last else None,
            towns=towns,
            effort=self._settings.flyer_scope_effort,
        )
        # A flyer that names no format is for every store of the chain.
        formats = tuple(sorted(set(answer.get("formats") or ()) & set(STORE_FORMATS)))
        formats = formats or STORE_FORMATS
        centers = tuple(scope_centers(answer))
        added = len(centers) - len([c for c in answer.get("centers") or () if str(c).strip()])
        if added:
            log.warning(
                "flyer %s/%s: %s of our towns found only when asked one by one",
                scope.code,
                ref.slug,
                added,
            )
        rule = answer.get("centers_rule") if centers else None
        rule = rule if rule in ("only", "except") else None
        if centers and rule is None:
            rule = "only"
        applies = bool(answer.get("grocery")) and (bool(answer.get("region_ok")) or bool(rule))
        accumulates = bool(answer.get("card_accumulates"))
        note = str(answer.get("reason") or "")
        with self._sessions() as session:
            session.execute(
                text(
                    "update flyer set applies = :applies, store_formats = :formats, "
                    "centers = :centers, centers_rule = :rule, card_accumulates = :accumulates, "
                    "scope_note = :note, scoped_by = :scoper where id = :id"
                ),
                {
                    "applies": applies,
                    "formats": list(formats),
                    "centers": list(centers),
                    "rule": rule,
                    "accumulates": accumulates,
                    "note": note,
                    "scoper": self._scoper,
                    "id": flyer.id,
                },
            )
        log.info(
            "flyer %s/%s applies=%s formats=%s towns=%s %s: %s",
            scope.code,
            ref.slug,
            applies,
            formats,
            rule,
            len(centers),
            note,
        )
        return replace(
            flyer,
            applies=applies,
            store_formats=formats,
            centers=centers,
            centers_rule=rule,
            card_accumulates=accumulates,
            scoped_by=self._scoper,
        )

    def _read_pages(
        self,
        pool: ThreadPoolExecutor,
        scope: ChainScope,
        ref: FlyerRef,
        flyer: StoredFlyer,
        pictures: dict[int, tuple[str, bytes]],
    ) -> dict[int, dict[str, Any]]:
        """Only pages confirmed by a current picture may feed matching and publication."""
        readings: dict[int, dict[str, Any]] = {}
        with self._sessions() as session:
            known = {
                int(row.page): row
                for row in session.execute(
                    text(
                        "select page, image_sha256, image_url, model, reading "
                        "from flyer_page where flyer_id = :id"
                    ),
                    {"id": flyer.id},
                )
            }
        pending: dict[int, tuple[str, str, Future[dict[str, Any]]]] = {}
        for number in range(1, ref.pages + 1):
            found = pictures.pop(number, None) or self._picture(scope, ref, number)
            if found is None:
                continue
            url, picture = found
            sha = _sha(picture)
            cached = known.get(number)
            if cached and cached.image_sha256 == sha and cached.model == self._reader:
                readings[number] = cached.reading
                if cached.image_url != url:
                    with self._sessions() as session:
                        session.execute(
                            text(
                                "update flyer_page set image_url = :url "
                                "where flyer_id = :id and page = :page"
                            ),
                            {"url": url, "id": flyer.id, "page": number},
                        )
                self.summary.pages_kept += 1
                continue
            future = pool.submit(
                read_page,
                self._client,
                self._model,
                picture,
                year=self._today.year,
                effort=self._settings.flyer_read_effort,
            )
            pending[number] = (url, sha, future)
        for number, (url, sha, future) in sorted(pending.items()):
            try:
                reading = future.result()
            except LLMQuotaError:
                raise
            except LLMError as exc:
                self.summary.errors.append(f"{scope.code}/{ref.slug} p{number}: {exc}")
                continue
            with self._sessions() as session:
                session.execute(
                    text(
                        "insert into flyer_page (flyer_id, page, image_url, image_sha256, "
                        "model, reading) values (:flyer, :page, :url, :sha, :model, "
                        "cast(:reading as jsonb)) on conflict (flyer_id, page) do update set "
                        "image_url = excluded.image_url, "
                        "image_sha256 = excluded.image_sha256, model = excluded.model, "
                        "reading = excluded.reading, read_at = now()"
                    ),
                    {
                        "flyer": flyer.id,
                        "page": number,
                        "url": url,
                        "sha": sha,
                        "model": self._reader,
                        "reading": json.dumps(reading, ensure_ascii=False),
                    },
                )
            readings[number] = reading
            self.summary.pages_read += 1
        _align_cover_year(readings, flyer, ref.pages)
        return dict(sorted(readings.items()))

    def _match_offers(
        self,
        pool: ThreadPoolExecutor,
        scope: ChainScope,
        flyer: StoredFlyer,
        products: Sequence[ShopProduct],
        readings: Mapping[int, Mapping[str, Any]],
    ) -> None:
        with self._sessions() as session:
            decided = {
                (int(row.page), int(row.position)): (row.offer, row.matcher)
                for row in session.execute(
                    text(
                        "select page, position, offer, matcher from flyer_offer "
                        "where flyer_id = :id"
                    ),
                    {"id": flyer.id},
                )
            }
        pending: list[tuple[int, int, dict[str, Any], Future[Any] | None, str, str]] = []
        current: set[tuple[int, int]] = set()
        for page, reading in readings.items():
            valid = page_validity(reading, flyer)
            expired = valid is None or valid[1] < self._today
            for position, raw in enumerate(reading.get("offers") or ()):
                key = (page, position)
                current.add(key)
                if expired or (not self._rematch and decided.get(key) == (raw, self._matcher)):
                    # A page whose dates are over makes nothing, so it is not matched again.
                    self.summary.offers_kept += 1
                    continue
                offer = FlyerOffer.from_reading(raw)
                status, note, future = self._submit(pool, scope, offer, products)
                pending.append((key[0], position, raw, future, status, note))
        # A failed read is not proof that the page lost its decisions. They can be
        # reused if a later capture confirms the exact same offer.
        stale = {key for key in decided if key[0] in readings} - current
        resolved: list[tuple[int, int, dict[str, Any], str, str, list[dict[str, int]]]] = []
        for page_number, position, raw, future, status, note in pending:
            choices: list[Choice] = []
            if future is not None:
                try:
                    choices, rejected, reason = future.result()
                except LLMQuotaError:
                    raise
                except LLMError as exc:
                    self.summary.errors.append(f"{scope.code} offer p{page_number}: {exc}")
                    continue
                status = "matched" if choices else "unmatched"
                note = reason + (f" | rejected: {'; '.join(rejected)}" if rejected else "")
            picked = [
                {"product_id": choice.product.id, "option": choice.index} for choice in choices
            ]
            resolved.append((page_number, position, raw, status, note, picked))
        resolved = self._find_twins(pool, scope, products, resolved)
        for page_number, position, raw, status, note, picked in resolved:
            if status == "matched":
                self.summary.offers_matched += 1
            elif status == "unmatched":
                self.summary.offers_unmatched += 1
            else:
                self.summary.offers_skipped += 1
            with self._sessions() as session:
                session.execute(
                    text(
                        "insert into flyer_offer (flyer_id, page, position, offer, status, "
                        "matcher, choices, note) values (:flyer, :page, :position, "
                        "cast(:offer as jsonb), :status, :matcher, cast(:choices as jsonb), "
                        ":note) on conflict (flyer_id, page, position) do update set offer = "
                        "excluded.offer, status = excluded.status, matcher = excluded.matcher, "
                        "choices = excluded.choices, note = excluded.note, decided_at = now()"
                    ),
                    {
                        "flyer": flyer.id,
                        "page": page_number,
                        "position": position,
                        "offer": json.dumps(raw, ensure_ascii=False),
                        "status": status,
                        "matcher": self._matcher,
                        "choices": json.dumps(picked),
                        "note": note,
                    },
                )
        if stale:
            with self._sessions() as session:
                for page_number, position in stale:
                    session.execute(
                        text(
                            "delete from flyer_offer where flyer_id = :flyer and page = :page "
                            "and position = :position"
                        ),
                        {"flyer": flyer.id, "page": page_number, "position": position},
                    )

    def _find_twins(
        self,
        pool: ThreadPoolExecutor,
        scope: ChainScope,
        products: Sequence[ShopProduct],
        resolved: list[tuple[int, int, dict[str, Any], str, str, list[dict[str, int]]]],
    ) -> list[tuple[int, int, dict[str, Any], str, str, list[dict[str, int]]]]:
        """Offers no product of the chain carries, matched to the same item in other chains.

        An item priced by the unit with its size printed, or a fresh one by the kilo. The
        chain's own products in each canonical are shown too: one the matcher missed under
        another name is named as the item, and takes the offer.
        """
        futures: dict[int, Future[Any]] = {}
        sold = {product.id for product in products}
        twins = [twin for twin in self._twins_for(scope) if not twin.own or twin.id in sold]
        for at, (_page, _position, raw, status, _note, _picked) in enumerate(resolved):
            if status != "unmatched":
                continue
            offer = FlyerOffer.from_reading(raw)
            if not wants_twin(offer):
                continue
            found = groups(offer, twins)
            if not found:
                continue
            futures[at] = pool.submit(
                choose_twins,
                self._client,
                self._model,
                offer,
                found,
                effort=self._settings.flyer_match_effort,
            )
        out = list(resolved)
        for at, future in futures.items():
            page_number, position, raw, status, note, picked = out[at]
            try:
                chosen, rejected, reason = future.result()
            except LLMQuotaError:
                raise
            except LLMError as exc:
                self.summary.errors.append(f"{scope.code} twin p{page_number}: {exc}")
                continue
            twin_note = "twins: " + reason
            if rejected:
                twin_note += f" | rejected: {'; '.join(rejected)}"
            if chosen:
                status = "matched"
                picked = [
                    # An item the chain sells under another name takes the offer itself.
                    {"product_id": c.own_product_id, "option": c.index}
                    if c.own_product_id
                    else {
                        "canonical_id": c.canonical_id,
                        "option": c.index,
                        "twin_id": c.twin_id,
                        "name": c.name,
                    }
                    for c in chosen
                ]
            out[at] = (page_number, position, raw, status, f"{note} || {twin_note}", picked)
        return out

    def _submit(
        self,
        pool: ThreadPoolExecutor,
        scope: ChainScope,
        offer: FlyerOffer,
        products: Sequence[ShopProduct],
    ) -> tuple[str, str, Future[Any] | None]:
        if offer.mechanic in SKIPPED_MECHANICS:
            return "skipped", f"mechanic {offer.mechanic} is not a price", None
        if GIFT_SET.search(offer.product):
            return "skipped", "a gift set, not an item of a shopping list", None
        if not offer.options or all(offer.single_price(o) is None for o in offer.options):
            return "skipped", "no price printed", None
        if (
            offer.brand
            and not offer.own_brand
            and not any(brand_in_name(offer.brand, product.name) for product in products)
        ):
            return "unmatched", "no product of the brand online", None
        found = candidates(offer, scope.code, products)
        future = pool.submit(
            choose,
            self._client,
            self._model,
            scope.code,
            offer,
            found,
            effort=self._settings.flyer_match_effort,
        )
        return "unmatched", "", future

    def _promote(
        self,
        scope: ChainScope,
        flyer: StoredFlyer,
        products: Sequence[ShopProduct],
        readings: Mapping[int, Mapping[str, Any]],
    ) -> None:
        by_id = {product.id: product for product in products}
        with self._sessions() as session:
            session.execute(text("delete from promotion where flyer_id = :id"), {"id": flyer.id})
            accumulates = self._card_accumulates(scope, flyer, readings)
            rows = session.execute(
                text(
                    "select page, position, offer, choices from flyer_offer "
                    "where flyer_id = :id and status = 'matched' order by page, position"
                ),
                {"id": flyer.id},
            ).all()
            # An item printed on several pages (a cover and its section) is one product,
            # on sale from the first of their dates to the last.
            # The variety's own name wins over the printed list of them.
            spans: dict[tuple[Any, ...], tuple[date, date]] = {}
            chosen: dict[tuple[Any, ...], tuple[tuple[int, int, int], bool]] = {}
            active = []
            for row in rows:
                valid = _current_offer(row, readings, flyer, self._today)
                if valid is None:
                    continue
                v_from, v_until = valid
                reading = readings[int(row.page)]
                offer = FlyerOffer.from_reading(row.offer)
                saved = saved_for_later(offer, reading.get("notes"))
                deferred = (accumulates and offer.requires_card) or saved
                active.append((row, offer, v_from, v_until, saved, deferred))
                for choice in row.choices:
                    if "canonical_id" in choice and (
                        key := _item_key(offer, choice, deferred=deferred)
                    ):
                        start, end = spans.get(key, (v_from, v_until))
                        spans[key] = (min(start, v_from), max(end, v_until))
                        at = (int(row.page), int(row.position), int(choice["canonical_id"]))
                        has_name = bool(choice.get("name"))
                        if key not in chosen or (has_name and not chosen[key][1]):
                            chosen[key] = (at, has_name)
            made: set[int] = set()
            done: set[tuple[Any, ...]] = set()
            for row, offer, v_from, v_until, saved, deferred in active:
                for choice in row.choices:
                    index = int(choice.get("option") or 0)
                    if not 0 <= index < len(offer.options):
                        continue
                    if "canonical_id" in choice:
                        key = _item_key(offer, choice, deferred=deferred)
                        if key is None or key in done:
                            continue
                        at = (int(row.page), int(row.position), int(choice["canonical_id"]))
                        if chosen[key][0] != at:
                            continue
                        done.add(key)
                        made_id = self._flyer_product(
                            session,
                            scope,
                            flyer,
                            row,
                            offer,
                            choice,
                            spans[key],
                            accumulates,
                            saved,
                        )
                        if made_id is not None:
                            made.add(made_id)
                        continue
                    product = by_id.get(int(choice["product_id"]))
                    if product is None:
                        continue
                    for terms in promotion_terms(
                        offer,
                        offer.options[index],
                        shelf_price=product.price,
                        measure_quantity=product.measure_quantity(),
                        card_accumulates=accumulates,
                        saved_later=saved,
                    ):
                        self._insert_promotion(
                            session, scope, flyer, row.page, product, offer, terms, v_from, v_until
                        )
            retire_flyer_products(session, flyer.id, keep=made)

    def _flyer_product(
        self,
        session: Session,
        scope: ChainScope,
        flyer: StoredFlyer,
        row: Any,
        offer: FlyerOffer,
        choice: Mapping[str, Any],
        valid: tuple[date, date],
        accumulates: bool,
        saved: bool,
    ) -> int | None:
        """The chain's product made from an offer whose item other chains sell (decision
        0033): priced as printed, on sale only in the flyer's stores and on its page's dates,
        with the offer's multi-buy or card terms as its promotions."""
        canonical_id = int(choice["canonical_id"])
        index = int(choice.get("option") or 0)
        option = offer.options[index]
        price = offer.flyer_price(option, deferred=saved or (accumulates and offer.requires_card))
        measure = offer_measure(offer, option)
        zones = sorted({s.zone_id for s in scope.stores if s.id in flyer.store_ids})
        if price is None or measure is None or not zones:
            return None
        v_from, v_until = valid
        variety = str(choice.get("name") or "")
        if not variety:
            canonical_name = session.execute(
                text("select name from canonical_product where id = :id"), {"id": canonical_id}
            ).scalar_one_or_none()
            variety = canonical_variety_name(offer, option, str(canonical_name or ""))
        name = flyer_product_name(
            offer,
            index,
            variety,
            single_choice=scope.code == "carrefour" and len(row.choices) == 1,
        )
        quantity = measure.quantity
        measures = product_measures(quantity, measure.unit, measure.pack_count, name)
        # The SKU encodes the printed choice. Replaying that same choice refreshes its
        # price and availability, but must not reverse a later catalog decision.
        product_id = int(
            session.execute(
                text(
                    "insert into chain_product (chain_id, chain_sku, name, base_quantity, "
                    "base_unit, pack_count, dietary_tags, measures, canonical_id, match_method, "
                    "url, is_active) values (:chain, :sku, :name, :quantity, :unit, :pack, "
                    ":tags, cast(:measures as jsonb), :canonical, 'flyer', :url, true) "
                    "on conflict (chain_id, chain_sku) do update set name = excluded.name, "
                    "base_quantity = excluded.base_quantity, base_unit = excluded.base_unit, "
                    "pack_count = excluded.pack_count, dietary_tags = excluded.dietary_tags, "
                    # The new base size already is the printed size. A previous conversion
                    # must not bring its old count back during comparable-size sync.
                    "stated_quantity = null, stated_unit = null, stated_pack_count = null, "
                    "measures = excluded.measures, "
                    "canonical_id = coalesce(chain_product.canonical_id, excluded.canonical_id), "
                    "match_method = coalesce(chain_product.match_method, excluded.match_method), "
                    "url = excluded.url, is_active = true, "
                    "last_seen = now() returning id"
                ),
                {
                    "chain": scope.chain_id,
                    "sku": f"{FLYER_SKU}{flyer.id}:p{row.page}:{row.position}:{canonical_id}",
                    "name": name,
                    "quantity": quantity,
                    "unit": measure.unit,
                    "pack": measure.pack_count,
                    "tags": list(extract_dietary_tags(name)),
                    "measures": json.dumps({unit: str(value) for unit, value in measures.items()}),
                    "canonical": canonical_id,
                    "url": None,
                },
            ).scalar_one()
        )
        session.execute(
            text(
                "insert into product_match (chain_product_id, canonical_id, method) "
                "select :product, :canonical, 'flyer' where exists (select 1 from chain_product "
                "where id = :product and canonical_id = :canonical and match_method = 'flyer') "
                "and not exists (select 1 from "
                "product_match where chain_product_id = :product and canonical_id = :canonical)"
            ),
            {"product": product_id, "canonical": canonical_id},
        )
        session.execute(
            text(
                "insert into flyer_product (chain_product_id, flyer_id, page, position, valid, "
                "store_ids) values (:product, :flyer, :page, :position, "
                "daterange(:v_from, :v_until, '[]'), :stores) on conflict (chain_product_id) "
                "do update set flyer_id = excluded.flyer_id, page = excluded.page, "
                "position = excluded.position, valid = excluded.valid, "
                "store_ids = excluded.store_ids, decided_at = now()"
            ),
            {
                "product": product_id,
                "flyer": flyer.id,
                "page": row.page,
                "position": row.position,
                "v_from": v_from,
                "v_until": v_until,
                "stores": list(flyer.store_ids),
            },
        )
        on_sale = v_from <= self._today <= v_until
        per_unit = (price / measure.total).quantize(Decimal("0.0001"))
        for zone_id in zones:
            session.execute(
                text(
                    "insert into chain_product_zone (chain_product_id, zone_id, is_available) "
                    "values (:product, :zone, :on_sale) on conflict (chain_product_id, zone_id) "
                    "do update set is_available = excluded.is_available, last_seen = now()"
                ),
                {"product": product_id, "zone": zone_id, "on_sale": on_sale},
            )
            session.execute(
                text(
                    "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
                    "valid_from) values (:product, :zone, :price, :ppu, :v_from) "
                    "on conflict (chain_product_id, zone_id) do update set price = "
                    "excluded.price, price_per_unit = excluded.price_per_unit, "
                    "valid_from = excluded.valid_from, last_seen_at = now()"
                ),
                {
                    "product": product_id,
                    "zone": zone_id,
                    "price": price,
                    "ppu": per_unit,
                    "v_from": datetime.combine(
                        v_from, datetime.min.time(), tzinfo=ZoneInfo(self._settings.timezone)
                    ),
                },
            )
        shop = ShopProduct(product_id, name, price, quantity, measure.unit, measure.pack_count)
        for terms in promotion_terms(
            offer,
            option,
            shelf_price=price,
            measure_quantity=None if measure.unit == "ud" else measure.total,
            card_accumulates=accumulates,
            saved_later=saved,
        ):
            self._insert_promotion(
                session, scope, flyer, row.page, shop, offer, terms, v_from, v_until
            )
        self.summary.flyer_products += 1
        return product_id

    def _insert_promotion(
        self,
        session: Session,
        scope: ChainScope,
        flyer: StoredFlyer,
        page: int,
        product: ShopProduct,
        offer: FlyerOffer,
        terms: Terms,
        v_from: date,
        v_until: date,
    ) -> None:
        promotion_id = session.execute(
            text(
                "insert into promotion (chain_id, kind, promo_price, percent, buy_n, pay_m, "
                "reference_price, requires_loyalty, applied_in_price, valid, source, source_ref, "
                "raw_text, flyer_id, store_ids) values (:chain, :kind, :promo_price, "
                ":percent, :buy_n, :pay_m, :reference, :loyalty, false, "
                "daterange(:v_from, :v_until, '[]'), 'flyer', :ref, :label, :flyer, :stores) "
                "returning id"
            ),
            {
                "chain": scope.chain_id,
                "kind": terms.kind,
                "promo_price": terms.promo_price,
                "percent": terms.percent,
                "buy_n": terms.buy_n,
                "pay_m": terms.pay_m,
                "reference": product.price,
                "loyalty": terms.requires_loyalty,
                "v_from": v_from,
                "v_until": v_until,
                "ref": f"{SOURCE}:{scope.code}/{flyer.id}#p{page}",
                "label": offer_label(terms, offer),
                "flyer": flyer.id,
                "stores": list(flyer.store_ids),
            },
        ).scalar_one()
        session.execute(
            text(
                "insert into promotion_target (promotion_id, chain_product_id) "
                "values (:promotion, :product)"
            ),
            {"promotion": promotion_id, "product": product.id},
        )
        zones = sorted({s.zone_id for s in scope.stores if s.id in flyer.store_ids})
        for zone_id in zones:
            session.execute(
                text("insert into promotion_zone (promotion_id, zone_id) values (:p, :z)"),
                {"p": promotion_id, "z": zone_id},
            )
        self.summary.promotions += 1


def retire_flyer_products(session: Session, flyer_id: int, keep: Iterable[int] = ()) -> int:
    """Take off sale the products a flyer made that its offers no longer make."""
    kept = sorted(set(keep))
    gone = [
        int(product_id)
        for product_id in session.execute(
            text(
                "select chain_product_id from flyer_product where flyer_id = :flyer "
                "and not (chain_product_id = any(cast(:kept as bigint[])))"
            ),
            {"flyer": flyer_id, "kept": kept},
        ).scalars()
    ]
    if gone:
        session.execute(
            text(
                "update chain_product_zone set is_available = false "
                "where chain_product_id = any(cast(:gone as bigint[]))"
            ),
            {"gone": gone},
        )
        session.execute(
            text(
                "update chain_product set is_active = false where id = any(cast(:gone as bigint[]))"
            ),
            {"gone": gone},
        )
        session.execute(
            text("delete from flyer_product where chain_product_id = any(cast(:gone as bigint[]))"),
            {"gone": gone},
        )
    return len(gone)


def sync_flyer_products(session: Session, today: date) -> tuple[int, int]:
    """Put on sale the flyer products whose page starts `today` and take off those whose page
    has ended: (started, ended). Runs with the nightly offer expiry and after every refresh."""
    started = session.execute(
        text(
            "update chain_product_zone z set is_available = true from flyer_product fp "
            "join chain_product p on p.id = fp.chain_product_id "
            "where z.chain_product_id = fp.chain_product_id and p.is_active "
            "and fp.valid @> cast(:today as date) and not z.is_available"
        ),
        {"today": today},
    ).rowcount
    ended = session.execute(
        text(
            "update chain_product_zone z set is_available = false from flyer_product fp "
            "where z.chain_product_id = fp.chain_product_id "
            "and not fp.valid @> cast(:today as date) and z.is_available"
        ),
        {"today": today},
    ).rowcount
    return int(started or 0), int(ended or 0)


#: A flyer page with thinking can take a while to read; the agents' 30 s is too short.
TIMEOUT_SECONDS = 180.0


def run_refresh(
    settings: Settings,
    chains: Sequence[str],
    only: str | None = None,
    *,
    rescope: bool = False,
    rematch: bool = False,
) -> FlyerSummary:
    """One refresh against the live database and RadarSuper; raises `LLMQuotaError`."""
    if settings.llm_provider == "openai":
        client = openai_provider(settings, timeout=TIMEOUT_SECONDS)
    elif settings.anthropic_api_key:
        client = claude_client(settings.anthropic_api_key, TIMEOUT_SECONDS)
    else:
        raise LLMError("ANTHROPIC_API_KEY is not set")
    install_db_usage_sink()
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    source = RadarSuperFlyers(Fetcher(delay=settings.ingest_delay_seconds))
    try:
        refresher = FlyerRefresher(
            session_scope, settings, client, source, today, rescope=rescope, rematch=rematch
        )
        return refresher.run(chains, only)
    finally:
        source.close()


def chains_setting(value: str) -> list[str]:
    return [code.strip() for code in value.split(",") if code.strip()]


def describe(terms_list: Iterable[Terms]) -> str:
    return ", ".join(
        f"{t.kind}"
        + (f" {t.promo_price}" if t.promo_price is not None else "")
        + (f" {t.percent}%" if t.percent is not None else "")
        + (f" {t.buy_n}x{t.pay_m}" if t.pay_m else "")
        + (f" n={t.buy_n}" if t.kind == "second_unit" and t.buy_n else "")
        + (" card" if t.requires_loyalty else "")
        for t in terms_list
    )
