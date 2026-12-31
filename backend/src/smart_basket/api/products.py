"""Supermarket-style catalog: sections, products and product detail (iteration 12, task E4).

The web browses the chain products by taxonomy section, searches them by folded text and opens a
product with its alternatives. Prices are read from the zone of each chain's active stores in
León, so a product is listed only when that zone sells it with a current price. Everything here
is read-only and answerable in a couple of queries.
"""

from __future__ import annotations

import re
import threading
import time
from array import array
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, computed_field
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.lexicon_cache import search_forms_for
from smart_basket.api.price_signals import PriceSignal, read_signals
from smart_basket.api.recommendations import get_today
from smart_basket.api.unit_price import UNIT_PRICE_SQL, pack_quantity, unit_price_text
from smart_basket.api.zones import _CHAIN_ZONE, _CHAIN_ZONE_ON_DAY, VERIFIED_ZONE_SQL
from smart_basket.brands import Brands, brand_parts, brands_for
from smart_basket.config import get_settings
from smart_basket.db.engine import get_session
from smart_basket.flyers.eci_store import AdvertisedPrice, advertised_price
from smart_basket.ingestion.verified_sizes import listed_pieces
from smart_basket.navigation.freshness import expired
from smart_basket.navigation.service import KeyedCache
from smart_basket.offer_choices import CanonicalOut, VarietyChoice, detail_choices
from smart_basket.packet_counts import counts_packets, whole_lot_only
from smart_basket.photos import (
    COPIED_SQL,
    USABLE_PHOTO_SQL,
    PhotoUrl,
    VariantPhoto,
    large_photo,
    variant_photos,
)
from smart_basket.preprocessor.diapers import reviewed_label
from smart_basket.preprocessor.rules_es import CONNECTORS
from smart_basket.preprocessor.text import fold, tokenize
from smart_basket.price_quality import CHECKOUT_OFFER_SQL, FRESH_PRICE_SQL
from smart_basket.recommender.explanation import decimal_text

router = APIRouter(tags=["catalog"])

SessionDep = Annotated[Session, Depends(get_session)]

SORTS = ("relevance", "popular", "unit_price", "price", "name")
MAX_PAGE_SIZE = 60
ALTERNATIVES_LIMIT = 12
#: The sections summary changes only when the catalog changes; reuse it across a session.
SECTIONS_TTL_SECONDS = 600.0
#: Neither does the order of the whole catalog: reuse it across a session instead of sorting
#: every product or canonical again for each page of a listing without search or product filters.
CATALOG_ORDER_TTL_SECONDS = 600.0

SIZE_ERROR = "El tamaño de la página debe estar entre 1 y 60."
#: No listing is this long, and the offset of the page has to fit in a `bigint`.
MAX_PAGE = 1_000_000
PAGE_ERROR = f"La página debe estar entre 1 y {MAX_PAGE}."
SORT_ERROR = "El orden debe ser relevance, popular, unit_price, price o name."
SECTION_ERROR = "La sección no existe."
CATEGORY_ERROR = "La categoría no existe."
PRODUCT_ERROR = "El producto no existe o no está disponible."
NEAR_PAIR_ERROR = "Debes indicar la latitud y la longitud juntas."
MODE_ERROR = "El modo debe ser walk o car."
LATITUDE_ERROR = "La latitud debe estar entre -90 y 90."
LONGITUDE_ERROR = "La longitud debe estar entre -180 y 180."
MIN_PRICE_ERROR = "El precio mínimo no puede ser negativo."
MAX_PRICE_ERROR = "El precio máximo no puede ser negativo."
PRICE_RANGE_ERROR = "El precio mínimo no puede ser mayor que el precio máximo."
TRAVEL_MODES = ("walk", "car")

#: Product joined with its chosen zone and a current price. `{products}` is the relation the
#: products are read from and `{chain}` the place of the join with their chain, which not every
#: query reads.
_PRICED_PRODUCT_FROM_TEMPLATE = """
from {products} cp
{chain}
join chosen cz on cz.chain_id = cp.chain_id
join chain_product_zone cpz
    on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
join shelf_prices pc
    on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
"""
_CHAIN_JOIN = "join chain ch on ch.id = cp.chain_id"

#: Active product joined with its chain and chosen zone with a current price.
_ACTIVE_PRICED_PRODUCT_FROM = _PRICED_PRODUCT_FROM_TEMPLATE.format(
    products="chain_product", chain=_CHAIN_JOIN
)

#: Active promotions today in each chain's chosen zone, split by target kind once per query
#: so `_PROMO_ACTIVE_SQL` probes tiny materialized sets instead of scanning `promotion_target`
#: for every product in the catalog.
_PROMO_CTES = f"""
active_promos as materialized (
    select distinct pr.id, pr.chain_id, cz.zone_id, pr.applied_in_price, pr.promo_price,
           upper_inf(pr.valid) as undated
    from promotion pr
    join chosen cz on cz.chain_id = pr.chain_id
    left join promotion_zone pz on pz.promotion_id = pr.id
    where pr.valid @> (select day from catalog_day)
      and {CHECKOUT_OFFER_SQL.format(alias="pr")}
      and (pz.promotion_id is null or pz.zone_id = cz.zone_id)
),
promo_products as materialized (
    select distinct ap.chain_id, pt.chain_product_id
    from active_promos ap
    join promotion_target pt on pt.promotion_id = ap.id
    join shelf_prices pc on pc.chain_product_id = pt.chain_product_id and pc.zone_id = ap.zone_id
    where pt.chain_product_id is not null
      and (not ap.applied_in_price or ap.promo_price = pc.price)
      and (not ap.undated or {FRESH_PRICE_SQL})
),
promo_canonicals as materialized (
    select distinct ap.chain_id, pt.canonical_id
    from active_promos ap
    join promotion_target pt on pt.promotion_id = ap.id
    where pt.canonical_id is not null
),
promo_categories as materialized (
    select distinct ap.chain_id, pt.category_id
    from active_promos ap
    join promotion_target pt on pt.promotion_id = ap.id
    where pt.category_id is not null
)
"""

#: Whether a promotion of the product's chain is active today in the product's chosen zone.
#: Requires `_PROMO_CTES` in the enclosing WITH clause.
_PROMO_ACTIVE_SQL = """
exists (
    select 1 from promo_products pp
    where pp.chain_id = cp.chain_id and pp.chain_product_id = cp.id
)
or exists (
    select 1 from promo_canonicals pc_promo
    where pc_promo.chain_id = cp.chain_id and pc_promo.canonical_id = cp.canonical_id
)
or exists (
    select 1 from promo_categories pcat
    where pcat.chain_id = cp.chain_id and pcat.category_id = ec.id
)
"""

#: The same answer as `_PROMO_ACTIVE_SQL` for the few products of a page or a detail: each one
#: looks its own promotions up by index instead of reading every active promotion first.
#: Requires `_PROMO_GROUP_CTE` in the WITH clause and `cz`, the chosen zone, in the FROM.
_PROMO_VALID_SQL = f"""
pr.valid @> (select day from catalog_day)
and {CHECKOUT_OFFER_SQL.format(alias="pr")}
and (
    not exists (select 1 from promotion_zone pz where pz.promotion_id = pr.id)
    or exists (
        select 1 from promotion_zone pz where pz.promotion_id = pr.id and pz.zone_id = cz.zone_id
    )
)
"""
_PROMO_GROUP_CTE = f"""
promo_groups as materialized (
    select pr.chain_id, pt.canonical_id, pt.category_id
    from promotion_target pt
    join promotion pr on pr.id = pt.promotion_id
    join chosen cz on cz.chain_id = pr.chain_id
    where (pt.canonical_id is not null or pt.category_id is not null) and {_PROMO_VALID_SQL}
)
"""
# A partial crawl leaves old windows open. A discount included in the observed
# price stops being evidence of a sale once a different shelf price is seen.
_PROMO_LOOKUP_SQL = f"""
exists (
    select 1
    from promotion_target pt
    join promotion pr on pr.id = pt.promotion_id
    where pt.chain_product_id = cp.id and pr.chain_id = cp.chain_id and {_PROMO_VALID_SQL}
      and (not pr.applied_in_price or pr.promo_price = pc.price)
      and (not upper_inf(pr.valid) or {FRESH_PRICE_SQL})
)
or exists (
    select 1 from promo_groups pg
    where pg.chain_id = cp.chain_id
      and (pg.canonical_id = cp.canonical_id or pg.category_id = ec.id)
)
"""

#: Superset check over `chain_product` alone (before joining categories) to pre-narrow
#: `listed_products` via index lookup when `on_promo=true`.
_PROMO_PREFILTER_SQL = """
cp.id in (
    select pp.chain_product_id
    from promo_products pp
    union
    select cp2.id
    from promo_canonicals pc_promo
    join chain_product cp2
        on cp2.canonical_id = pc_promo.canonical_id
       and cp2.chain_id = pc_promo.chain_id
       and cp2.is_active
    union
    select cp3.id
    from promo_categories pcat
    join chain_product cp3
        on cp3.chain_id = pcat.chain_id
       and cp3.is_active
)
"""

#: A listed product: active and available in its chain's zone, with a current price.
_PRODUCT_COLUMNS = f"""
    cp.id, cp.name, cp.packaging, cp.image_url, cp.base_quantity, cp.base_unit,
    cp.pack_count, cp.dietary_tags, (cp.measures->>'ud')::numeric as stated_pieces,
    cp.chain_id, ch.code as chain_code, cp.chain_sku, ch.name as chain_name,
    pc.price, pc.last_seen_at, cp.canonical_id, canon.name as canonical_name,
    ec.id as category_id, ec.key as category_key, ec.name as category_name,
    ec.exact_only,
    ({VERIFIED_ZONE_SQL} and ({_PROMO_LOOKUP_SQL})) as on_promo
"""
#: A priced item can arrive before either taxonomy is mapped. Keep it searchable
#: and viewable by ID. Section filters and alternatives still require a real link.
_PRODUCT_CATEGORY_JOINS = """
left join canonical_product canon on canon.id = cp.canonical_id
left join chain_category ccat on ccat.id = cp.chain_category_id
left join category ec on ec.id = coalesce(canon.category_id, ccat.category_id)
"""
_PRODUCT_FROM = _ACTIVE_PRICED_PRODUCT_FROM + _PRODUCT_CATEGORY_JOINS

# Only the detail can link a missing photo to its source. For the two chains that
# use a flyer as their catalog, a retained staple can still carry an expired URL.
# Tie the offer to the same SKU, zone and observation as the current price.
_DETAIL_SOURCE_COLUMNS = """
    cz.zone_id, cp.url as retailer_url, pg.page as flyer_page,
    case
        when cp.image_url is not null and cp.image_url not like '/api/photos/%' then null
        when ch.code in ('carrefour', 'alcampo') then pg.image_url
        when ch.code in ('lidl', 'eleclerc') and exists (
            select 1 from promotion_target pt
            join promotion pr on pr.id = pt.promotion_id
            join promotion_zone pz on pz.promotion_id = pr.id
            where pt.chain_product_id = cp.id and pr.chain_id = cp.chain_id
              and pz.zone_id = cz.zone_id and pr.source = 'flyer'
              and pr.source_ref = cp.chain_sku and pr.run_id = pc.last_seen_run
              and pr.valid @> cast(:today as date) and not upper_inf(pr.valid)
        ) then cp.url
    end as flyer_url,
"""
_DETAIL_FLYER_JOINS = """
left join flyer_product fp on fp.chain_product_id = cp.id and fp.valid @> cast(:today as date)
left join flyer f on f.id = fp.flyer_id and f.chain_id = cp.chain_id
    and f.source = 'radarsuper' and f.valid @> cast(:today as date)
    and f.applies is not false and fp.page between 1 and f.pages
left join flyer_page pg on pg.flyer_id = f.id and pg.page = fp.page
"""

_PUBLIC_FLYERS = {
    "lidl": re.compile(
        r"https://www\.lidl\.es/l/folletos/[a-zA-Z0-9_-]+"
        r"(?:/view/flyer/page/(?P<page>[1-9][0-9]{0,2}))?/?"
    ),
    "eleclerc": re.compile(
        r"https://folletos\.e-leclerc\.es/eleclerc-spain/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?"
        r"(?:\?page=(?P<page>[1-9][0-9]{0,2}))?"
    ),
}

#: The products a listing can show, read before they are joined with prices and categories.
#: `{restrict}` holds the filters on the product itself and a restriction an index answers, and
#: `{materialized}` makes the planner read them first and once: it underestimates the join with
#: the chosen zone and, left to choose, may read the whole catalog or repeat the filters.
_LISTED_PRODUCTS_CTE = """
listed_products as {materialized} (
    select
        cp.id, cp.chain_id, cp.canonical_id, cp.chain_category_id, cp.name,
        cp.base_quantity, cp.base_unit, cp.pack_count, cp.dietary_tags, cp.is_active
    from chain_product cp
    where cp.is_active {restrict}
)
"""
_LISTED_PRODUCT_FROM = (
    _PRICED_PRODUCT_FROM_TEMPLATE.format(products="listed_products", chain=_CHAIN_JOIN)
    + _PRODUCT_CATEGORY_JOINS
)

_ORDERS = {
    "unit_price": (
        "(cp.base_quantity is null and cp.base_unit is distinct from 'ud'), "
        f"{UNIT_PRICE_SQL}, {FRESH_PRICE_SQL} desc, cp.name, cp.id"
    ),
    "price": f"{VERIFIED_ZONE_SQL} desc, pc.price, {FRESH_PRICE_SQL} desc, cp.name, cp.id",
    "name": f"cp.name, {FRESH_PRICE_SQL} desc, cp.id",
    # Popularity: how many chains sell the product's canonical, then the package price.
    "popular": (
        "coalesce((select count(distinct cp2.chain_id) from chain_product cp2"
        " where cp2.canonical_id = cp.canonical_id and cp2.is_active), 0) desc,"
        f" {VERIFIED_ZONE_SQL} desc, pc.price, {FRESH_PRICE_SQL} desc, cp.name, cp.id"
    ),
}


#: The product name folded the way `smart_basket.preprocessor.text.fold` does.
def _fold_sql(col: str) -> str:
    return f"translate(lower({col}), 'áàäâãéèëêíìïîóòöôõúùüûñç', 'aaaaaeeeeiiiiooooouuuunc')"


_FOLDED_NAME = _fold_sql("cp.name")

#: Characters with a meaning inside a PostgreSQL regular expression (the hyphen is literal).
_REGEX_SPECIAL = frozenset(".^$*+?()[]{}|\\")

# Resolve section membership once. Joining every active product to all top-level
# sections before resolving the product's category can exhaust the connection pool.
_SECTION_CTES = (
    _CHAIN_ZONE
    + """,
section_members as materialized (
    select cl.ancestor_id, cl.descendant_id
    from category section
    join category_closure cl on cl.ancestor_id = section.id
    where section.parent_id is null
)
"""
)

# Count each canonical once regardless of how many chains sell it.
_SECTION_COUNTS_SQL = (
    _SECTION_CTES
    + """
select cl.ancestor_id as section_id,
       count(distinct coalesce(cp.canonical_id, -cp.id)) as products
from chain_product cp
join chosen cz on cz.chain_id = cp.chain_id
join chain_product_zone cpz
    on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
join shelf_prices pc
    on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
left join canonical_product canon on canon.id = cp.canonical_id
left join chain_category ccat on ccat.id = cp.chain_category_id
join section_members cl on cl.descendant_id = coalesce(canon.category_id, ccat.category_id)
where cp.is_active
group by cl.ancestor_id
"""
)

#: One representative photo per top-level section, chosen entirely in SQL: the photo of the
#: lowest product id of the most common canonical (or leaf category) holding a photo. Canonical
#: ids and category ids are different id spaces, so `by_canonical` keeps them apart.
_SECTION_PHOTOS_SQL = (
    _SECTION_CTES
    + f""",
section_products as (
    select cl.ancestor_id as section_id, cp.id as product_id, cp.image_url,
           cp.canonical_id is not null as by_canonical,
           coalesce(cp.canonical_id, canon.category_id, ccat.category_id) as node_id
    from chain_product cp
    join chosen cz on cz.chain_id = cp.chain_id
    join chain_product_zone cpz
        on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
    join shelf_prices pc
        on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
    left join canonical_product canon on canon.id = cp.canonical_id
    left join chain_category ccat on ccat.id = cp.chain_category_id
    join section_members cl on cl.descendant_id = coalesce(canon.category_id, ccat.category_id)
    where cp.is_active and {USABLE_PHOTO_SQL}
),
photo_counts as (
    select section_id, by_canonical, node_id,
           count(*) as photos, min(product_id) as first_id
    from section_products
    group by section_id, by_canonical, node_id
),
chosen_group as (
    select distinct on (section_id) section_id, by_canonical, node_id
    from photo_counts
    order by section_id, photos desc, first_id
)
select distinct on (sp.section_id) sp.section_id, sp.image_url
from section_products sp
join chosen_group cg
    on cg.section_id = sp.section_id
    and cg.by_canonical = sp.by_canonical
    and cg.node_id = sp.node_id
order by sp.section_id, (sp.image_url !~ '{COPIED_SQL}'), sp.product_id
"""
)


# Response models -----------------------------------------------------------


class SectionSummary(BaseModel):
    key: str
    name: str
    products: int
    image_url: PhotoUrl


class SectionsResponse(BaseModel):
    sections: list[SectionSummary]


class ProductOut(BaseModel):
    id: int
    name: str
    brand: str | None
    private_label: bool
    packaging: str | None
    image_url: PhotoUrl
    chain: str
    price: str
    price_seen_at: datetime
    unit_price: str | None
    base_unit: str | None
    base_quantity: str | None
    #: Total per retail pack, e.g. 0.3 kg for three individually wrapped 100 g pieces.
    pack_quantity: str | None
    #: A count can be known alongside the weight, e.g. four yoghurt pots in 500 g.
    pack_pieces: int | None
    canonical: CanonicalOut | None
    #: Wave 0 contract: populated from `chain_product.dietary_tags` when available.
    dietary_tags: list[str] = Field(default_factory=list)
    #: True when a promotion of the chain is valid today in the product's chosen zone.
    on_promo: bool = False


class ProductsResponse(BaseModel):
    items: list[ProductOut]
    total: int
    page: int
    size: int


class ProductDetail(ProductOut):
    alternatives: list[ProductOut]
    variant_photos: list[VariantPhoto] = Field(default_factory=list)
    variety_choices: list[VarietyChoice] = Field(default_factory=list)
    #: The retailer's item page, opened only on request if the photo fails.
    retailer_url: str | None = None
    flyer_url: str | None = None
    flyer_page: int | None = None
    advertised_price: AdvertisedPrice | None = None
    #: What the recorded prices say of it today (FR-43).
    price_signal: PriceSignal = Field(default_factory=PriceSignal)

    @computed_field
    @property
    def image_full_url(self) -> str | None:
        """The photo as the chain publishes it: a page of its own shows it large."""
        return large_photo(self.image_url)


# Helpers -------------------------------------------------------------------


def _regex_escape(word: str) -> str:
    return "".join(
        "\\" + character if character in _REGEX_SPECIAL else character for character in word
    )


def _word_regex_body(word: str) -> str:
    """Alternation of `word` and its -s/-es plural or singular variants."""
    variants = {word, word + "s", word + "es"}
    if word.endswith("s") and len(word) > 1:
        variants.add(word[:-1])
    if word.endswith("es") and len(word) > 2:
        variants.add(word[:-2])
    return "|".join(
        _regex_escape(variant) for variant in sorted(variants, key=len, reverse=True) if variant
    )


def _word_pattern(word: str) -> str:
    """Whole-word pattern for `word`, tolerating a plural -s or -es on either side."""
    body = _word_regex_body(word)
    return rf"(^|[^a-z0-9])({body})([^a-z0-9]|$)"


def _start_pattern(word: str) -> str:
    """Start-of-string whole-word pattern for `word`, tolerating plural -s or -es."""
    body = _word_regex_body(word)
    return rf"^({body})([^a-z0-9]|$)"


def _phrase_pattern(phrase: str) -> str:
    """Whole-word pattern for a phrase, tolerating a plural -s or -es on each word."""
    body = r"[^a-z0-9]+".join(f"({_word_regex_body(word)})" for word in phrase.split() if word)
    return rf"(^|[^a-z0-9])({body})([^a-z0-9]|$)"


def _relevance_rank_sql(
    name_columns: Sequence[str], has_categories: bool, canonical_column: str = "cp.canonical_id"
) -> str:
    """Deterministic relevance rank of `q` against the given folded name columns.

    Level 0 is an exact name match or a category-form match whose name starts with the query;
    level 1 is a canonical prefix match of the whole normalized phrase; level 2 is a category
    subtree match or a prefix match of the first word; level 3 is a plain all-words match.
    A canonical that a leaf the query names stood for (`canonical_column`, decision 0036) ranks
    as one below it.
    """
    folded = [_fold_sql(column) for column in name_columns]
    exact = " or ".join(f"{name} = :q_norm" for name in folded)
    phrase = " or ".join(f"{name} ~ :q_phrase" for name in folded)
    starts = " or ".join(f"{name} ~ :q_start" for name in folded)
    if has_categories:
        in_categories = (
            f"(ec.id in ({_QUERY_CATEGORIES_SQL})"
            f" or {canonical_column} in ({linked_canonicals_sql(QUERY_LINKS)}))"
        )
        level_zero = f"({exact}) or ({in_categories} and ({starts}))"
        level_two = f"({in_categories}) or ({starts})"
    else:
        level_zero = exact
        level_two = starts
    return (
        f"(case when {level_zero} then 0 when {phrase} then 1 when {level_two} then 2 else 3 end)"
    )


def _query_tokens(q: str) -> tuple[str, ...]:
    """Every folded word or number of `q`, connectors included."""
    return tuple(token.key for token in tokenize(q) if token.kind in ("word", "num"))


def _query_words(q: str) -> tuple[str, ...]:
    """Folded content tokens of `q`; connectors such as "de" carry no product meaning."""
    return tuple(word for word in _query_tokens(q) if word not in CONNECTORS)


def search_params(
    q: str,
    forms: Mapping[int, Iterable[str]],
    params: dict[str, Any],
) -> tuple[tuple[str, ...], list[int]]:
    """Folded content tokens, regex patterns and matching category IDs for `q`."""
    tokens = _query_tokens(q)
    query = tuple(word for word in tokens if word not in CONNECTORS)
    if not query:
        return (), []
    for index, word in enumerate(query):
        params[f"q_word_{index}"] = _word_pattern(word)
    params["q_start"] = _start_pattern(query[0])
    params["q_norm"] = " ".join(tokens)
    params["q_phrase"] = (
        "^" + "[^a-z0-9]+".join(f"({_word_regex_body(word)})" for word in tokens) + r"([^a-z0-9]|$)"
    )
    normalized = " ".join(query)
    category_ids = sorted(
        category_id
        for category_id, category_forms in forms.items()
        if any(form.strip() == normalized for form in category_forms)
    )
    if category_ids:
        params["q_categories"] = category_ids
    return query, category_ids


#: The categories a query names, with every category below them.
_QUERY_CATEGORIES_SQL = (
    "select descendant_id from category_closure where ancestor_id = any(:q_categories)"
)


def _name_match_sql(query: tuple[str, ...]) -> str:
    """Every word of the query in the folded product name."""
    return " and ".join(f"{_FOLDED_NAME} ~ :q_word_{index}" for index in range(len(query)))


def _search_restriction(query: tuple[str, ...], category_ids: list[int]) -> str:
    """Condition on `cp`: every word in the product name, or `q` naming the product's category.

    A query naming a group ("lacteos") matches the products of every leaf below it. That side
    and the name are two index scans joined by a union: an `or` of both would read every product.
    """
    if not category_ids:
        return f"({_name_match_sql(query)})"
    return (
        "cp.id in (select cp.id from chain_product cp"
        f" where cp.is_active and ({_name_match_sql(query)})"
        f" union all {_products_in_categories_sql(_QUERY_CATEGORIES_SQL, QUERY_LINKS)})"
    )


def _products_in_categories_sql(categories: str, links: str) -> str:
    """Ids of the active products whose effective category is one of `categories` (a query), or
    whose canonical one of them stood for (`links`, decision 0036)."""
    return (
        "select cp.id from chain_product cp where cp.is_active and cp.canonical_id in ("
        f"select canon.id from canonical_product canon where canon.category_id in ({categories}))"
        " union all"
        " select cp.id from chain_product cp where cp.is_active and cp.canonical_id is null"
        " and cp.chain_category_id in ("
        f"select ccat.id from chain_category ccat where ccat.category_id in ({categories}))"
        " union all"
        " select cp.id from chain_product cp where cp.is_active"
        f" and cp.canonical_id in ({linked_canonicals_sql(links)})"
    )


#: The parameters with the canonicals that the categories a query names, and the section and
#: category asked for, stand for besides the ones they hold (`LeafMeaningCache`).
QUERY_LINKS = "q_linked"
TAXONOMY_LINKS = "taxonomy_linked"


def linked_canonicals_sql(links: str) -> str:
    """The canonicals in the parameter `links`: what the leaves that went to an article type
    meant (`leaf_meaning`, decision 0036)."""
    return f"select unnest(cast(:{links} as bigint[]))"


def bind_query_links(session: Session, category_ids: list[int], params: dict[str, Any]) -> None:
    """Set `QUERY_LINKS` for a query that names categories."""
    if category_ids:
        below = set(session.execute(text(_QUERY_CATEGORIES_SQL), params).scalars())
        params[QUERY_LINKS] = sorted(default_leaf_meaning.canonicals(session, below))


def bind_taxonomy_links(session: Session, taxonomy: Sequence[str], params: dict[str, Any]) -> None:
    """Set `TAXONOMY_LINKS` for a listing narrowed to a section or a category."""
    if taxonomy:
        categories = _taxonomy_categories(session, taxonomy, params)
        params[TAXONOMY_LINKS] = sorted(default_leaf_meaning.canonicals(session, categories))


def taxonomy_with_links(taxonomy: Sequence[str], canonical_column: str) -> str:
    """The section and category conditions on `ec`, met by the row's own category or by a
    leaf that stood for its canonical (`canonical_column`, decision 0036)."""
    own = " and ".join(taxonomy)
    return f"(({own}) or {canonical_column} in ({linked_canonicals_sql(TAXONOMY_LINKS)}))"


#: The active products of the canonicals a listing holds through a leaf that stood for them.
_LINKED_PRODUCTS_SQL = text(
    "select cp.id from chain_product cp where cp.is_active and cp.canonical_id = any(:canonicals)"
)


class LeafMeaningCache(KeyedCache[dict[int, array[int]]]):
    """The view `leaf_meaning` (decision 0036): category id → the canonicals it stood for.

    The view joins every consolidation, and a search read it twice, so it is read whole once and
    reused like the order of the catalog, which changes with it.
    """

    def __init__(self) -> None:
        super().__init__(CATALOG_ORDER_TTL_SECONDS)

    @staticmethod
    def _load(session: Session) -> dict[int, array[int]]:
        links: dict[int, array[int]] = {}
        for category_id, canonical_id in session.execute(
            text("select category_id, canonical_id from leaf_meaning")
        ):
            links.setdefault(category_id, array("q")).append(canonical_id)
        return links

    def canonicals(self, session: Session, categories: Collection[int] | None) -> set[int]:
        """The canonicals any of `categories` stood for; none when the listing is not narrowed."""
        if not categories:
            return set()
        links = self.cached(0, lambda: self._load(session))
        return {canonical for category in categories for canonical in links.get(category, ())}


default_leaf_meaning = LeafMeaningCache()


def _linked_products(session: Session, categories: Collection[int] | None) -> set[int]:
    """The products listed under `categories` because one of them stood for their canonical."""
    canonicals = default_leaf_meaning.canonicals(session, categories)
    if not canonicals:
        return set()
    return set(session.execute(_LINKED_PRODUCTS_SQL, {"canonicals": sorted(canonicals)}).scalars())


def _taxonomy_categories(
    session: Session, taxonomy: Sequence[str], params: Mapping[str, Any]
) -> set[int] | None:
    """Ids of the categories under the section and category asked for; None without either."""
    if not taxonomy:
        return None
    return set(
        session.execute(
            text(f"select ec.id from category ec where {' and '.join(taxonomy)}"), params
        ).scalars()
    )


def _taxonomy_conditions(
    section_id: int | None,
    category_id: int | None,
    params: dict[str, Any],
) -> list[str]:
    conditions: list[str] = []
    if section_id is not None:
        params["section_id"] = section_id
        conditions.append(
            "ec.id in (select descendant_id from category_closure where ancestor_id = :section_id)"
        )
    if category_id is not None:
        params["category_id"] = category_id
        conditions.append(
            "ec.id in (select descendant_id from category_closure where ancestor_id = :category_id)"
        )
    return conditions


@dataclass(frozen=True, slots=True)
class CatalogFilters:
    """Product-level filters shared by the product and canonical listings."""

    chains: frozenset[str]
    brand: str | None
    private_label: bool | None
    dietary: tuple[str, ...]
    on_promo: bool | None
    min_price: Decimal | None
    max_price: Decimal | None


def _split_values(value: str | None) -> list[str]:
    """Comma-separated values, trimmed and lower-cased, in order and without repeats."""
    if not value:
        return []
    parts = (part.strip().lower() for part in value.split(","))
    return list(dict.fromkeys(part for part in parts if part))


def _chains_filter(chain: str | None, chains: str | None) -> frozenset[str]:
    """The deduplicated lowercase chain codes of `chain` and `chains` together."""
    return frozenset(_split_values(f"{chain or ''},{chains or ''}"))


def _validate_price_bounds(min_price: Decimal | None, max_price: Decimal | None) -> None:
    if min_price is not None and min_price < 0:
        raise HTTPException(status_code=422, detail=MIN_PRICE_ERROR)
    if max_price is not None and max_price < 0:
        raise HTTPException(status_code=422, detail=MAX_PRICE_ERROR)
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(status_code=422, detail=PRICE_RANGE_ERROR)


def _near_radius(near_lat: float | None, near_lon: float | None, mode: str | None) -> int | None:
    """Radius in metres of the origin search, or None when no coordinates were given."""
    if mode is not None and mode not in TRAVEL_MODES:
        raise HTTPException(status_code=422, detail=MODE_ERROR)
    if (near_lat is None) != (near_lon is None):
        raise HTTPException(status_code=422, detail=NEAR_PAIR_ERROR)
    if near_lat is None or near_lon is None:
        return None
    if not -90 <= near_lat <= 90:
        raise HTTPException(status_code=422, detail=LATITUDE_ERROR)
    if not -180 <= near_lon <= 180:
        raise HTTPException(status_code=422, detail=LONGITUDE_ERROR)
    settings = get_settings()
    return settings.walk_radius_m if (mode or "walk") == "walk" else settings.car_radius_m


def _chains_within_radius(
    session: Session, near_lat: float, near_lon: float, radius: int
) -> frozenset[str]:
    """Codes of the chains with an active store within `radius` metres of the origin."""
    rows = session.execute(
        text(
            "select distinct ch.code"
            " from store s"
            " join chain ch on ch.id = s.chain_id"
            " where s.is_active"
            "   and st_dwithin("
            "       s.geom, st_setsrid(st_makepoint(:lon, :lat), 4326)::geography, :radius)"
        ),
        {"lon": near_lon, "lat": near_lat, "radius": radius},
    ).scalars()
    return frozenset(rows)


def _brand_pattern(term: str) -> str:
    """Whole-word pattern for a brand: its words written apart, together or hyphenated.

    The same spellings `brands.contains_brand` accepts («El Pozo», «ELPOZO», «EL-POZO»); a
    one-word brand is never split, so «Lacasa» does not match «la casa».
    """
    body = r"[^a-z0-9]*".join(f"({_word_regex_body(part)})" for part in brand_parts(term))
    return rf"(^|[^a-z0-9])({body})([^a-z0-9]|$)"


def _brand_condition(brand: str, brands: Brands, params: dict[str, Any]) -> str:
    """Whole-word match of the brand's folded name or any of its aliases."""
    patterns = []
    for index, term in enumerate(sorted(brands.terms(brand))):
        key = f"brand_{index}"
        params[key] = _brand_pattern(term)
        patterns.append(f"{_FOLDED_NAME} ~ :{key}")
    return f"({' or '.join(patterns)})"


def _private_label_condition(private_label: bool, brands: Brands, params: dict[str, Any]) -> str:
    """Keep (or exclude) the products naming one of their own chain's private labels."""
    clauses = []
    for index, (chain_id, labels) in enumerate(sorted(brands.private_label_terms().items())):
        chain_key = f"private_chain_{index}"
        params[chain_key] = chain_id
        patterns = []
        for label_index, label in enumerate(labels):
            key = f"private_label_{index}_{label_index}"
            params[key] = _phrase_pattern(" ".join(label))
            patterns.append(f"{_FOLDED_NAME} ~ :{key}")
        clauses.append(f"(cp.chain_id = :{chain_key} and ({' or '.join(patterns)}))")
    clause = f"({' or '.join(clauses)})" if clauses else "false"
    return clause if private_label else f"not {clause}"


def _own_conditions(
    filters: CatalogFilters,
    brands: Brands,
    params: dict[str, Any],
) -> list[str]:
    """SQL conditions of the filters that read nothing but the product itself (alias cp)."""
    conditions: list[str] = []
    if filters.brand:
        conditions.append(_brand_condition(filters.brand, brands, params))
    if filters.private_label is not None:
        conditions.append(_private_label_condition(filters.private_label, brands, params))
    if filters.dietary:
        params["dietary"] = list(filters.dietary)
        conditions.append("cp.dietary_tags @> cast(:dietary as text[])")
    return conditions


def _joined_conditions(filters: CatalogFilters, params: dict[str, Any]) -> list[str]:
    """SQL conditions of the filters on the chain, promotions and price (ch, cz, pc, ec)."""
    conditions: list[str] = []
    if filters.chains:
        params["chains"] = sorted(filters.chains)
        conditions.append("ch.code = any(:chains)")
    if any(v is not None for v in (filters.on_promo, filters.min_price, filters.max_price)):
        conditions.append(VERIFIED_ZONE_SQL)
    if filters.on_promo is not None:
        conditions.append(
            f"({_PROMO_ACTIVE_SQL})" if filters.on_promo else f"not ({_PROMO_ACTIVE_SQL})"
        )
    if filters.min_price is not None:
        params["min_price"] = filters.min_price
        conditions.append("pc.price >= :min_price")
    if filters.max_price is not None:
        params["max_price"] = filters.max_price
        conditions.append("pc.price <= :max_price")
    return conditions


def _product_conditions(
    filters: CatalogFilters,
    brands: Brands,
    params: dict[str, Any],
) -> list[str]:
    """SQL conditions for the product-level catalog filters (aliases cp, ch, cz, pc, ec)."""
    return [*_own_conditions(filters, brands, params), *_joined_conditions(filters, params)]


def _category_id(session: Session, key: str, error: str) -> int:
    category_id = session.execute(
        text("select id from category where key = :key"), {"key": key}
    ).scalar_one_or_none()
    if category_id is None:
        raise HTTPException(status_code=422, detail=error)
    return category_id


def _to_product(row: Mapping[str, Any], brands: Brands) -> ProductOut:
    total = pack_quantity(row["base_quantity"], row.get("pack_count"))
    canonical = None
    if row["canonical_id"] is not None:
        canonical = CanonicalOut(
            id=row["canonical_id"],
            name=row["canonical_name"],
            category_key=row["category_key"],
            category_name=row["category_name"],
            exact_only=row["exact_only"] or whole_lot_only(row),
        )
    return ProductOut(
        id=row["id"],
        name=reviewed_label(
            row["name"],
            row["image_url"],
            row["base_quantity"],
            row["base_unit"],
            row.get("pack_count"),
        ),
        brand=brands.brand_for(row["name"]),
        private_label=brands.is_private_label(row["chain_id"], row["name"]),
        packaging=row["packaging"],
        image_url=row["image_url"],
        chain=row["chain_name"],
        price=decimal_text(row["price"]),
        price_seen_at=row["last_seen_at"],
        unit_price=None
        if counts_packets(row)
        else unit_price_text(
            row["price"], row["base_quantity"], row["base_unit"], row.get("pack_count")
        ),
        base_unit=row["base_unit"],
        base_quantity=(
            decimal_text(row["base_quantity"]) if row["base_quantity"] is not None else None
        ),
        pack_quantity=decimal_text(total) if total is not None else None,
        pack_pieces=listed_pieces(
            row, row["base_quantity"], row["base_unit"], row.get("pack_count")
        ),
        canonical=canonical,
        dietary_tags=list(row.get("dietary_tags") or ()),
        on_promo=bool(row.get("on_promo")),
    )


class SectionsCache:
    """The sections summary, reused for `ttl_seconds`; tests call `reset` between databases."""

    def __init__(
        self,
        ttl_seconds: float = SECTIONS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._refresh = threading.Lock()
        self._value: SectionsResponse | None = None
        self._stored_at: float | None = None

    def get(self) -> SectionsResponse | None:
        with self._lock:
            if self._value is None or self._stored_at is None:
                return None
            if expired(self._stored_at, self.ttl_seconds, self._clock()):
                return None
            return self._value

    def get_or_load(self, load: Callable[[], SectionsResponse]) -> SectionsResponse:
        """Only one request should read the catalog when a cached result expires."""
        cached = self.get()
        if cached is not None:
            return cached
        with self._refresh:
            cached = self.get()
            if cached is not None:
                return cached
            started = self._clock()
            result = load()
            self.set(result, started)
            return result

    def set(self, value: SectionsResponse, started: float | None = None) -> None:
        with self._lock:
            self._value = value
            self._stored_at = self._clock() if started is None else started

    def reset(self) -> None:
        """Forget the cached summary; tests call it between databases."""
        with self._lock:
            self._value = None
            self._stored_at = None


default_sections_cache = SectionsCache()


#: Whether a price is by the piece. Euros a piece and euros a kilo or litre do not compare.
_BY_PIECE_SQL = f"(case when {VERIFIED_ZONE_SQL} then cp.base_unit is not distinct from 'ud' end)"


def by_unit_kind(by_piece: str) -> str:
    """The first key of an order by unit price: the unit most of the listing is priced in.

    A triangle of cheese at 0,18 € apiece is not cheaper than a wedge at 7 € a kilo, so the
    prices by weight or volume and the prices by the piece are listed one after the other.
    An unconfirmed price has no group and follows both, without a vote in the majority.
    """
    return (
        f"case when count(*) filter (where {by_piece}) over () * 2 > count({by_piece}) over ()"
        f" then not {by_piece} else {by_piece} end"
    )


def _catalog_order_sql(order: str) -> str:
    """Id and category of every listed product, in the order of `_ORDERS[order]`."""
    select = (
        _CHAIN_ZONE
        # The compact sort cache uses integer arrays. Zero is outside the taxonomy.
        + f"select cp.id, coalesce(ec.id, 0) as category_id, {_BY_PIECE_SQL} as by_piece"
        + _PRODUCT_FROM
    )
    if order != "popular":
        return f"{select} where cp.is_active order by {_ORDERS[order]}"
    # The same order as `_ORDERS["popular"]`, with the chains of each canonical counted once
    # for the whole catalog instead of once per product.
    return (
        f"{select} left join (select cp2.canonical_id, count(distinct cp2.chain_id) as chains"
        " from chain_product cp2 where cp2.is_active and cp2.canonical_id is not null"
        " group by cp2.canonical_id) sold on sold.canonical_id = cp.canonical_id"
        " where cp.is_active order by coalesce(sold.chains, 0) desc, " + _ORDERS["price"]
    )


type _OrderLoader = Callable[[], Iterable[tuple[int, int, bool | None]]]


@dataclass(frozen=True, slots=True)
class _CatalogOrder:
    loaded: float
    ids: array[int]
    categories: array[int]
    by_piece: frozenset[int]
    unverified: frozenset[int]

    def page(
        self, sort: str, listed: Sequence[int], offset: int, size: int
    ) -> tuple[list[int], int]:
        if sort == "unit_price":
            # The same grouping as `by_unit_kind`, over the rows this listing keeps.
            pieces, rest, unknown = [], [], []
            for row_id in listed:
                if row_id in self.unverified:
                    unknown.append(row_id)
                elif row_id in self.by_piece:
                    pieces.append(row_id)
                else:
                    rest.append(row_id)
            listed = (pieces + rest if len(pieces) > len(rest) else rest + pieces) + unknown
        return list(listed[offset : offset + size]), len(listed)


class CatalogOrderCache:
    """Every row of a whole listing in each sort order, reused for `ttl_seconds`.

    An entry holds the id and the category of every listed row (product or canonical) in the
    order of one sort. A page without search or product filters is a slice of it, narrowed to
    the categories of the section, so only the rows of the page are read from the database.
    Tests call `reset` between databases.
    """

    def __init__(
        self,
        ttl_seconds: float = CATALOG_ORDER_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, _CatalogOrder] = {}

    def _entry(self, sort: str, load: _OrderLoader) -> _CatalogOrder:
        # The lock is held while loading so that concurrent requests sort the catalog once.
        # Read without the lock first: a refresh holds it while it sorts the new catalog.
        entry = self._entries.get(sort)
        if entry is not None and not expired(entry.loaded, self.ttl_seconds, self._clock()):
            return entry
        with self._lock:
            entry = self._entries.get(sort)
            if entry is None or expired(entry.loaded, self.ttl_seconds, self._clock()):
                ids, category_ids = array("q"), array("q")
                by_piece, unverified = set[int](), set[int]()
                for row_id, category_id, piece in load():
                    ids.append(row_id)
                    category_ids.append(category_id)
                    if piece is None and sort == "unit_price":
                        unverified.add(row_id)
                    elif piece:
                        by_piece.add(row_id)
                entry = _CatalogOrder(
                    self._clock(), ids, category_ids, frozenset(by_piece), frozenset(unverified)
                )
                self._entries[sort] = entry
        return entry

    def page(
        self,
        sort: str,
        load: _OrderLoader,
        categories: Collection[int] | None,
        offset: int,
        size: int,
        also: Collection[int] = frozenset(),
    ) -> tuple[list[int], int]:
        """Ids of one page in the order of `sort`, and how many rows the listing has.

        `load` returns the id, the category and whether the price is by the piece of every row
        of the whole listing in order; it runs when the
        entry is missing or older than the TTL. `categories` keeps the rows of those categories,
        and `also` the rows listed there through a link of their canonical (decision 0030).
        """
        entry = self._entry(sort, load)
        if categories is None:
            return entry.page(sort, entry.ids, offset, size)
        listed = [
            row_id
            for row_id, category_id in zip(entry.ids, entry.categories, strict=True)
            if category_id in categories or row_id in also
        ]
        return entry.page(sort, listed, offset, size)

    def page_for_ids(
        self,
        sort: str,
        load: _OrderLoader,
        allowed: Collection[int],
        offset: int,
        size: int,
    ) -> tuple[list[int], int]:
        """Ids of one page in the order of `sort`, narrowed to `allowed`."""
        if not allowed:
            return [], 0
        entry = self._entry(sort, load)
        listed = [row_id for row_id in entry.ids if row_id in allowed]
        return entry.page(sort, listed, offset, size)

    def reset(self) -> None:
        """Forget every cached order; tests call it between databases."""
        with self._lock:
            self._entries.clear()


default_product_order_cache = CatalogOrderCache()


def ranked_page(
    session: Session, page_sql: str, params: Mapping[str, Any], offset: int, size: int
) -> tuple[list[int], int]:
    """Ids of one page of `page_sql` and the `total` its rows carry.

    `page_sql` returns `id` and `total` (the size of the whole listing) with `limit :size offset
    :offset`. A page past the end carries no row to read the total from, so the first row is
    asked for instead.
    """
    statement = text(page_sql)
    rows = session.execute(statement, {**params, "size": size, "offset": offset}).all()
    if rows:
        return [row.id for row in rows], rows[0].total
    if offset == 0:
        return [], 0
    first = session.execute(statement, {**params, "size": 1, "offset": 0}).first()
    return [], first.total if first is not None else 0


# Routes --------------------------------------------------------------------


@router.get("/sections", response_model=SectionsResponse)
def sections(session: SessionDep) -> SectionsResponse:
    """Top-level taxonomy sections with how many articles each lists and a representative photo."""
    return default_sections_cache.get_or_load(lambda: _load_sections(session))


def _load_sections(session: Session) -> SectionsResponse:
    rows = (
        session.execute(
            text("select id, key, name from category where parent_id is null order by id")
        )
        .mappings()
        .all()
    )
    counts = {
        row["section_id"]: row["products"]
        for row in session.execute(text(_SECTION_COUNTS_SQL)).mappings()
    }
    images = {
        row["section_id"]: row["image_url"]
        for row in session.execute(text(_SECTION_PHOTOS_SQL)).mappings()
    }
    return SectionsResponse(
        sections=[
            SectionSummary(
                key=row["key"],
                name=row["name"],
                products=counts[row["id"]],
                image_url=images.get(row["id"]),
            )
            for row in rows
            if counts.get(row["id"], 0) > 0
        ]
    )


@router.get("/products", response_model=ProductsResponse)
def products(
    session: SessionDep,
    section: str | None = None,
    category: str | None = None,
    q: str = "",
    chain: str | None = None,
    chains: str | None = None,
    brand: str | None = None,
    private_label: bool | None = None,
    dietary: str | None = None,
    on_promo: bool | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    near_lat: float | None = None,
    near_lon: float | None = None,
    mode: str | None = None,
    sort: str = "unit_price",
    page: int = 1,
    size: int = 24,
) -> ProductsResponse:
    """A page of the chain products of a section or category, filtered, searched and sorted."""
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise HTTPException(status_code=422, detail=SIZE_ERROR)
    if not 1 <= page <= MAX_PAGE:
        raise HTTPException(status_code=422, detail=PAGE_ERROR)
    if sort not in SORTS:
        raise HTTPException(status_code=422, detail=SORT_ERROR)
    _validate_price_bounds(min_price, max_price)
    radius = _near_radius(near_lat, near_lon, mode)
    section_id = _category_id(session, section, SECTION_ERROR) if section else None
    category_id = _category_id(session, category, CATEGORY_ERROR) if category else None

    chains_set = _chains_filter(chain, chains)
    if radius is not None:
        nearby = _chains_within_radius(session, near_lat, near_lon, radius)
        chains_set = chains_set & nearby if chains_set else nearby
        if not chains_set:
            return ProductsResponse(items=[], total=0, page=page, size=size)

    brands = brands_for(session)
    params: dict[str, Any] = {}
    taxonomy = _taxonomy_conditions(section_id, category_id, params)
    query, category_ids = search_params(q, search_forms_for(session), params)
    brand_name = (brand or "").strip() or None
    filters = CatalogFilters(
        chains=chains_set,
        brand=brand_name,
        private_label=private_label,
        dietary=tuple(_split_values(dietary)),
        on_promo=on_promo,
        min_price=min_price,
        max_price=max_price,
    )
    own_conditions = _own_conditions(filters, brands, params)
    joined_conditions = _joined_conditions(filters, params)
    # Without a search, relevance is popularity.
    order = "popular" if sort == "relevance" else sort
    order_clause = _ORDERS[order]
    if order == "unit_price":
        order_clause = f"{by_unit_kind(_BY_PIECE_SQL)}, {order_clause}"
    offset = (page - 1) * size
    if not query and not own_conditions and not joined_conditions:
        # Nothing but the section narrows the listing: a slice of the cached catalog order.
        categories = _taxonomy_categories(session, taxonomy, params)
        ids, total = default_product_order_cache.page(
            order,
            lambda: session.execute(text(_catalog_order_sql(order)), params),
            categories,
            offset,
            size,
            _linked_products(session, categories),
        )
    else:
        bind_query_links(session, category_ids, params)
        bind_taxonomy_links(session, taxonomy, params)
        if query:
            rank = _relevance_rank_sql(("cp.name", "canon.name"), bool(category_ids))
            order_clause = f"{rank}, {order_clause}"
        # The search and the filters on the product itself are checked while reading the
        # products, so the indexes on the name answer them and they run once per product.
        if query:
            restrict = f" and {_search_restriction(query, category_ids)}"
        elif taxonomy and not brand_name:
            # Only narrows what is read: the section is checked again below. A brand is more
            # selective than a section and has its own index.
            in_categories = _products_in_categories_sql(
                f"select ec.id from category ec where {' and '.join(taxonomy)}",
                TAXONOMY_LINKS,
            )
            restrict = f" and cp.id in ({in_categories})"
        else:
            restrict = ""
        restrict += "".join(f" and {condition}" for condition in own_conditions)
        if on_promo is True:
            restrict += f" and ({_PROMO_PREFILTER_SQL})"
        narrowed = [taxonomy_with_links(taxonomy, "cp.canonical_id")] if taxonomy else []
        where = "".join(f" and {condition}" for condition in [*narrowed, *joined_conditions])
        promo_ctes = f",\n{_PROMO_CTES}" if on_promo is not None else ""
        ids, total = ranked_page(
            session,
            _CHAIN_ZONE
            + promo_ctes
            + ","
            + _LISTED_PRODUCTS_CTE.format(
                materialized="materialized" if restrict else "", restrict=restrict
            )
            + "select cp.id, count(*) over () as total"
            + _LISTED_PRODUCT_FROM
            + " where cp.is_active"
            + where
            + " order by "
            + order_clause
            + " limit :size offset :offset",
            params,
            offset,
            size,
        )

    rows = {}
    if ids:
        rows = {
            row["id"]: row
            for row in session.execute(
                text(
                    _CHAIN_ZONE
                    + ","
                    + _PROMO_GROUP_CTE
                    + "select "
                    + _PRODUCT_COLUMNS
                    + _PRODUCT_FROM
                    + " where cp.is_active and cp.id = any(:ids)"
                ),
                {"ids": ids},
            ).mappings()
        }
    return ProductsResponse(
        # The page and its rows are read in two statements (and the catalog order may be a
        # minute old): a product that stopped being listed in between has no row.
        items=[_to_product(rows[product_id], brands) for product_id in ids if product_id in rows],
        total=total,
        page=page,
        size=size,
    )


def _flyer_reference(
    chain: str, url: str | None, page: int | None
) -> tuple[str | None, int | None]:
    """Return only the observed public URL, never a reconstructed address."""
    if url and chain in _PUBLIC_FLYERS and (match := _PUBLIC_FLYERS[chain].fullmatch(url)):
        number = match["page"]
        return url, int(number) if number else None
    if not url or chain not in ("carrefour", "alcampo") or page is None or page <= 0:
        return None, None
    if re.fullmatch(
        rf"https://radarsuper\.com/img/s/chain-leaflets/{chain}/[0-9]+/page-{page:03d}\.jpg"
        r"(?:\?width=(?:480|1200)&quality=80)?",
        url,
    ):
        return url, page
    return None, None


_ITEM_PATHS = {
    "alimerka": re.compile(r"https://www\.alimerkaonline\.es/(?P<sku>[0-9]+)\.html"),
    "froiz": re.compile(
        r"https://supermercado\.froiz\.com/producto/(?P<sku>[0-9]+)-(?P<slug>[a-z0-9-]+)"
    ),
    "lupa": re.compile(
        r"https://www\.lupaonline\.com/santander/(?P<slug>[a-z0-9-]+)-(?P<sku>[0-9]+)"
    ),
    "gadis": re.compile(r"https://www\.gadisline\.com/(?P<slug>[a-z0-9-]+)"),
}


def _retailer_reference(chain: str, sku: str, name: str, url: str | None) -> str | None:
    """Keep only observed item paths. An old Lupa slug can point to a different item."""
    pattern = _ITEM_PATHS.get(chain)
    if not pattern or not url or not (match := pattern.fullmatch(url)):
        return None
    fields = match.groupdict()
    if "sku" in fields and fields["sku"].lstrip("0") != sku.lstrip("0"):
        return None
    if "slug" in fields:
        words = set(re.findall(r"[a-z]{4,}", fold(name))) - {"kilo", "kilos", "litros", "unidades"}
        common = words.intersection(fields["slug"].split("-"))
        # Gadis has no numeric identifier in the path. Require two matching words.
        if len(common) < (2 if chain == "gadis" else 1):
            return None
    return url


@router.get("/products/{product_id}", response_model=ProductDetail)
def product(
    product_id: int, session: SessionDep, today: Annotated[date, Depends(get_today)]
) -> ProductDetail:
    """One available product and the cheapest other products of its canonical."""
    row = (
        session.execute(
            text(
                _CHAIN_ZONE_ON_DAY
                + ","
                + _PROMO_GROUP_CTE
                + "select "
                + _DETAIL_SOURCE_COLUMNS
                + _PRODUCT_COLUMNS
                + _PRODUCT_FROM
                + _DETAIL_FLYER_JOINS
                + " where cp.is_active and cp.id = :product_id"
            ),
            {"product_id": product_id, "today": today},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=PRODUCT_ERROR)
    brands = brands_for(session)
    alternatives = []
    if row["canonical_id"] is not None:
        alternatives = [
            _to_product(other, brands)
            for other in session.execute(
                text(
                    _CHAIN_ZONE_ON_DAY
                    + ","
                    + _PROMO_GROUP_CTE
                    + "select "
                    + _PRODUCT_COLUMNS
                    + _PRODUCT_FROM
                    + " where cp.is_active and cp.canonical_id = :canonical_id"
                    + " and cp.id <> :product_id"
                    + f" order by {VERIFIED_ZONE_SQL} desc, "
                    + _ORDERS["unit_price"]
                    + " limit :limit"
                ),
                {
                    "canonical_id": row["canonical_id"],
                    "product_id": product_id,
                    "limit": ALTERNATIVES_LIMIT,
                    "today": today,
                },
            ).mappings()
        ]
    reading = read_signals(session, [product_id], today).get(product_id)
    flyer_url, flyer_page = _flyer_reference(row["chain_code"], row["flyer_url"], row["flyer_page"])
    return ProductDetail(
        # Dumping turns the photo into the address of its copy, and the page needs the original.
        **_to_product(row, brands).model_dump(exclude={"image_url"}),
        image_url=row["image_url"],
        variant_photos=variant_photos(get_settings().data_dir, row),
        variety_choices=detail_choices(session, row, today),
        retailer_url=_retailer_reference(
            row["chain_code"], row["chain_sku"], row["name"], row["retailer_url"]
        ),
        flyer_url=flyer_url,
        flyer_page=flyer_page,
        advertised_price=advertised_price(session, product_id, today)
        if row["chain_code"] == "elcorteingles"
        else None,
        alternatives=alternatives,
        price_signal=reading.signal if reading is not None else PriceSignal(),
    )
