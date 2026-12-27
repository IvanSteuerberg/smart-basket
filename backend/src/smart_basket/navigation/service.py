"""Navigation of a family: its listed canonicals, sections, facet counts and brands.

The API finds here the logic behind the navigation endpoints (iteration 23, decision 0035).
A family is a level-2 category and its navigation sections are rules over the leaf, the values
and the name of each canonical (decision 0035, built on 0031). This module reads the listable
canonicals of a family once, keeps them for ten minutes, and answers the three questions the
routes ask: which canonicals fall in a section with the requested values, how many canonicals
each facet value leaves with the other filters applied, and how many canonicals carry each
brand. It also sums a whole section of the catalog into the cards of its families, a count and a
photo each, without reading the rows of any of them. Nothing here knows about FastAPI: the routes
translate query parameters into these calls.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.brands import Brands
from smart_basket.navigation.freshness import expired
from smart_basket.navigation.sections import (
    ARTICLE,
    FamilyNav,
    NavCatalog,
    NavSection,
    default_sections_path,
    fold_name,
    has_values,
    load_sections,
    matches,
)
from smart_basket.photos import COPIED_SQL, USABLE_PHOTO_SQL, placeholder

if TYPE_CHECKING:
    # Imported for the annotations only: `api.navigation` imports this module for its routes.
    from smart_basket.api.navigation import BrandCountOut, FacetOut, NavSectionOut

#: How long the listable canonicals of a family and the mosaic of a section are reused. The
#: catalog changes overnight, so a cold load every minute only makes the shopper wait.
FAMILY_ROWS_TTL_SECONDS = 600.0

#: The name on screen of the filter over the article types.
ARTICLE_LABEL = "Tipo de producto"

#: Values that only say a characteristic is unspecified: a facet never offers them.
SILENT_VALUES = frozenset(
    {
        "sin_especificar",
        "sin_variedad",
        "generica",
        "ninguna",
        "ninguno",
        "sin_preparacion",
        "sin_denominacion",
        "dop_sin_especificar",
        "aceite_sin_especificar",
        "productos_corporales_sin_especificar",
        "no_especificado",
        "no_especificada",
        "sin_calidad_regulada",
        "sin_sabor",
        "habitual",
        "general",
        "uso_general",
        "normal",
        "no",
        "sin_inclusiones",
        "sin_indicar",
    }
)

#: The most brands a listing offers at once.
MAX_BRANDS = 30


class NavCatalogCache:
    """The navigation sections file, parsed once per process and keyed by family.

    The file is data: the code does not assume which families or sections it carries, so a
    family missing from it simply has no navigation. Tests inject another path with `path`.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._catalog: NavCatalog | None = None

    @property
    def path(self) -> Path:
        """The file that will be parsed, `seed/data/sections_es.json` unless one was given."""
        return self._path if self._path is not None else default_sections_path()

    def catalog(self) -> NavCatalog:
        """The parsed file, read on first use."""
        with self._lock:
            if self._catalog is None:
                self._catalog = load_sections(self.path)
            return self._catalog

    def family(self, key: str) -> FamilyNav | None:
        """The navigation of a family, or None when the file does not describe it."""
        return self.catalog().families.get(key)

    def reset(self) -> None:
        """Forget the parsed file; tests that inject another path call it."""
        with self._lock:
            self._catalog = None


default_catalog = NavCatalogCache()


def family_nav(key: str) -> FamilyNav | None:
    """The navigation of a family from the process-wide file, or None without one."""
    return default_catalog.family(key)


@dataclass(frozen=True, slots=True)
class FamilyInfo:
    """A level-2 family with the top-level section it hangs from."""

    id: int
    key: str
    name: str
    section_id: int
    section_key: str
    section_name: str


@dataclass(frozen=True, slots=True)
class CanonicalRow:
    """A listable canonical of a family as the navigation sees it.

    `facets` maps each characteristic to the values of `canonical_product.facets`, which gathers
    every active product of the canonical, not only those with a price; `brands` is the set of
    brands its priced products name, and `product_count` how many of them are listed.
    `folded_name` is `fold_name(name)`, computed once when the family is read.
    """

    id: int
    leaf: str
    leaf_name: str
    name: str
    folded_name: str
    facets: Mapping[str, Sequence[str]]
    image_url: str | None
    product_count: int
    brands: frozenset[str]
    #: Whether the row falls in each section asked for so far: the rules are the dearest part of
    #: a family page, and the answer cannot change while the row is kept.
    in_section: dict[NavSection, bool] = field(default_factory=dict, compare=False, repr=False)


_family_rows_sql_cache: str | None = None


def _family_rows_sql() -> str:
    """The family rows statement, built on first use.

    `smart_basket.api` loads the FastAPI app when imported, and that app imports this module,
    so the SQL shared with the listing is imported here, at call time, not at module load.
    """
    global _family_rows_sql_cache
    if _family_rows_sql_cache is None:
        from smart_basket.api.products import _CHAIN_ZONE, _PRICED_PRODUCT_FROM_TEMPLATE

        # One row per listable canonical of a family. It reads the same active, available and
        # priced products the listing reads (`_PRICED_PRODUCT_FROM_TEMPLATE`) and keeps only those
        # with a size, as its `listed_products` does, so the counts match its cards; it keeps the
        # names of those products to deduce the brands in Python. A canonical counts in the family
        # of its article type and nowhere else (decision 0036). Materializing `family_canonicals`
        # first lets the planner start from the family's canonicals via the index on
        # `chain_product` instead of scanning the whole catalog.
        priced_from = _PRICED_PRODUCT_FROM_TEMPLATE.format(
            products="chain_product",
            chain="join family_canonicals fc on fc.canonical_id = cp.canonical_id",
        )
        _family_rows_sql_cache = (
            _CHAIN_ZONE
            + f""",
family_canonicals as materialized (
    select canon.id as canonical_id, ec.key as leaf, ec.name as leaf_name,
           canon.name, canon.facets
    from category_closure closure
    join canonical_product canon on canon.category_id = closure.descendant_id
    join category ec on ec.id = canon.category_id
    where closure.ancestor_id = :family_id
      and canon.merged_into is null
)
select
    fc.canonical_id as id,
    fc.leaf,
    fc.leaf_name,
    fc.name,
    fc.facets,
    count(*) as product_count,
    array_agg(cp.name) as product_names,
    (array_agg(cp.image_url order by cp.image_url !~ '{COPIED_SQL}', pc.price, cp.id)
        filter (where {USABLE_PHOTO_SQL}))[1] as image_url
{priced_from}
where cp.is_active
  and cp.base_quantity is not null
group by fc.canonical_id, fc.leaf, fc.leaf_name, fc.name, fc.facets
order by fc.name, fc.canonical_id
"""
        )
    return _family_rows_sql_cache


def _article_name(name: str) -> str:
    """The name of a type without the aisle that tells it apart from its namesakes.

    Inside «Congelados», «Pollo (congelados)» is just «Pollo».
    """
    return re.sub(r"\s*\([^()]*\)$", "", name) or name


def load_family_rows(session: Session, family_id: int, brands: Brands) -> list[CanonicalRow]:
    """Read the listable canonicals of a family in one statement."""
    rows: list[CanonicalRow] = []
    for row in session.execute(text(_family_rows_sql()), {"family_id": family_id}).mappings():
        facets = {key: tuple(values) for key, values in (row["facets"] or {}).items()}
        names = row["product_names"] or ()
        found = {brand for name in names if (brand := brands.brand_for(name)) is not None}
        rows.append(
            CanonicalRow(
                id=row["id"],
                leaf=row["leaf"],
                leaf_name=_article_name(row["leaf_name"]),
                name=row["name"],
                folded_name=fold_name(row["name"]),
                facets=facets,
                image_url=row["image_url"],
                product_count=row["product_count"],
                brands=frozenset(found),
            )
        )
    return rows


class KeyedCache[Value]:
    """One value per key, reused for `ttl_seconds` and read once per key at a time.

    Each key has its own lock, so reading a slow entry does not hold up the cached values of
    the others; the global lock only creates those per-key locks. Tests call `reset` between
    databases.
    """

    def __init__(
        self,
        ttl_seconds: float = FAMILY_ROWS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._key_locks: dict[int, threading.Lock] = {}
        self._entries: dict[int, tuple[float, Value]] = {}

    def _lock_for(self, key: int) -> threading.Lock:
        """The lock of a key, created on first use under the global lock."""
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def cached(self, key: int, load: Callable[[], Value]) -> Value:
        """The value of a key, read by `load` on first use or when the entry is older."""
        entry = self._entries.get(key)
        # Read without the lock first: a refresh holds it while it makes the next entry.
        if entry is not None and not expired(entry[0], self.ttl_seconds, self._clock()):
            return entry[1]
        with self._lock_for(key):
            entry = self._entries.get(key)
            if entry is None or expired(entry[0], self.ttl_seconds, self._clock()):
                entry = (self._clock(), load())
                self._entries[key] = entry
        return entry[1]

    def reset(self) -> None:
        """Forget every entry; tests call it between databases."""
        with self._lock:
            self._entries.clear()


class FamilyRows(KeyedCache[list[CanonicalRow]]):
    """The listable canonicals of each family, reused for `ttl_seconds`.

    The rows change with the catalog, which is loaded overnight: a long TTL saves the shopper
    a cold read of the whole family without ever showing yesterday's cards.
    """

    def rows(self, session: Session, family_id: int, brands: Brands) -> list[CanonicalRow]:
        """The cached rows of a family, read on first use or when the entry is older."""
        return self.cached(family_id, lambda: load_family_rows(session, family_id, brands))


default_family_rows = FamilyRows()


@dataclass(frozen=True, slots=True)
class FamilyCard:
    """A family of a section as its mosaic card: how many canonicals it lists and one photo."""

    key: str
    name: str
    count: int
    image_url: str | None


_section_families_sql_cache: str | None = None


def _section_families_sql() -> str:
    """The section mosaic statement, built on first use.

    One row per family of the section with how many canonicals it lists and the photo of the
    one with the most products, read in a single statement: the mosaic needs no row of each
    family. A canonical counts with the same products and the same leaves as
    `_family_rows_sql` (active, available, priced and sized, in the family of its
    article type), so a card agrees with the family's own page and with the listing.
    """
    global _section_families_sql_cache
    if _section_families_sql_cache is None:
        from smart_basket.api.products import (
            _CHAIN_ZONE,
            _PRICED_PRODUCT_FROM_TEMPLATE,
        )

        priced_from = _PRICED_PRODUCT_FROM_TEMPLATE.format(
            products="chain_product",
            chain="join family_canonicals fc on fc.canonical_id = cp.canonical_id",
        )
        _section_families_sql_cache = (
            _CHAIN_ZONE
            + f""",
section_families as materialized (
    select c.id, c.key, c.name
    from category c
    where c.parent_id = :section_id and c.level = 2
),
family_canonicals as materialized (
    select fam.id as family_id, canon.id as canonical_id
    from section_families fam
    join category_closure closure on closure.ancestor_id = fam.id
    join canonical_product canon on canon.category_id = closure.descendant_id
    where canon.merged_into is null
),
canonical_cards as materialized (
    select
        fc.family_id,
        fc.canonical_id,
        count(*) as product_count,
        bool_or({USABLE_PHOTO_SQL}) as has_image
    {priced_from}
    where cp.is_active
      and cp.base_quantity is not null
    group by fc.family_id, fc.canonical_id
),
family_counts as (
    select family_id, count(*) as card_count
    from canonical_cards
    group by family_id
),
best_canonical as materialized (
    select distinct on (family_id) family_id, canonical_id
    from canonical_cards
    where has_image
    order by family_id, product_count desc, canonical_id
),
best_image as materialized (
    select distinct on (bc.family_id) bc.family_id, cp.image_url
    from best_canonical bc
    join chain_product cp
        on cp.canonical_id = bc.canonical_id
       and cp.is_active
       and cp.base_quantity is not null
       and {USABLE_PHOTO_SQL}
    join chosen cz on cz.chain_id = cp.chain_id
    join chain_product_zone cpz
        on cpz.chain_product_id = cp.id and cpz.zone_id = cz.zone_id and cpz.is_available
    join price_current pc
        on pc.chain_product_id = cp.id and pc.zone_id = cz.zone_id
    order by bc.family_id, cp.image_url !~ '{COPIED_SQL}', pc.price, cp.id
)
select
    fam.id,
    fam.key,
    fam.name,
    fc.card_count,
    best.image_url
from section_families fam
join family_counts fc on fc.family_id = fam.id
left join best_image best on best.family_id = fam.id
order by fc.card_count desc, fam.name, fam.id
"""
        )
    return _section_families_sql_cache


def load_section_families(session: Session, section_id: int) -> list[FamilyCard]:
    """Read the mosaic of a section in one statement: a card per family that lists something."""
    return [
        FamilyCard(
            key=row["key"],
            name=row["name"],
            count=row["card_count"],
            image_url=row["image_url"],
        )
        for row in session.execute(
            text(_section_families_sql()), {"section_id": section_id}
        ).mappings()
    ]


class SectionFamilies(KeyedCache[list[FamilyCard]]):
    """The mosaic cards of each section, reused for `ttl_seconds`.

    A card carries only a count and a photo, so the families of a section are read once and
    without loading the rows of each of them.
    """

    def cards(self, session: Session, section_id: int) -> list[FamilyCard]:
        """The cached cards of a section, read on first use or when the entry is older."""
        return self.cached(section_id, lambda: load_section_families(session, section_id))


default_section_families = SectionFamilies()


#: A level-2 family with its parent section.
_FAMILY_INFO_SQL = text(
    "select c.id, c.key, c.name, p.id as section_id, p.key as section_key,"
    " p.name as section_name"
    " from category c join category p on p.id = c.parent_id"
    " where c.key = :key and c.level = 2"
)


def family_info(session: Session, key: str) -> FamilyInfo | None:
    """The family named `key`, or None when no level-2 category has that key."""
    row = session.execute(_FAMILY_INFO_SQL, {"key": key}).mappings().first()
    if row is None:
        return None
    return FamilyInfo(
        id=row["id"],
        key=row["key"],
        name=row["name"],
        section_id=row["section_id"],
        section_key=row["section_key"],
        section_name=row["section_name"],
    )


#: The written label of every value of a family's characteristics.
_LABELS_SQL = text(
    "select characteristic.key as characteristic, value.key as value, value.name as label"
    " from characteristic"
    " join characteristic_value value on value.characteristic_id = characteristic.id"
    " where characteristic.family_category_id = :family_id"
)


def characteristic_labels(session: Session, family_id: int) -> dict[str, dict[str, str]]:
    """Characteristic key → value key → written label, from `characteristic_value`."""
    labels: dict[str, dict[str, str]] = {}
    for row in session.execute(_LABELS_SQL, {"family_id": family_id}).mappings():
        labels.setdefault(row["characteristic"], {})[row["value"]] = shown_label(row["label"])
    return labels


def shown_label(name: str) -> str:
    """A value's name as a shopper reads it: values the models proposed are named with their key
    («fresa_y_sandia») or in lower case. A word with its own capitals («iO») stays."""
    label = " ".join(name.replace("_", " ").split())
    if label.lower() == "si":
        return "Sí"
    first = label.split(" ")[0] if label else ""
    return label[:1].upper() + label[1:] if first == first.lower() else label


def section_of(family_nav: FamilyNav | None, key: str) -> NavSection:
    """The section named `key`, or ValueError when the family has no such section."""
    if family_nav is not None:
        for section in family_nav.sections:
            if section.key == key:
                return section
    raise ValueError(f"unknown navigation section {key!r}")


def _in_section(row: CanonicalRow, section: NavSection) -> bool:
    found = row.in_section.get(section)
    if found is None:
        found = row.in_section[section] = matches(
            section.rule,
            leaf=row.leaf,
            name=row.name,
            facets=row.facets,
            folded_name=row.folded_name,
        )
    return found


def _keeps(row: CanonicalRow, values: Mapping[str, set[str]]) -> bool:
    """Whether the row has one of the requested values of every requested characteristic."""
    return not values or has_values(values, leaf=row.leaf, facets=row.facets)


def _wanted(values: Mapping[str, Iterable[str]]) -> dict[str, set[str]]:
    return {key: set(found) for key, found in values.items() if found}


def select(
    rows: Iterable[CanonicalRow],
    family_nav: FamilyNav | None,
    nav: str | None,
    values: Mapping[str, set[str]],
) -> list[CanonicalRow]:
    """The rows of a section that meet every requested characteristic.

    `nav` must name a section of `family_nav`; a missing one raises ValueError. With `nav` None
    the whole family is considered. `values` maps a characteristic to the values any of which
    the row may have: characteristics combine with and, their values with or, and a requested
    characteristic the row does not carry leaves the row out.
    """
    section = section_of(family_nav, nav) if nav is not None else None
    wanted = _wanted(values)
    return [
        row
        for row in rows
        if (section is None or _in_section(row, section)) and _keeps(row, wanted)
    ]


def _article_facet(
    members: Sequence[CanonicalRow], wanted: Mapping[str, set[str]]
) -> FacetOut | None:
    """The article types on screen as one more filter; one type alone is nothing to choose.

    They are not written down in the sections file: they come from the catalog, so a new type
    is a filter from the day it holds something.
    """
    from smart_basket.api.navigation import FacetOut, FacetValueOut

    names = {row.leaf: row.leaf_name for row in members}
    requested = wanted.get(ARTICLE, set())
    if len(names) < 2 and not requested:
        return None
    others = {key: found for key, found in wanted.items() if key != ARTICLE}
    counts = Counter(row.leaf for row in members if _keeps(row, others))
    for leaf in requested:
        counts.setdefault(leaf, 0)
    if not counts:
        return None
    return FacetOut(
        key=ARTICLE,
        label=ARTICLE_LABEL,
        kind="pick",
        values=[
            FacetValueOut(key=leaf, label=names.get(leaf, leaf), count=count)
            for leaf, count in sorted(
                counts.items(), key=lambda item: (-item[1], names.get(item[0], item[0]))
            )
        ],
    )


def facet_counts(
    rows: Sequence[CanonicalRow],
    family_nav: FamilyNav | None,
    nav: str | None,
    values: Mapping[str, set[str]],
    labels: Mapping[str, Mapping[str, str]],
) -> list[FacetOut]:
    """The filters of a family with the canonicals each value leaves.

    A characteristic is counted with the section and with every other requested value applied,
    but not with its own one, so a pick keeps offering the sibling values. A value that leaves
    no canonical is hidden, as is a whole filter without values, except a requested one: it
    stays with count 0 so the shopper can always turn it off. With `nav` None the counts are
    taken over the whole family, which is what the family's own page shows.
    """
    from smart_basket.api.navigation import FacetOut, FacetValueOut

    if family_nav is None:
        return []
    section = section_of(family_nav, nav) if nav is not None else None
    members = [row for row in rows if section is None or _in_section(row, section)]
    wanted = _wanted(values)
    facets: list[FacetOut] = []
    if (articles := _article_facet(members, wanted)) is not None:
        facets.append(articles)
    for spec in family_nav.facets:
        others = {key: found for key, found in wanted.items() if key != spec.characteristic}
        kept = [row for row in members if _keeps(row, others)]
        known = labels.get(spec.characteristic, {})
        requested = wanted.get(spec.characteristic, set())
        if spec.kind == "flag":
            assert spec.value is not None
            count = sum(
                1 for row in kept if spec.value in (row.facets.get(spec.characteristic) or ())
            )
            if count or spec.value in requested:
                facets.append(
                    FacetOut(
                        key=spec.characteristic,
                        label=spec.label,
                        kind=spec.kind,
                        values=[
                            FacetValueOut(
                                key=spec.value,
                                label=known.get(spec.value) or shown_label(spec.value),
                                count=count,
                            )
                        ],
                    )
                )
            continue
        counts = Counter(
            value
            for row in kept
            for value in set(row.facets.get(spec.characteristic) or ())
            if value not in SILENT_VALUES
        )
        for value in requested:
            if value not in SILENT_VALUES:
                counts.setdefault(value, 0)
        if not counts:
            continue
        facets.append(
            FacetOut(
                key=spec.characteristic,
                label=spec.label,
                kind=spec.kind,
                values=[
                    FacetValueOut(
                        key=value, label=known.get(value) or shown_label(value), count=count
                    )
                    for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
                ],
            )
        )
    return facets


def brand_counts(rows: Iterable[CanonicalRow], limit: int = MAX_BRANDS) -> list[BrandCountOut]:
    """How many canonicals have a product of each brand, most common first."""
    from smart_basket.api.navigation import BrandCountOut

    counts = Counter(brand for row in rows for brand in row.brands)
    return [
        BrandCountOut(name=name, count=count)
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def family_image(rows: Iterable[CanonicalRow]) -> str | None:
    """The photo of the canonical with the most listed products that has one."""
    rows = list(rows)
    with_image = [row for row in rows if row.image_url and not placeholder(row.image_url)]
    if not with_image:
        return None
    return max(with_image, key=lambda row: (row.product_count, -row.id)).image_url


def section_counts(
    rows: Sequence[CanonicalRow], family_nav: FamilyNav | None
) -> list[NavSectionOut]:
    """Each non-empty section with its count and the photo of its fullest canonical."""
    from smart_basket.api.navigation import NavSectionOut

    if family_nav is None:
        return []
    counts: list[NavSectionOut] = []
    for section in family_nav.sections:
        members = [row for row in rows if _in_section(row, section)]
        if not members:
            continue
        counts.append(
            NavSectionOut(
                key=section.key,
                name=section.name,
                count=len(members),
                image_url=family_image(members),
            )
        )
    return counts


__all__ = [
    "FAMILY_ROWS_TTL_SECONDS",
    "MAX_BRANDS",
    "SILENT_VALUES",
    "CanonicalRow",
    "FamilyCard",
    "FamilyInfo",
    "FamilyRows",
    "KeyedCache",
    "NavCatalogCache",
    "SectionFamilies",
    "brand_counts",
    "characteristic_labels",
    "default_catalog",
    "default_family_rows",
    "default_section_families",
    "facet_counts",
    "family_image",
    "family_info",
    "family_nav",
    "load_family_rows",
    "load_section_families",
    "section_counts",
    "section_of",
    "select",
]
