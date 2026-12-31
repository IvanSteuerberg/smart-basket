"""What a chain adapter observes, independent of the chain and of the database.

The adapter yields observations while it crawls; `collect` folds them into one result so the
persistence layer never has to know which chain produced them (decision 0006, NFR-12).
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

type BaseUnit = Literal["kg", "l", "ud"]
type RunStatus = Literal["running", "succeeded", "partial", "failed"]
type FinalStatus = Literal["succeeded", "partial", "failed"]


@dataclass(frozen=True, slots=True)
class CategoryObservation:
    """A category of the chain's tree; `parent_code` is None for the roots."""

    code: str
    name: str
    parent_code: str | None


type OfferKind = Literal["promo_price", "percent_off", "nxm", "second_unit", "loyalty_price"]


@dataclass(frozen=True, slots=True)
class OfferObservation:
    """An offer the product's shelf price does not include (decision 0007, point 6).

    A price for the chain's card or app (`loyalty_price`, `requires_loyalty`), an offer that
    starts later (`promo_price` from `valid_from`), or a mechanic that needs several units
    (`nxm`: buy `buy_n`, pay `pay_m`; `second_unit`: the second at `percent` off). The store
    keeps them as `promotion` rows of the product, replaced at every run that sees it, and the
    optimizer applies them on the shopping date. Dates are ISO strings and both ends count;
    no `valid_from` means from the run, no `valid_until` means while the chain shows it.
    """

    kind: OfferKind
    source: Literal["web", "flyer"]
    promo_price: Decimal | None = None
    percent: Decimal | None = None
    buy_n: int | None = None
    pay_m: int | None = None
    requires_loyalty: bool = False
    valid_from: str | None = None
    valid_until: str | None = None
    label: str | None = None


@dataclass(frozen=True, slots=True)
class ProductObservation:
    """A product as sold by the chain, with its size and the price seen in one crawl.

    Flyer-borne observations may also carry the regular (pre-offer) price, a temporary-item
    flag and the offer validity dates; the controlled-staples retention of decision 0006
    reads them to keep staples sellable after the flyer that carried them rotates away.

    `price_is_current` is false when the source shows the price only as the last one known
    (RadarSuper: «Último precio conocido, a 1 dic»): the product stays in the catalog but is
    not on sale in the zone, and its recorded price is left as it was.

    `announced_previous_price` is the previous price the chain itself announces when it lowers
    a price (Mercadona: «antes 5,00 €»). It is not an offer: the price is the regular one, so it
    never travels with `regular_price` or a promotion row.
    """

    sku: str
    name: str
    packaging: str | None
    url: str | None
    category_code: str
    base_quantity: Decimal | None
    base_unit: BaseUnit | None
    pack_count: int
    price: Decimal
    price_per_unit: Decimal | None
    image_url: str | None = None
    regular_price: Decimal | None = None
    is_temporary: bool = False
    valid_from: str | None = None
    valid_until: str | None = None
    dietary_tags: tuple[str, ...] = ()
    offers: tuple[OfferObservation, ...] = ()
    price_is_current: bool = True
    announced_previous_price: Decimal | None = None
    # Exact published figure, only when read directly from the flyer price box.
    flyer_price_text: str | None = None


@dataclass(frozen=True, slots=True)
class RawResponse:
    """HTTP response or public DOM snapshot (no HTTP status), archived with the run."""

    url: str
    status_code: int | None
    body: bytes


@dataclass(frozen=True, slots=True)
class CrawlError:
    """A request that failed, reported without aborting the rest of the crawl (NFR-09)."""

    url: str
    error: str
    # Optional, sanitized diagnostics do not change the identity of a failure.
    request_context: str | None = field(default=None, kw_only=True, compare=False)

    def as_record(self) -> dict[str, str]:
        record = {"url": self.url, "error": self.error}
        if self.request_context:
            record["request_context"] = self.request_context
        return record


@dataclass(frozen=True, slots=True)
class SkippedProduct(CrawlError):
    """A product the parser dropped; a small share of them does not spoil the run."""


@dataclass(frozen=True, slots=True)
class OfferError(CrawlError):
    """An offer source that failed apart from the catalog: it is recorded, but the catalog is
    whole, so the run keeps its status and may still close out the products it did not see."""


type Observation = CategoryObservation | ProductObservation | RawResponse | CrawlError


@dataclass(frozen=True, slots=True)
class CrawlResult:
    """Everything one crawl produced, deduplicated, plus how it ended."""

    categories: tuple[CategoryObservation, ...]
    products: tuple[ProductObservation, ...]
    raw: tuple[RawResponse, ...]
    errors: tuple[CrawlError, ...]
    status: FinalStatus
    complete: bool


class ChainAdapter(Protocol):
    """One adapter per chain (NFR-12): crawls a zone and yields what it observes.

    An adapter may also declare `zone_kind`, the `zone.kind` its zone codes refer to (for
    example `warehouse` for Mercadona or `postal_code` for Dia). It stays optional so adapters
    and test fakes written before it keep working: the store reads it with `getattr` and falls
    back to `warehouse`.
    """

    chain_code: str

    def crawl(self, zone_code: str, *, max_categories: int | None = None) -> Iterator[Observation]:
        """Yield categories, products, raw responses and per-request errors for one zone."""
        ...


def collect(
    adapter: ChainAdapter, zone_code: str, *, max_categories: int | None = None
) -> CrawlResult:
    """Consume an adapter once, keeping the first sighting of every category and product.

    A failure that escapes the adapter (for example the category tree request) ends the run as
    `failed`, and so does a crawl whose requests failed without a single product (refused by the
    site); other errors the adapter reports per request make it `partial`. Products the parser
    had to drop are recorded but tolerated at 1 % of those seen (at least one), so a single
    broken item does not spoil a whole catalog. A run is complete only when it was not limited
    and ended without hard errors and with at least one product, so a broken or empty crawl can
    never mark products unavailable.
    """

    categories: dict[str, CategoryObservation] = {}
    products: dict[str, ProductObservation] = {}
    raw: list[RawResponse] = []
    errors: list[CrawlError] = []
    skipped = 0
    hard_error = False
    failed = False
    try:
        for observation in adapter.crawl(zone_code, max_categories=max_categories):
            match observation:
                case SkippedProduct():
                    errors.append(observation)
                    skipped += 1
                case OfferError():
                    errors.append(observation)
                case CategoryObservation():
                    categories.setdefault(observation.code, observation)
                case ProductObservation():
                    products.setdefault(observation.sku, observation)
                case RawResponse():
                    raw.append(observation)
                case CrawlError():
                    errors.append(observation)
                    hard_error = True
    except Exception as exc:  # a chain failure must not stop the run bookkeeping
        failed = True
        url = getattr(exc, "url", None) or zone_code
        errors.append(CrawlError(url=str(url), error=str(exc)))

    status: FinalStatus
    if failed or (hard_error and not products):
        status = "failed"
    elif hard_error or skipped > _allowed_skips(len(products)):
        status = "partial"
    else:
        status = "succeeded"
    complete = status == "succeeded" and max_categories is None and bool(products)
    return CrawlResult(
        categories=tuple(categories.values()),
        products=tuple(products.values()),
        raw=tuple(raw),
        errors=tuple(errors),
        status=status,
        complete=complete,
    )


def _allowed_skips(products_seen: int) -> int:
    """Tolerate 1 % of the products seen as parser drops, and at least one in small catalogs."""
    return max(1, products_seen // 100)
