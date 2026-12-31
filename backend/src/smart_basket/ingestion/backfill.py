"""Replay the raw responses already archived, without crawling again.

A response is kept gzipped under `DATA_DIR` for every crawl, so two things can be rebuilt from
them: the photos of the products collected before the adapter read `thumbnail` (the newest
response that mentions a SKU wins, as in a crawl) and the web offer windows the store once
deleted when an offer ended (I22, §3.3 of the plan), replayed run by run through the same
writer the live store uses.
"""

import gzip
import json
import logging
import re
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope
from smart_basket.ingestion.aldi import (
    ALGOLIA_QUERY_URL,
    OFFERS_CURRENT_URL,
    parse_aldi_product,
    parse_aldi_products,
)
from smart_basket.ingestion.alimerka import GRID_URL, parse_alimerka_grid
from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.dia import parse_dia_products
from smart_basket.ingestion.eci_visible import replay_grid
from smart_basket.ingestion.elcorteingles import STORE_PREFIX as ECI_STORE_PREFIX
from smart_basket.ingestion.elcorteingles import (
    eci_delivery_postcode,
    online_listing_zone,
    parse_eci_products,
)
from smart_basket.ingestion.froiz import (
    BASE_WEB_URL,
    PRODUCTS_API_URL,
    SITEMAP_URL,
    parse_froiz_product,
)
from smart_basket.ingestion.gadis import SEARCH_API_URL, parse_gadis_products
from smart_basket.ingestion.lupa import STORE_PREFIX as LUPA_STORE_PREFIX
from smart_basket.ingestion.lupa import parse_lupa_products
from smart_basket.ingestion.mercadona import iter_product_images
from smart_basket.ingestion.quality import (
    derived_price_per_unit,
    extract_dietary_tags,
    normalize_image_url,
    reparse_multipack_from_name,
    sanitize_unit_pricing,
)
from smart_basket.ingestion.store import (
    close_web_offers_as_of,
    record_web_offer_as_of,
    web_offer_decision,
)

log = logging.getLogger("smart_basket.ingestion")

# How to find the photos inside the archived body of each chain.
IMAGE_EXTRACTORS: dict[str, Callable[[Mapping[str, Any]], Iterator[tuple[str, str]]]] = {
    "mercadona": iter_product_images,
}

# Rows per update statement, so a large catalog does not send one huge batch.
UPDATE_BATCH_SIZE = 500


@dataclass(frozen=True, slots=True)
class ImageBackfillSummary:
    """What one backfill did, for the caller to log and for tests to assert."""

    updated: int
    unchanged: int
    missing: int
    responses_skipped: int

    def message(self) -> str:
        """The one-line summary the CLI prints."""
        return (
            f"images: {self.updated} updated, {self.unchanged} unchanged, "
            f"{self.missing} without image"
        )


def backfill_images(
    chain_code: str, *, data_dir: Path, database_url: str | None = None
) -> ImageBackfillSummary:
    """Give every active product of `chain_code` the photo of the newest archived response."""
    extractor = IMAGE_EXTRACTORS.get(chain_code)
    if extractor is None:
        raise ValueError(f"no image extractor for chain '{chain_code}'")

    with session_scope(database_url) as session:
        products = session.execute(
            text(
                "select p.id, p.chain_sku, p.image_url from chain_product p "
                "join chain c on c.id = p.chain_id "
                "where c.code = :chain and p.is_active order by p.id"
            ),
            {"chain": chain_code},
        ).all()
        response_paths = (
            session.execute(
                text(
                    "select r.path from raw_response r "
                    "join ingest_run i on i.id = r.run_id "
                    "join chain c on c.id = i.chain_id "
                    "where c.code = :chain order by r.fetched_at desc, r.id desc"
                ),
                {"chain": chain_code},
            )
            .scalars()
            .all()
        )

    images, responses_skipped = _images_from_archive(
        response_paths,
        targets={row.chain_sku for row in products},
        data_dir=data_dir,
        extractor=extractor,
    )

    updated = unchanged = missing = 0
    updates: list[dict[str, Any]] = []
    for row in products:
        image = images.get(row.chain_sku)
        if image is None:
            missing += 1
        elif image == row.image_url:
            unchanged += 1
        else:
            updates.append({"image": image, "id": row.id})
            updated += 1

    if updates:
        with session_scope(database_url) as session:
            for start in range(0, len(updates), UPDATE_BATCH_SIZE):
                session.execute(
                    text("update chain_product set image_url = :image where id = :id"),
                    updates[start : start + UPDATE_BATCH_SIZE],
                )

    return ImageBackfillSummary(
        updated=updated,
        unchanged=unchanged,
        missing=missing,
        responses_skipped=responses_skipped,
    )


@dataclass(frozen=True, slots=True)
class CatalogQualityBackfillSummary:
    """What one catalog-quality backfill did, for the caller to log and for idempotency."""

    products: int
    multipacks_fixed: int
    outliers_sanitized: int
    dietary_tagged: int
    images_normalized: int = 0

    def message(self) -> str:
        """The one-line summary the CLI prints."""
        text_ = (
            f"catalog quality: {self.products} products, "
            f"{self.multipacks_fixed} multipacks fixed, "
            f"{self.outliers_sanitized} unit-price outliers sanitized, "
            f"{self.dietary_tagged} dietary tag sets filled"
        )
        if self.images_normalized:
            text_ += f", {self.images_normalized} image URLs normalized"
        return text_


def backfill_catalog_quality(
    target: Session | str | None = None,
) -> CatalogQualityBackfillSummary:
    """Sanitize the rows already stored, without crawling again (A1 and FR-42).

    Reparses multipack sizes hidden in the name, repairs or clears impossible unit prices and
    fills `dietary_tags` from the explicit declarations of the name and packaging. Running it
    twice changes nothing the second time. `target` is a session (the caller owns its
    transaction) or a database URL.
    """
    if isinstance(target, Session):
        return _backfill_catalog_quality(target)
    with session_scope(target) as session:
        return _backfill_catalog_quality(session)


def _backfill_catalog_quality(session: Session) -> CatalogQualityBackfillSummary:
    rows = session.execute(
        text(
            "select p.id as product_id, p.name, p.packaging, p.base_quantity, p.base_unit, "
            "p.pack_count, p.dietary_tags, p.image_url, c.zone_id, c.price, c.price_per_unit, "
            "p.stated_quantity is not null as converted "
            "from chain_product p "
            "left join price_current c on c.chain_product_id = p.id "
            "where p.is_active order by p.id, c.zone_id"
        )
    ).all()
    grouped: dict[int, list[Any]] = {}
    for row in rows:
        grouped.setdefault(row.product_id, []).append(row)

    multipacks_fixed = outliers_sanitized = dietary_tagged = images_normalized = 0
    for product_id, price_rows in grouped.items():
        first = price_rows[0]
        name = first.name
        quantity, unit, pack_count = first.base_quantity, first.base_unit, first.pack_count
        name_quantity, name_unit, name_pack = reparse_multipack_from_name(name)
        # Compared in another measure than the stated one (decision 0029): its size and unit
        # prices are derived by `sync_comparable_sizes`, and only tags and image are repaired.
        converted = bool(first.converted)
        multipack_fixed = pack_count == 1 and name_pack > 1 and not converted
        if multipack_fixed:
            if name_quantity is not None and name_unit not in (None, "ud"):
                quantity, unit = name_quantity, name_unit
            pack_count = name_pack

        sanitized = False
        price_updates: list[tuple[int, Decimal | None]] = []
        for price_row in price_rows:
            if price_row.zone_id is None or converted:
                continue
            candidate = price_row.price_per_unit
            if multipack_fixed:
                candidate = derived_price_per_unit(price_row.price, quantity, unit, pack_count)
            pricing = sanitize_unit_pricing(
                name,
                price_row.price,
                quantity,
                unit,
                pack_count,
                price_per_unit=candidate,
            )
            if pricing.repaired:
                sanitized = True
                quantity, unit, pack_count = (
                    pricing.base_quantity,
                    pricing.base_unit,
                    pricing.pack_count,
                )
            if pricing.price_per_unit != price_row.price_per_unit:
                price_updates.append((price_row.zone_id, pricing.price_per_unit))

        tags = extract_dietary_tags(name, first.packaging)
        tags_changed = tags != tuple(first.dietary_tags or ())
        image = normalize_image_url(first.image_url)
        image_changed = image != first.image_url
        if multipack_fixed:
            multipacks_fixed += 1
        if sanitized:
            outliers_sanitized += 1
        if tags_changed:
            dietary_tagged += 1
        if image_changed:
            images_normalized += 1
        if not (multipack_fixed or sanitized or tags_changed or image_changed):
            continue
        session.execute(
            text(
                "update chain_product set base_quantity = :quantity, base_unit = :unit, "
                "pack_count = :pack_count, dietary_tags = :tags, image_url = :image "
                "where id = :product"
            ),
            {
                "product": product_id,
                "image": image,
                "quantity": quantity,
                "unit": unit,
                "pack_count": pack_count,
                "tags": list(tags),
            },
        )
        for zone_id, price_per_unit in price_updates:
            session.execute(
                text(
                    "update price_current set price_per_unit = :price_per_unit "
                    "where chain_product_id = :product and zone_id = :zone"
                ),
                {"product": product_id, "zone": zone_id, "price_per_unit": price_per_unit},
            )

    return CatalogQualityBackfillSummary(
        products=len(grouped),
        multipacks_fixed=multipacks_fixed,
        outliers_sanitized=outliers_sanitized,
        dietary_tagged=dietary_tagged,
        images_normalized=images_normalized,
    )


def _images_from_archive(
    response_paths: Iterable[str],
    *,
    targets: set[str],
    data_dir: Path,
    extractor: Callable[[Mapping[str, Any]], Iterator[tuple[str, str]]],
) -> tuple[dict[str, str], int]:
    """Map each target SKU to the photo of the newest response that mentions it.

    Responses are read newest first, so the first sighting of a SKU is the one kept. Files that
    are missing or unreadable are counted and skipped with a warning: one lost archive entry must
    not stop the backfill. A path that resolves outside `data_dir` is skipped the same way, so a
    bad row can never make the backfill read the rest of the disk.
    """
    root = data_dir.resolve()
    images: dict[str, str] = {}
    skipped = 0
    read: set[str] = set()
    for path in response_paths:
        if path in read:
            continue
        read.add(path)
        if len(images) == len(targets):
            break
        file = (root / path).resolve()
        if not file.is_relative_to(root):
            skipped += 1
            log.warning("skipping raw response outside the data directory %s", path)
            continue
        payload = _read_response(file)
        if payload is None:
            skipped += 1
            log.warning("skipping missing or unreadable raw response %s", path)
            continue
        for sku, image in extractor(payload):
            if sku in targets and sku not in images:
                images[sku] = image
    return images, skipped


def _read_response(path: Path) -> Mapping[str, Any] | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as body:
            payload = json.load(body)
    except OSError, ValueError, EOFError:
        return None
    return payload if isinstance(payload, Mapping) else None


# ---------------------------------------------------------------------------------------------
# Web offer windows from the archived responses (I22 E4a)
# ---------------------------------------------------------------------------------------------

#: The category a replayed response is filed under when its parser asks for one. Offers ignore
#: it: the category only matters to the catalog, and the backfill writes no catalog.
BACKFILL_CATEGORY = "backfill"


class PromotionBackfillError(ValueError):
    """The chain has no parser that reads its offers out of the archived responses."""


def _json_body(body: bytes) -> Mapping[str, Any]:
    try:
        payload = json.loads(body)
    except TypeError, ValueError:
        raise ValueError("the archived body is not JSON") from None
    if not isinstance(payload, Mapping):
        raise ValueError("the archived body is not a JSON object")
    return payload


def _dia_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Día listing page; its bootstrap answers a menu."""
    if "navigation=" not in url:
        raise ValueError("not a Día listing page")
    return parse_dia_products(_json_body(body), category_code=BACKFILL_CATEGORY)


def _gadis_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Gadis search page; stores and categories carry none."""
    if not url.startswith(SEARCH_API_URL):
        raise ValueError("not a Gadis product search page")
    return parse_gadis_products(_json_body(body), category_code=BACKFILL_CATEGORY)


def _froiz_rows(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The product rows of one archived Froiz page, in either of its two envelopes."""
    members = payload.get("hydra:member")
    if not isinstance(members, list):
        return []
    if members and isinstance(members[0], list):
        members = members[0]
    return [row for row in members if isinstance(row, Mapping)]


def _froiz_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Froiz page; the sitemap, coverage and categories carry none."""
    if url == SITEMAP_URL or not url.startswith((PRODUCTS_API_URL, BASE_WEB_URL)):
        raise ValueError("not a Froiz product page")
    products = [
        product
        for row in _froiz_rows(_json_body(body))
        if (product := parse_froiz_product(row)) is not None
    ]
    return products


def _aldi_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Aldi page: the Algolia listings and the weekly offers.

    The facets query (posted without a `?category=` in the archive name) answers the category
    tree and no hits at all, so it is no product page. `valid_category_codes` is left unset:
    it only picks the category a product is filed under, and a placeholder would hide the real
    one without dropping anything.
    """
    payload = _json_body(body)
    if url.startswith(OFFERS_CURRENT_URL):
        offers = payload.get("algoliaDataMap")
        if not isinstance(offers, Mapping):
            raise ValueError("the Aldi offers answer carries no products")
        products: list[ProductObservation] = []
        for object_id, raw in offers.items():
            if not isinstance(raw, Mapping):
                continue
            entry = dict(raw)
            if not str(entry.get("objectID") or "").strip():
                entry["objectID"] = str(object_id)
            product = parse_aldi_product(entry, default_category_code=BACKFILL_CATEGORY)
            if product is not None:
                products.append(product)
        return products
    if url.startswith(ALGOLIA_QUERY_URL) and "?" in url:
        return parse_aldi_products(payload, default_category_code=BACKFILL_CATEGORY)
    raise ValueError("not an Aldi product listing")


#: The archived Lupa URL of a category page (`{STORE_PREFIX}/{code}?p={page}`); the home is not
#: one, as the live crawl only reads products from the paginated category pages.
_LUPA_LISTING_RE = re.compile(rf"^{re.escape(LUPA_STORE_PREFIX)}/.+\?p=\d+$")
#: The archived El Corte Inglés listing URLs: the section page and its numeric pagination.
_ECI_LISTING_RE = re.compile(rf"^{re.escape(ECI_STORE_PREFIX)}/[a-z0-9-]+/(?:\d+/)?$")


def _html_body(body: bytes) -> str:
    """The archived HTML as text, decoded the way the live crawl decodes it."""
    return body.decode("utf-8", errors="replace")


def _lupa_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Lupa category page; the home carries none."""
    if not _LUPA_LISTING_RE.match(url):
        raise ValueError("not a Lupa product page")
    return parse_lupa_products(_html_body(body), category_code=BACKFILL_CATEGORY)


def _alimerka_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived Alimerka grid; the zip lookup and the home carry none."""
    if not url.startswith(f"{GRID_URL}?cgid="):
        raise ValueError("not an Alimerka product grid")
    return parse_alimerka_grid(_html_body(body), category_code=BACKFILL_CATEGORY)


def _elcorteingles_observations(url: str, body: bytes) -> list[ProductObservation]:
    """The products of one archived El Corte Inglés listing; no other page carries any."""
    if not _ECI_LISTING_RE.match(url):
        raise ValueError("not an El Corte Inglés product listing")
    return parse_eci_products(_html_body(body), category_code=BACKFILL_CATEGORY)


#: How to read the products out of one archived body, by chain (`url`, `body`) → observations.
#: A parser raises for a body of its chain that is no product page (Día's bootstrap menu, Aldi's
#: facets) or that it cannot read, and the backfill counts any such error as unreadable.
PROMOTION_PARSERS: dict[str, Callable[[str, bytes], list[ProductObservation]]] = {
    "dia": _dia_observations,
    "gadis": _gadis_observations,
    "froiz": _froiz_observations,
    "aldi": _aldi_observations,
    "lupa": _lupa_observations,
    "alimerka": _alimerka_observations,
    "elcorteingles": _elcorteingles_observations,
}


@dataclass(frozen=True, slots=True)
class RunPromotionBackfill:
    """What replaying one archived run did, for the caller to log and for tests to assert.

    `files` counts the archive entries the run names, of which `missing`, `outside` and
    `unreadable` are the ones skipped; the windows are counted as `inserted`, `covered`
    (already there), `closed`, `capped` and `conflicts` (a same-day offer already written).
    """

    run_id: int
    zone_code: str
    day: date
    status: str
    files: int = 0
    missing: int = 0
    outside: int = 0
    unreadable: int = 0
    unknown_products: int = 0
    inserted: int = 0
    covered: int = 0
    closed: int = 0
    capped: int = 0
    conflicts: int = 0

    def message(self) -> str:
        """The one line this run contributes to the summary."""
        return (
            f"run {self.run_id} ({self.zone_code}, {self.day.isoformat()}, {self.status}): "
            f"{self.files} files, {self.inserted} inserted, {self.covered} covered, "
            f"{self.closed} closed, {self.capped} capped, {self.conflicts} conflicts, "
            f"{self.unknown_products} unknown products, {self.missing} missing, "
            f"{self.outside} outside, {self.unreadable} unreadable"
        )


@dataclass(frozen=True, slots=True)
class PromotionBackfillSummary:
    """What the backfill did run by run, and the total the CLI prints last."""

    runs: tuple[RunPromotionBackfill, ...]
    skipped_runs: int

    @property
    def files(self) -> int:
        return sum(run.files for run in self.runs)

    @property
    def missing(self) -> int:
        return sum(run.missing for run in self.runs)

    @property
    def outside(self) -> int:
        return sum(run.outside for run in self.runs)

    @property
    def unreadable(self) -> int:
        return sum(run.unreadable for run in self.runs)

    @property
    def unknown_products(self) -> int:
        return sum(run.unknown_products for run in self.runs)

    @property
    def inserted(self) -> int:
        return sum(run.inserted for run in self.runs)

    @property
    def covered(self) -> int:
        return sum(run.covered for run in self.runs)

    @property
    def closed(self) -> int:
        return sum(run.closed for run in self.runs)

    @property
    def capped(self) -> int:
        return sum(run.capped for run in self.runs)

    @property
    def conflicts(self) -> int:
        return sum(run.conflicts for run in self.runs)

    def message(self) -> str:
        """The one-line total the CLI prints after the runs."""
        return (
            f"promotions: {len(self.runs)} runs, {self.files} files, {self.missing} missing, "
            f"{self.outside} outside the data directory, {self.unreadable} unreadable, "
            f"{self.unknown_products} unknown products, {self.inserted} windows inserted, "
            f"{self.covered} covered, {self.closed} closed, {self.capped} capped, "
            f"{self.conflicts} conflicts, {self.skipped_runs} runs skipped"
        )

    def lines(self) -> list[str]:
        """The summary of each run and the total, as the CLI prints them."""
        return [run.message() for run in self.runs] + [self.message()]


def backfill_promotions(
    chain_code: str,
    *,
    data_dir: Path,
    zone_code: str | None = None,
    database_url: str | None = None,
) -> PromotionBackfillSummary:
    """Write the web offer windows the archived responses of `chain_code` show, in one pass.

    Each `ingest_run` that archived responses is replayed in the order it happened, one
    transaction per run, through the parsers of its adapter and the as-of writer of the store.
    The day of the run is the day of its last archived response, so every window lands where
    the live run would have written it. Prices, sightings and availability are left alone: the
    backfill only adds and shortens `promotion` rows, and running it twice changes nothing.
    """
    parser = PROMOTION_PARSERS.get(chain_code)
    if parser is None:
        raise PromotionBackfillError(
            f"no archived offer parser for chain '{chain_code}'; it has one of "
            f"{', '.join(sorted(PROMOTION_PARSERS))}"
        )

    runs, skipped = _promotion_runs(database_url, chain_code=chain_code, zone_code=zone_code)
    root = data_dir.resolve()
    summaries = [
        _backfill_promotion_run(
            database_url, run=run, parser=parser, root=root, chain_code=chain_code
        )
        for run in runs
    ]
    return PromotionBackfillSummary(runs=tuple(summaries), skipped_runs=skipped)


def _promotion_runs(
    database_url: str | None, *, chain_code: str, zone_code: str | None
) -> tuple[list[Any], int]:
    """The runs to replay, per zone and oldest first, and how many the chain has with no zone."""
    params: dict[str, Any] = {"chain": chain_code}
    zone_filter = ""
    if zone_code is not None:
        zone_filter = "and z.code = :zone "
        params["zone"] = zone_code
    with session_scope(database_url) as session:
        skipped = session.execute(
            text(
                "select count(*) from ingest_run i join chain c on c.id = i.chain_id "
                "where c.code = :chain and i.zone_id is null "
                "and exists (select 1 from raw_response r where r.run_id = i.id)"
            ),
            {"chain": chain_code},
        ).scalar_one()
        runs = session.execute(
            text(
                "select i.id, i.chain_id, i.status, i.zone_id, z.code as zone_code, "
                "max(r.fetched_at) as fetched_at "
                "from ingest_run i "
                "join chain c on c.id = i.chain_id "
                "join zone z on z.id = i.zone_id "
                "join raw_response r on r.run_id = i.id "
                "where c.code = :chain "
                + zone_filter
                + "group by i.id, i.chain_id, i.status, i.zone_id, z.code "
                "order by z.code, i.started_at, i.id"
            ),
            params,
        ).all()
    return list(runs), skipped


@dataclass(frozen=True, slots=True)
class _ReplayedArchive:
    """The products one archived run shows and the day it observed them."""

    observations: dict[str, ProductObservation]
    day: date
    files: int
    missing: int
    outside: int
    unreadable: int


def _backfill_promotion_run(
    database_url: str | None,
    *,
    run: Any,
    parser: Callable[[str, bytes], list[ProductObservation]],
    root: Path,
    chain_code: str,
) -> RunPromotionBackfill:
    """Replay one archived run in its own transaction and report what it wrote."""
    with session_scope(database_url) as session:
        replay = _observations_from_archive(
            session,
            run_id=run.id,
            parser=parser,
            root=root,
            chain_code=chain_code,
            zone_code=run.zone_code,
        )
        unknown = 0
        known = dict(
            session.execute(
                text(
                    "select p.chain_sku, p.id from chain_product p "
                    "where p.chain_id = :chain "
                    "and p.chain_sku = any(cast(:skus as text[]))"
                ),
                {"chain": run.chain_id, "skus": list(replay.observations)},
            ).all()
        )
        inserted = covered = closed = capped = conflicts = 0
        for sku, product in replay.observations.items():
            product_id = known.get(sku)
            if product_id is None:
                unknown += 1
                continue
            if not product.price_is_current:
                # Seen with the last price the source knows: the live store leaves it alone.
                continue
            offer = web_offer_decision(product)
            if offer.is_offer:
                written = record_web_offer_as_of(
                    session,
                    chain_id=run.chain_id,
                    zone_id=run.zone_id,
                    product_id=product_id,
                    product=product,
                    reference_price=offer.reference_price,
                    run_id=run.id,
                    observed_on=replay.day,
                )
                inserted += written.inserted
                covered += written.covered
                capped += written.capped
                conflicts += written.conflict
                closed += written.closed
            elif run.status == "succeeded":
                # A partial or failed run may not have seen the product at all: it records
                # offers but closes nothing, as the live store does with its final status.
                closed += close_web_offers_as_of(
                    session,
                    product_id=product_id,
                    zone_id=run.zone_id,
                    observed_on=replay.day,
                )

    return RunPromotionBackfill(
        run_id=run.id,
        zone_code=run.zone_code,
        day=replay.day,
        status=run.status,
        files=replay.files,
        missing=replay.missing,
        outside=replay.outside,
        unreadable=replay.unreadable,
        unknown_products=unknown,
        inserted=inserted,
        covered=covered,
        closed=closed,
        capped=capped,
        conflicts=conflicts,
    )


def _observations_from_archive(
    session: Session,
    *,
    run_id: int,
    parser: Callable[[str, bytes], list[ProductObservation]],
    root: Path,
    chain_code: str,
    zone_code: str,
) -> _ReplayedArchive:
    """Parse the archived responses of one run, first sighting of a SKU winning as in a crawl.

    A path that resolves outside `DATA_DIR` is skipped with a warning, so a bad row can never
    make the backfill read the rest of the disk. A missing file and a body the parser cannot
    read are counted and skipped: one lost archive entry must not stop the rest of the run.
    """
    rows = session.execute(
        text(
            "select r.url, r.path, r.fetched_at, r.status_code, r.sha256, i.status "
            "from raw_response r join ingest_run i on i.id = r.run_id "
            "where r.run_id = :run order by r.id"
        ),
        {"run": run_id},
    ).all()
    observations: dict[str, ProductObservation] = {}
    if chain_code == "elcorteingles" and any(row.status_code is None for row in rows):
        day = rows[0].fetched_at.astimezone(UTC).date()
        try:
            if rows[0].status != "succeeded":
                raise ValueError("Unpublished ECI capture")
            catalog = replay_grid(root, rows, zone_code)
            observations = catalog.products()
        except ValueError, OSError, EOFError, zlib.error:
            log.warning("skipping unverified ECI grid run %s", run_id)
            return _ReplayedArchive({}, day, len(rows), 0, 0, 1)
        return _ReplayedArchive(observations, day, len(rows), 0, 0, 0)
    eci_source = None
    missing = outside = unreadable = 0
    seen: set[str] = set()
    for row in rows:
        if chain_code == "elcorteingles" and row.status_code in (401, 403, 429):
            log.warning("skipping ECI run %s: HTTP %s", run_id, row.status_code)
            observations.clear()
            unreadable += 1
            break
        if row.path in seen:
            continue
        seen.add(row.path)
        file = (root / row.path).resolve()
        if not file.is_relative_to(root):
            outside += 1
            log.warning("skipping raw response outside the data directory %s", row.path)
            continue
        try:
            body = gzip.decompress(file.read_bytes())
        except FileNotFoundError:
            missing += 1
            log.warning("skipping missing raw response %s", row.path)
            continue
        except OSError, EOFError, zlib.error:
            unreadable += 1
            log.warning("skipping unreadable raw response %s", row.path)
            continue
        if chain_code == "elcorteingles" and _ECI_LISTING_RE.match(row.url):
            label = eci_delivery_postcode(_html_body(body))
            if eci_source is None:
                eci_source = online_listing_zone(zone_code, label)
            if label != eci_source:
                # A late mismatch invalidates the run, including offers on earlier pages.
                log.warning("skipping ECI run %s: mixed or missing labels", run_id)
                observations.clear()
                unreadable += 1
                break
        try:
            products = parser(row.url, body)
        except Exception as error:  # an odd body must not abort the rest of the run
            unreadable += 1
            log.warning(
                "skipping the %s response %s the parser cannot read (%s)",
                chain_code,
                row.path,
                type(error).__name__,
            )
            continue
        for product in products:
            observations.setdefault(product.sku, product)
    return _ReplayedArchive(
        observations=observations,
        # The run is observed when its last response arrived, as a live run is when its crawl
        # ends; its day is that one in UTC, the day `_record_web_price_window` would derive.
        day=max(row.fetched_at for row in rows).astimezone(UTC).date(),
        files=len({row.path for row in rows}),
        missing=missing,
        outside=outside,
        unreadable=unreadable,
    )
