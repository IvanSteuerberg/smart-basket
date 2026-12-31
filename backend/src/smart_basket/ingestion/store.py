"""Persistence shared by every chain adapter: runs, products and change-only prices (0006, 0007).

The chain and the zone come from the seed loader; the adapter only provides observations. The
price stays in `price_current` until the value or the verified delivery zone changes. The old
interval is then closed in `price_history`.

The run is bookkept across three transactions (open, persist, close) so a failure while
persisting still leaves an `ingest_run` row with a final status.
"""

import gzip
import hashlib
import json
import logging
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.ingestion.base import (
    CategoryObservation,
    ChainAdapter,
    CrawlResult,
    FinalStatus,
    ProductObservation,
    RawResponse,
    RunStatus,
    collect,
)
from smart_basket.ingestion.quality import (
    derived_price_per_unit,
    extract_dietary_tags,
    normalize_image_url,
    sanitize_unit_pricing,
)
from smart_basket.ingestion.sizes import (
    comparable_size,
    one_package,
    whole_pack_size,
)
from smart_basket.ingestion.verified_sizes import (
    observed_measures,
    verified_label,
    verified_name,
    verified_size,
)
from smart_basket.photos import listing_photo, placeholder
from smart_basket.price_quality import ECI_ZONE_CHECK_START

log = logging.getLogger("smart_basket.ingestion")

# A complete run that sees less than half of the available catalog is not trusted to close
# price intervals: the missing products were most likely a broken crawl, not a withdrawal.
MIN_SEEN_SHARE = 0.5

# A category that loses most of its products in one run points at a broken listing too (an ad
# banner once ended an Alimerka category after its first page), not at a withdrawal: its unseen
# products stay on sale for up to a week, until a run sees the category whole again. The run
# keeps its status: the rest of the catalog was read whole, and a season that really ends (the
# Christmas aisle in January) must not stop the run from serving as the next one's baseline.
MIN_CATEGORY_SEEN_SHARE = 0.5
MIN_CATEGORY_SIZE = 10
CATEGORY_HOLD = timedelta(days=7)

# A `running` row this old belongs to a process that died and will never close it.
ABANDONED_RUN_AFTER = timedelta(hours=6)

# Option B of decision 0006: a flyer staple not seen for this long stops being retained.
STAPLE_RETENTION_TTL = timedelta(days=21)
#: Offers end at midnight of the chains' own day.
TIMEZONE = "Europe/Madrid"
#: The `chain_sku` prefix of the products a flyer added to a chain (decision 0033): no crawl
#: sees them, so none takes them off sale; their flyer does.
FLYER_SKU = "flyer:"

# Private-label staples of the flyer chains (Lidl's own brands and a few shared names): only
# these are worth retaining once their flyer is gone, because the regular price is what the
# product will cost in every future flyer.
STAPLE_PRIVATE_LABEL_BRANDS = frozenset(
    {
        "milbona",
        "bellarom",
        "baresa",
        "alesto",
        "chef select",
        "kania",
        "combino",
        "formil",
        "cien",
        "w5",
        "solevita",
        "freeway",
        "crownfield",
        "campo largo",
        "nixe",
        "pikok",
        "gelatelli",
        "sondey",
        "trattoria alfredo",
        "marca guia",
        "marca guía",
        "eco+",
    }
)


def is_retendable_staple_name(name: str) -> bool:
    """Whether a flyer product is a private-label staple worth retaining (Option B, 0006).

    Seasonal and limited-edition items (`deluxe`, `artículo limitado`) are excluded: they never
    come back at their flyer price, so retaining them would freeze a stale offer forever.
    """
    low = name.casefold()
    if "deluxe" in low or "artículo limitado" in low or "articulo limitado" in low:
        return False
    return any(brand in low for brand in STAPLE_PRIVATE_LABEL_BRANDS)


class IngestSetupError(RuntimeError):
    """The chain or the zone is missing; the seed loader has to run first."""


@dataclass(frozen=True, slots=True)
class IngestSummary:
    """What one catalog run did, for the caller to log and for tests to assert."""

    chain_code: str
    zone_code: str
    run_id: int
    status: FinalStatus
    complete: bool
    products_seen: int
    prices_changed: int
    errors: tuple[dict[str, str], ...]


def ingest_catalog(
    adapter: ChainAdapter,
    zone_code: str,
    *,
    data_dir: Path,
    max_categories: int | None = None,
    now: datetime | None = None,
    database_url: str | None = None,
) -> IngestSummary:
    """Crawl one zone with `adapter` and persist the result, closing the `ingest_run`."""
    zone_kind = getattr(adapter, "zone_kind", "warehouse")
    retention_policy = getattr(adapter, "retention_policy", "live_sync")
    started_at = datetime.now(UTC)
    with session_scope(database_url) as session:
        chain_id = _lookup_chain(session, adapter.chain_code)
        zone_id = _lookup_zone(session, chain_id, adapter.chain_code, zone_code, zone_kind)
        run_id = _open_run(session, chain_id=chain_id, zone_id=zone_id, started_at=started_at)

    try:
        # Only a reader that needs to identify a repeated document opens old responses.
        read_archive = getattr(adapter, "read_archive", None)
        if read_archive is not None:
            with session_scope(database_url) as session:
                read_archive(_archived_runs(session, data_dir, chain_id, zone_id, run_id))
        result = collect(adapter, zone_code, max_categories=max_categories)
    except BaseException as exc:  # an interrupted crawl must still close the run
        _close_failed_run(
            database_url,
            run_id=run_id,
            products_seen=0,
            errors=[{"url": zone_code, "error": str(exc)}],
        )
        raise

    # ECI fragments share their earliest capture time, including those collected
    # directly by the worker. Other live catalogs use the end of the crawl.
    captured = (
        getattr(adapter, "captured_at", None) if adapter.chain_code == "elcorteingles" else None
    )
    observation_time = now or (captured if isinstance(captured, datetime) else datetime.now(UTC))
    try:
        with session_scope(database_url) as session:
            prices_changed, errors, status = _persist(
                session,
                run_id=run_id,
                chain_id=chain_id,
                zone_id=zone_id,
                chain_code=adapter.chain_code,
                zone_code=zone_code,
                result=result,
                data_dir=data_dir,
                observation_time=observation_time,
                retention_policy=retention_policy,
            )
    except BaseException as exc:  # an interrupted persistence must still close the run
        _close_failed_run(
            database_url,
            run_id=run_id,
            products_seen=len(result.products),
            errors=[{"url": zone_code, "error": f"persistence failed: {exc}"}],
        )
        raise

    _close_run(
        database_url,
        run_id=run_id,
        status=status,
        products_seen=len(result.products),
        prices_changed=prices_changed,
        errors=errors,
    )
    return IngestSummary(
        chain_code=adapter.chain_code,
        zone_code=zone_code,
        run_id=run_id,
        status=status,
        complete=result.complete and status == "succeeded",
        products_seen=len(result.products),
        prices_changed=prices_changed,
        errors=tuple(errors),
    )


def _close_failed_run(
    database_url: str | None,
    *,
    run_id: int,
    products_seen: int,
    errors: list[dict[str, str]],
) -> None:
    """Close a run as failed after an error without masking that original error."""
    try:
        _close_run(
            database_url,
            run_id=run_id,
            status="failed",
            products_seen=products_seen,
            prices_changed=0,
            errors=errors,
        )
    except Exception:
        log.exception("could not close run %s after a failure", run_id)


def log_ingest_summary(summary: IngestSummary) -> None:
    """One log line per run, shared by the CLI and the worker."""
    log.info(
        "catalog run %s for %s/%s: %s, %s products, %s price changes, %s errors",
        summary.run_id,
        summary.chain_code,
        summary.zone_code,
        summary.status,
        summary.products_seen,
        summary.prices_changed,
        len(summary.errors),
    )


#: How far a printed unit price may be from the price over the size: a share of it, or the
#: rounding to cents of a very small one.
UNIT_PRICE_TOLERANCE = Decimal("0.05")
UNIT_PRICE_ROUNDING = Decimal("0.01")


def _quality_checked(product: ProductObservation, *, chain_code: str = "") -> ProductObservation:
    """Apply the unit-price outlier guard before the observation is stored (A1).

    A corrupted size or unit price is re-derived from the multipack expression in the name
    when that expression is sane, and cleared otherwise, so no impossible `price_per_unit`
    ever reaches `price_current`. A pack with free units or extra content («30 + 30 uds»,
    «330+70 ml») is sized whole first: the price pays for all of it. A product left without a
    size is one package.
    """
    size = (product.base_quantity, product.base_unit, product.pack_count)
    whole = verified_size(chain_code, product) or whole_pack_size(product.name, size)
    if whole is not None and (
        whole != size or verified_label(chain_code, product) != product.packaging
    ):
        quantity, unit, pack_count = whole
        product = replace(
            product,
            name=verified_name(chain_code, product),
            packaging=verified_label(chain_code, product),
            base_quantity=quantity,
            base_unit=unit,
            pack_count=pack_count,
            price_per_unit=(product.price / (quantity * pack_count)).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            ),
        )
    elif whole is not None and (title := verified_name(chain_code, product)) != product.name:
        # A reviewed label may be the only discrepancy. Keep the published
        # unit price, subject to the same checks as any other unchanged size.
        product = replace(product, name=title)
    pricing = sanitize_unit_pricing(
        product.name,
        product.price,
        product.base_quantity,
        product.base_unit,
        product.pack_count,
        price_per_unit=product.price_per_unit,
        packaging=product.packaging,
    )
    if pricing.base_quantity is None or pricing.base_unit is None:
        quantity, unit, pack_count = one_package()
        return replace(
            product,
            base_quantity=quantity,
            base_unit=unit,
            pack_count=pack_count,
            price_per_unit=product.price,
        )
    # Some chains print the unit price per 100 ml, per package or over the drained weight: one
    # that contradicts the size kept gives way to the price over that size. One that agrees
    # stays, or its rounding would open a new price interval for every product.
    unit_price = pricing.price_per_unit
    derived = derived_price_per_unit(
        product.price, pricing.base_quantity, pricing.base_unit, pricing.pack_count
    )
    if (
        unit_price is not None
        and derived is not None
        and abs(unit_price - derived) > max(derived * UNIT_PRICE_TOLERANCE, UNIT_PRICE_ROUNDING)
    ):
        unit_price = derived
    if not pricing.repaired and unit_price == product.price_per_unit:
        return product
    return replace(
        product,
        base_quantity=pricing.base_quantity,
        base_unit=pricing.base_unit,
        pack_count=pricing.pack_count,
        price_per_unit=unit_price,
    )


def _lookup_chain(session: Session, chain_code: str) -> int:
    chain_id = session.execute(
        text("select id from chain where code = :code"), {"code": chain_code}
    ).scalar_one_or_none()
    if chain_id is None:
        raise IngestSetupError(f"chain '{chain_code}' not found; run `smart-basket-seed` first")
    return chain_id


def _lookup_zone(
    session: Session, chain_id: int, chain_code: str, zone_code: str, zone_kind: str
) -> int:
    zone_id = session.execute(
        text("select id from zone where chain_id = :chain and kind = :kind and code = :code"),
        {"chain": chain_id, "kind": zone_kind, "code": zone_code},
    ).scalar_one_or_none()
    if zone_id is None:
        raise IngestSetupError(
            f"{zone_kind} zone '{zone_code}' of chain '{chain_code}' not found; "
            "run `smart-basket-seed` first"
        )
    return zone_id


def _open_run(session: Session, *, chain_id: int, zone_id: int, started_at: datetime) -> int:
    """Mark abandoned runs failed, then insert the `running` row with its own transaction."""
    _close_abandoned_runs(session, chain_id=chain_id, zone_id=zone_id)
    return session.execute(
        text(
            "insert into ingest_run (chain_id, zone_id, kind, started_at, status) "
            "values (:chain, :zone, 'catalog', :started, 'running') returning id"
        ),
        {"chain": chain_id, "zone": zone_id, "started": started_at},
    ).scalar_one()


def _close_abandoned_runs(session: Session, *, chain_id: int, zone_id: int) -> None:
    """A run of the same chain and zone still `running` after six hours will never close itself."""
    session.execute(
        text(
            "update ingest_run set status = 'failed', "
            "finished_at = greatest(now(), started_at), "
            "errors = cast(:errors as jsonb) "
            "where chain_id = :chain and zone_id = :zone and status = 'running' "
            "and started_at < now() - :age"
        ),
        {
            "chain": chain_id,
            "zone": zone_id,
            "age": ABANDONED_RUN_AFTER,
            "errors": json.dumps([{"url": None, "error": "abandoned run"}]),
        },
    )


def _close_run(
    database_url: str | None,
    *,
    run_id: int,
    status: RunStatus,
    products_seen: int,
    prices_changed: int,
    errors: list[dict[str, str]],
) -> None:
    """Write the final status and commit it, whatever happened before."""
    with session_scope(database_url) as session:
        session.execute(
            text(
                "update ingest_run set status = :status, "
                "finished_at = greatest(now(), started_at), "
                "products_seen = :seen, prices_changed = :changed, "
                "errors = cast(:errors as jsonb) where id = :run"
            ),
            {
                "status": status,
                "seen": products_seen,
                "changed": prices_changed,
                "errors": json.dumps(errors, ensure_ascii=False),
                "run": run_id,
            },
        )


def _persist(
    session: Session,
    *,
    run_id: int,
    chain_id: int,
    zone_id: int,
    chain_code: str,
    zone_code: str,
    result: CrawlResult,
    data_dir: Path,
    observation_time: datetime,
    retention_policy: str = "live_sync",
) -> tuple[int, list[dict[str, str]], FinalStatus]:
    """Write the crawl in one transaction: prices changed, errors and the final status."""
    _lock_zone(session, zone_id)

    # A local ECI capture can reach the worker after a fresher live read. Reject
    # the whole replay under the zone lock, before even changing names or stock.
    eci_catalog = chain_code == "elcorteingles" and retention_policy == "live_sync"
    if eci_catalog and result.products:
        if not result.complete:
            error = "An incomplete ECI catalog cannot replace a delivery zone"
            return 0, [{"url": zone_code, "error": error}], "failed"
        already_seen = session.scalar(
            text(
                "select exists (select 1 from chain_product_zone z "
                "join chain_product p on p.id = z.chain_product_id "
                "where z.zone_id = :zone and z.last_seen >= :observed "
                "and p.chain_sku not like :flyer)"
            ),
            {"zone": zone_id, "observed": observation_time, "flyer": f"{FLYER_SKU}%"},
        )
        if already_seen:
            error = "An ECI catalog observation at this time or later already exists"
            return 0, [{"url": zone_code, "error": error}], "failed"

    # Before this date ECI served 28224 under the same database zone as León.
    verified_eci = eci_catalog and result.complete and observation_time >= ECI_ZONE_CHECK_START
    if verified_eci:
        previous = _available_count(
            session, chain_id=chain_id, zone_id=zone_id, exclude_flyers=True
        )
        if previous:
            # Match the global guard's denominator (previously available plus
            # additions), but check it before any product or price is changed.
            overlap = session.scalar(
                text(
                    "select count(*) from chain_product p join chain_product_zone z "
                    "on p.id = z.chain_product_id where z.zone_id = :zone "
                    "and p.chain_id = :chain and z.is_available and p.chain_sku = any(:skus)"
                ),
                {"zone": zone_id, "chain": chain_id, "skus": [p.sku for p in result.products]},
            )
            combined = previous + len(result.products) - (overlap or 0)
            if len(result.products) < combined * MIN_SEEN_SHARE:
                error = f"only {len(result.products)} of {combined} ECI products seen"
                return 0, [{"url": zone_code, "error": error}], "partial"
    _upsert_categories(session, chain_id, result.categories)
    category_ids = dict(
        session.execute(
            text("select code, id from chain_category where chain_id = :chain"),
            {"chain": chain_id},
        ).all()
    )
    prices_changed = 0
    # An absence cannot close an offer until the run's status says the catalog was read whole.
    windows_to_end: list[tuple[int, date]] = []
    for observed in result.products:
        product = _quality_checked(observed, chain_code=chain_code)
        product_id, converted = _upsert_product(
            session,
            chain_id=chain_id,
            chain_code=chain_code,
            zone_id=zone_id,
            product=product,
            category_id=category_ids.get(product.category_code),
            observation_time=observation_time,
        )
        if converted is not None:
            # Compared in the unit of its canonical: the unit price follows that size, or every
            # run would see the price per stated unit as a price change.
            product = replace(
                product, price_per_unit=derived_price_per_unit(product.price, *converted)
            )
        if not product.price_is_current:
            # Seen, but only with the last price the source knew: off sale here, price kept.
            _refresh_kept_unit_price(
                session, product_id=product_id, zone_id=zone_id, product=product
            )
            continue
        prices_changed += _update_price(
            session,
            product_id=product_id,
            zone_id=zone_id,
            product=product,
            run_id=run_id,
            observation_time=observation_time,
            verified_eci=verified_eci,
        )
        regular = web_offer_decision(product).reference_price
        if retention_policy == "controlled_staples":
            # A private-label staple keeps its regular price as the reference the retention and
            # the expiry go back to; any other flyer product only sells while its flyer lasts.
            staple = (
                regular is not None
                and not product.is_temporary
                and is_retendable_staple_name(product.name)
            )
            if product.is_temporary or product.regular_price is None:
                # An older reference must not revert a price that no longer travels with one.
                _delete_flyer_promotions(session, chain_id=chain_id, product_id=product_id)
            if staple or product.valid_until is not None:
                _record_price_window(
                    session,
                    chain_id=chain_id,
                    zone_id=zone_id,
                    product_id=product_id,
                    product=product,
                    reference_price=regular if staple else None,
                    source="flyer",
                    run_id=run_id,
                    observation_time=observation_time,
                )
            else:
                _delete_price_windows(session, product_id=product_id, zone_id=zone_id)
        else:
            offer = web_offer_decision(product)
            if offer.is_offer:
                # A web offer keeps its history: the same offer prolongs its window and a
                # different one ends the old window instead of deleting it, so the watcher sees
                # an ended offer rather than a spike. A temporary product without an end gets
                # no window.
                _record_web_price_window(
                    session,
                    chain_id=chain_id,
                    zone_id=zone_id,
                    product_id=product_id,
                    product=product,
                    reference_price=offer.reference_price,
                    run_id=run_id,
                    observation_time=observation_time,
                )
            else:
                windows_to_end.append((product_id, observation_time.date()))
        _replace_offers(
            session,
            chain_id=chain_id,
            zone_id=zone_id,
            product_id=product_id,
            product=product,
            run_id=run_id,
            observation_time=observation_time,
        )

    for raw in result.raw:
        _store_raw_response(
            session,
            run_id=run_id,
            chain_code=chain_code,
            raw=raw,
            data_dir=data_dir,
            observation_time=observation_time,
        )

    errors = [error.as_record() for error in result.errors]
    status = result.status
    if result.complete or (result.status == "succeeded" and not result.products):
        available = _available_count(
            session, chain_id=chain_id, zone_id=zone_id, exclude_flyers=verified_eci
        )
        if result.complete and retention_policy == "controlled_staples":
            # Weekly flyers rotate their products by design, so the seen-share cutoff does not
            # apply: unseen staples keep selling at their recorded reference price while the
            # 21-day TTL holds, and everything else is marked unavailable (Option B, 0006).
            prices_changed += _apply_controlled_staple_retention(
                session,
                chain_id=chain_id,
                zone_id=zone_id,
                run_id=run_id,
                observation_time=observation_time,
            )
        elif result.complete and len(result.products) >= available * MIN_SEEN_SHARE:
            held = _mark_unavailable(
                session,
                chain_id=chain_id,
                zone_id=zone_id,
                observation_time=observation_time,
                verified_eci=verified_eci,
            )
            for name, seen, total in held:
                errors.append(
                    {
                        "url": zone_code,
                        "error": (
                            f"category {name}: only {seen} of {total} available products seen; "
                            "its unseen products stay available for up to a week"
                        ),
                    }
                )
        elif available:
            errors.append(
                {
                    "url": zone_code,
                    "error": (
                        f"only {len(result.products)} of {available} available products seen; "
                        "kept every product as available"
                    ),
                }
            )
            status = "partial"
    if status == "succeeded":
        for product_id, observed_on in windows_to_end:
            _end_open_web_windows(
                session, product_id=product_id, zone_id=zone_id, observed_on=observed_on
            )
    return prices_changed, errors, status


def _lock_zone(session: Session, zone_id: int) -> None:
    """Serialize persistence per zone so two runs cannot close the same interval at once."""
    session.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"smart_basket.ingest:{zone_id}"},
    )


def _available_count(
    session: Session, *, chain_id: int, zone_id: int, exclude_flyers: bool = False
) -> int:
    return session.execute(
        text(
            "select count(*) from chain_product_zone z "
            "join chain_product p on p.id = z.chain_product_id "
            "where p.chain_id = :chain and z.zone_id = :zone and z.is_available "
            "and (not :exclude_flyers or p.chain_sku not like :flyer)"
        ),
        {
            "chain": chain_id,
            "zone": zone_id,
            "exclude_flyers": exclude_flyers,
            "flyer": f"{FLYER_SKU}%",
        },
    ).scalar_one()


def _upsert_categories(
    session: Session, chain_id: int, categories: tuple[CategoryObservation, ...]
) -> None:
    for category in categories:
        session.execute(
            text(
                "insert into chain_category (chain_id, code, name, parent_code) "
                "values (:chain, :code, :name, :parent) "
                "on conflict (chain_id, code) do update "
                "set name = excluded.name, parent_code = excluded.parent_code"
            ),
            {
                "chain": chain_id,
                "code": category.code,
                "name": category.name,
                "parent": category.parent_code,
            },
        )


#: The stored product is compared in another measure and still states the size observed now.
_STILL_CONVERTED = (
    "chain_product.stated_quantity is not null and "
    "(chain_product.stated_quantity, chain_product.stated_unit, chain_product.stated_pack_count)"
    " is not distinct from (excluded.base_quantity, excluded.base_unit, excluded.pack_count)"
)


def _upsert_product(
    session: Session,
    *,
    chain_id: int,
    chain_code: str,
    zone_id: int,
    product: ProductObservation,
    category_id: int | None,
    observation_time: datetime,
) -> tuple[int, tuple[Decimal, str, int] | None]:
    """Store the product; return its id and, when it differs from the observed one, its size.

    The observed size is the one the chain states. A product matched to a canonical compared in
    another unit is stored with its size in that unit when it states it, next to the stated
    size (decision 0029), and that comparable size is returned.
    """
    stated = (product.base_quantity, product.base_unit, product.pack_count)
    measures = observed_measures(chain_code, product)
    image = listing_photo(normalize_image_url(product.image_url))
    row = session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, packaging, url, image_url, "
            "base_quantity, base_unit, pack_count, measures, dietary_tags, chain_category_id, "
            "first_seen, "
            "last_seen, is_active) values (:chain, :sku, :name, :packaging, :url, :image_url, "
            ":quantity, :unit, :pack_count, cast(:measures as jsonb), :tags, :category, "
            ":now, :now, true) "
            "on conflict (chain_id, chain_sku) do update set name = excluded.name, "
            "packaging = excluded.packaging, url = excluded.url, "
            # ECI sometimes omits a public detail photo from the listing. Only keep
            # it for the same product page, label and pack, never a reused SKU.
            "image_url = case "
            # A local copy was checked against this exact pack. A retailer photo
            # takes precedence. A changed label or size invalidates the review.
            "when :missing_photo and chain_product.image_url ~ "
            "'^/api/photos/[a-f0-9]{2}/[a-f0-9]{32}[.]webp$' "
            "and chain_product.name = excluded.name "
            "and chain_product.packaging is not distinct from excluded.packaging "
            "and (coalesce(chain_product.stated_quantity, chain_product.base_quantity), "
            "     coalesce(chain_product.stated_unit, chain_product.base_unit), "
            "     coalesce(chain_product.stated_pack_count, chain_product.pack_count)) "
            "is not distinct from "
            "(excluded.base_quantity, excluded.base_unit, excluded.pack_count) "
            "then chain_product.image_url "
            "when :eci and excluded.image_url is null "
            "  and chain_product.image_url like 'https://cdn.grupoelcorteingles.es/SGFM/%' "
            "  and chain_product.url = excluded.url and chain_product.name = excluded.name "
            "  and chain_product.packaging is not distinct from excluded.packaging "
            "  then chain_product.image_url else excluded.image_url end, "
            "measures = excluded.measures, "
            f"base_quantity = case when {_STILL_CONVERTED} "
            "  then chain_product.base_quantity else excluded.base_quantity end, "
            f"base_unit = case when {_STILL_CONVERTED} "
            "  then chain_product.base_unit else excluded.base_unit end, "
            f"pack_count = case when {_STILL_CONVERTED} "
            "  then chain_product.pack_count else excluded.pack_count end, "
            f"stated_quantity = case when {_STILL_CONVERTED} "
            "  then chain_product.stated_quantity end, "
            f"stated_unit = case when {_STILL_CONVERTED} then chain_product.stated_unit end, "
            f"stated_pack_count = case when {_STILL_CONVERTED} "
            "  then chain_product.stated_pack_count end, "
            "dietary_tags = excluded.dietary_tags, "
            "chain_category_id = excluded.chain_category_id, "
            "last_seen = excluded.last_seen, is_active = true "
            "returning id, base_quantity, base_unit, pack_count, "
            "  stated_quantity is not null as converted, "
            # A returning item may still point to a retired card. Use the same live target
            # as follow_merges before deriving its unit price or opening a history interval.
            "  (with recursive path as ("
            "    select c.base_unit, c.merged_into, 0 as depth from canonical_product c "
            "    where c.id = chain_product.canonical_id "
            "    union all select c.base_unit, c.merged_into, path.depth + 1 "
            "    from path join canonical_product c on c.id = path.merged_into "
            "    where path.depth < 50"
            "  ) select base_unit from path where merged_into is null) as canonical_unit"
        ),
        {
            "chain": chain_id,
            "sku": product.sku,
            "name": product.name,
            "packaging": product.packaging,
            "url": product.url,
            "eci": chain_code == "elcorteingles",
            "image_url": image,
            "missing_photo": not image or placeholder(image),
            "quantity": product.base_quantity,
            "unit": product.base_unit,
            "pack_count": product.pack_count,
            "measures": json.dumps({unit: format(qty, "f") for unit, qty in measures.items()}),
            "tags": list(
                product.dietary_tags or extract_dietary_tags(product.name, product.packaging)
            ),
            "category": category_id,
            "now": observation_time,
        },
    ).one()
    product_id = row.id
    converted: tuple[Decimal, str, int] | None = None
    if row.canonical_unit is not None and stated[1] not in (None, row.canonical_unit):
        quantity, unit, pack_count = comparable_size(stated, measures, row.canonical_unit)
        if quantity is not None and unit == row.canonical_unit:
            converted = (quantity, unit, pack_count)
    stored = (row.base_quantity, row.base_unit, row.pack_count)
    if converted is not None and not (row.converted and converted == stored):
        session.execute(
            text(
                "update chain_product set base_quantity = :quantity, base_unit = :unit, "
                "pack_count = :pack_count, stated_quantity = :stated_quantity, "
                "stated_unit = :stated_unit, stated_pack_count = :stated_pack_count "
                "where id = :product"
            ),
            {
                "product": product_id,
                "quantity": converted[0],
                "unit": converted[1],
                "pack_count": converted[2],
                "stated_quantity": stated[0],
                "stated_unit": stated[1],
                "stated_pack_count": stated[2],
            },
        )
    elif converted is None and row.converted:
        # It no longer states the unit of its canonical: back to the stated size.
        session.execute(
            text(
                "update chain_product set base_quantity = stated_quantity, "
                "base_unit = stated_unit, pack_count = stated_pack_count, "
                "stated_quantity = null, stated_unit = null, stated_pack_count = null "
                "where id = :product"
            ),
            {"product": product_id},
        )
    session.execute(
        text(
            "insert into chain_product_zone "
            "(chain_product_id, zone_id, first_seen, last_seen, is_available) "
            "values (:product, :zone, :now, :now, :available) "
            "on conflict (chain_product_id, zone_id) do update "
            "set last_seen = excluded.last_seen, is_available = excluded.is_available"
        ),
        {
            "product": product_id,
            "zone": zone_id,
            "now": observation_time,
            "available": product.price_is_current,
        },
    )
    return product_id, converted


def _refresh_kept_unit_price(
    session: Session, *, product_id: int, zone_id: int, product: ProductObservation
) -> None:
    """Give a product off sale the price per unit of the size it states now.

    Its last price is kept, but a size read again (a tray first taken as 1 kg, then as the
    0.5 kg its price per kilo gives) must not leave the old price per unit beside it. Nothing
    changes unless the kept price is the one the source shows.
    """
    if product.price_per_unit is None:
        return
    session.execute(
        text(
            "update price_current set price_per_unit = :unit_price "
            "where chain_product_id = :product and zone_id = :zone and price = :price "
            "and price_per_unit is distinct from :unit_price"
        ),
        {
            "unit_price": product.price_per_unit,
            "product": product_id,
            "zone": zone_id,
            "price": product.price,
        },
    )


def _archived_flyer_run(
    session: Session, product_id: int, zone_id: int, seen_at: datetime, price: Decimal
) -> int | None:
    """Recover a lost sighting only if the flyer and its archived response agree."""
    return session.execute(
        text(
            "select case when count(distinct r.id) = 1 then min(r.id) end "
            "from promotion_target pt "
            "join promotion pr on pr.id = pt.promotion_id "
            "join promotion_zone pz on pz.promotion_id = pr.id "
            "join ingest_run r on r.id = pr.run_id and r.zone_id = pz.zone_id "
            "and r.chain_id = pr.chain_id "
            "where pt.chain_product_id = :product and pz.zone_id = :zone "
            "and pr.applied_in_price and pr.source = 'flyer' and pr.reference_price = :price "
            "and r.kind = 'catalog' and r.status = 'succeeded' "
            "and exists (select 1 from raw_response rr where rr.run_id = r.id "
            "and rr.fetched_at = :seen and rr.status_code = 200)"
        ),
        {"product": product_id, "zone": zone_id, "seen": seen_at, "price": price},
    ).scalar_one()


def _update_price(
    session: Session,
    *,
    product_id: int,
    zone_id: int,
    product: ProductObservation,
    run_id: int,
    observation_time: datetime,
    retained_last_seen: datetime | None = None,
    verified_eci: bool = False,
) -> int:
    """A retained price can take effect today without a new product sighting."""
    current = session.execute(
        text(
            "select price, price_per_unit, valid_from, last_seen_at, last_seen_run "
            "from price_current "
            "where chain_product_id = :product and zone_id = :zone"
        ),
        {"product": product_id, "zone": zone_id},
    ).one_or_none()
    seen_at = retained_last_seen or observation_time
    seen_run = run_id
    if retained_last_seen is not None:
        # Older releases refreshed the run id on every rotation.
        if current and current.last_seen_at == seen_at and current.last_seen_run is not None:
            seen_run = current.last_seen_run
        else:
            seen_run = _archived_flyer_run(session, product_id, zone_id, seen_at, product.price)
    if current is None:
        session.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, price_per_unit, "
                "announced_previous_price, valid_from, last_seen_run, last_seen_at) "
                "values (:product, :zone, :price, :unit_price, :previous, :now, :run, :seen)"
            ),
            {
                "product": product_id,
                "zone": zone_id,
                "price": product.price,
                "unit_price": product.price_per_unit,
                "previous": product.announced_previous_price,
                "now": observation_time,
                "run": seen_run,
                "seen": seen_at,
            },
        )
        return 1

    old_price, old_unit_price, old_from = current[:3]
    same_price = old_price == product.price and old_unit_price == product.price_per_unit
    # Equal amounts across delivery zones still start distinct intervals.
    changed_zone = verified_eci and old_from < ECI_ZONE_CHECK_START
    if (same_price and not changed_zone) or observation_time <= old_from:
        # An observation that is not newer than the current interval cannot replace it: closing
        # the interval would make valid_to <= valid_from, and an older price would travel back in
        # time. Only the sighting is refreshed.
        session.execute(
            text(
                "update price_current set last_seen_run = :run, last_seen_at = :now, "
                "announced_previous_price = :previous "
                "where chain_product_id = :product and zone_id = :zone"
            ),
            {
                "run": seen_run,
                "now": seen_at,
                "product": product_id,
                "zone": zone_id,
                "previous": product.announced_previous_price,
            },
        )
        return 0

    session.execute(
        text(
            "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
            "valid_from, valid_to, run_id) "
            "values (:product, :zone, :price, :unit_price, :valid_from, :now, :run)"
        ),
        {
            "product": product_id,
            "zone": zone_id,
            "price": old_price,
            "unit_price": old_unit_price,
            "valid_from": old_from,
            "now": observation_time,
            "run": run_id,
        },
    )
    session.execute(
        text(
            "update price_current set price = :price, price_per_unit = :unit_price, "
            "announced_previous_price = :previous, "
            "valid_from = :now, last_seen_run = :run, last_seen_at = :seen "
            "where chain_product_id = :product and zone_id = :zone"
        ),
        {
            "product": product_id,
            "zone": zone_id,
            "price": product.price,
            "unit_price": product.price_per_unit,
            "previous": product.announced_previous_price,
            "now": observation_time,
            "run": seen_run,
            "seen": seen_at,
        },
    )
    return int(not same_price)


def _archived_runs(
    session: Session, data_dir: Path, chain_id: int, zone_id: int, before_run: int
) -> Iterator[dict[str, str]]:
    """Intact responses in observation order, paired only within a run.

    A partial run can still have a complete index and viewer pair for one flyer.
    """
    rows = session.execute(
        text(
            "select r.run_id, r.url, r.path, r.sha256 from raw_response r "
            "join ingest_run i on i.id = r.run_id "
            "where i.chain_id = :chain and i.zone_id = :zone and i.id < :before "
            "and i.status in ('succeeded', 'partial') and r.status_code = 200 "
            "order by max(r.fetched_at) over (partition by r.run_id), r.run_id, r.id"
        ),
        {"chain": chain_id, "zone": zone_id, "before": before_run},
    )
    root = (data_dir / "raw").resolve()
    previous = None
    documents: dict[str, str] = {}
    for run_id, url, path, digest in rows:
        if previous != run_id:
            if documents:
                yield documents
            previous, documents = run_id, {}
        try:
            source = (data_dir / path).resolve()
            if not source.is_relative_to(root):
                continue
            with gzip.open(source, "rb") as stream:
                body = stream.read()
            if hashlib.sha256(body).hexdigest() == digest:
                documents[url] = body.decode("utf-8")
        except OSError, EOFError, UnicodeError, zlib.error:
            continue
    if documents:
        yield documents


def _store_raw_response(
    session: Session,
    *,
    run_id: int,
    chain_code: str,
    raw: RawResponse,
    data_dir: Path,
    observation_time: datetime,
) -> None:
    digest = hashlib.sha256(raw.body).hexdigest()
    relative = Path("raw") / chain_code / observation_time.strftime("%Y-%m-%d")
    relative = relative / f"{digest}.json.gz"
    target = data_dir / relative
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wb") as body:
            body.write(raw.body)
    session.execute(
        text(
            "insert into raw_response (run_id, url, fetched_at, status_code, sha256, path) "
            "values (:run, :url, :fetched_at, :status, :sha, :path)"
        ),
        {
            "run": run_id,
            "url": raw.url,
            "fetched_at": observation_time,
            "status": raw.status_code,
            "sha": digest,
            "path": relative.as_posix(),
        },
    )


def _mark_unavailable(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    observation_time: datetime,
    verified_eci: bool = False,
) -> list[tuple[str, int, int]]:
    """After a trusted complete run: mark unseen products unavailable and deactivate them.

    Seen products were just stamped with `observation_time`, so anything older was not seen.
    A category of at least `MIN_CATEGORY_SIZE` products that saw less than
    `MIN_CATEGORY_SEEN_SHARE` of them keeps its unseen products available while they were seen
    within `CATEGORY_HOLD`; those categories are returned as (name, seen, available).
    """
    # A sparse category can retain recent observations only from the same zone.
    hold_from = observation_time - CATEGORY_HOLD
    if verified_eci:
        hold_from = max(hold_from, ECI_ZONE_CHECK_START)
    held = session.execute(
        text(
            "select p.chain_category_id as category, max(cc.name) as name, "
            "count(*) as available, "
            "count(*) filter (where z.last_seen >= :observed) as seen "
            "from chain_product_zone z join chain_product p on p.id = z.chain_product_id "
            "left join chain_category cc on cc.id = p.chain_category_id "
            "where p.chain_id = :chain and z.zone_id = :zone and z.is_available "
            "and p.chain_category_id is not null "
            "group by p.chain_category_id "
            "having count(*) >= :min_size "
            "and count(*) filter (where z.last_seen >= :observed) < count(*) * :share "
            "and (not :verified or "
            "bool_or(z.last_seen >= :hold_from and z.last_seen < :observed)) "
            "order by p.chain_category_id"
        ),
        {
            "chain": chain_id,
            "zone": zone_id,
            "observed": observation_time,
            "min_size": MIN_CATEGORY_SIZE,
            "share": MIN_CATEGORY_SEEN_SHARE,
            "verified": verified_eci,
            "hold_from": hold_from,
        },
    ).all()
    session.execute(
        text(
            "update chain_product_zone z set is_available = false "
            "from chain_product p "
            "where p.id = z.chain_product_id and p.chain_id = :chain "
            "and z.zone_id = :zone and z.is_available and z.last_seen < :observed "
            "and not coalesce(p.chain_category_id = any(cast(:held as bigint[])) "
            "and z.last_seen >= :hold_from, false) "
            # Products a flyer added are never in the catalog the crawl reads (decision 0033).
            f"and p.chain_sku not like '{FLYER_SKU}%'"
        ),
        {
            "chain": chain_id,
            "zone": zone_id,
            "observed": observation_time,
            "held": [row.category for row in held],
            "hold_from": hold_from,
        },
    )
    session.execute(
        text(
            "update chain_product p set is_active = false "
            "where p.chain_id = :chain and p.is_active and not exists ("
            "select 1 from chain_product_zone z "
            "where z.chain_product_id = p.id and z.is_available) "
            f"and p.chain_sku not like '{FLYER_SKU}%'"
        ),
        {"chain": chain_id},
    )
    return [(row.name or str(row.category), row.seen, row.available) for row in held]


def _flyer_date(value: str | None) -> date | None:
    """Parse a flyer date like `2026-11-16` (ISO or ISO datetime prefix); None when invalid."""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _record_price_window(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    product_id: int,
    product: ProductObservation,
    reference_price: Decimal | None,
    source: str,
    run_id: int,
    observation_time: datetime,
) -> None:
    """Store the dated offer the shelf price carries, in place of the one seen before.

    The promotion is `applied_in_price` (the offer price is the observed price). Its
    `reference_price` is the regular price: the staple retention reads it back when the flyer
    rotates, and `expire_offers` puts it back on the day after the offer's last day; without
    one, that day the product stops being on sale in the zone. A flyer offer without an end
    lasts a week.
    """
    _delete_price_windows(session, product_id=product_id, zone_id=zone_id)
    v_from = _flyer_date(product.valid_from) or observation_time.date()
    v_until = _flyer_date(product.valid_until)
    if v_until is None or v_until < v_from:
        v_until = v_from + timedelta(days=7)
    promotion_id = session.execute(
        text(
            "insert into promotion (chain_id, kind, promo_price, reference_price, "
            "applied_in_price, valid, source, source_ref, run_id, raw_text) "
            "values (:chain, 'promo_price', :promo_price, :reference_price, true, "
            "daterange(:v_from, :v_until, '[]'), :source, :source_ref, :run, :printed) returning id"
        ),
        {
            "chain": chain_id,
            "promo_price": product.price,
            "reference_price": reference_price,
            "v_from": v_from,
            "v_until": v_until,
            "printed": product.flyer_price_text,
            "source": source,
            "source_ref": product.sku,
            "run": run_id,
        },
    ).scalar_one()
    session.execute(
        text(
            "insert into promotion_target (promotion_id, chain_product_id) "
            "values (:promotion, :product)"
        ),
        {"promotion": promotion_id, "product": product_id},
    )
    session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:promotion, :zone)"),
        {"promotion": promotion_id, "zone": zone_id},
    )


@dataclass(frozen=True, slots=True)
class _PriceWindow:
    """A web offer window, with its inclusive first and last day (`last_day` None if open)."""

    id: int
    promo_price: Decimal | None
    reference_price: Decimal | None
    first_day: date
    last_day: date | None


@dataclass(frozen=True, slots=True)
class WebOfferDecision:
    """Whether an observation carries a web offer, and the regular price it goes back to."""

    is_offer: bool
    reference_price: Decimal | None = None


def web_offer_decision(product: ProductObservation) -> WebOfferDecision:
    """Read the web offer out of one observation, the way the live store and the backfill must.

    A struck-through regular price above the observed one is an offer that goes back to it.
    A temporary item with an end date is one too, even with no regular price (Gadis): it says
    «on offer until then» and is closed when a run no longer sees it.
    """
    regular = (
        product.regular_price
        if product.regular_price is not None and product.regular_price > product.price
        else None
    )
    offer = regular is not None or (product.is_temporary and product.valid_until is not None)
    return WebOfferDecision(is_offer=offer, reference_price=regular)


def _record_web_price_window(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    product_id: int,
    product: ProductObservation,
    reference_price: Decimal | None,
    run_id: int,
    observation_time: datetime,
) -> None:
    """Store a web offer in the shelf price without losing the windows seen before.

    The same offer (same promo and reference price) keeps its row and only moves its end, so
    the original start survives; a different offer ends the previous window the day before the
    observation instead of deleting it. An offer without an end is stored open; one whose end
    is already past when it was first read is not stored at all.
    """
    today = observation_time.date()
    announced_from = _flyer_date(product.valid_from)
    first_day = announced_from or today
    last_day = _flyer_date(product.valid_until)
    if last_day is not None and last_day < first_day:
        if announced_from is None:
            # The chain is still listing an offer that already ended: recording it would turn
            # its stale end date into a week-long offer starting today. It is already over.
            return
        # An end before the start is the chain's typo: the offer lasts a week, as it always did.
        last_day = first_day + timedelta(days=7)
    if _has_web_window(
        session,
        product_id=product_id,
        zone_id=zone_id,
        sku=product.sku,
        promo_price=product.price,
        reference_price=reference_price,
        first_day=first_day,
        last_day=last_day,
    ):
        # Already recorded, ended or not: an offer whose dates had passed when it was first
        # seen would otherwise gain a duplicate of the same closed window on every run.
        return
    windows = _web_price_windows(session, product_id=product_id, zone_id=zone_id, today=today)
    same = next(
        (
            window
            for window in windows
            if window.promo_price == product.price and window.reference_price == reference_price
        ),
        None,
    )
    if same is not None:
        # The offer is still on: never delete it, so its original start stays in history.
        for window in windows:
            if window.id != same.id:
                _end_price_window(session, window=window, day=today - timedelta(days=1))
        _prolong_price_window(session, window=same, last_day=last_day)
        return
    for window in windows:
        _end_price_window(session, window=window, day=today - timedelta(days=1))
    _insert_price_window(
        session,
        chain_id=chain_id,
        zone_id=zone_id,
        product_id=product_id,
        product=product,
        reference_price=reference_price,
        source="web",
        run_id=run_id,
        first_day=first_day,
        last_day=last_day,
    )


def _web_price_windows(
    session: Session, *, product_id: int, zone_id: int, today: date
) -> list[_PriceWindow]:
    """The web windows of a product in a zone that still cover `today` or start later."""
    rows = session.execute(
        text(
            "select p.id, p.promo_price, p.reference_price, lower(p.valid) as first_day, "
            "case when upper_inf(p.valid) then null else upper(p.valid) - 1 end as last_day "
            "from promotion p "
            "join promotion_target pt on pt.promotion_id = p.id "
            "join promotion_zone pz on pz.promotion_id = p.id "
            "where pt.chain_product_id = :product and pz.zone_id = :zone "
            "and p.applied_in_price and p.source = 'web' "
            "and (upper_inf(p.valid) or upper(p.valid) > :today) "
            "order by lower(p.valid) desc"
        ),
        {"product": product_id, "zone": zone_id, "today": today},
    ).all()
    return [
        _PriceWindow(
            id=row.id,
            promo_price=row.promo_price,
            reference_price=row.reference_price,
            first_day=row.first_day,
            last_day=row.last_day,
        )
        for row in rows
    ]


def _has_web_window(
    session: Session,
    *,
    product_id: int,
    zone_id: int,
    sku: str,
    promo_price: Decimal,
    reference_price: Decimal | None,
    first_day: date,
    last_day: date | None,
) -> bool:
    """Whether the product already has this exact web window, ended or not.

    The lookup of windows still covering today cannot see an offer whose dates had already
    passed when it was read, so the insert asks for the whole history of the product.
    """
    return (
        session.execute(
            text(
                "select 1 from promotion p "
                "join promotion_target pt on pt.promotion_id = p.id "
                "join promotion_zone pz on pz.promotion_id = p.id "
                "where pt.chain_product_id = :product and pz.zone_id = :zone "
                "and p.applied_in_price and p.source = 'web' and p.source_ref = :sku "
                "and p.promo_price = :promo_price "
                "and p.reference_price is not distinct from :reference_price "
                "and lower(p.valid) = :first_day "
                "and (case when upper_inf(p.valid) then null else upper(p.valid) - 1 end) "
                "is not distinct from :last_day"
            ),
            {
                "product": product_id,
                "zone": zone_id,
                "sku": sku,
                "promo_price": promo_price,
                "reference_price": reference_price,
                "first_day": first_day,
                "last_day": last_day,
            },
        ).first()
        is not None
    )


def _prolong_price_window(session: Session, *, window: _PriceWindow, last_day: date | None) -> None:
    """Move a window's end only forward: a later end, or no end at all."""
    if last_day is None:
        if window.last_day is None:
            return
        session.execute(
            text("update promotion set valid = daterange(lower(valid), null, '[)') where id = :id"),
            {"id": window.id},
        )
    elif window.last_day is not None and last_day > window.last_day:
        session.execute(
            text("update promotion set valid = daterange(lower(valid), :day, '[]') where id = :id"),
            {"day": last_day, "id": window.id},
        )


def _end_price_window(session: Session, *, window: _PriceWindow, day: date) -> None:
    """End a window on `day`, dropping it when that would leave an empty range."""
    if day < window.first_day:
        session.execute(text("delete from promotion where id = :id"), {"id": window.id})
        return
    session.execute(
        text("update promotion set valid = daterange(lower(valid), :day, '[]') where id = :id"),
        {"day": day, "id": window.id},
    )


def _end_open_web_windows(
    session: Session, *, product_id: int, zone_id: int, observed_on: date
) -> None:
    """Close the web windows a successful run no longer sees as offers, the day before."""
    for window in _web_price_windows(
        session, product_id=product_id, zone_id=zone_id, today=observed_on
    ):
        _end_price_window(session, window=window, day=observed_on - timedelta(days=1))


@dataclass(frozen=True, slots=True)
class WebWindowWrite:
    """What the as-of writer did with one offer seen in an archived run."""

    inserted: bool = False
    covered: bool = False
    capped: bool = False
    conflict: bool = False
    closed: int = 0


def record_web_offer_as_of(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    product_id: int,
    product: ProductObservation,
    reference_price: Decimal | None,
    run_id: int,
    observed_on: date,
) -> WebWindowWrite:
    """Write a web offer for the day it was observed, touching only what is not in the future.

    The rules of the live writer hold (an offer whose dates had already passed when it was read
    is not stored, and an end before the start is a week-long typo), but every decision is
    taken as of `observed_on`, so replaying an archive in any order lands on the same table:

    - the same offer (same promo and reference price) on that day is already recorded: nothing
      is written, which is what makes a second backfill a no-op;
    - the same window (same promo and reference price, first and last day, ended or not) is
      already in the table: the stale offer an archive still lists is not inserted again;
    - another offer on that day is ended the day before, unless it started that very day, in
      which case the two conflict and neither wins: the backfill never rewrites a live run;
    - a window that starts after `observed_on` is never touched, so the new one is capped the
      day before the earliest of them and dropped, leaving everything as it was, when nothing
      is left of it.

    Nothing is ever deleted here: the history of the offers is the point of the backfill.
    """
    announced_from = _flyer_date(product.valid_from)
    first_day = announced_from or observed_on
    last_day = _flyer_date(product.valid_until)
    if last_day is not None and last_day < first_day:
        if announced_from is None:
            # The chain was still listing an offer that had already ended on that day.
            return WebWindowWrite()
        # An end before the start is the chain's typo: the offer lasts a week, as it always did.
        last_day = first_day + timedelta(days=7)

    # The cap comes first: a window that starts later is never touched, and when no day is left
    # between the observation and the next known window nothing changes, not even the offer
    # that covered the day.
    capped = False
    later = _web_windows_starting_after(
        session, product_id=product_id, zone_id=zone_id, day=observed_on
    )
    if later:
        cap = min(window.first_day for window in later) - timedelta(days=1)
        if last_day is None or last_day > cap:
            last_day, capped = cap, True
        if last_day is not None and last_day < first_day:
            # The window has no day left between the observation and the next known one.
            return WebWindowWrite(capped=True)

    if _has_web_window(
        session,
        product_id=product_id,
        zone_id=zone_id,
        sku=product.sku,
        promo_price=product.price,
        reference_price=reference_price,
        first_day=first_day,
        last_day=last_day,
    ):
        # The same window is already in the table, ended or not: an offer whose dates had
        # already passed when it was read would otherwise be inserted again on every run.
        return WebWindowWrite(covered=True)

    covering = _web_windows_covering(
        session, product_id=product_id, zone_id=zone_id, day=observed_on
    )
    if any(
        window.promo_price == product.price and window.reference_price == reference_price
        for window in covering
    ):
        return WebWindowWrite(covered=True)
    if any(window.first_day >= observed_on for window in covering):
        # A window of that same day is another offer already written there; two cannot share
        # the day and the backfill leaves the one the table has.
        return WebWindowWrite(conflict=True)

    closed = 0
    for window in covering:
        _end_price_window_as_of(session, window=window, day=observed_on - timedelta(days=1))
        closed += 1

    _insert_price_window(
        session,
        chain_id=chain_id,
        zone_id=zone_id,
        product_id=product_id,
        product=product,
        reference_price=reference_price,
        source="web",
        run_id=run_id,
        first_day=first_day,
        last_day=last_day,
    )
    return WebWindowWrite(inserted=True, capped=capped, closed=closed)


def close_web_offers_as_of(
    session: Session, *, product_id: int, zone_id: int, observed_on: date
) -> int:
    """End, the day before, the web windows a successful run no longer saw as offers that day.

    Only a window that started before `observed_on` and still covers it is closed: one that
    starts on or after that day belongs to a later run (or to an offer the chain announced
    ahead) and is none of this run's business. Returns how many windows were closed.
    """
    closed = 0
    for window in _web_windows_started_before_covering(
        session, product_id=product_id, zone_id=zone_id, day=observed_on
    ):
        _end_price_window_as_of(session, window=window, day=observed_on - timedelta(days=1))
        closed += 1
    return closed


def _end_price_window_as_of(session: Session, *, window: _PriceWindow, day: date) -> None:
    """End a window on `day`, never deleting it: the backfill only ever adds or shortens."""
    if day < window.first_day:
        # An empty range would make `_end_price_window` drop the row; the backfill keeps it.
        return
    _end_price_window(session, window=window, day=day)


#: The web windows of a product in a zone, with the inclusive days of their range.
_WEB_WINDOW_COLUMNS = (
    "select p.id, p.promo_price, p.reference_price, lower(p.valid) as first_day, "
    "case when upper_inf(p.valid) then null else upper(p.valid) - 1 end as last_day "
    "from promotion p "
    "join promotion_target pt on pt.promotion_id = p.id "
    "join promotion_zone pz on pz.promotion_id = p.id "
    "where pt.chain_product_id = :product and pz.zone_id = :zone "
    "and p.applied_in_price and p.source = 'web' "
)


def _as_price_windows(rows: Sequence[Row]) -> list[_PriceWindow]:
    return [
        _PriceWindow(
            id=row.id,
            promo_price=row.promo_price,
            reference_price=row.reference_price,
            first_day=row.first_day,
            last_day=row.last_day,
        )
        for row in rows
    ]


def _web_windows_covering(
    session: Session, *, product_id: int, zone_id: int, day: date
) -> list[_PriceWindow]:
    """The web windows of a product in a zone whose range contains `day`."""
    rows = session.execute(
        text(
            _WEB_WINDOW_COLUMNS
            + "and lower(p.valid) <= :day and (upper_inf(p.valid) or upper(p.valid) > :day) "
            "order by lower(p.valid)"
        ),
        {"product": product_id, "zone": zone_id, "day": day},
    ).all()
    return _as_price_windows(rows)


def _web_windows_starting_after(
    session: Session, *, product_id: int, zone_id: int, day: date
) -> list[_PriceWindow]:
    """The web windows of a product in a zone that start after `day`, earliest first."""
    rows = session.execute(
        text(_WEB_WINDOW_COLUMNS + "and lower(p.valid) > :day order by lower(p.valid)"),
        {"product": product_id, "zone": zone_id, "day": day},
    ).all()
    return _as_price_windows(rows)


def _web_windows_started_before_covering(
    session: Session, *, product_id: int, zone_id: int, day: date
) -> list[_PriceWindow]:
    """The web windows of a product in a zone that started before `day` and still cover it."""
    rows = session.execute(
        text(
            _WEB_WINDOW_COLUMNS
            + "and lower(p.valid) < :day and (upper_inf(p.valid) or upper(p.valid) > :day) "
            "order by lower(p.valid)"
        ),
        {"product": product_id, "zone": zone_id, "day": day},
    ).all()
    return _as_price_windows(rows)


def _insert_price_window(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    product_id: int,
    product: ProductObservation,
    reference_price: Decimal | None,
    source: str,
    run_id: int,
    first_day: date,
    last_day: date | None,
) -> None:
    """Insert a price window, open when it has no end."""
    # An inclusive end keeps the chain's last day; an open window is half-open by convention.
    bounds = "[]" if last_day is not None else "[)"
    promotion_id = session.execute(
        text(
            "insert into promotion (chain_id, kind, promo_price, reference_price, "
            "applied_in_price, valid, source, source_ref, run_id) "
            "values (:chain, 'promo_price', :promo_price, :reference_price, true, "
            "daterange(:first_day, :last_day, cast(:bounds as text)), :source, :source_ref, "
            ":run) returning id"
        ),
        {
            "chain": chain_id,
            "promo_price": product.price,
            "reference_price": reference_price,
            "first_day": first_day,
            "last_day": last_day,
            "bounds": bounds,
            "source": source,
            "source_ref": product.sku,
            "run": run_id,
        },
    ).scalar_one()
    session.execute(
        text(
            "insert into promotion_target (promotion_id, chain_product_id) "
            "values (:promotion, :product)"
        ),
        {"promotion": promotion_id, "product": product_id},
    )
    session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:promotion, :zone)"),
        {"promotion": promotion_id, "zone": zone_id},
    )


def _replace_offers(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    product_id: int,
    product: ProductObservation,
    run_id: int,
    observation_time: datetime,
) -> None:
    """Store the offers the shelf price does not include, in place of the ones seen before.

    The offers of a product in a zone are whatever the latest run that saw it showed: a card
    price that is gone, or a 2x1 that ended, disappears with that run. An offer whose end is
    already past is not stored. The flyer reference promotions (`applied_in_price`) are left
    to the controlled-staples retention, and the offers read from a chain's flyer
    (`flyer_id`) to the flyer reader.
    """
    session.execute(
        text(
            "delete from promotion where id in ("
            "select p.id from promotion_target pt "
            "join promotion p on p.id = pt.promotion_id "
            "join promotion_zone pz on pz.promotion_id = p.id "
            "where pt.chain_product_id = :product and pz.zone_id = :zone "
            "and p.chain_id = :chain and not p.applied_in_price and p.flyer_id is null)"
        ),
        {"chain": chain_id, "product": product_id, "zone": zone_id},
    )
    today = observation_time.date()
    for offer in product.offers:
        v_from = _flyer_date(offer.valid_from) or today
        v_until = _flyer_date(offer.valid_until)
        if v_until is not None and (v_until < v_from or v_until < today):
            continue
        # An end over a year out is a typo (Froiz once wrote 2202): the offer stays open until a
        # run no longer sees it, as an undated one does.
        if v_until is not None and v_until > v_from + timedelta(days=366):
            v_until = None
        promotion_id = session.execute(
            text(
                "insert into promotion (chain_id, kind, promo_price, percent, buy_n, pay_m, "
                "requires_loyalty, applied_in_price, valid, source, source_ref, raw_text, run_id) "
                "values (:chain, :kind, :promo_price, :percent, :buy_n, :pay_m, :loyalty, false, "
                "daterange(:v_from, :v_until, '[]'), :source, :source_ref, :label, :run) "
                "returning id"
            ),
            {
                "chain": chain_id,
                "kind": offer.kind,
                "promo_price": offer.promo_price,
                "percent": offer.percent,
                "buy_n": offer.buy_n,
                "pay_m": offer.pay_m,
                "loyalty": offer.requires_loyalty,
                "v_from": v_from,
                "v_until": v_until,
                "source": offer.source,
                "source_ref": product.sku,
                "label": offer.label,
                "run": run_id,
            },
        ).scalar_one()
        session.execute(
            text(
                "insert into promotion_target (promotion_id, chain_product_id) "
                "values (:promotion, :product)"
            ),
            {"promotion": promotion_id, "product": product_id},
        )
        session.execute(
            text("insert into promotion_zone (promotion_id, zone_id) values (:promotion, :zone)"),
            {"promotion": promotion_id, "zone": zone_id},
        )


def _delete_price_windows(session: Session, *, product_id: int, zone_id: int) -> None:
    """Drop the dated offers recorded for the product's shelf price in the zone."""
    session.execute(
        text(
            "delete from promotion where id in ("
            "select p.id from promotion_target pt "
            "join promotion p on p.id = pt.promotion_id "
            "join promotion_zone pz on pz.promotion_id = p.id "
            "where pt.chain_product_id = :product and pz.zone_id = :zone "
            "and p.applied_in_price)"
        ),
        {"product": product_id, "zone": zone_id},
    )


@dataclass(frozen=True, slots=True)
class ExpirySummary:
    """What `expire_offers` changed: prices put back and products taken off sale."""

    reverted: int
    withdrawn: int

    def message(self) -> str:
        return (
            f"offers ended: {self.reverted} prices back to regular, "
            f"{self.withdrawn} products off sale"
        )


def expire_offers(
    database_url: str | None = None, *, today: date | None = None, timezone: str = TIMEZONE
) -> ExpirySummary:
    """End the dated offers whose last day has passed, without waiting for the next crawl.

    A shelf price that carried a dated offer (`applied_in_price` with a validity) goes back to
    its regular price from midnight after the offer's last day, closing the offer interval in
    `price_history`. A flyer offer without a regular price takes the product off sale in the
    zone, and the chain when no zone sells it: a flyer product is only sold while its flyer
    lasts. A web offer without a regular price is left as history, because the next crawl
    brings the chain's real price and the product is still on the shelf. A price that changed
    since (a later run saw another price) is left as it is, so running it twice changes
    nothing.

    Only a window the calendar ended expires: one the store closed because a later run saw
    another offer, or saw the same price without the offer, was already dealt with by that run,
    and reverting it would invent a price rise or take a product off sale that is still sold.
    """
    zone = ZoneInfo(timezone)
    today = today or datetime.now(zone).date()
    reverted = withdrawn = 0
    with session_scope(database_url) as session:
        rows = session.execute(
            text(
                "select pt.chain_product_id, pz.zone_id, p.reference_price, p.source, "
                "upper(p.valid) as ended, "
                "pc.price, pc.price_per_unit, pc.last_seen_run "
                "from promotion p "
                "join promotion_target pt on pt.promotion_id = p.id "
                "join promotion_zone pz on pz.promotion_id = p.id "
                "join price_current pc on pc.chain_product_id = pt.chain_product_id "
                "and pc.zone_id = pz.zone_id "
                "join chain_product_zone z on z.chain_product_id = pt.chain_product_id "
                "and z.zone_id = pz.zone_id "
                "where p.applied_in_price and upper(p.valid) <= :today "
                "and pc.price = p.promo_price and z.is_available "
                "and pc.valid_from < (upper(p.valid)::timestamp at time zone :tz) "
                # A run that saw the product on or after the window's end closed it itself:
                # the offer did not expire, it was replaced or the chain dropped its reference.
                "and pc.last_seen_at < (upper(p.valid)::timestamp at time zone :tz) "
                # Nor does an offer expire while another one of the product in the zone
                # covers today: the old window was superseded, not left to end by date.
                "and not exists ("
                "select 1 from promotion newer "
                "join promotion_target nt on nt.promotion_id = newer.id "
                "join promotion_zone nz on nz.promotion_id = newer.id "
                "where newer.applied_in_price and newer.id <> p.id "
                "and nt.chain_product_id = pt.chain_product_id "
                "and nz.zone_id = pz.zone_id "
                "and newer.valid @> :today)"
            ),
            {"today": today, "tz": timezone},
        ).all()
        for product_id, zone_id, reference, source, ended, price, ppu, run in rows:
            ended_at = datetime.combine(ended, datetime.min.time(), tzinfo=zone)
            if reference is None:
                if source != "flyer":
                    # A web window without a reference is only history: the offer in the shelf
                    # price ended, but the product is still sold at the price last seen, and
                    # the next crawl brings the chain's real price. Only a flyer product is
                    # sold just while its flyer lasts, so only that one leaves the zone.
                    continue
                session.execute(
                    text(
                        "update chain_product_zone set is_available = false "
                        "where chain_product_id = :product and zone_id = :zone"
                    ),
                    {"product": product_id, "zone": zone_id},
                )
                withdrawn += 1
                continue
            # The unit price scales with the price, in whatever unit the product is compared.
            regular_ppu = (
                (ppu * reference / price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                if ppu is not None and price
                else None
            )
            session.execute(
                text(
                    "insert into price_history (chain_product_id, zone_id, price, price_per_unit, "
                    "valid_from, valid_to, run_id) "
                    "select chain_product_id, zone_id, price, price_per_unit, valid_from, :ended, "
                    ":run from price_current where chain_product_id = :product and zone_id = :zone"
                ),
                {"ended": ended_at, "run": run, "product": product_id, "zone": zone_id},
            )
            session.execute(
                text(
                    "update price_current set price = :price, price_per_unit = :ppu, "
                    # The previous price the chain announced belonged to the ended offer.
                    "announced_previous_price = null, "
                    "valid_from = :ended where chain_product_id = :product and zone_id = :zone"
                ),
                {
                    "price": reference,
                    "ppu": regular_ppu,
                    "ended": ended_at,
                    "product": product_id,
                    "zone": zone_id,
                },
            )
            reverted += 1
        if withdrawn:
            session.execute(
                text(
                    "update chain_product p set is_active = false "
                    "where p.is_active and not exists ("
                    "select 1 from chain_product_zone z "
                    "where z.chain_product_id = p.id and z.is_available) "
                    f"and p.chain_sku not like '{FLYER_SKU}%'"
                )
            )
    return ExpirySummary(reverted=reverted, withdrawn=withdrawn)


def _delete_flyer_promotions(session: Session, *, chain_id: int, product_id: int) -> None:
    """Drop the flyer promotions of one product, targets and zones cascading along."""
    session.execute(
        text(
            "delete from promotion p where p.chain_id = :chain and p.source = 'flyer' "
            "and exists (select 1 from promotion_target pt "
            "where pt.promotion_id = p.id and pt.chain_product_id = :product)"
        ),
        {"chain": chain_id, "product": product_id},
    )


def _apply_controlled_staple_retention(
    session: Session,
    *,
    chain_id: int,
    zone_id: int,
    run_id: int,
    observation_time: datetime,
) -> int:
    """Keep unseen flyer staples available at their reference price; drop everything else.

    A product the run did not see keeps selling while its last sighting is within the 21-day
    TTL and its latest flyer promotion recorded a reference price, and only if it is a
    private-label staple: `price_current` reverts to the reference price, closing the offer
    interval in `price_history`. `last_seen` is never bumped, so the TTL clock keeps ticking
    from the real last sighting. Anything else (expired, temporary, non-staple or without a
    reference price) is marked unavailable, and products with no available zone are
    deactivated. Returns how many prices the retention changed.
    """
    # A complete flyer rotation ends undated extras even for a retained staple.
    # As in _replace_offers, only replace the adapter's own single-SKU offers.
    # Keep the reference price, dated promotions and page-based flyers intact.
    session.execute(
        text(
            "delete from promotion pr using promotion_target pt, promotion_zone pz, "
            "chain_product cp, chain_product_zone z "
            "where pt.promotion_id = pr.id and pz.promotion_id = pr.id "
            "and pt.chain_product_id = cp.id and z.chain_product_id = cp.id "
            "and pz.zone_id = :zone and z.zone_id = :zone and z.last_seen < :observed "
            "and pr.chain_id = :chain and cp.chain_id = :chain and pr.source = 'flyer' "
            "and pr.source_ref = cp.chain_sku and pr.flyer_id is null "
            "and not pr.applied_in_price and upper_inf(pr.valid) "
            "and not exists (select 1 from promotion_zone other "
            "where other.promotion_id = pr.id and other.zone_id <> :zone) "
            "and not exists (select 1 from promotion_target other "
            "where other.promotion_id = pr.id and other.chain_product_id is distinct from cp.id)"
        ),
        {"chain": chain_id, "zone": zone_id, "observed": observation_time},
    )
    rows = session.execute(
        text(
            "select p.id, p.chain_sku as sku, p.name, p.packaging, p.url, p.image_url, "
            "p.base_quantity, p.base_unit, p.pack_count, z.last_seen, "
            "(select pr.reference_price from promotion pr "
            "join promotion_target pt on pt.promotion_id = pr.id "
            "join promotion_zone pz on pz.promotion_id = pr.id "
            "where pt.chain_product_id = p.id and pz.zone_id = :zone "
            "and pr.source = 'flyer' and pr.reference_price is not null "
            "order by pr.id desc limit 1) as reference_price "
            "from chain_product p "
            "join chain_product_zone z on z.chain_product_id = p.id "
            "where p.chain_id = :chain and z.zone_id = :zone "
            "and z.is_available and z.last_seen < :observed"
        ),
        {"chain": chain_id, "zone": zone_id, "observed": observation_time},
    ).all()
    prices_changed = 0
    for row in rows:
        (
            product_id,
            sku,
            name,
            packaging,
            url,
            image_url,
            base_quantity,
            base_unit,
            pack_count,
            last_seen,
            reference_price,
        ) = row
        within_ttl = (observation_time - last_seen) <= STAPLE_RETENTION_TTL
        if within_ttl and reference_price is not None and is_retendable_staple_name(name):
            # Keep it available at the recorded regular price; the TTL clock keeps ticking
            # because `last_seen` is not refreshed here.
            reg_ppu: Decimal | None = None
            if (
                base_quantity is not None
                and base_unit is not None
                and base_quantity * pack_count > 0
            ):
                reg_ppu = (reference_price / (base_quantity * pack_count)).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
            prices_changed += _update_price(
                session,
                product_id=product_id,
                zone_id=zone_id,
                product=_quality_checked(
                    ProductObservation(
                        sku=sku,
                        name=name,
                        packaging=packaging,
                        url=url,
                        category_code="",
                        base_quantity=base_quantity,
                        base_unit=base_unit,
                        pack_count=pack_count,
                        price=reference_price,
                        price_per_unit=reg_ppu,
                        image_url=image_url,
                    )
                ),
                run_id=run_id,
                observation_time=observation_time,
                retained_last_seen=last_seen,
            )
        else:
            session.execute(
                text(
                    "update chain_product_zone set is_available = false "
                    "where chain_product_id = :product and zone_id = :zone"
                ),
                {"product": product_id, "zone": zone_id},
            )
    session.execute(
        text(
            "update chain_product p set is_active = false "
            "where p.chain_id = :chain and p.is_active and not exists ("
            "select 1 from chain_product_zone z "
            "where z.chain_product_id = p.id and z.is_available) "
            f"and p.chain_sku not like '{FLYER_SKU}%'"
        ),
        {"chain": chain_id},
    )
    return prices_changed
