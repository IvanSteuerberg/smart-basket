"""Canonical products catalog (iteration 12, task E6b).

Canonical products represent leaves of the taxonomy with variants, without brand or package size.
The web lists them as cards ("from X €/kg") with the photo and unit price of their cheapest product,
and opens a detail view with all available chain products of that canonical.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, computed_field
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.lexicon_cache import search_forms_for
from smart_basket.api.navigation import BrandCountOut, FacetOut
from smart_basket.api.photos import get_photo_store
from smart_basket.api.products import (
    _ACTIVE_PRICED_PRODUCT_FROM,
    _CHAIN_JOIN,
    _CHAIN_ZONE,
    _ORDERS,
    _PRICED_PRODUCT_FROM_TEMPLATE,
    _PROMO_CTES,
    _PROMO_GROUP_CTE,
    _PROMO_LOOKUP_SQL,
    CATEGORY_ERROR,
    MAX_PAGE,
    MAX_PAGE_SIZE,
    PAGE_ERROR,
    QUERY_LINKS,
    SECTION_ERROR,
    SIZE_ERROR,
    SORT_ERROR,
    SORTS,
    CatalogFilters,
    CatalogOrderCache,
    ProductOut,
    _brand_condition,
    _category_id,
    _chains_filter,
    _chains_within_radius,
    _fold_sql,
    _near_radius,
    _product_conditions,
    _relevance_rank_sql,
    _split_values,
    _taxonomy_categories,
    _taxonomy_conditions,
    _to_product,
    _validate_price_bounds,
    bind_query_links,
    bind_taxonomy_links,
    by_unit_kind,
    default_leaf_meaning,
    linked_canonicals_sql,
    ranked_page,
    search_params,
    taxonomy_with_links,
)
from smart_basket.api.unit_price import UNIT_PRICE_SQL, unit_price_text
from smart_basket.api.zones import VERIFIED_ZONE_SQL
from smart_basket.brands import brands_for
from smart_basket.db.engine import get_session
from smart_basket.navigation.sections import parse_view_values
from smart_basket.navigation.service import (
    CanonicalRow,
    brand_counts,
    characteristic_labels,
    default_family_rows,
    facet_counts,
    family_info,
    family_nav,
    section_counts,
)
from smart_basket.navigation.service import select as select_nav_rows
from smart_basket.packet_counts import PACKETS_SQL, counts_packets
from smart_basket.photos import PhotoUrl, copied, large_photo, photo_key, placeholder
from smart_basket.recommender.explanation import decimal_text

router = APIRouter(tags=["catalog"])

SessionDep = Annotated[Session, Depends(get_session)]

CANONICAL_ERROR = "Producto no encontrado."
FAMILY_CATEGORY_ERROR = "No se pueden combinar family y category."
NAV_FAMILY_ERROR = "El parámetro nav requiere una familia."
NAV_VALUE_ERROR = "Cada valor debe tener la forma característica:valor."

#: Order by chain coverage first (how many chains sell it), then by product count. The plain
#: article of its shelf counts half as much again: «pan de molde» opens with the white loaf that
#: nine chains sell and not with the wholemeal one of ten. One that came to an article type from
#: another leaf is plain for that leaf alone: condensed milk is not the plain milk.
_COVERAGE_ORDER = "reach desc, product_count desc, length(name), name, id"
#: Popularity: most products first, then the canonical sold by more chains.
_POPULAR_ORDER = "product_count desc, chain_count desc, name, id"
#: Unit price of the cheapest product of each canonical.
_UNIT_PRICE_ORDER = f"{by_unit_kind('by_piece')}, unit_price asc nulls last, name, id"
_UNITS = ("kg", "l", "ud")

#: A product that does not state the unit of its canonical keeps its own size (decision 0029):
#: it is listed, but the products compared in the canonical's unit come first.
_BEST_FIRST = (
    f"{VERIFIED_ZONE_SQL} desc, (cp.base_unit is distinct from canon.base_unit), "
    + _ORDERS["unit_price"]
)


class CanonicalSummary(BaseModel):
    id: int
    name: str
    category_key: str
    category_name: str
    image_url: PhotoUrl
    #: The displayed photo belongs to another offer than the advertised unit price.
    image_from_alternative: bool = False
    #: No local minimum when every matching product comes from an unverified zone.
    from_price: str | None
    from_unit_price: str | None
    #: The product behind the unit price can differ from the cheapest pack and the photo.
    price_seen_at: datetime
    #: Chain of the displayed unit price, which may differ from the cheapest pack.
    price_chain: str
    base_unit: str
    product_count: int
    chains: list[str]
    #: Only concrete products are bought in this category (shades): no generic "any" line.
    exact_only: bool
    #: True when at least one listed product of this canonical has an active promotion today.
    on_promo: bool = False


class CanonicalsResponse(BaseModel):
    items: list[CanonicalSummary]
    total: int
    page: int
    size: int
    #: Buttons of the family being navigated; absent until the listing is opened by navigation.
    facets: list[FacetOut] | None = None
    #: Brands of the listed canonicals, most common first.
    brands: list[BrandCountOut] | None = None
    #: How many canonicals each section of the family would list with the filters in force.
    section_counts: dict[str, int] | None = None
    #: The same over the whole family («Todo»).
    family_count: int | None = None


class CanonicalDetail(CanonicalSummary):
    products: list[ProductOut]

    @computed_field
    @property
    def image_full_url(self) -> str | None:
        """The photo as the chain publishes it: a page of its own shows it large."""
        return large_photo(self.image_url)


#: A listed product always has a canonical, and a canonical always has a category (foreign keys
#: and `not null`), so its effective category is the canonical's one: inner joins lose no row.
_CANONICAL_CATEGORY_JOINS = """
join canonical_product canon on canon.id = cp.canonical_id
join category ec on ec.id = canon.category_id
"""


def _representative_photo(urls: Sequence[str | None]) -> str | None:
    """Pick in price order, preferring a thumbnail that actually exists.

    An allowed host can still publish a broken link. Check the shared files only
    when there is a choice. On a cold installation keep the first copyable URL
    so it can still be fetched on demand. Never change an individual product.
    """
    available = list(dict.fromkeys(url for url in urls if url and not placeholder(url)))
    if len(available) < 2:
        return available[0] if available else None
    candidates = [url for url in available if copied(url)]
    if len(candidates) > 1:
        store = get_photo_store()
        for url in candidates:
            try:
                if store.file(photo_key(url)).is_file():
                    return url
            except OSError:
                # An unavailable photo volume must not take the catalog down.
                break
    return candidates[0] if candidates else available[0]


_CANONICAL_DETAIL_SQL = (
    _CHAIN_ZONE
    + ","
    + _PROMO_GROUP_CTE
    + f"""
select
    cp.id, cp.name, cp.packaging, cp.image_url, cp.base_quantity, cp.base_unit,
    cp.pack_count, cp.dietary_tags, (cp.measures->>'ud')::numeric as stated_pieces,
    cp.chain_id, cp.chain_sku, ch.code as chain_code, ch.name as chain_name,
    pc.price, pc.last_seen_at, cp.canonical_id, canon.name as canonical_name,
    ec.id as category_id, ec.key as category_key, ec.name as category_name,
    ec.exact_only,
    {VERIFIED_ZONE_SQL} as verified,
    ({VERIFIED_ZONE_SQL} and ({_PROMO_LOOKUP_SQL})) as on_promo
"""
    + _ACTIVE_PRICED_PRODUCT_FROM
    + _CANONICAL_CATEGORY_JOINS
    + """
where cp.is_active and cp.canonical_id = :canonical_id and cp.base_quantity is not null
order by
"""
    + _BEST_FIRST
)


def _listed_ctes(
    *,
    keep: str = "",
    taxonomy: str = "",
    nav_ids: bool = False,
    search: str = "",
    brand: str = "",
    on_promo: bool | None = None,
    needs_category: bool = False,
    where_sql: str = "",
    rank: str = "",
) -> str:
    """The CTEs up to `listed`: the canonicals of a listing with what their order needs.

    One pass reads only the products the listing can show. The unit price of a canonical is the
    lowest among the products compared in its unit, so it is kept per unit until the canonical
    is joined. Under a section or category
    (`taxonomy`), a navigation view (`nav_ids`), a search (`search`, the CTEs `named_products`
    and `matched`), a brand filter (`brand`, its condition on the product name) or
    `on_promo=True`, the canonicals that can be listed are found first and only their products
    are read; that set is materialized so the planner, which underestimates the join with the
    chosen zone, cannot choose to read the whole catalog instead. The pass aggregates by
    canonical and chain, so the chains selling a canonical are counted over every product while
    the product filters (`keep`) decide which products count for the price and the product
    count.
    """
    conditions: list[str] = []
    if nav_ids:
        conditions.append("canon.id = any(:nav_ids)")
    elif taxonomy:
        conditions.append(taxonomy)
    if search:
        conditions.append("canon.id in (select canonical_id from matched)")
    if brand:
        # Only a canonical with a product of the brand can be listed; the trigram index finds
        # them, and `keep` still decides product by product.
        conditions.append(
            "canon.id in (select cp.canonical_id from chain_product cp"
            f" where cp.is_active and cp.canonical_id is not null and {brand})"
        )
    if on_promo is True:
        # Narrow to canonicals that have at least one active promotion target; `chain_stats`
        # still reads every chain of those canonicals so `chain_count` stays exact.
        conditions.append(
            "canon.id in ("
            "select cp.canonical_id from promo_products pp"
            " join chain_product cp on cp.id = pp.chain_product_id"
            " where cp.is_active and cp.canonical_id is not null and cp.chain_id = pp.chain_id"
            " union "
            "select canonical_id from promo_canonicals"
            " union "
            "select c2.id from canonical_product c2"
            " join promo_categories pcat on pcat.category_id = c2.category_id"
            ")"
        )
    materialized = "materialized" if conditions else ""
    candidates = restrict = ""
    if nav_ids:
        # Said on the product too: the planner takes the semi join with `candidates` for most of
        # the catalog and would read all of it.
        restrict = "and cp.canonical_id = any(:nav_ids)"
    if conditions == ["canon.id in (select canonical_id from matched)"]:
        # As an array, for the same reason.
        restrict = "and cp.canonical_id = any(array(select canonical_id from matched))"
    elif len(conditions) > nav_ids:
        candidates = f"""
candidates as (
    select canon.id
    from canonical_product canon
    join category ec on ec.id = canon.category_id
    where {" and ".join(conditions)}
),"""
        restrict += " and cp.canonical_id in (select id from candidates)"
    promo_ctes = f",\n{_PROMO_CTES}" if on_promo is not None else ""
    # Whether a canonical came from another leaf: looked up for the few of a narrowed listing,
    # and gathered once for the whole catalog.
    moved_from = """
            from category_consolidation_canonical moved
            join category_consolidation active
              on active.id = moved.consolidation_id and active.undone_at is null
            where (moved.arrived or moved.old_category_id <> moved.new_category_id)"""
    moved = (
        f"exists (select 1 {moved_from} and moved.canonical_id = canon.id)"
        if conditions
        else f"canon.id in (select moved.canonical_id {moved_from})"
    )
    named = ", cp.id in (select id from named_products) as name_match" if search else ""
    # The filters are computed once per product, below the aggregates that share them; without
    # `offset 0` the planner would inline them into each aggregate.
    kept_column, fence, kept = (f", ({keep}) as kept", "offset 0", " filter (where kept)")
    if not keep:
        kept_column = fence = kept = ""
    also_kept = "kept and " if keep else ""
    unit_prices = "".join(
        f", min(unit_price) filter (where {also_kept}base_unit = '{unit}') as unit_price_{unit}"
        for unit in _UNITS
    )
    unit_price_minima = "".join(f", min(unit_price_{unit}) as unit_price_{unit}" for unit in _UNITS)
    # With no product left in the canonical's unit, the card shows one that keeps its own.
    in_its_unit = (
        "case canon.base_unit "
        + " ".join(f"when '{unit}' then cs.unit_price_{unit}" for unit in _UNITS)
        + " end"
    )
    in_any_unit = "least(" + ", ".join(f"cs.unit_price_{unit}" for unit in _UNITS) + ")"
    unit_price_of_canonical = f"coalesce({in_its_unit}, {in_any_unit})"
    by_piece = (
        "case when cs.from_price is null then null"
        f" when {in_its_unit} is not null then canon.base_unit = 'ud'"
        f" else coalesce(cs.unit_price_ud = {in_any_unit}, false) end"
    )
    return (
        _CHAIN_ZONE
        + promo_ctes
        + search
        + f""",
{candidates}
listed_products as {materialized} (
    select
        cp.id, cp.canonical_id, cp.chain_id, cp.name, cp.base_quantity, cp.base_unit,
        cp.pack_count, cp.dietary_tags
        {named}
    from chain_product cp
    where cp.is_active
      and cp.canonical_id is not null
      and cp.base_quantity is not null
      {restrict}
),
chain_stats as (
    select
        canonical_id,
        chain_id,
        count(*){kept} as product_count,
        min(price){kept} as from_price
        {unit_prices}
        {f", bool_or(name_match){kept} as name_match" if search else ""}
    from (
        select
            cp.canonical_id,
            cp.chain_id,
            cp.base_unit,
            case when {VERIFIED_ZONE_SQL} then pc.price end as price,
            case when {VERIFIED_ZONE_SQL} then {UNIT_PRICE_SQL} end as unit_price
            {", cp.name_match" if search else ""}
            {kept_column}
        {_PRICED_PRODUCT_FROM_TEMPLATE.format(products="listed_products", chain=_CHAIN_JOIN)}
        {_CANONICAL_CATEGORY_JOINS if needs_category else ""}
        {fence}
    ) priced
    group by canonical_id, chain_id
),
canonical_stats as (
    select
        canonical_id,
        sum(product_count) as product_count,
        min(from_price) as from_price,
        count(*) as chain_count
        {unit_price_minima}
        {", bool_or(name_match) as name_match" if search else ""}
    from chain_stats
    group by canonical_id
    having sum(product_count) > 0
),
listed as (
    select
        canon.id,
        canon.name,
        canon.category_id,
        cs.product_count,
        cs.from_price,
        {unit_price_of_canonical} as unit_price,
        {by_piece} as by_piece,
        cs.chain_count,
        cs.chain_count * case when canon.ordinary and not {moved}
            then 1.5 else 1 end as reach
        {f", {rank} as rank" if rank else ""}
    from canonical_stats cs
    join canonical_product canon on canon.id = cs.canonical_id
    {"join category ec on ec.id = canon.category_id" if where_sql or rank else ""}
    {where_sql}
)
"""
    )


#: One page of `listed` and, on each row, how many canonicals the listing has.
_PAGE_SQL = """
select id, (select count(*) from listed) as total
from listed
order by {order}
limit :size offset :offset
"""

#: Every canonical of `listed`, in order: a family listing cuts its page and counts from it.
_ALL_IDS_SQL = """
select id
from listed
order by {order}
"""

#: The whole catalog in the order asked for, with the category that sections filter by.
_CATALOG_ORDER_SQL = """
select id, category_id, by_piece
from listed
order by {order}
"""


def _search_ctes(canon_name_match: str, product_name_match: str, in_categories: str) -> str:
    """The canonicals a search can list, found through the trigram indexes on the folded names.

    `named_products` are the products named like the query, read once and reused to tell
    whether a listed product matches; `matched` adds the canonicals named like the query and,
    when the query names a category, the ones below it.
    """
    below_categories = (
        " union select canon.id from canonical_product canon"
        f" where canon.category_id in ({in_categories})"
        f" union {linked_canonicals_sql(QUERY_LINKS)}"
        if in_categories
        else ""
    )
    return f""",
named_products as materialized (
    select cp.id, cp.canonical_id
    from chain_product cp
    where cp.is_active and cp.canonical_id is not null and {product_name_match}
),
matched as (
    select canon.id as canonical_id from canonical_product canon where {canon_name_match}
    union select canonical_id from named_products
    {below_categories}
)"""


#: The card of each canonical of a page: the count, lowest price and cheapest product of the
#: products the filters keep (`{product_where}`), and the chains selling it whatever the filters.
_CARDS_SQL = (
    _CHAIN_ZONE
    + ","
    + _PROMO_GROUP_CTE
    + f"""{{promo_ctes}},
active_products as (
    select
        cp.canonical_id,
        cp.image_url as own_image_url,
        {PACKETS_SQL} as packets_only,
        cp.base_unit,
        cp.base_quantity,
        cp.pack_count,
        ch.code,
        pc.price,
        pc.last_seen_at,
        count(*) over (partition by cp.canonical_id) as product_count,
        min(pc.price) filter (where {VERIFIED_ZONE_SQL})
            over (partition by cp.canonical_id) as from_price,
        bool_or({VERIFIED_ZONE_SQL} and ({_PROMO_LOOKUP_SQL}))
            over (partition by cp.canonical_id) as on_promo,
        row_number() over (
            partition by cp.canonical_id
            order by {_BEST_FIRST}
        ) as rn
    {_ACTIVE_PRICED_PRODUCT_FROM}
    {_CANONICAL_CATEGORY_JOINS}
    where cp.is_active
      and cp.canonical_id = any(:ids)
      and cp.base_quantity is not null
      {{product_where}}
),
card_photos as (
    select canonical_id, array_agg(own_image_url order by rn) as urls
    from active_products
    group by canonical_id
),
all_chains as materialized (
    {{all_chains}}
)
select
    canon.id,
    canon.name,
    ec.key as category_key,
    ec.name as category_name,
    ec.exact_only,
    card_photos.urls as image_urls,
    cheap.own_image_url,
    cheap.price as best_price,
    cheap.last_seen_at,
    cheap.code as price_chain,
    cheap.base_quantity as best_quantity,
    cheap.base_unit as best_unit,
    cheap.pack_count as best_pack_count,
    cheap.packets_only,
    cheap.product_count,
    cheap.from_price,
    cheap.on_promo,
    ac.chains
from canonical_product canon
join category ec on ec.id = canon.category_id
join active_products cheap on cheap.canonical_id = canon.id and cheap.rn = 1
join card_photos on card_photos.canonical_id = canon.id
join all_chains ac on ac.canonical_id = canon.id
where canon.id = any(:ids)
"""
)


#: Only the list of sellers may include products hidden by a filter.
_LISTED_CHAINS_SQL = """
    select canonical_id, array_agg(distinct code order by code) as chains
    from active_products
    group by canonical_id
"""
_EVERY_CHAIN_SQL = f"""
    select cp.canonical_id, array_agg(distinct ch.code order by ch.code) as chains
    {_ACTIVE_PRICED_PRODUCT_FROM}
    where cp.is_active
      and cp.canonical_id = any(:ids)
      and cp.base_quantity is not null
    group by cp.canonical_id
"""


def _cards_sql(product_conditions: Sequence[str], on_promo: bool | None) -> str:
    """`_CARDS_SQL` for the products the filters keep; only `on_promo` reads every promotion."""
    return (
        _CARDS_SQL.replace("{promo_ctes}", "" if on_promo is None else f",\n{_PROMO_CTES}")
        .replace("{all_chains}", _EVERY_CHAIN_SQL if product_conditions else _LISTED_CHAINS_SQL)
        .replace("{product_where}", "".join(f" and {part}" for part in product_conditions))
    )


def _canonicals_order(sort: str) -> str:
    """The requested order over the columns of `listed`; a search ranks by relevance first."""
    if sort == "relevance":
        return _COVERAGE_ORDER
    if sort == "popular":
        return _POPULAR_ORDER
    if sort == "unit_price":
        return _UNIT_PRICE_ORDER
    if sort == "price":
        return "from_price asc, name, id"
    return "name, id"


default_catalog_order_cache = CatalogOrderCache()


def _nav_values(raw: list[str] | None) -> dict[str, set[str]]:
    """Parse repeated `característica:valor` filters; a malformed one is a 422."""
    try:
        return parse_view_values(raw or ())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=NAV_VALUE_ERROR) from error


@router.get("/canonicals", response_model=CanonicalsResponse)
def canonicals(
    session: SessionDep,
    section: str | None = None,
    category: str | None = None,
    family: str | None = None,
    nav: str | None = None,
    v: Annotated[list[str] | None, Query()] = None,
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
    sort: str = "relevance",
    page: int = 1,
    size: int = 24,
) -> CanonicalsResponse:
    """A page of canonical products, filtered by taxonomy, chain, brand or text, with prices."""
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise HTTPException(status_code=422, detail=SIZE_ERROR)
    if not 1 <= page <= MAX_PAGE:
        raise HTTPException(status_code=422, detail=PAGE_ERROR)
    if sort not in SORTS:
        raise HTTPException(status_code=422, detail=SORT_ERROR)
    _validate_price_bounds(min_price, max_price)
    radius = _near_radius(near_lat, near_lon, mode)
    if category and family:
        raise HTTPException(status_code=422, detail=FAMILY_CATEGORY_ERROR)
    if nav is not None and family is None:
        raise HTTPException(status_code=422, detail=NAV_FAMILY_ERROR)
    if v and family is None:
        raise HTTPException(status_code=422, detail=NAV_VALUE_ERROR)
    nav_values = _nav_values(v)

    section_id = _category_id(session, section, SECTION_ERROR) if section else None
    family_row = family_info(session, family) if family else None
    if family and family_row is None:
        raise HTTPException(status_code=422, detail=CATEGORY_ERROR)
    # A family narrows the listing exactly as `category=<family>` does.
    category_id = (
        family_row.id
        if family_row is not None
        else _category_id(session, category, CATEGORY_ERROR)
        if category
        else None
    )

    chains_set = _chains_filter(chain, chains)
    if radius is not None:
        nearby = _chains_within_radius(session, near_lat, near_lon, radius)
        chains_set = chains_set & nearby if chains_set else nearby
        if not chains_set:
            none = {} if family_row is not None else None
            return CanonicalsResponse(
                items=[],
                total=0,
                page=page,
                size=size,
                section_counts=none,
                family_count=None if none is None else 0,
            )

    brands = brands_for(session)
    params: dict[str, Any] = {}
    taxonomy = _taxonomy_conditions(section_id, category_id, params)
    # A canonical is listed under its article type; an old leaf lists what it stood for (0036).
    # For a navigation family, `nav_ids` already holds the exact set.
    narrowed = taxonomy_with_links(taxonomy, "canon.id") if taxonomy else ""
    where_parts = [] if family_row is not None else ([narrowed] if narrowed else [])

    nav_facets = nav_brands = nav_sections = family_count = None
    family_rows: list[CanonicalRow] = []
    nav_family = None
    chosen_ids: frozenset[int] = frozenset()
    if family_row is not None:
        family_rows = default_family_rows.rows(session, family_row.id, brands)
        nav_family = family_nav(family_row.key)
        try:
            chosen_rows = select_nav_rows(family_rows, nav_family, nav, nav_values)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=SECTION_ERROR) from error
        # The family listing is always the set the navigation selected, so a canonical merged
        # away or without a priced product never comes back through the plain taxonomy.
        where_parts.append("canon.id = any(:nav_ids)")
        params["nav_ids"] = [row.id for row in family_rows]
        chosen_ids = frozenset(row.id for row in chosen_rows)
        # The brands are the ones of the view: the brand filter would leave only its own.
        nav_brands = brand_counts(chosen_rows)

    query, category_ids = search_params(q, search_forms_for(session), params)
    search = rank = ""
    if query:
        words = range(len(query))
        canon_name_match = " and ".join(f"{_fold_sql('canon.name')} ~ :q_word_{i}" for i in words)
        product_name_match = " and ".join(f"{_fold_sql('cp.name')} ~ :q_word_{i}" for i in words)
        in_categories = (
            "select descendant_id from category_closure where ancestor_id = any(:q_categories)"
            if category_ids
            else ""
        )
        search = _search_ctes(canon_name_match, product_name_match, in_categories)
        # Listed when the canonical is named like the query, one of its listed products is, or
        # the query names a category above it.
        match = f"({canon_name_match}) or cs.name_match"
        if in_categories:
            match += f" or ec.id in ({in_categories})"
            match += f" or canon.id in ({linked_canonicals_sql(QUERY_LINKS)})"
        where_parts.append(f"({match})")
        rank = _relevance_rank_sql(("canon.name",), bool(category_ids), "canon.id")

    brand_name = (brand or "").strip() or None
    product_conditions = _product_conditions(
        CatalogFilters(
            chains=chains_set,
            brand=brand_name,
            private_label=private_label,
            dietary=tuple(_split_values(dietary)),
            on_promo=on_promo,
            min_price=min_price,
            max_price=max_price,
        ),
        brands,
        params,
    )
    offset = (page - 1) * size
    if not query and not product_conditions:
        # Nothing but the section or the navigation view narrows the listing: slice the cached
        # catalog order in memory so section switches and facet clicks never re-sort the catalog.
        def _load_order():
            return session.execute(
                text(_listed_ctes() + _CATALOG_ORDER_SQL.format(order=_canonicals_order(sort))),
                params,
            )

        if family_row is not None:
            ids, total = default_catalog_order_cache.page_for_ids(
                sort, _load_order, chosen_ids, offset, size
            )
        else:
            categories = _taxonomy_categories(session, taxonomy, params)
            ids, total = default_catalog_order_cache.page(
                sort,
                _load_order,
                categories,
                offset,
                size,
                default_leaf_meaning.canonicals(session, categories),
            )
    else:
        bind_query_links(session, category_ids, params)
        if family_row is None:
            bind_taxonomy_links(session, taxonomy, params)
        listed_sql = _listed_ctes(
            keep=" and ".join(product_conditions),
            taxonomy=narrowed,
            nav_ids=family_row is not None,
            search=search,
            brand=_brand_condition(brand_name, brands, params) if brand_name else "",
            on_promo=on_promo,
            # The promotion filter reads the category of the product.
            needs_category=on_promo is not None,
            where_sql=(" where " + " and ".join(where_parts)) if where_parts else "",
            rank=rank,
        )
        order = ("rank, " if rank else "") + _canonicals_order(sort)
        if family_row is not None:
            # The whole family is read with the search and the filters, and its view is cut
            # here: every section and value is counted over the same listing the page shows.
            found = list(
                session.execute(text(listed_sql + _ALL_IDS_SQL.format(order=order)), params)
                .scalars()
                .all()
            )
            passing = set(found)
            family_rows = [row for row in family_rows if row.id in passing]
            view = [canonical_id for canonical_id in found if canonical_id in chosen_ids]
            ids, total = view[offset : offset + size], len(view)
        else:
            ids, total = ranked_page(
                session, listed_sql + _PAGE_SQL.format(order=order), params, offset, size
            )
    if family_row is not None:
        nav_facets = facet_counts(
            family_rows,
            nav_family,
            nav,
            nav_values,
            characteristic_labels(session, family_row.id),
        )
        kept_rows = select_nav_rows(family_rows, nav_family, None, nav_values)
        family_count = len(kept_rows)
        nav_sections = {
            section.key: section.count for section in section_counts(kept_rows, nav_family)
        }

    cards = {}
    if ids:
        cards = {
            row["id"]: row
            for row in session.execute(
                text(_cards_sql(product_conditions, on_promo)),
                {**params, "ids": ids},
            ).mappings()
        }

    items = []
    for canonical_id in ids:
        # The page and its cards are read in two statements (and the catalog order may be a
        # minute old): a canonical that stopped being listed in between has no card.
        row = cards.get(canonical_id)
        if row is None:
            continue
        local_price = row["from_price"]
        unit_price = None
        if local_price is not None and not row["packets_only"]:
            unit_price = unit_price_text(
                row["best_price"], row["best_quantity"], row["best_unit"], row["best_pack_count"]
            )
        assert row["best_unit"] is not None
        image = _representative_photo(row["image_urls"])
        items.append(
            CanonicalSummary(
                id=row["id"],
                name=row["name"],
                category_key=row["category_key"],
                category_name=row["category_name"],
                image_url=image,
                image_from_alternative=bool(image and image != row["own_image_url"]),
                from_price=decimal_text(local_price) if local_price is not None else None,
                from_unit_price=unit_price,
                price_seen_at=row["last_seen_at"],
                price_chain=row["price_chain"],
                base_unit=row["best_unit"],
                product_count=row["product_count"],
                chains=list(row["chains"]),
                exact_only=row["exact_only"],
                on_promo=bool(row["on_promo"]),
            )
        )
    return CanonicalsResponse(
        items=items,
        total=total,
        page=page,
        size=size,
        facets=nav_facets,
        section_counts=nav_sections,
        family_count=family_count,
        brands=nav_brands,
    )


@router.get("/canonicals/{canonical_id}", response_model=CanonicalDetail)
def canonical(canonical_id: int, session: SessionDep) -> CanonicalDetail:
    """One canonical product with its active priced chain products sorted by unit price."""
    rows = (
        session.execute(
            text(_CANONICAL_DETAIL_SQL),
            {"canonical_id": canonical_id},
        )
        .mappings()
        .all()
    )
    if not rows:
        raise HTTPException(status_code=404, detail=CANONICAL_ERROR)

    best = rows[0]
    unit_price = unit_price_text(
        best["price"], best["base_quantity"], best["base_unit"], best["pack_count"]
    )
    if unit_price is None or best["base_unit"] is None:
        raise HTTPException(status_code=404, detail=CANONICAL_ERROR)

    brands = brands_for(session)
    products = [_to_product(row, brands) for row in rows]
    image = _representative_photo([row["image_url"] for row in rows])
    local_price = min((row["price"] for row in rows if row["verified"]), default=None)
    return CanonicalDetail(
        id=canonical_id,
        name=best["canonical_name"],
        category_key=best["category_key"],
        category_name=best["category_name"],
        image_url=image,
        image_from_alternative=bool(image and image != best["image_url"]),
        from_price=decimal_text(local_price) if local_price is not None else None,
        from_unit_price=unit_price if best["verified"] and not counts_packets(best) else None,
        price_seen_at=best["last_seen_at"],
        price_chain=best["chain_code"],
        base_unit=best["base_unit"],
        product_count=len(rows),
        chains=sorted({row["chain_code"] for row in rows}),
        exact_only=best["exact_only"],
        on_promo=any(product.on_promo for product in products),
        products=products,
    )
