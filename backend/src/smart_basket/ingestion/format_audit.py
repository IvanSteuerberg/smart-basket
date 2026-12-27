"""Replay archived RadarSuper listings without creating a client or writing products."""

import gzip
import hashlib
import json
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.carrefour import (
    BASE_URL,
    _read_listing,
    has_next_page,
    parse_radarsuper_category_links,
)
from smart_basket.ingestion.carrefour_offers import API_PREFIX
from smart_basket.ingestion.carrefour_offers import BASE_URL as OFFERS
from smart_basket.ingestion.quality import derived_price_per_unit
from smart_basket.ingestion.sizes import comparable_size, product_measures, size_text
from smart_basket.ingestion.store import _flyer_date, _quality_checked


@dataclass
class Archive:
    chain: str
    counts: Counter = field(default_factory=Counter)
    products: dict[str, ProductObservation] = field(default_factory=dict)
    expected: set[str] = field(default_factory=set)
    found: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    items: list[dict] = field(default_factory=list)

    def read(self, root: Path, url: str, path: str, digest: str, status: int) -> None:
        """Only successful responses matching their recorded SHA-256 contribute evidence."""
        src = (root / path).resolve()
        if not src.is_relative_to(root.resolve() / "raw" / self.chain):
            raise ValueError("archive outside the chain directory")
        try:
            with gzip.open(src) as stream:
                body = stream.read()
            if hashlib.sha256(body).hexdigest() != digest:
                self.counts["bad_digest"] += 1
                return
            html = body.decode()
        except FileNotFoundError:
            self.counts["missing_files"] += 1
            return
        except OSError, EOFError, UnicodeDecodeError, zlib.error:
            self.counts["unreadable_files"] += 1
            return
        self.counts["verified_files"] += 1
        if status != 200:
            self.counts["http_errors"] += 1
        elif self.chain == "carrefour" and url.startswith(OFFERS + API_PREFIX):
            try:
                items = json.loads(html)["results"]["items"]
                if not isinstance(items, list):
                    raise TypeError
            except ValueError, KeyError, TypeError:
                self.counts["invalid_offer_pages"] += 1
                return
            self.items.extend(item for item in items if isinstance(item, dict))
            self.counts["offer_pages"] += 1
        elif url == f"{BASE_URL}/{self.chain}":
            self.counts["indexes"] += 1
            self.expected.update(p for _, p in parse_radarsuper_category_links(html, self.chain))
        elif url.startswith(f"{BASE_URL}/{self.chain}/c/"):
            listing = url.removeprefix(BASE_URL)
            self.found.add(listing)
            category, _, page = listing.partition("/pagina/")
            number = int(page or 1)
            if has_next_page(html, category, number):
                self.expected.add(f"{category}/pagina/{number + 1}")
            products, skipped = _read_listing(html, self.chain, category.split("/")[-1])
            self.counts["unreadable_cards"] += len(skipped)
            self.skipped.update(skipped)
            for sku, product in products.items():
                self.products.setdefault(sku, product)
        else:
            self.counts["other_responses"] += 1


def web_offers(product: ProductObservation, observed: date) -> Counter:
    """Reconstruct offer mechanics and inclusive dates as stored by _replace_offers."""
    offers = Counter()
    for offer in product.offers:
        start = _flyer_date(offer.valid_from) or observed
        end = _flyer_date(offer.valid_until)
        if end and end < max(start, observed):
            continue
        if end and end > start + timedelta(days=366):
            end = None
        offers[
            offer.kind,
            offer.promo_price,
            offer.percent,
            offer.buy_n,
            offer.pay_m,
            offer.requires_loyalty,
            start,
            end,
        ] += 1
    return offers


def differences(chain: str, product: ProductObservation, row, *, check_price: bool) -> list[str]:
    """Compare the declared size separately from any conversion to the canonical unit."""
    product = _quality_checked(product)
    stated = product.base_quantity, product.base_unit, product.pack_count
    label = size_text(chain, product.name, product.packaging)
    measures = product_measures(*stated, label, product.packaging)
    comparable = comparable_size(stated, measures, row.canonical_unit)
    current = row.base_quantity, row.base_unit, row.pack_count
    declared = current
    if row.stated_quantity is not None:
        declared = row.stated_quantity, row.stated_unit, row.stated_pack_count
    checks = {
        "declared": stated != declared,
        "comparable": comparable != current,
        "measures": measures != {k: Decimal(v) for k, v in row.measures.items()},
        "availability": product.price_is_current != row.is_available,
    }
    if check_price and product.price_is_current:
        rate = product.price_per_unit
        if comparable != stated:
            rate = derived_price_per_unit(product.price, *comparable)
        checks["price"] = product.price != row.price
        checks["unit_price"] = rate != row.price_per_unit
        checks["announced_previous"] = (
            product.announced_previous_price != row.announced_previous_price
        )
    return [key for key, changed in checks.items() if changed]
