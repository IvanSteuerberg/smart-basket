"""Catalog, list interpretation and geocoding behind one router (decision 0008).

The web browses the seeded taxonomy, searches it, sends a free-text list and asks for an
address. Everything here is read-only over the database; the LLM and Nominatim failures never
surface as a bare 500.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlalchemy import Row, bindparam, text
from sqlalchemy.orm import Session

from smart_basket.agent.executors import ReadLine
from smart_basket.api.lexicon_cache import (
    hidden_categories_for,
    preprocessor_for,
    search_forms_for,
    shelf_words_for,
)
from smart_basket.api.products import SECTIONS_TTL_SECONDS, _unit_price
from smart_basket.brands import brands_for
from smart_basket.config import get_settings
from smart_basket.db.engine import get_session
from smart_basket.geo.nominatim import GeocodingError, NominatimGeocoder
from smart_basket.llm.base import LLMError, LLMProvider, provider_from_settings
from smart_basket.llm.interpret import Interpretation, interpret_unresolved
from smart_basket.navigation.freshness import expired, watch
from smart_basket.navigation.service import KeyedCache
from smart_basket.optimizer import Unit
from smart_basket.photos import PhotoUrl, copied
from smart_basket.preprocessor import PreprocessedItem, Preprocessor, PreprocessResult
from smart_basket.preprocessor.text import fold
from smart_basket.recommender.catalog import CategoryInfo, Item, load_categories
from smart_basket.vocabulary.shelf_words import with_descendants

router = APIRouter(tags=["catalog"])

SessionDep = Annotated[Session, Depends(get_session)]

SEARCH_MIN_SCORE = 60.0
SEARCH_LIMIT = 10
SEARCH_MIN_LENGTH = 2
GEOCODE_MIN_LENGTH = 3
SEARCH_SHORT_ERROR = "La búsqueda debe tener al menos 2 caracteres."
GEOCODE_SHORT_ERROR = "La dirección debe tener al menos 3 caracteres."
GEOCODING_ERROR = "No se ha podido buscar la dirección. Prueba a marcar el punto en el mapa."

_CATEGORIES_SQL = text(
    "select c.id, c.key, c.name, c.parent_id, c.level, c.base_unit, c.forms, c.is_vague,"
    "  c.exact_only,"
    "  coalesce(p.products, 0) as products, coalesce(l.listed, 0) as listed,"
    "  h.category_id is not null as held"
    " from category c"
    " left join ("
    "   select cc.ancestor_id as category_id, count(distinct cp.id) as products"
    "   from category_closure cc"
    "   join chain_category ccat on ccat.category_id = cc.descendant_id"
    "   join chain_product cp on cp.chain_category_id = ccat.id and cp.is_active"
    "   join chain_product_zone cpz"
    "     on cpz.chain_product_id = cp.id and cpz.is_available"
    "   group by cc.ancestor_id"
    " ) p on p.category_id = c.id"
    # What the catalog lists under a category: a product lives in the leaf of its canonical,
    # else in the one its chain category maps to (the effective category of `products.py`), and
    # is also listed under the leaves its canonical is linked to (decision 0030); a product
    # counts once under a category it reaches both ways. A leaf that went to an article type
    # lists nothing of its own: it is not a place to browse any more (decision 0036).
    " left join ("
    "   select cc.ancestor_id as category_id, count(distinct placed.id) as listed"
    "   from ("
    "     select cp.id, coalesce(canon.category_id, ccat.category_id) as category_id"
    "     from chain_product cp"
    "     left join canonical_product canon on canon.id = cp.canonical_id"
    "     left join chain_category ccat on ccat.id = cp.chain_category_id"
    "     where cp.is_active"
    "     union all"
    "     select cp.id, link.category_id"
    "     from chain_product cp"
    "     join canonical_category_link link"
    "       on link.canonical_id = cp.canonical_id and link.accepted"
    "     where cp.is_active and not exists ("
    "       select 1 from category_consolidation_leaf gone"
    "       join category_consolidation k on k.id = gone.consolidation_id"
    "         and k.undone_at is null"
    "       where gone.old_category_id = link.category_id)"
    "   ) placed"
    "   join category_closure cc on cc.descendant_id = placed.category_id"
    "   group by cc.ancestor_id"
    " ) l on l.category_id = c.id"
    # Held: a canonical lived under it at some time, so the catalog under it has been ingested.
    " left join ("
    "   select distinct cc.ancestor_id as category_id"
    "   from category_closure cc"
    "   join canonical_product held on held.category_id = cc.descendant_id"
    " ) h on h.category_id = c.id"
    " order by c.name, c.key"
)


# Catalog -------------------------------------------------------------------


class LeafCategory(BaseModel):
    key: str
    name: str
    base_unit: str | None
    products: int
    #: Active products the catalog lists under it; the filters hide a category with none.
    listed: int


class GroupCategory(BaseModel):
    key: str
    name: str
    vague: bool
    products: int
    listed: int
    children: list[LeafCategory]


class Section(BaseModel):
    key: str
    name: str
    children: list[GroupCategory]


class CategoriesResponse(BaseModel):
    sections: list[Section]


def _is_stale(name: str, forms: Sequence[str]) -> bool:
    return not forms and "(obsoleta " in name and name.endswith(")")


def _order(row: Row) -> tuple[str, str]:
    return (fold(row.name), row.key)


def _checked_query(q: str, minimum: int, error: str) -> str:
    """`q` without surrounding blanks, or a 422 when it is too short once stripped."""
    query = q.strip()
    if len(query) < minimum:
        raise HTTPException(status_code=422, detail=error)
    return query


#: Leaves that went to an article type (decision 0036) and mean nothing on sale today: neither
#: what they held or were linked to, nor a value their name implies.
_MEANINGLESS_LEAVES_SQL = text(
    "select l.old_category_id from category_consolidation_leaf l"
    " join category_consolidation k on k.id = l.consolidation_id and k.undone_at is null"
    " where l.old_category_id <> l.new_category_id and l.implied_values = '{}'"
    "   and not exists ("
    "     select 1 from leaf_meaning m"
    "     join chain_product p on p.canonical_id = m.canonical_id and p.is_active"
    "     where m.category_id = l.old_category_id)"
)


class CategoryRowsCache(KeyedCache[tuple[list[Row], frozenset[int]]]):
    """The categories with their product counts, and the ids of the meaningless leaves.

    Both statements count over the whole catalog and every key typed in the search box needs
    them, so they are reused like the sections summary.
    """

    def __init__(self) -> None:
        super().__init__(SECTIONS_TTL_SECONDS)

    @staticmethod
    def _load(session: Session) -> tuple[list[Row], frozenset[int]]:
        rows = session.execute(_CATEGORIES_SQL)
        return (
            [row for row in rows if not _is_stale(row.name, row.forms)],
            frozenset(session.execute(_MEANINGLESS_LEAVES_SQL).scalars()),
        )

    def read(self, session: Session) -> tuple[list[Row], frozenset[int]]:
        return self.cached(0, lambda: self._load(session))


default_category_rows = CategoryRowsCache()
#: The taxonomy already written as JSON: it is near a megabyte and the same for everyone.
default_categories_body: KeyedCache[bytes] = KeyedCache(SECTIONS_TTL_SECONDS)


@router.get("/categories", response_model=CategoriesResponse)
def categories(session: SessionDep) -> Response:
    """The taxonomy as sections, groups and leaves, with product counts."""
    body = default_categories_body.cached(
        0, lambda: _categories(session).model_dump_json().encode()
    )
    return Response(body, media_type="application/json")


def _categories(session: Session) -> CategoriesResponse:
    rows, _ = default_category_rows.read(session)
    by_id = {row.id: row for row in rows}
    children: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        # A category whose parent was left out (a stale one) is left out with it.
        parent = by_id.get(row.parent_id) if row.parent_id is not None else None
        if parent is not None:
            children[parent.id].append(row)
    sections = [
        Section(
            key=section.key,
            name=section.name,
            children=[
                GroupCategory(
                    key=group.key,
                    name=group.name,
                    vague=group.is_vague,
                    products=group.products,
                    listed=group.listed,
                    children=[
                        LeafCategory(
                            key=leaf.key,
                            name=leaf.name,
                            base_unit=leaf.base_unit,
                            products=leaf.products,
                            listed=leaf.listed,
                        )
                        for leaf in sorted(children[group.id], key=_order)
                        # Most leaves were folded into article types and hold nothing.
                        if leaf.products or leaf.listed
                    ],
                )
                for group in sorted(children[section.id], key=_order)
            ],
        )
        for section in sorted((row for row in rows if row.parent_id is None), key=_order)
    ]
    return CategoriesResponse(sections=sections)


# Search --------------------------------------------------------------------


class SearchResult(BaseModel):
    key: str
    name: str
    kind: Literal["leaf", "group"]
    path: str
    #: Only concrete products are bought here (shades): the list line is never generic.
    exact_only: bool


class SearchResponse(BaseModel):
    results: list[SearchResult]


def _ancestor_path(row: Row, by_id: dict[int, Row]) -> str:
    names: list[str] = []
    parent_id = row.parent_id
    while parent_id is not None:
        ancestor = by_id.get(parent_id)
        if ancestor is None:
            break
        names.append(ancestor.name)
        parent_id = ancestor.parent_id
    return " › ".join(reversed(names))


def _match_tier(query: str, forms: Sequence[str]) -> int:
    """2 for an exact form, 1 when one starts with the query, 0 for a fuzzy match alone."""
    if query in forms:
        return 2
    return 1 if any(form.startswith(query) for form in forms) else 0


@router.get("/search", response_model=SearchResponse)
def search(q: Annotated[str, Query()], session: SessionDep) -> SearchResponse:
    """Categories whose forms or name resemble `q`: exact and prefix matches first, then
    leaves before groups and by name. A category a regroup or a merge emptied, or one never
    filled, is left out: nothing would be found under it (`hidden_category_ids`). So is one that
    held canonicals and lists nothing on sale today, its own or linked: it comes back with its
    products. The same goes for a leaf that joined an article type and means nothing on sale.
    A category that never held a canonical stays, so a catalog not yet ingested is
    still searchable, and so does a vague node («Pollo»): what it offers is its options."""
    query = fold(_checked_query(q, SEARCH_MIN_LENGTH, SEARCH_SHORT_ERROR))
    rows, meaningless = default_category_rows.read(session)
    by_id = {row.id: row for row in rows}
    with_children = {row.parent_id for row in rows}
    folded = search_forms_for(session)
    hidden = hidden_categories_for(session) | meaningless
    scored: list[tuple[int, float, Row]] = []
    for row in rows:
        if row.id in hidden or (row.held and not row.listed and not row.is_vague):
            continue
        forms = folded.get(row.id, (fold(row.name),))
        score = max(fuzz.WRatio(query, form) for form in forms if form)
        if score >= SEARCH_MIN_SCORE:
            scored.append((_match_tier(query, forms), score, row))
    scored.sort(
        key=lambda pair: (
            -pair[0],
            -pair[1],
            0 if pair[2].id not in with_children else 1,
            fold(pair[2].name),
            pair[2].key,
        )
    )
    results = [
        SearchResult(
            key=row.key,
            name=row.name,
            kind="leaf" if row.id not in with_children else "group",
            path=_ancestor_path(row, by_id),
            exact_only=row.exact_only,
        )
        for _, _, row in scored[:SEARCH_LIMIT]
    ]
    return SearchResponse(results=results)


# Interpretation ------------------------------------------------------------


class InterpretRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class OptionOut(BaseModel):
    """One choice a vague category offers: a leaf, its cheapest unit price and a photo."""

    category_key: str
    name: str
    image_url: PhotoUrl
    from_unit_price: str
    base_unit: str | None
    #: Only concrete products are bought here (shades): choosing it needs a product.
    exact_only: bool


class InterpretedItem(BaseModel):
    line: int
    text: str
    item: str
    quantity: str
    unit: Literal["ud", "kg", "g", "l", "ml"]
    category_key: str | None
    category_name: str | None
    brand: str | None
    alternatives: list[str]
    resolved: bool
    needs_llm: bool
    #: The category's products are never interchangeable (shades): the shopper picks a product.
    exact_only: bool
    #: Photo of the cheapest product per unit of its category and descendants, if any.
    image_url: PhotoUrl
    #: The line names a general product ("yogur"): any canonical below its category is accepted;
    #: `options` stay as refinements.
    generic: bool = False
    #: What the bare word buys when it has a usual meaning («queso» → «Queso en lonchas»).
    usual_names: list[str] = []
    options: list[OptionOut]


class InterpretResponse(BaseModel):
    items: list[InterpretedItem]
    llm_used: bool
    degraded: bool


def get_llm_provider() -> LLMProvider | None:
    """The configured provider, or None (degraded mode) when it cannot be built."""
    try:
        return provider_from_settings(get_settings())
    except LLMError:
        return None


def _quantity_text(value: Decimal | int | float) -> str:
    """A JSON-safe decimal string: "1", "0.5" or the full precision of a fraction."""
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(number.normalize(), "f")


def _category_key(preprocessor: Preprocessor, item: str) -> str | None:
    items = preprocessor.preprocess(item).items
    return items[0].generic_key if items else None


def _llm_quantity(item: dict[str, Any], line: PreprocessedItem | None) -> tuple[Any, Any]:
    """The quantity and unit of a model's item; a line that wrote none keeps 1 ud.

    The model is told to answer 1 ud when the line gives no quantity, but it may still invent
    one («Pollo» came back as 1 kg), which would buy more than the usual pack.
    """
    if line is not None and not line.quantity_stated:
        return 1, "ud"
    return item.get("quantity", 1), item.get("unit", "ud")


def _source_items(
    result: PreprocessResult, interpretation: Interpretation
) -> list[tuple[PreprocessedItem | None, int]]:
    """Which rule-based item (and line) each merged item comes from; None for LLM items.

    `interpret_unresolved` keeps resolved items in order and replaces the unresolved block at
    the position of the first unresolved line, so the merged list can be aligned back.
    """
    if not interpretation.llm_used:
        return [(item, item.line) for item in result.items]
    first = next(index for index, item in enumerate(result.items) if item.needs_llm)
    before = [(item, item.line) for item in result.items[:first]]
    after = [(item, item.line) for item in result.items[first:] if not item.needs_llm]
    unresolved = [item for item in result.items if item.needs_llm]
    count = max(len(interpretation.items) - len(before) - len(after), 0)
    block = [(None, unresolved[min(k, len(unresolved) - 1)].line) for k in range(count)]
    return before + block + after


def _interpreted_item(
    preprocessor: Preprocessor,
    item: dict[str, Any],
    source: PreprocessedItem | None,
    line: int,
    key: str | None,
    vague: bool,
    exact_only: bool,
    image_url: str | None,
    options: Sequence[OptionOut],
    line_item: PreprocessedItem | None = None,
    usual_names: Sequence[str] = (),
    shelf_name: str | None = None,
) -> InterpretedItem:
    text = str(item.get("item", ""))
    term = preprocessor.generic_by_key.get(key) if key is not None else None
    quantity, unit = (
        (source.quantity, source.unit) if source is not None else _llm_quantity(item, line_item)
    )
    return InterpretedItem(
        line=line,
        text=source.raw if source is not None else text,
        item=text,
        quantity=_quantity_text(quantity),
        unit=unit,
        category_key=key,
        category_name=term.name if term is not None else shelf_name,
        brand=source.brand if source is not None else _llm_brand(preprocessor, item.get("brand")),
        alternatives=list(source.alternatives) if source is not None else [],
        resolved=(source.resolved if source is not None else True) and not vague and not exact_only,
        needs_llm=source.needs_llm if source is not None else False,
        exact_only=exact_only,
        generic=vague,
        usual_names=list(usual_names),
        image_url=image_url,
        options=list(options),
    )


def _reach(session: Session, category: CategoryInfo) -> frozenset[int]:
    """Every category a line of this one can buy from."""
    meant = (category, *category.usual)
    ids = {part.category_id for part in meant}
    for part in meant:
        ids.update(part.option_ids)
        ids.update(part.elsewhere)
    return with_descendants(session, ids)


def _on_their_shelf(
    session: Session, result: PreprocessResult
) -> tuple[PreprocessResult, dict[str, str]]:
    """The lines moved to the shelf that sells what they say, and the names of those shelves.

    A line whose category sells nothing named like it («romero» among the dried herbs, «fanta de
    limón» among the lemons), or that no form explained («cabrales»), goes where the products
    with its words are. Only what is left without a shelf is asked to the LLM.
    """
    shelves = shelf_words_for(session)
    brand_of = brands_for(session).brand_for
    keys = {item.generic_key for item in result.items if item.generic_key is not None}
    categories = load_categories(session, keys)
    reach = {key: _reach(session, info) for key, info in categories.items()}
    names: dict[str, str] = {}
    items = []
    for item in result.items:
        shelf = None
        if item.said and item.canonical_id is None and not item.alternatives:
            shelf = shelves.shelf_for(
                item.said,
                reach.get(item.generic_key or "", frozenset()),
                explained=item.explained,
                brand_of=brand_of,
            )
        if shelf is not None:
            names[shelf.key] = shelf.name
            item = replace(item, generic_key=shelf.key, resolved=True, ambiguous=False, reasons=())
        items.append(item)
    return PreprocessResult(tuple(items)), names


def _llm_brand(preprocessor: Preprocessor, brand: Any) -> str | None:
    """A brand answered by the model, kept only when the lexicon knows it, in its spelling.

    An unknown brand would leave the line without products: «Petisuis (yogur)» came back as
    «yogur» of brand «Petisuis».
    """
    if not isinstance(brand, str) or not brand.strip():
        return None
    return preprocessor.known_brand(brand)


def _exact_only_keys(session: Session, keys: set[str]) -> set[str]:
    """The keys among `keys` whose category only sells concrete products."""
    return {key for key, info in load_categories(session, keys).items() if info.exact_only}


def _item_key(
    preprocessor: Preprocessor, item: dict[str, Any], source: PreprocessedItem | None
) -> str | None:
    # A rule-resolved line already knows its category; only LLM items are parsed again.
    if source is not None:
        return source.generic_key
    return _category_key(preprocessor, str(item.get("item", "")))


def _child_counts(session: Session, parent_ids: Sequence[int]) -> dict[int, list[Row]]:
    """Direct children of the given nodes with the number of priced products below them."""
    if not parent_ids:
        return {}
    rows = session.execute(
        text(
            """
            select p.id as parent_id, c.id as child_id, c.key, c.name,
                   count(distinct cp.id) as products
            from category p
            join category c on c.parent_id = p.id
            join category_closure cl on cl.ancestor_id = c.id
            join (
                select cp.id, coalesce(canon.category_id, ccat.category_id) as category_id
                from chain_product cp
                left join canonical_product canon on canon.id = cp.canonical_id
                left join chain_category ccat on ccat.id = cp.chain_category_id
                where cp.is_active
            ) cp on cp.category_id = cl.descendant_id
            join chain_product_zone cpz
              on cpz.chain_product_id = cp.id and cpz.is_available
            join price_current pc
              on pc.chain_product_id = cp.id and pc.zone_id = cpz.zone_id
            where p.id in :parents
            group by p.id, c.id, c.key, c.name
            having count(distinct cp.id) > 0
            """
        ).bindparams(bindparam("parents", expanding=True)),
        {"parents": list(parent_ids)},
    ).mappings()
    grouped: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        grouped[row["parent_id"]].append(row)
    return grouped


class _ByCategory[Value]:
    """What a list shows of each category (its price and photo, its options), kept in memory.

    It changes with the catalog, not with the list: only the categories nobody has written yet
    are read. None is an answer too: the category has nothing on sale.
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, int, Value | None]] = {}

    def read(
        self, keys: set[str], load: Callable[[set[str]], dict[str, Value]]
    ) -> dict[str, Value]:
        now, generation = time.monotonic(), watch.generation
        found: dict[str, Value | None] = {}
        for key in keys:
            entry = self._entries.get(key)
            if (
                entry is not None
                and entry[1] == generation
                and not expired(entry[0], SECTIONS_TTL_SECONDS, now)
            ):
                found[key] = entry[2]
        missing = keys - found.keys()
        if missing:
            loaded = load(missing)
            for key in missing:
                found[key] = loaded.get(key)
                self._entries[key] = (now, generation, found[key])
        return {key: value for key, value in found.items() if value is not None}

    def reset(self) -> None:
        """Forget every category; tests call it between databases."""
        self._entries.clear()


default_option_prices: _ByCategory[dict[str, Any]] = _ByCategory()
default_category_options: _ByCategory[list[OptionOut]] = _ByCategory()


def _option_prices(session: Session, keys: set[str]) -> dict[str, dict[str, Any]]:
    return default_option_prices.read(keys, lambda missing: _read_option_prices(session, missing))


def _read_option_prices(session: Session, keys: set[str]) -> dict[str, dict[str, Any]]:
    """Cheapest priced product per category (and descendants): unit price, photo and base unit.

    Prices per kilo, per litre and per unit do not compare: the cheapest is taken among the
    products in the unit most chains sell the category in (then the one most products use,
    then the category's own), and that unit labels the price, as on a canonical's card. The
    photo is of the cheapest one the app has a copy of, when there is any.
    """
    if not keys:
        return {}
    rows = session.execute(
        text(
            """
            select opt.key as option_key, opt.name as option_name,
                   opt.base_unit as option_base_unit,
                   cp.id as product_id, cp.chain_id, cp.name, cp.base_quantity, cp.base_unit,
                   cp.pack_count, cp.image_url, pc.price
            from category opt
            join category_closure cl on cl.ancestor_id = opt.id
            join (
                select cp.id, coalesce(canon.category_id, ccat.category_id) as category_id
                from chain_product cp
                left join canonical_product canon on canon.id = cp.canonical_id
                left join chain_category ccat on ccat.id = cp.chain_category_id
                where cp.is_active
                union
                -- What a leaf consolidated into an article type still means (decision 0036).
                select cp.id, meaning.category_id
                from leaf_meaning meaning
                join category asked on asked.id = meaning.category_id and asked.key in :keys
                join chain_product cp on cp.canonical_id = meaning.canonical_id and cp.is_active
            ) eff on eff.category_id = cl.descendant_id
            join chain_product cp on cp.id = eff.id
            join chain_product_zone cpz
              on cpz.chain_product_id = cp.id and cpz.is_available
            join price_current pc
              on pc.chain_product_id = cp.id and pc.zone_id = cpz.zone_id
            where opt.key in :keys
            """
        ).bindparams(bindparam("keys", expanding=True)),
        {"keys": sorted(keys)},
    ).mappings()
    priced: dict[str, list[tuple[Row, str]]] = defaultdict(list)
    for row in rows:
        price = _unit_price(row["price"], row["base_quantity"], row["base_unit"], row["pack_count"])
        if price is not None and row["base_unit"] is not None:
            priced[row["option_key"]].append((row, price))
    best: dict[str, dict[str, Any]] = {}
    photos: dict[str, tuple[Decimal, int, str]] = {}
    for key, options in priced.items():
        unit = _prevailing_unit(options)
        for row, price in options:
            if row["base_unit"] != unit:
                continue
            candidate = {
                "price": Decimal(price),
                "product_id": row["product_id"],
                "image_url": row["image_url"],
                "base_unit": unit,
                "name": row["option_name"],
                "from_unit_price": price,
            }
            if row["image_url"] and copied(row["image_url"]):
                photo = (candidate["price"], row["product_id"], row["image_url"])
                photos[key] = min(photos.get(key, photo), photo)
            current = best.get(key)
            if current is None or (candidate["price"], candidate["product_id"]) < (
                current["price"],
                current["product_id"],
            ):
                best[key] = candidate
    for key, (_, _, image_url) in photos.items():
        best[key]["image_url"] = image_url
    return best


def _prevailing_unit(options: Sequence[tuple[Row, str]]) -> str:
    """The unit most chains sell these products in, then most products, then the category's."""
    chains: dict[str, set[int]] = defaultdict(set)
    products: dict[str, set[int]] = defaultdict(set)
    for row, _ in options:
        chains[row["base_unit"]].add(row["chain_id"])
        products[row["base_unit"]].add(row["product_id"])
    own = options[0][0]["option_base_unit"]
    return max(chains, key=lambda unit: (len(chains[unit]), len(products[unit]), unit == own, unit))


def _category_options(session: Session, keys: set[str]) -> dict[str, list[OptionOut]]:
    return default_category_options.read(
        keys, lambda missing: _read_category_options(session, missing)
    )


def _read_category_options(session: Session, keys: set[str]) -> dict[str, list[OptionOut]]:
    """The options each vague category offers, with the cheapest unit price and its photo.

    An explicit `options` list keeps its order; a vague node without one offers at most eight
    direct children with priced products, most products first and then by name.
    """
    if not keys:
        return {}
    rows = (
        session.execute(
            text(
                "select id, key, name, base_unit, options from category where key in :keys"
            ).bindparams(bindparam("keys", expanding=True)),
            {"keys": sorted(keys)},
        )
        .mappings()
        .all()
    )
    children = _child_counts(session, [row["id"] for row in rows if not row["options"]])
    option_keys: dict[str, list[str]] = {}
    for row in rows:
        if row["options"]:
            option_keys[row["key"]] = list(row["options"])
            continue
        candidates = sorted(
            children.get(row["id"], []),
            key=lambda child: (-child["products"], fold(child["name"]), child["key"]),
        )
        option_keys[row["key"]] = [child["key"] for child in candidates[:8]]
    offered_keys = {key for keys_ in option_keys.values() for key in keys_}
    prices = _option_prices(session, offered_keys)
    exact_only_keys = _exact_only_keys(session, offered_keys)
    options: dict[str, list[OptionOut]] = {}
    for key, category_keys in option_keys.items():
        offered = []
        for category_key in category_keys:
            price = prices.get(category_key)
            if price is None:
                continue
            offered.append(
                OptionOut(
                    category_key=category_key,
                    name=price["name"],
                    image_url=price["image_url"],
                    from_unit_price=price["from_unit_price"],
                    base_unit=price["base_unit"],
                    exact_only=category_key in exact_only_keys,
                )
            )
        options[key] = offered
    return options


def prefill_lists(session: Session, batch: int = 50) -> int:
    """Read what a list shows of every category with something on sale; how many categories."""
    rows, _ = default_category_rows.read(session)
    vague = [row.key for row in rows if row.is_vague and (row.listed or row.products)]
    keys = [row.key for row in rows if row.parent_id is not None and (row.listed or row.products)]
    for start in range(0, len(vague), batch):
        _category_options(session, set(vague[start : start + batch]))
    for start in range(0, len(keys), batch):
        _option_prices(session, set(keys[start : start + batch]))
    return len(keys)


def _usual_leaves(session: Session, keys: set[str]) -> dict[str, list[tuple[str, str]]]:
    """The (key, name) of the leaves the bare word of each vague category means, in order."""
    if not keys:
        return {}
    rows = session.execute(
        text(
            "select vague.key, leaf.key as leaf_key, leaf.name as leaf_name from category vague "
            "cross join unnest(vague.usual) with ordinality as meant(key, position) "
            "join category leaf on leaf.key = meant.key "
            "where vague.key in :keys order by vague.key, meant.position"
        ).bindparams(bindparam("keys", expanding=True)),
        {"keys": sorted(keys)},
    )
    usual: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in rows:
        usual[row.key].append((row.leaf_key, row.leaf_name))
    return usual


@router.post("/interpret", response_model=InterpretResponse)
def interpret(
    body: InterpretRequest,
    session: SessionDep,
    provider: Annotated[LLMProvider | None, Depends(get_llm_provider)],
) -> InterpretResponse:
    """Turn a free-text list into items, asking the LLM only for the unresolved lines."""
    preprocessor = preprocessor_for(session)
    result, moved = _on_their_shelf(session, preprocessor.preprocess(body.text))
    # The LLM can take seconds: release the connection before waiting on it.
    session.close()
    interpretation = interpret_unresolved(result, provider)
    sources = _source_items(result, interpretation)
    keys = [
        _item_key(preprocessor, item, source)
        for item, (source, _) in zip(interpretation.items, sources, strict=True)
    ]
    vague_keys = {
        key
        for key in keys
        if key is not None and getattr(preprocessor.generic_by_key.get(key), "vague", False)
    }
    exact_only_keys = _exact_only_keys(session, {key for key in keys if key is not None})
    options = _category_options(session, vague_keys)
    # The cheapest priced product of each line's category gives its photo, as for options; a
    # bare word shows what it buys.
    usual = _usual_leaves(session, vague_keys)
    prices = _option_prices(
        session,
        {key for key in keys if key is not None}
        | {leaf for leaves in usual.values() for leaf, _ in leaves},
    )
    images = {key: price["image_url"] for key, price in prices.items()}
    for key, leaves in usual.items():
        images[key] = next(
            (images[leaf] for leaf, _ in leaves if images.get(leaf)), images.get(key)
        )
    by_line = {item.line: item for item in result.items}
    items = [
        _interpreted_item(
            preprocessor,
            item,
            source,
            line,
            key,
            key in vague_keys,
            key in exact_only_keys,
            images.get(key),
            options.get(key, ()),
            by_line.get(line),
            [name for _, name in usual.get(key, ())],
            moved.get(key) if key is not None else None,
        )
        for item, key, (source, line) in zip(interpretation.items, keys, sources, strict=True)
    ]
    return InterpretResponse(
        items=items, llm_used=interpretation.llm_used, degraded=interpretation.degraded
    )


def read_line(session: Session, value: str) -> ReadLine | None:
    """One product named to the agent, read by the same rules as a line of the list.

    Only the rules: the agent already had its model write the name of the product, and a name
    they do not know is something the shopper should hear about.
    """
    result, _ = _on_their_shelf(session, preprocessor_for(session).preprocess(value))
    item = next(iter(result.items), None)
    if item is None or item.generic_key is None:
        return None
    category = load_categories(session, {item.generic_key}).get(item.generic_key)
    vague = category is not None and category.is_vague
    name = item.item
    if item.brand and fold(item.brand) not in fold(name):
        name = f"{name} {item.brand}"
    return ReadLine(
        item=Item(
            text=value,
            category_key=item.generic_key,
            accept="any" if vague else "equivalent",
            quantity=item.quantity,
            unit=Unit(item.unit),
            brand=item.brand,
        ),
        name=name,
        quantity_stated=item.quantity_stated,
    )


# Geocoding -----------------------------------------------------------------


class GeocodeResult(BaseModel):
    label: str
    lat: float
    lon: float


class GeocodeResponse(BaseModel):
    results: list[GeocodeResult]


@lru_cache
def get_geocoder() -> NominatimGeocoder:
    """The process-wide Nominatim client, with its rate limiter and cache."""
    return NominatimGeocoder(get_settings().nominatim_url)


@router.get("/geocode", response_model=GeocodeResponse)
def geocode(
    q: Annotated[str, Query()],
    geocoder: Annotated[NominatimGeocoder, Depends(get_geocoder)],
) -> GeocodeResponse:
    """Up to five places inside León for an address; a failed lookup is a 503."""
    query = _checked_query(q, GEOCODE_MIN_LENGTH, GEOCODE_SHORT_ERROR)
    try:
        places = geocoder.search(query)
    except GeocodingError:
        raise HTTPException(status_code=503, detail=GEOCODING_ERROR) from None
    return GeocodeResponse(
        results=[GeocodeResult(label=place.label, lat=place.lat, lon=place.lon) for place in places]
    )
