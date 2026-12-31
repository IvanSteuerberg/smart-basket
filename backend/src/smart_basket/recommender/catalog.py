"""Products of the chain catalog for each requested line, resolved through canonical products.

Every chain product has a canonical product (decision 0004): a leaf of the taxonomy plus the
variants that change equivalence, without brand or size. A generic line takes the products of
the canonicals under the requested category whose variant set matches the line; a concrete line
takes one product (exact) or every product of its canonical (equivalent). Each line gets a
synthetic canonical id inside the optimizer, so two lines of the same canonical do not share
products and options, while the response reports the real canonical of the chosen product.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import cache, lru_cache
from itertools import pairwise
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.brands import Brands, brands_for, matches_brand
from smart_basket.config import get_settings
from smart_basket.ingestion.quality import extract_dietary_tags
from smart_basket.ingestion.sizes import sold_by_the_kilo
from smart_basket.ingestion.verified_sizes import listed_pieces
from smart_basket.navigation.sections import (
    NavCatalog,
    Rule,
    UnknownNavSection,
    default_sections_path,
    has_values,
    load_sections,
    matches,
    parse_view_values,
)
from smart_basket.offer_choices import active_choices
from smart_basket.optimizer.models import (
    UNIT_TO_BASE,
    BaseUnit,
    Line,
    LinePreferences,
    Product,
    Unit,
)
from smart_basket.packet_counts import counts_packets, whole_lot_only
from smart_basket.preprocessor import rules_es as R
from smart_basket.preprocessor.diapers import diaper_size, requested_diaper_size, reviewed_label
from smart_basket.preprocessor.preprocessor import MOST_COUNTED
from smart_basket.preprocessor.retail import CONTAINERS, retail_format
from smart_basket.preprocessor.text import Token, same_word, tokenize, words
from smart_basket.reader.reading import CLOSE, may_be_of
from smart_basket.reader.store import Marks, line_key, marks_for
from smart_basket.seed import DEFAULT_DATA_DIR

#: How strictly a line accepts the products of its canonical product. A generic line ("yogur")
#: with `any` accepts every canonical below its category, not only the plain ones.
Accept = Literal["exact", "equivalent", "any"]

#: Measured dimension of each base unit. A product measured by mass cannot satisfy a line
#: measured by volume or the other way round; counted lines accept weighed products (bread by kg).
_DIMENSIONS = {"kg": "mass", "g": "mass", "l": "volume", "ml": "volume"}
#: Departments sold at a counter or loose, where a product priced per kilo is weighed to order.
#: Elsewhere a name ending in «kilo» is a one-kilogram bag (legumes, pet food).
_FRESH_ROOTS = ("carne", "charcuteria_quesos", "fruta_verdura", "pescado_marisco")
#: General Spanish variants shipped with the seed; their forms tell "integral" from "tiburón".
VARIANTS_FILE = DEFAULT_DATA_DIR / "variants_es.json"
#: Usual weight of one apple or one fillet, which no chain prints.
PIECE_WEIGHTS_FILE = DEFAULT_DATA_DIR / "piece_weights_es.json"
LINE_WORDS_FILE = DEFAULT_DATA_DIR / "line_words_es.json"


class UnknownProduct(Exception):
    """A line names a product id that has never been in the catalog."""


@dataclass(frozen=True, slots=True)
class Item:
    """One requested list line, as sent by the client.

    Exactly one of `category_key` (generic line) and `product_id` (concrete line) is set.
    """

    text: str
    category_key: str | None = None
    product_id: int | None = None
    #: The canonical a catalog card stood for, on a generic line: any product of it and only of
    #: it. Its category alone does not say it, since a type holds many articles (decision 0036).
    canonical_id: int | None = None
    accept: Accept = "equivalent"
    variants: tuple[str, ...] | None = None
    #: Navigation view (decision 0035): a level-2 family, one of its sections and
    #: `characteristic:value` pairs, any value within a characteristic and all across.
    family: str | None = None
    nav: str | None = None
    values: tuple[str, ...] | None = None
    quantity: Decimal = Decimal(1)
    unit: Unit = Unit.UD
    brand: str | None = None
    private_label_ok: bool = True
    #: The marks the reader of the shelves gave the products for this line (decision 0042).
    marks: Marks | None = field(default=None, compare=False, repr=False)
    #: Reviewed variety of a single retailer offer. Only affects this concrete line.
    variety_key: str | None = None


@dataclass(frozen=True, slots=True)
class CategoryInfo:
    category_id: int
    parent_id: int | None
    name: str
    default_quantity: Decimal | None
    base_unit: str | None
    is_vague: bool
    #: Leaf of products that are never interchangeable (shades): only a concrete product is bought.
    exact_only: bool = False
    #: Categories a vague node offers as refinements ("leche" -> leche de vaca, de cabra...): a
    #: general line on it accepts their products too, since a vague leaf holds none itself.
    option_ids: tuple[int, ...] = ()
    #: Names of the categories above it, from the family down («Fiambres y embutidos»): a line
    #: written at that level («Embutido») and refined to this leaf repeats their words.
    ancestor_names: tuple[str, ...] = ()
    #: A leaf whose family was consolidated into article types (decision 0036): `category_id`
    #: is then the type the leaf went to, and the line takes the type's canonicals that carry
    #: every `(characteristic, value)` pair the leaf's name implied, plus the `members` that
    #: were in the leaf or linked to it, so a distinction without a value yet is not lost. The
    #: name stays the leaf's.
    translated: bool = False
    implied: tuple[tuple[str, str], ...] = ()
    members: frozenset[int] = frozenset()
    #: Ids of the values the leaf's name implied: what the leaf sells, so a canonical carrying
    #: only them is still a plain one of its line, as it was on the leaf.
    own_value_ids: frozenset[int] = frozenset()
    #: The line's category is an article type that leaves were consolidated into: its words
    #: beyond the category («manzanilla» on infusions) pick the type's canonicals before the
    #: plain ones are chosen, as the leaf they came from did by holding only those.
    gathers: bool = False
    #: Other types the table sent some of the leaf's canonicals to, one by one (a catch-all leaf
    #: split), and those canonicals: the line still takes them there. A leaf kept as its own type
    #: has no translation but may have sent some away too.
    elsewhere: tuple[int, ...] = ()
    sent: frozenset[int] = frozenset()
    #: The leaves a vague category's bare word usually means («queso» is sliced cheese). A
    #: general line that says nothing more buys their ordinary products.
    usual: tuple[CategoryInfo, ...] = ()
    #: The words that name a category with a usual purchase: a line with one of them and nothing
    #: else is bare («comida de perro», «pescado congelado»).
    bare_forms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """One item resolved to an optimizer line and the products each candidate zone sells.

    `line` is None when the category key is unknown: the item cannot be bought and is reported
    as not available without a canonical product.
    """

    item_index: int
    text: str
    line: Line | None
    products_by_zone: Mapping[int, tuple[Product, ...]]
    product_names: Mapping[int, str]
    product_canonicals: Mapping[int, int | None]
    product_brands: Mapping[int, str | None]
    product_images: Mapping[int, str | None]
    #: Whether the line asked for a concrete product with `accept="exact"`.
    exact: bool
    #: The line is a concrete product of an exact-only leaf (shades): never swapped.
    exact_only: bool = False
    #: What the line asks for and the name of a near product does not say, by product.
    product_lacks: Mapping[int, str] = field(default_factory=dict)
    #: A reachable zone has alternatives, but their labels cannot establish a common size.
    incompatible_sizes: bool = False


@dataclass(frozen=True, slots=True)
class VariantTerm:
    """One general variant, with the word forms that name it in a text or product name.

    `plain` marks a canonical variant that a line without variants still accepts ("atún"
    takes tinned tuna in olive oil); the rest change the product enough to be asked for.
    """

    key: str
    forms: tuple[tuple[str, ...], ...]
    canonical: bool
    plain: bool = False


#: Each asked leaf of an active consolidation (decision 0036), with the type it went to, the values
#: its name implied and the canonicals that were in it or linked to it: the translation old
#: leaf -> (type, values) while the families coexist. Only the leaves a request names, and the
#: options they offer, are translated: working all of them out took a second per request.
_CONSOLIDATED = """
    select l.old_category_id, l.new_category_id, l.implied_values,
           -- The type may have moved to another family with its characteristics since.
           coalesce(
               (select ch.family_category_id from category_closure up
                join characteristic ch on ch.family_category_id = up.ancestor_id
                where up.descendant_id = l.new_category_id
                  and jsonb_exists(l.implied_values, ch.key) limit 1),
               c.family_category_id) as family_category_id,
           array(select m.canonical_id from category_consolidation_canonical m
                 where m.consolidation_id = l.consolidation_id
                   and m.old_category_id = l.old_category_id and not m.arrived
                 union
                 select k.canonical_id from category_consolidation_link k
                 where k.consolidation_id = l.consolidation_id
                   and k.category_id = l.old_category_id and k.accepted) as members
    from category_consolidation_leaf l
    join category_consolidation c on c.id = l.consolidation_id and c.undone_at is null
    where l.old_category_id in (
        select asked.id from category asked where asked.key in :keys
        union
        select offered.id from category asked
        join category offered on offered.key = any(asked.options)
        where asked.key in :keys)
"""


#: The canonicals a leaf `c` meant that now sit in another type than the line's (`m` is its
#: consolidated row, if any): the ones the table sent from it one by one, and the ones linked to
#: it whose link the consolidation took away (decision 0036). Their line still means them.
_SENT = """
    select mc.canonical_id, mc.new_category_id as category_id
    from category_consolidation_canonical mc
    join category_consolidation mk on mk.id = mc.consolidation_id and mk.undone_at is null
    where mc.old_category_id = c.id and not mc.arrived
      and mc.new_category_id <> coalesce(m.new_category_id, c.id)
    union
    select kl.canonical_id, lp.category_id
    from category_consolidation_link kl
    join category_consolidation lk on lk.id = kl.consolidation_id and lk.undone_at is null
    join canonical_product lp on lp.id = kl.canonical_id and lp.merged_into is null
    where kl.category_id = c.id and kl.accepted
      and lp.category_id <> coalesce(m.new_category_id, c.id)
"""


def load_categories(session: Session, keys: set[str]) -> dict[str, CategoryInfo]:
    """Taxonomy rows for the requested keys, each vague one with the leaves it usually means."""
    if not keys:
        return {}
    usual = {
        row.key: row
        for row in session.execute(
            text(
                "select key, name, usual, forms from category "
                "where key in :keys and is_vague and usual <> '{}'"
            ).bindparams(bindparam("keys", expanding=True)),
            {"keys": sorted(keys)},
        )
    }
    found = _load_categories(session, keys | {leaf for row in usual.values() for leaf in row.usual})
    return {
        key: replace(
            found[key],
            usual=tuple(found[leaf] for leaf in usual[key].usual if leaf in found),
            bare_forms=(usual[key].name, *usual[key].forms),
        )
        if key in usual
        else found[key]
        for key in keys
        if key in found
    }


def _load_categories(session: Session, keys: set[str]) -> dict[str, CategoryInfo]:
    """Taxonomy rows for the requested keys, with the fields the line needs.

    A leaf of a consolidated family resolves to the article type it went to, with the values
    its name implied, so a line written or saved before the consolidation keeps its meaning.
    """
    rows = session.execute(
        text(
            f"with moved as ({_CONSOLIDATED}) "
            "select c.key, coalesce(m.new_category_id, c.id) as id, c.parent_id, c.name, "
            "c.default_quantity, c.base_unit, c.is_vague, c.exact_only, "
            "m.old_category_id is not null as translated, "
            "exists (select 1 from category_consolidation_leaf gl "
            "        join category_consolidation gk on gk.id = gl.consolidation_id "
            "         and gk.undone_at is null "
            "        where gl.new_category_id = coalesce(m.new_category_id, c.id)) as gathers, "
            "coalesce(m.implied_values, '{}') as implied, coalesce(m.members, '{}') as members, "
            "array(select distinct x.category_id from ("
            f"{_SENT}) x order by 1) as elsewhere, "
            f"array(select x.canonical_id from ({_SENT}) x) as sent, "
            "case when m.old_category_id is null and exists ("
            "  select 1 from category_consolidation_canonical mi "
            "  join category_consolidation mk on mk.id = mi.consolidation_id "
            "   and mk.undone_at is null "
            "  where mi.new_category_id = c.id "
            "    and (mi.arrived or mi.old_category_id <> c.id)) "
            "then array(select cp.id from canonical_product cp "
            "  where cp.category_id = c.id and cp.merged_into is null and not exists ("
            "    select 1 from category_consolidation_canonical mi "
            "    join category_consolidation mk on mk.id = mi.consolidation_id "
            "     and mk.undone_at is null "
            "    where mi.canonical_id = cp.id and mi.new_category_id = c.id "
            "      and (mi.arrived or mi.old_category_id <> c.id)) "
            "  union select kl.canonical_id from category_consolidation_link kl "
            "  join category_consolidation mk on mk.id = kl.consolidation_id "
            "   and mk.undone_at is null "
            "  where kl.category_id = c.id and kl.accepted "
            "  union select ll.canonical_id from canonical_category_link ll "
            "  where ll.category_id = c.id and ll.accepted) "
            "else '{}'::bigint[] end as kept_own, "
            "(select t.name from category t where t.id = m.new_category_id) as type_name, "
            "array(select f from jsonb_each_text(m.implied_values) iv(characteristic, value) "
            "      join characteristic ch on ch.key = iv.characteristic "
            "       and ch.family_category_id = m.family_category_id "
            "      join characteristic_value v on v.characteristic_id = ch.id "
            "       and v.key = iv.value "
            "      cross join unnest(v.forms || array[v.name]) f) as implied_forms, "
            "array(select v.id from jsonb_each_text(m.implied_values) iv(characteristic, value) "
            "      join characteristic ch on ch.key = iv.characteristic "
            "       and ch.family_category_id = m.family_category_id "
            "      join characteristic_value v on v.characteristic_id = ch.id "
            "       and v.key = iv.value) as own_value_ids, "
            "array(select distinct coalesce(mo.new_category_id, o.id) from category o "
            "      left join moved mo on mo.old_category_id = o.id "
            "      where o.key = any(c.options) order by 1) as option_ids, "
            "array(select a.name from category_closure cl join category a "
            "      on a.id = cl.ancestor_id "
            "      where cl.descendant_id = c.id and a.id <> c.id and a.level >= 2 "
            "      order by a.level) as ancestor_names "
            "from category c left join moved m on m.old_category_id = c.id "
            "where c.key in :keys"
        ).bindparams(bindparam("keys", expanding=True)),
        {"keys": sorted(keys)},
    ).mappings()
    found = [dict(row) for row in rows]
    remnants = _remnants(session, found)
    for row in found:
        if row["id"] in remnants:
            row["kept_own"] = ()
    return {row["key"]: _category(row) for row in found}


#: A leaf that held less than one in this many products of the type that took its name was the
#: drawer of what fitted nowhere else.
_REMNANT_SHARE = 10


def _remnants(session: Session, rows: Sequence[Mapping[str, Any]]) -> set[int]:
    """The kept leaves whose own canonicals are a remnant of the type they now name.

    «Café» held 6 odd products next to the leaves of ground coffee, beans and capsules, and now
    names the type with the 1,641: a line on it means the type, as on one that held nothing.
    """
    kept = [(row["id"], canonical) for row in rows for canonical in row["kept_own"] or ()]
    if not kept:
        return set()
    return set(
        session.execute(
            text(
                "with kept as ("
                "  select * from unnest(cast(:types as bigint[]), cast(:canonicals as bigint[])) "
                "  as k(category_id, canonical_id)), "
                "own as (select kept.category_id, count(p.id) as products from kept "
                "  left join chain_product p on p.canonical_id = kept.canonical_id "
                "   and p.is_active group by 1) "
                "select own.category_id from own where own.products * :share < ("
                "  select count(*) from canonical_product k "
                "  join chain_product p on p.canonical_id = k.id and p.is_active "
                "  where k.category_id = own.category_id)"
            ),
            {
                "types": [pair[0] for pair in kept],
                "canonicals": [pair[1] for pair in kept],
                "share": _REMNANT_SHARE,
            },
        ).scalars()
    )


def _category(row: Mapping[str, Any]) -> CategoryInfo:
    implied = _implied(row)
    # A vague leaf that held no products was only a question («Leche sin especificar»). Once
    # its family is consolidated it means the whole type it went to, and only that one: among
    # its options, a soya drink is the cheapest and nobody who writes «leche» wants it.
    question = bool(
        row["is_vague"]
        and row.get("translated")
        and not (implied or row.get("members") or row.get("sent"))
    )
    return CategoryInfo(
        category_id=row["id"],
        parent_id=row["parent_id"],
        name=row["name"],
        default_quantity=row["default_quantity"],
        base_unit=row["base_unit"],
        is_vague=row["is_vague"],
        exact_only=row["exact_only"],
        option_ids=() if question else tuple(row.get("option_ids") or ()),
        ancestor_names=tuple(row.get("ancestor_names") or ()),
        # A leaf kept as the type other leaves went to still means what it held: its line
        # reads like a translated one whose members are its own and its linked canonicals.
        translated=bool((row.get("translated") and not question) or row.get("kept_own")),
        implied=implied,
        members=frozenset(row.get("members") or row.get("kept_own") or ()),
        own_value_ids=frozenset(row.get("own_value_ids") or ()),
        gathers=bool(row.get("gathers")),
        elsewhere=tuple(row.get("elsewhere") or ()),
        sent=frozenset(row.get("sent") or ()),
    )


#: Words that join a leaf name's words and state nothing themselves («Queso en lonchas»).
_LINK_WORDS = frozenset({"a", "al", "con", "de", "del", "el", "en", "la", "las", "los", "y"})


def _implied(row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """The values a consolidated leaf's line takes from the whole type (decision 0036).

    Only when they state every word its name adds to the type's («Queso en lonchas» over
    «Queso»): «Cápsulas Nespresso» implies capsules but no value says Nespresso yet, so its
    line keeps to the canonicals the leaf held instead of taking every capsule.
    """
    implied = tuple(sorted((row.get("implied") or {}).items()))
    if not implied:
        return ()
    said = set(words(row.get("type_name") or ""))
    said.update(word for form in row.get("implied_forms") or () for word in words(form))
    for word in words(row["name"]):
        if word in _LINK_WORDS or any(same_word(word, other) for other in said):
            continue
        return ()
    return implied


def _carries(row: Mapping[str, Any], implied: Sequence[tuple[str, str]]) -> bool:
    """Whether the row carries every implied value: by its canonical's facets (decision 0031),
    and by the product's own value where the canonical mixes several (a multi-purpose cleaner
    of which one product disinfects is not a disinfectant)."""
    facets = row.get("canonical_facets") or {}
    own = row.get("own_values")
    return all(
        value in (facets.get(characteristic) or ())
        and (own is None or characteristic not in own or own[characteristic] == value)
        for characteristic, value in implied
    )


def _meant(row: Mapping[str, Any], category: CategoryInfo) -> bool:
    """Whether a row of the type is one the line's consolidated leaf meant (decision 0036)."""
    if row["canonical_id"] in category.members or row["canonical_id"] in category.sent:
        return True
    if category.implied and _carries(row, category.implied):
        return True
    # A product named as the leaf is one of its own though no value says so yet: «Fabada
    # asturiana» in a tin of another maker, «Aceitunas verdes sin hueso».
    return _named_as(row["name"], category.name)


def _said_words(item: Item, brands: Brands) -> list[str]:
    """The words of the line without its amount, its connectors and its brand."""
    amount = {*R.CONNECTORS, *R.NUMBER_WORDS, *R.FRACTION_WORDS, *(term.form for term in R.UNITS)}
    if item.brand:
        amount.update(word for term in brands.terms(item.brand) for word in words(term))
    return [word for word in words(item.text) if word not in amount and not word[:1].isdigit()]


def _line_says(item: Item, category: CategoryInfo, brands: Brands) -> str | None:
    """The words of the line that name the product, or None when they only name the shelf.

    «Sal» is the shelf and widens nothing; «parmesano» on the shelf of special cheeses does.
    """
    said = _said_words(item, brands)
    own = words(category.name)
    beyond = any(not any(same_word(word, other) for other in own) for word in said)
    return " ".join(said) if beyond or len(said) > 1 else None


@lru_cache(maxsize=65_536)
def _named_as(name: str, leaf: str) -> bool:
    """Whether a product's name says every word of a leaf's, «sin» included."""
    said = words(name)
    own = [word for word in words(leaf) if word not in _LINK_WORDS]
    return bool(own) and all(any(same_word(word, other) for other in said) for word in own)


class _RowIndex:
    """Fetched product rows indexed by ancestor category, canonical and product id.

    Each list keeps the fetch order (product id, zone id), so a line sees the same rows in the
    same order as a scan of the whole list would give.
    """

    __slots__ = ("by_ancestor", "by_canonical", "by_product")

    def __init__(self, rows: Iterable[Mapping[str, Any]]) -> None:
        by_ancestor: dict[int, list[Mapping[str, Any]]] = {}
        by_canonical: dict[int, list[Mapping[str, Any]]] = {}
        by_product: dict[int, list[Mapping[str, Any]]] = {}
        for row in rows:
            if row.get("canonical_leaf") == "panales":
                label = _reviewed_name(row)
                if label != row["name"]:
                    row = {**row, "name": label}
            by_product.setdefault(row["product_id"], []).append(row)
            canonical = row["canonical_id"]
            if canonical is None:
                continue
            by_canonical.setdefault(canonical, []).append(row)
            # A canonical listed under a sibling leaf too (decision 0030) is a candidate of the
            # generic lines of that leaf and of the categories above it, once per category.
            linked = row.get("link_ancestor_ids") or []
            for ancestor in dict.fromkeys([*(row["ancestor_ids"] or []), *linked]):
                by_ancestor.setdefault(ancestor, []).append(row)
        self.by_ancestor = {key: tuple(value) for key, value in by_ancestor.items()}
        self.by_canonical = {key: tuple(value) for key, value in by_canonical.items()}
        self.by_product = {key: tuple(value) for key, value in by_product.items()}


def _reviewed_name(row: Mapping[str, Any]) -> str:
    return reviewed_label(
        row["name"], row.get("image_url"), row["base_quantity"], row["base_unit"], row["pack_count"]
    )


def _canonical_of(item: Item, header: Mapping[str, Any]) -> int | None:
    """Canonical product a concrete line may swap for, or None when it buys its own product.

    Products of an exact-only leaf are never swapped for another one of the canonical product.
    """
    if item.accept == "equivalent" and not header["exact_only"]:
        return header["canonical_id"]
    return None


def build_catalog(
    session: Session,
    items: Sequence[Item],
    categories: Mapping[str, CategoryInfo],
    zone_ids: set[int],
    *,
    brands: Brands | None = None,
    prefetched_rows: Sequence[Mapping[str, Any]] | None = None,
    prefetched_headers: Mapping[int, Mapping[str, Any]] | None = None,
    dietary_rules: Sequence[str] = (),
) -> tuple[CatalogEntry, ...]:
    """Resolve every item against the priced products of the candidate zones.

    `prefetched_rows` / `prefetched_headers` come from `fetch_catalog_rows` /
    `load_product_headers` when the caller already holds them, to skip the queries. The rows can
    include other chains for generic interpretation. Only the reachable zones in `zone_ids`
    determine whether a concrete selection needs its second stated measure.
    """
    if brands is None:
        brands = brands_for(session)
    headers = (
        prefetched_headers
        if prefetched_headers is not None
        else load_product_headers(session, _requested_product_ids(items), items=items)
    )
    rows = (
        prefetched_rows
        if prefetched_rows is not None
        else fetch_catalog_rows(
            session, items, categories, zone_ids, headers=headers, dietary_rules=dietary_rules
        )
    )
    index = _RowIndex(rows)
    forms = load_value_forms(
        session,
        (value_id for row in rows for value_id in (row.get("unusual") or ())),
    )
    synonyms = load_value_synonyms(
        session,
        (
            categories[item.category_key].category_id
            for item in items
            if item.category_key in categories
        ),
    )
    return tuple(
        _entry(
            position,
            item,
            categories.get(item.category_key) if item.category_key else None,
            index,
            brands,
            headers,
            zone_ids,
            forms,
            synonyms,
        )
        for position, item in enumerate(items)
    )


def with_marks(session: Session, items: Sequence[Item]) -> tuple[Item, ...]:
    """The typed lines with what the reader of the shelves decided for their words.

    A line with a product, a card or a view of the navigation already says what it buys. A line
    the rules found no shelf for gets the one most of its products are on.
    """

    def typed(item: Item) -> bool:
        pointed = (item.product_id, item.canonical_id, item.family, item.variants)
        return pointed == (None, None, None, None)

    found = marks_for(session, [item.text for item in items if typed(item)])
    if not found:
        return tuple(items)
    shelves = _shelves_of(session, [marks.wanted for marks in found.values()])
    read = []
    for item in items:
        marks = found.get(line_key(item.text)) if typed(item) else None
        shelf = shelves.get(tuple(marks.wanted)) if marks is not None else None
        if marks is None or item.category_key not in (None, marks.category_key, shelf):
            # Another type than the one shown for the words: the shopper changed it.
            read.append(item)
        else:
            read.append(replace(item, marks=marks, category_key=item.category_key or shelf))
    return tuple(read)


def _shelves_of(
    session: Session, groups: Sequence[Sequence[int]]
) -> dict[tuple[int, ...], str | None]:
    """The type most of the products of each group are."""
    ids = sorted({product_id for group in groups for product_id in group})
    leaf = dict(
        session.execute(
            text(
                "select p.id, c.key from chain_product p "
                "join canonical_product k on k.id = p.canonical_id "
                "join category c on c.id = k.category_id where p.id = any(:ids)"
            ),
            {"ids": ids},
        )
        .tuples()
        .all()
    )
    shelves: dict[tuple[int, ...], str | None] = {}
    for group in groups:
        votes = Counter(leaf[product_id] for product_id in group if product_id in leaf)
        shelves[tuple(group)] = votes.most_common(1)[0][0] if votes else None
    return shelves


def with_live_canonicals(session: Session, items: Sequence[Item]) -> tuple[Item, ...]:
    """The items with the canonical of each card as it is today.

    A list saved weeks ago may name one that was merged since: the line follows it. One with
    nothing on sale is dropped, and the line reads its category and its text as any other.
    """
    asked = sorted({item.canonical_id for item in items if item.canonical_id is not None})
    if not asked:
        return tuple(items)
    live = {
        row.asked: row.id
        for row in session.execute(
            text(
                "with recursive trail as ("
                "  select id as asked, id, merged_into, 0 as steps from canonical_product "
                "  where id = any(cast(:ids as bigint[])) "
                "  union all "
                "  select t.asked, k.id, k.merged_into, t.steps + 1 from trail t "
                "  join canonical_product k on k.id = t.merged_into where t.steps < 20"
                ") select asked, id from trail where merged_into is null and exists ("
                "  select 1 from chain_product p where p.canonical_id = trail.id and p.is_active)"
            ),
            {"ids": asked},
        )
    }
    return tuple(
        item
        if item.canonical_id is None
        else replace(item, canonical_id=live.get(item.canonical_id))
        for item in items
    )


def _requested_product_ids(items: Sequence[Item]) -> list[int]:
    return sorted({item.product_id for item in items if item.product_id is not None})


def load_product_headers(
    session: Session,
    product_ids: Iterable[int],
    *,
    items: Sequence[Item] = (),
    day: date | None = None,
) -> dict[int, Mapping[str, Any]]:
    """Resolve the identity of a saved product even after it leaves the shelf.

    The size and canonical still describe what the shopper requested. Only the
    active, available products fetched below can be bought. An exact line with a
    retired reference therefore stays missing while the rest of the list works.
    """
    ids = sorted(set(product_ids))
    if not ids:
        return {}
    rows = session.execute(
        text(
            "select p.id, p.canonical_id, p.base_quantity, p.base_unit, p.pack_count, "
            "p.stated_pack_count, p.name, p.image_url, c.key as canonical_leaf, "
            "case when c.key is distinct from 'panales' then (p.measures->>'kg')::numeric end "
            "as stated_kg, (p.measures->>'l')::numeric as stated_l, "
            "(p.canonical_id is null or c.exact_only) as exact_only "
            "from chain_product p "
            "left join canonical_product cp on cp.id = p.canonical_id "
            "left join category c on c.id = cp.category_id "
            "where p.id = any(:ids)"
        ),
        {"ids": ids},
    ).mappings()
    headers: dict[int, Mapping[str, Any]] = {
        row["id"]: {**row, "exact_only": True} if whole_lot_only(row) else row for row in rows
    }
    if len(headers) != len(ids):
        raise UnknownProduct
    wanted = {
        item.product_id: item.variety_key
        for item in items
        if item.product_id is not None and item.variety_key is not None
    }
    if wanted:
        on_day = day or datetime.now(ZoneInfo(get_settings().timezone)).date()
        for (pid, zone), choices in active_choices(session, sorted(wanted), on_day).items():
            for choice in choices:
                if choice.key == wanted[pid]:
                    card = choice.canonical
                    headers[pid] = {
                        **headers[pid],
                        "variety_key": choice.key,
                        "variety_zone": zone,
                        "pack_count": choice.pack_count or headers[pid]["pack_count"],
                        "name": choice.name,
                        "image_url": choice.image_url,
                        "canonical_id": card.id if card else None,
                        "canonical_leaf": card.category_key if card else None,
                        "category_name": card.category_name if card else None,
                        "exact_only": card is None or card.exact_only,
                    }
    return headers


def load_value_forms(
    session: Session, value_ids: Iterable[int]
) -> dict[int, tuple[tuple[str, ...], ...]]:
    """The word forms of the characteristic values, in one query for the whole catalog.

    The forms are what tells a line that names a value itself («para cocinar»), so a generic
    line can match them against its text; they are split into words here, once per value, as the
    general variants of the seed are.
    """
    ids = sorted(set(value_ids))
    if not ids:
        return {}
    rows = session.execute(
        text("select id, forms from characteristic_value where id = any(:ids)"),
        {"ids": ids},
    ).mappings()
    return {row["id"]: tuple(words(form) for form in row["forms"] or ()) for row in rows}


def load_value_synonyms(
    session: Session, category_ids: Iterable[int]
) -> dict[int, tuple[tuple[tuple[str, ...], ...], ...]]:
    """The word forms of every characteristic value of each category, value by value.

    The forms of one value name the same thing in other words («trozos», «taquitos»), so a line
    word that is one of them also finds the products named with another. Only values with more
    than one form say anything here.
    """
    ids = sorted(set(category_ids))
    if not ids:
        return {}
    rows = session.execute(
        text(
            """
            select c.id as category_id, v.forms
            from category c
            join category_closure cl on cl.descendant_id = c.id
            join characteristic ch on ch.family_category_id = cl.ancestor_id
            join characteristic_value v on v.characteristic_id = ch.id
            where c.id = any(:ids)
              and (cardinality(ch.leaf_keys) = 0 or c.key = any(ch.leaf_keys))
              and cardinality(v.forms) > 1
            order by c.id, ch.position, v.id
            """
        ),
        {"ids": ids},
    ).mappings()
    synonyms: dict[int, list[tuple[tuple[str, ...], ...]]] = {}
    for row in rows:
        synonyms.setdefault(row["category_id"], []).append(
            tuple(words(form) for form in row["forms"])
        )
    return {category_id: tuple(values) for category_id, values in synonyms.items()}


def fetch_catalog_rows(
    session: Session,
    items: Sequence[Item],
    categories: Mapping[str, CategoryInfo],
    zone_ids: set[int],
    *,
    headers: Mapping[int, Mapping[str, Any]] | None = None,
    include_exact_canonicals: bool = False,
    dietary_rules: Sequence[str] = (),
) -> list[Mapping[str, Any]]:
    """Only the product rows the items can use: their categories, canonicals and products.

    A generic line needs the products under its category; an equivalent concrete line, those of
    its canonical product; any concrete line, its own product. With `include_exact_canonicals`
    the canonical products of exact lines are fetched too, for callers that look for
    equivalents of the chosen products.
    """
    if not zone_ids:
        return []
    if headers is None:
        headers = load_product_headers(session, _requested_product_ids(items), items=items)
    category_ids: set[int] = set()
    canonical_ids: set[int] = set()
    product_ids: set[int] = set()
    for item in items:
        if item.product_id is not None:
            header = headers[item.product_id]
            product_ids.add(item.product_id)
            canonical = header["canonical_id"]
            if canonical is not None and (
                include_exact_canonicals or _canonical_of(item, header) is not None
            ):
                canonical_ids.add(canonical)
        elif item.canonical_id is not None:
            canonical_ids.add(item.canonical_id)
        elif item.category_key and (category := categories.get(item.category_key)):
            category_ids.add(category.category_id)
            if category.is_vague:
                category_ids.update(category.option_ids)
            category_ids.update(category.elsewhere)
            for leaf in category.usual:
                category_ids.update((leaf.category_id, *leaf.elsewhere))
        if item.marks:
            product_ids.update(item.marks.wanted)
            # The article of a marked product comes in more sizes and shops than were shown.
            canonical_ids.update(key for key, mark in item.marks.by_canonical.items() if mark)
    if not (category_ids or canonical_ids or product_ids):
        return []
    rows = _product_rows(session, zone_ids, category_ids, canonical_ids, product_ids, dietary_rules)
    asked = {
        pair[0]
        for category in categories.values()
        for meant in (category, *category.usual)
        for pair in meant.implied
    }
    return _with_own_values(session, rows, asked) if asked else rows


def _with_own_values(
    session: Session, rows: list[Mapping[str, Any]], characteristics: set[str]
) -> list[Mapping[str, Any]]:
    """The rows, with the product's own value (None when not stated) of each of the
    `characteristics` in which its canonical mixes several."""
    mixed: dict[int, set[str]] = {}
    for row in rows:
        facets = row["canonical_facets"] or {}
        several = {key for key in characteristics if len(facets.get(key) or ()) > 1}
        if several:
            mixed[row["product_id"]] = several
    if not mixed:
        return rows
    own: dict[int, dict[str, str | None]] = {
        product_id: dict.fromkeys(keys) for product_id, keys in mixed.items()
    }
    stated = session.execute(
        text(
            "select pc.chain_product_id, ch.key, pc.value_key from product_characteristic pc "
            "join characteristic ch on ch.id = pc.characteristic_id "
            "join chain_product p on p.id = pc.chain_product_id "
            "join canonical_product canon on canon.id = p.canonical_id "
            "join category_closure cl on cl.descendant_id = canon.category_id "
            " and cl.ancestor_id = ch.family_category_id "
            "where pc.chain_product_id = any(:products) and ch.key = any(:characteristics) "
            "and pc.status = 'value'"
        ),
        {"products": sorted(mixed), "characteristics": sorted(characteristics)},
    )
    for product_id, characteristic, value in stated:
        if characteristic in own[product_id]:
            own[product_id][characteristic] = value
    return [
        {**row, "own_values": own[row["product_id"]]} if row["product_id"] in own else row
        for row in rows
    ]


def _entry(
    index: int,
    item: Item,
    category: CategoryInfo | None,
    rows: _RowIndex,
    brands: Brands,
    headers: Mapping[int, Mapping[str, Any]],
    zone_ids: set[int],
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
    synonyms: Mapping[int, tuple[tuple[tuple[str, ...], ...], ...]],
) -> CatalogEntry:
    if item.product_id is not None:
        return _concrete_entry(index, item, rows, brands, headers[item.product_id], zone_ids)
    if category is None:
        return CatalogEntry(index, item.text, None, {}, {}, {}, {}, {}, item.accept == "exact")
    return _generic_entry(
        index, item, category, rows, brands, forms, synonyms.get(category.category_id, ())
    )


@cache
def navigation_sections() -> NavCatalog:
    """The packaged navigation sections, read from the seed once per process."""
    return load_sections(default_sections_path())


def _view_canonical_ids(
    rows: Sequence[Mapping[str, Any]],
    item: Item,
    sections: NavCatalog | None = None,
) -> set[int]:
    """The canonicals of a navigation view: its section rule and its values, over the facets.

    `sections` is the navigation catalog; callers without one load the packaged file only when
    the line names a section. A family or section the catalog does not have raises
    `UnknownNavSection`.
    """
    rule: Rule | None = None
    if item.nav is not None:
        family_nav = sections.families.get(item.family or "") if sections is not None else None
        if family_nav is None:
            raise UnknownNavSection(f"unknown navigation family {item.family!r}")
        section = next((found for found in family_nav.sections if found.key == item.nav), None)
        if section is None:
            raise UnknownNavSection(
                f"unknown navigation section {item.nav!r} of family {item.family!r}"
            )
        rule = section.rule
    wanted = parse_view_values(item.values or ())
    chosen: set[int] = set()
    for row in rows:
        facets = row.get("canonical_facets") or {}
        if rule is not None and not matches(
            rule,
            leaf=row.get("canonical_leaf") or "",
            name=row.get("canonical_name") or "",
            facets=facets,
        ):
            continue
        if not has_values(wanted, leaf=row.get("canonical_leaf") or "", facets=facets):
            continue
        chosen.add(row["canonical_id"])
    return chosen


_WEIGHED = (BaseUnit.KG.value, BaseUnit.L.value)
#: How many times dearer what says more of the line may be before the price decides.
_DEAR_WORDS = Decimal("1.6")
#: Words of a line that say how it comes and not what it is.
_HOW_IT_COMES = (
    *("paquete", "pack", "bolsa", "saco", "caja", "bote", "tarrina", "bandeja", "malla"),
    *("lata", "botella", "botellin", "brik", "garrafa", "vaso", "tarro", "sobre", "pieza"),
    *("grande", "pequeno", "mediano", "familiar", "ahorro", "barato", "normal", "suelto"),
)
#: What something comes in, when a line asks for it so.
_CONTAINERS = ("lata", "botella", "botellin", "brik", "garrafa", "vaso", "tarro", "sobre")
#: A large pack has at least this share of the largest of its shop, and the largest is no more
#: than this many times the usual size.
_LARGE = Decimal("0.7")
_LARGEST = 8
#: A tin, a can or a tub is one of the pieces asked when its size is within this many times it.
_LIKE_A_PIECE = 2


def _holding(
    rows: Sequence[tuple[Mapping[str, Any], Product]], pieces: Decimal
) -> list[tuple[Mapping[str, Any], Product]]:
    """The packs that do not say how many they bring, taken for one that brings the many asked.

    «Vasos de cartón 50» is one pack of cups, not the fifty packs of a shop that only prints
    «Vasos de cartón».
    """
    return [
        (row, replace(product, base_quantity=pieces))
        if product.base_unit is BaseUnit.UD and product.net_quantity == 1
        else (row, product)
        for row, product in rows
    ]


def _is_loose(row: Mapping[str, Any], product: Product) -> bool:
    return product.base_unit is BaseUnit.KG and sold_by_the_kilo(row["name"], row.get("packaging"))


def _cut(product: Product, pieces: int, each: Decimal) -> Product:
    """So many pieces of what the counter sells by the kilo, at the price of what they weigh."""
    price = product.price * pieces * each / product.net_quantity
    return replace(
        product,
        price=price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        base_quantity=Decimal(1),
        base_unit=BaseUnit.UD,
        pack_count=pieces,
        offer_scale=pieces * each / product.net_quantity,
    )


def _in_containers(
    rows: Sequence[tuple[Mapping[str, Any], Product]], piece: Decimal, line: str, asked: int = 1
) -> list[tuple[Mapping[str, Any], Product]] | None:
    """The packs of each shop counted in tins, cans or tubs of about the size of a piece.

    «6 latas de sardinas» are six tins, of 65 g or of 90 g. None on a shelf that is not sold in
    them, like cucumbers, unless the line names one: there it asks for the weight of so many.
    """

    def is_one(product: Product) -> bool:
        return piece / _LIKE_A_PIECE <= product.base_quantity <= piece * _LIKE_A_PIECE

    weighed = [
        (row, product)
        for row, product in rows
        if product.base_unit is not BaseUnit.UD
        and not sold_by_the_kilo(row["name"], row.get("packaging"))
    ]
    ones = {row["product_id"] for row, product in weighed if is_one(product)}
    named = any(same_word(said, held) for said in words(line) for held in _CONTAINERS)
    if len(ones) < _PIECE_PRODUCTS or (
        not named and 3 * len(ones) < len({row["product_id"] for row, _ in rows})
    ):
        return None
    served = {row["zone_id"] for row, product in weighed if is_one(product)}
    counted = []
    for row, product in rows:
        if product.base_unit is BaseUnit.UD:
            continue
        if _is_loose(row, product):
            # Two slices from the counter are weighed: nobody buys the kilo for them.
            counted.append((row, _cut(product, asked, piece)))
            continue
        if is_one(product):
            count = Decimal(1)
        elif row["zone_id"] in served:
            # A bottle of two litres is not six cans where there are cans.
            continue
        else:
            count = max(Decimal(1), (product.base_quantity / piece).to_integral_value())
        counted.append((row, replace(product, base_quantity=count, base_unit=BaseUnit.UD)))
    return counted


def _twice_the_usual(
    rows: Sequence[tuple[Mapping[str, Any], Product]], usual: Decimal | None
) -> bool:
    """Whether what a line accepts comes in packs of twice the usual size of its type or more."""
    sizes = sorted(product.net_quantity for _, product in rows)
    return usual is not None and bool(sizes) and sizes[(len(sizes) - 1) // 2] >= 2 * usual


def _half_the_usual(
    rows: Sequence[tuple[Mapping[str, Any], Product]], usual: Decimal | None
) -> bool:
    """Whether what a line accepts comes in packs of half the usual size of its type or less."""
    sizes = sorted(product.net_quantity for _, product in rows)
    return usual is not None and bool(sizes) and 2 * sizes[len(sizes) // 2] <= usual


def _by_packs(item: Item, rows: Sequence[tuple[Mapping[str, Any], Product]]) -> bool:
    """Whether a line that says no amount is one pack of the shelf, however small.

    «Sal fina» was four jars of 250 g. Fresh food is still added up by the piece: half a kilo of
    peppers is five of them. And «2 packs de latas» are not two cans.
    """
    if item.marks is None or item.marks.piece is not None or item.unit is not Unit.UD:
        return False
    if item.quantity > 1 or any(char.isdigit() for char in item.text):
        return False
    return not any(row.get("fresh") for row, _ in rows)


def _as_packs(
    rows: Sequence[tuple[Mapping[str, Any], Product]], *, several: bool = False
) -> list[tuple[Mapping[str, Any], Product]]:
    """Every pack counted as one, whatever it brings.

    When the line asks for `several`, two bottles sold together are two.
    """
    return [
        (
            row,
            replace(
                product,
                base_quantity=Decimal(1),
                base_unit=BaseUnit.UD,
                pack_count=product.pack_count if several else 1,
            ),
        )
        for row, product in rows
    ]


def _in_carafes(item: Item) -> bool:
    """«Lejía, 2 garrafas»: the large one of the shop, though the line does not say large."""
    return item.unit is Unit.UD and any(same_word(word, "garrafa") for word in words(item.text))


def _the_large(
    rows: Sequence[tuple[Mapping[str, Any], Product]], times: int = _LARGEST
) -> list[tuple[Mapping[str, Any], Product]]:
    """The large packs of each shop, for a line that asks for one without saying how large.

    A size far from the usual one of the shelf, so many `times` it, is for a bar and not for a
    home.
    """
    sizes: dict[str, list[Decimal]] = {}
    for _, product in rows:
        sizes.setdefault(product.base_unit.value, []).append(product.net_quantity)
    most = {unit: times * sorted(found)[(len(found) - 1) // 2] for unit, found in sizes.items()}
    largest: dict[tuple[int, str], Decimal] = {}
    for row, product in rows:
        place = (row["zone_id"], product.base_unit.value)
        if product.net_quantity <= most[product.base_unit.value]:
            largest[place] = max(largest.get(place, Decimal(0)), product.net_quantity)
    return [
        (row, product)
        for row, product in rows
        if (top := largest.get((row["zone_id"], product.base_unit.value))) is None
        or _LARGE * top <= product.net_quantity <= most[product.base_unit.value]
    ]


def _units_of_a_pack(
    item: Item, rows: Sequence[tuple[Mapping[str, Any], Product]], *, counted: bool = False
) -> Decimal | None:
    """What a usual pack brings, for a line the reader understood as counting packs.

    Twelve cans already `counted` one by one are not twelve packs of six.
    """
    if counted or item.marks is None or item.marks.piece is not None:
        return None
    if item.unit is not Unit.UD or item.quantity <= 1:
        return None
    counts = sorted(
        {
            row["product_id"]: product.net_quantity
            for row, product in rows
            if product.base_unit is BaseUnit.UD
        }.values()
    )
    return counts[(len(counts) - 1) // 2] if counts else None


def _generic_entry(
    index: int,
    item: Item,
    category: CategoryInfo,
    rows: _RowIndex,
    brands: Brands,
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
    synonyms: Sequence[tuple[tuple[str, ...], ...]] = (),
) -> CatalogEntry:
    item = _origin_request(item)
    item_rows = _generic_rows(item, category, rows, brands, forms, synonyms)
    claims = frozenset()
    if item.family is None and item.canonical_id is None:
        claims = _line_claims(item.text, item.variants)
    if item.marks is not None:
        read_rows = _as_read(item.text, item.marks, rows, item_rows, claims=claims)
        read_rows = _respect_shelf_choice(item, read_rows, item_rows)
        # A brand the shopper chose afterwards may be on none of the products they were read.
        terms = brands.terms(item.brand) if item.brand else ()
        if not terms or any(matches_brand(row["name"], terms) for row in read_rows):
            item_rows = read_rows
    if usual_rows := _usual_rows(item, category, item_rows, rows, brands, forms):
        # The line is then measured as the leaf it means: a pack of sliced cheese.
        item_rows, category = usual_rows, category.usual[0]
    # The reader or a usual shelf may have offered additional products after variant matching.
    if claims:
        item_rows = [row for row in item_rows if _declares(row, claims)]
    if size_label := requested_diaper_size(item.category_key, item.text):
        item_rows = [row for row in item_rows if diaper_size(row["name"]) == size_label]
    canonical_id = -(index + 1)
    chosen = _candidates(item_rows, item, brands, None, canonical_id)
    container = _retail_container(item)
    pack = retail_format(words(item.text))
    measured_shelf = chosen and (
        all(row.get("canonical_leaf") == "panuelos" for row, _ in chosen)
        or (
            any(whole_lot_only(row) for row, _ in chosen)
            and all(row.get("canonical_leaf") == "lima_de_unas" for row, _ in chosen)
        )
    )
    if measured_shelf and item.unit is Unit.UD and pack is None:
        # Count unsized requests and explicit retail packs by lot. An explicit
        # tissue count needs the total sheets, even for an N x M multipack.
        retail_lots = bool(container) or (
            _written_count(item.text) is None
            and _pieces_asked(item) is None
            and not re.search(r"\b\d+\b(?!\s+capas?\b)", item.text, re.IGNORECASE)
        )
        if container in {"caja", "cajas"}:
            chosen = [
                (row, p)
                for row, p in chosen
                if p.pack_count == 1 or {"caja", "cajas"} & set(words(row["name"]))
            ]
        elif not retail_lots:
            chosen = [(row, p) for row, p in chosen if not counts_packets(row)]
        line = Line(
            line_id=str(index),
            canonical_id=canonical_id,
            quantity=item.quantity,
            unit=item.unit,
            preferences=LinePreferences(private_label_ok=item.private_label_ok),
            retail_packs=retail_lots,
        )
        return _generic_result(index, item, line, chosen, brands)
    # A specific count or a mixed shelf cannot treat pockets as pieces.
    chosen = [(row, p) for row, p in chosen if not counts_packets(row)]
    multipack = container in ("pack", "packs") and any(
        p.base_unit is not BaseUnit.UD for _, p in chosen
    )
    if pack is not None and UNIT_TO_BASE[Unit(pack.unit)][0] == UNIT_TO_BASE[item.unit][0]:
        # Match declared contents before any usual pack sizes or counts are guessed.
        # Keep the shopper's current quantity, including changes made in the list.
        base, factor = UNIT_TO_BASE[Unit(pack.unit)]
        size = pack.pieces * (pack.each or Decimal(1)) * factor
        chosen = _matching_packs(chosen, pack.pieces, base, size)
        line = Line(
            line_id=str(index),
            canonical_id=canonical_id,
            quantity=item.quantity,
            unit=item.unit,
            preferences=LinePreferences(pack_quantity=size, private_label_ok=item.private_label_ok),
            retail_packs=pack.each is None and not pack.bare_pack,
        )
        return _generic_result(index, item, line, chosen, brands)
    if multipack:
        # A request for packs of beer cannot be met with loose cans.
        chosen = [(row, p) for row, p in chosen if p.pack_count > 1]
        line = Line(
            line_id=str(index),
            canonical_id=canonical_id,
            quantity=item.quantity,
            unit=Unit.UD,
            preferences=LinePreferences(private_label_ok=item.private_label_ok),
            retail_packs=True,
        )
        return _generic_result(index, item, line, chosen, brands)
    measure = _line_measure(item, category.base_unit, chosen)
    if measure is not None:
        chosen = [
            (row, product)
            for row, product in chosen
            if _DIMENSIONS.get(product.base_unit.value) in (None, _DIMENSIONS[measure])
        ]
        chosen = _without_the_uncompared(chosen, measure)
    # The leaf's usual quantity is stated in its own unit: it holds only when the line is too.
    usual = category.default_quantity if measure in (None, category.base_unit) else None
    if measure is None:
        chosen = _with_guessed_counts(chosen)
    if item.marks is not None and item.quantity > 1 and _twice_the_usual(chosen, usual):
        # «Dos garrafas de 8 l» are two of those, and not two of the usual bottles.
        usual = None
    if item.marks is not None and _half_the_usual(chosen, usual):
        # The tubs of rice for the microwave are not the kilo of rice of their type.
        usual = None
    read_piece = item.marks.piece if item.marks is not None else None
    if read_piece is not None and item.quantity >= _MANY_PIECES:
        chosen = _holding(chosen, item.quantity)
    one_large = False
    if item.marks is not None and (item.marks.large or _in_carafes(item)):
        chosen = _the_large(chosen)
        one_large = read_piece is None and item.unit is Unit.UD
    if one_large:
        # One of the largest of each shop, and not three small ones where they are small.
        weight, pieces = None, _as_packs(chosen, several=item.quantity > 1)
    elif read_piece and item.unit is Unit.UD and measure in _WEIGHED:
        # Twenty-four cans, and not the bottles its type usually comes in.
        weight, usual, pieces = (
            read_piece,
            read_piece,
            _in_containers(chosen, read_piece, item.text, max(1, int(item.quantity))),
        )
    else:
        weight = _piece_weight(item, measure, chosen)
        pieces = [] if weight is not None and _packs_of_packs(chosen, weight) else None
    if pieces is None and (weight is None or weight != read_piece):
        pieces = _by_the_piece(item, chosen)
    if pieces:
        chosen, measure, usual = pieces, None, None
    elif usual is None:
        usual = weight
    default_quantity = _default_quantity(item, usual, measure, chosen)
    # «Sal gorda» is a kilo of it, and not ten jars of the only shop that sells it in jars.
    # Nor are two packets of it nineteen of those jars.
    chosen = _without_the_tiny(
        chosen, _requested(item, measure, default_quantity), _most_packs(item, read_piece)
    )
    chosen = _weighed_to_order(chosen, _requested(item, measure, default_quantity))
    line = Line(
        line_id=str(index),
        canonical_id=canonical_id,
        quantity=item.quantity,
        unit=item.unit,
        preferences=LinePreferences(private_label_ok=item.private_label_ok),
        default_quantity=default_quantity,
        # Without a usual quantity of the leaf, the one above is the median pack on sale.
        default_is_pack=usual is None,
        one_pack_each=_by_packs(item, chosen),
        pack_units=None if one_large else _units_of_a_pack(item, chosen, counted=bool(pieces)),
        retail_packs=bool(container) and not pieces and measure is None,
    )
    return _generic_result(index, item, line, chosen, brands)


def _generic_result(
    index: int,
    item: Item,
    line: Line,
    chosen: Sequence[tuple[Mapping[str, Any], Product]],
    brands: Brands,
) -> CatalogEntry:
    products_by_zone, names, canonicals, brand_names, images = _collect(chosen, brands)
    return CatalogEntry(
        index,
        item.text,
        line,
        products_by_zone,
        names,
        canonicals,
        brand_names,
        images,
        False,
        product_lacks={row["product_id"]: row["near"] for row, _ in chosen if row.get("near")},
    )


def _usual_rows(
    item: Item,
    category: CategoryInfo,
    whole: Sequence[Mapping[str, Any]],
    rows: _RowIndex,
    brands: Brands,
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
) -> list[Mapping[str, Any]]:
    """What the bare word of a vague category means: the ordinary products of its usual leaves.

    «Queso» is a pack of sliced cheese and «pollo» a breast, not the cheapest thing of the
    family. A line that says more (a brand, a variant, a word that narrows the shelf: «queso de
    oveja») keeps the `whole` family, and so does one whose usual leaves have nothing on sale:
    the answer is then empty.
    """
    if (
        not category.usual
        or item.accept != "any"
        or item.brand
        or item.canonical_id is not None
        or item.family is not None
    ):
        return []
    if not _is_bare(item.text, category.bare_forms) or _content_words(item, category, brands):
        shelf = _generic_rows(replace(item, text=category.name), category, rows, brands, forms)
        if _requested_variants(item) or len(whole) < len(shelf):
            return []
    found: dict[tuple[int, int], Mapping[str, Any]] = {}
    for leaf in category.usual:
        line = replace(item, text=leaf.name, accept="equivalent")
        for row in _generic_rows(line, leaf, rows, brands, forms):
            found[row["product_id"], row["zone_id"]] = row
    if found:
        # A shop with none of them has the rest of the family: minced pork for «carne picada».
        served = {zone_id for _, zone_id in found}
        for row in whole:
            if row["zone_id"] not in served:
                found[row["product_id"], row["zone_id"]] = {"near": "", **row}
    return [found[key] for key in sorted(found)]


def _is_bare(line: str, forms: Iterable[str]) -> bool:
    """Whether the line, its amount aside, only says one of the forms."""
    amount = {*R.CONNECTORS, *R.NUMBER_WORDS, *R.FRACTION_WORDS, *(term.form for term in R.UNITS)}
    said = [
        word
        for word in words(line)
        if word not in amount and not any(char.isdigit() for char in word)
    ]
    return any(
        all(any(same_word(word, own) for own in words(form)) for word in said) for form in forms
    )


@dataclass(frozen=True, slots=True)
class _LineWords:
    """How the words few shops write are read (`line_words_es.json`), folded and split."""

    same: Mapping[str, tuple[tuple[str, ...], ...]]
    adds_nothing: Mapping[str, tuple[str, ...]]
    not_meant: Mapping[str, tuple[str, ...]]
    by_piece: frozenset[str]
    nuance: tuple[tuple[str, ...], ...]
    nuance_without: tuple[str, ...]


@cache
def _line_words() -> _LineWords:
    data = json.loads(LINE_WORDS_FILE.read_text(encoding="utf-8"))
    return _LineWords(
        same={word: tuple(words(other) for other in found) for word, found in data["same"].items()},
        adds_nothing={key: tuple(found) for key, found in data["adds_nothing"].items()},
        not_meant={key: tuple(found) for key, found in data["not_meant"].items()},
        by_piece=frozenset(data["by_piece"]),
        # The longest first: «ropa negra» before «negra».
        nuance=tuple(
            sorted((words(phrase) for phrase in data["nuance"]), key=lambda phrase: -len(phrase))
        ),
        nuance_without=tuple(data["nuance_without"]),
    )


def _said_otherwise(word: str) -> tuple[tuple[str, ...], ...]:
    """The other ways of saying a word: «cruasán» is a croissant."""
    return tuple(
        form for key, found in _line_words().same.items() if same_word(word, key) for form in found
    )


def _apart_from_nuances(item: Item, category: CategoryInfo) -> tuple[Item, str]:
    """The line without the nuances a product may lack, and those nuances as it writes them.

    «Fideos finos» is «fideos» and «finos». A word of the category itself is never a nuance:
    «queso en lonchas» on the shelf of sliced cheese.
    """
    table, own = _line_words(), words(category.name)
    tokens = [token for token in tokenize(item.text) if token.key]
    left_out: set[int] = set()
    for phrase in table.nuance:
        for start in range(len(tokens) - len(phrase) + 1):
            place = range(start, start + len(phrase))
            if (
                left_out.isdisjoint(place)
                and all(
                    same_word(tokens[at].key, word) for at, word in zip(place, phrase, strict=True)
                )
                and not any(same_word(tokens[at].key, word) for at in place for word in own)
                and not (start and tokens[start - 1].key == _WITHOUT)
            ):
                left_out.update(place)
    for at in range(1, len(tokens)):
        if tokens[at - 1].key == _WITHOUT and any(
            same_word(tokens[at].key, word) for word in table.nuance_without
        ):
            left_out.update((at - 1, at))
    kept = [token.text for at, token in enumerate(tokens) if at not in left_out]
    if not left_out:
        return item, ""
    if not any(any(char.isalpha() for char in word) for word in kept):
        # The nuance is the whole line: «colines» on the shelf of «Picos, regañás y rosquilletas».
        kept = [category.name]
    return replace(item, text=" ".join(kept)), " ".join(tokens[at].text for at in sorted(left_out))


_MILK_SHORT_FORM = re.compile(r"\b(?ai:semi|semidesn|desn)\b")
_COOKING_FRUIT = frozenset({"macho", "machos", "freir", "cocinar"})
_CANARY_ORIGIN = frozenset({"canario", "canarios", "canarias"})
_BANANA_NAMES = frozenset({"banana", "bananas", "americano", "americanos"})


def _banana_kind(item: Item) -> str | None:
    """Distinguish cooking plantains on the consolidated banana shelf."""
    if item.category_key not in ("platano", "platano_macho") or item.family is not None:
        return None
    if item.canonical_id is not None:
        return None
    label = words(item.text)
    if item.category_key == "platano_macho" or _COOKING_FRUIT.intersection(label):
        return "plantain"
    if _CANARY_ORIGIN.intersection(label):
        return "canary"
    if _BANANA_NAMES.intersection(label):
        return "banana"
    return "dessert"


def _matches_banana(name: str, kind: str) -> bool:
    label = words(name)
    if _COOKING_FRUIT.intersection(label):
        return kind == "plantain"
    if kind == "canary":
        return bool(_CANARY_ORIGIN.intersection(label))
    if _BANANA_NAMES.intersection(label):
        return kind == "banana"
    return kind == "dessert"


def _origin_request(item: Item) -> Item:
    """Older receipts treated the island name in 'plátano de Canarias' as a brand."""
    if item.brand == "Canarias" and _banana_kind(item) == "canary":
        return replace(item, brand=None)
    return item


def _respect_shelf_choice(
    item: Item, ranked: list[Mapping[str, Any]], eligible: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """A stored reading can rank the requested type, but cannot undo its selection."""
    size = requested_diaper_size(item.category_key, item.text)
    request = _milk_request(item)
    milk = item.category_key == "leche" and (request.brand or _requested_variants(request))
    if not ranked or not (size or milk or _banana_kind(item)):
        return ranked
    available = {(row["product_id"], row["zone_id"]) for row in eligible}
    matching = [row for row in ranked if (row["product_id"], row["zone_id"]) in available]
    return matching or eligible


def _milk_request(item: Item) -> Item:
    """Apply the list reader's milk spellings without changing saved request text."""
    if item.category_key != "leche" or item.canonical_id is not None or item.family is not None:
        return item
    label = _MILK_SHORT_FORM.sub(lambda m: R.ABBREVIATIONS[m[0].lower()][0], item.text)
    # Milk labels use Asturiana, C.L. Asturiana and Central Lechera Asturiana.
    # Keep the word even on labels where it would be removed with the brand.
    brand = item.brand
    tokens = words(label)
    if not brand and "asturiana" in tokens and not _contains_form(tokens, ("sin", "asturiana")):
        brand = "Asturiana"
    return replace(item, text=label, brand=brand)


def _generic_rows(
    item: Item,
    category: CategoryInfo,
    rows: _RowIndex,
    brands: Brands,
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
    synonyms: Sequence[tuple[tuple[str, ...], ...]] = (),
) -> list[Mapping[str, Any]]:
    """The products a generic line can buy, in fetch order.

    Few shops write every nuance («fideos finos», «detergente ropa negra»): those that sell none
    said so offer what they have for the line without it, marked `near` with what it lacks.
    """
    if item.canonical_id is None and item.family is None:
        label = _label_request(item.text)
        if label != item.text:
            item = replace(item, text=label)
    item = _milk_request(item)
    found = _asked_rows(item, category, rows, brands, forms, synonyms)
    if item.canonical_id is not None or item.family is not None:
        return found
    plain, nuance = _apart_from_nuances(item, category)
    # "Freír" can be a preference for potatoes, but it identifies a
    # different fruit on a saved line from the shared banana shelf.
    if not nuance or _banana_kind(plain) != _banana_kind(item):
        return found
    served = {row["zone_id"] for row in found}
    return found + [
        {**row, "near": nuance}
        for row in _asked_rows(plain, category, rows, brands, forms, synonyms)
        if row["zone_id"] not in served
    ]


def _asked_rows(
    item: Item,
    category: CategoryInfo,
    rows: _RowIndex,
    brands: Brands,
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
    synonyms: Sequence[tuple[tuple[str, ...], ...]] = (),
) -> list[Mapping[str, Any]]:
    """The products a generic line can buy, in fetch order."""
    # Products without a canonical product are never candidates of a generic line.
    card = item.canonical_id is not None
    item_rows = list(
        rows.by_canonical.get(item.canonical_id, ())
        if card
        else rows.by_ancestor.get(category.category_id, ())
    )
    if category.is_vague and category.option_ids and not card:
        # A vague node also takes the products of the refinements it offers, in fetch order.
        seen = {id(row) for row in item_rows}
        for option_id in category.option_ids:
            for row in rows.by_ancestor.get(option_id, ()):
                if id(row) not in seen:
                    seen.add(id(row))
                    item_rows.append(row)
        item_rows.sort(key=lambda row: (row["product_id"], row["zone_id"]))
    if category.elsewhere and not card:
        # Canonicals the table sent from the leaf to other types one by one are still what the
        # leaf's line meant, there and only them.
        seen = {id(row) for row in item_rows}
        for type_id in category.elsewhere:
            for row in rows.by_ancestor.get(type_id, ()):
                if id(row) not in seen and row["canonical_id"] in category.sent:
                    seen.add(id(row))
                    item_rows.append(row)
        item_rows.sort(key=lambda row: (row["product_id"], row["zone_id"]))
    # A product without a size can never be chosen, so it does not make a shelf either: the only
    # plain brush of its leaf would otherwise leave the line without the ones it can buy.
    item_rows = [row for row in item_rows if row["base_quantity"] is not None and row["base_unit"]]
    if category.translated and not card:
        # The line's leaf went to an article type (decision 0036): the values its name implied
        # pick the type's canonicals it meant, sliced gouda included wherever it was filed, and
        # the canonicals the leaf held stay, so a distinction without a value is not lost.
        # So does a product named with every word of the line where the leaf had few of them: the
        # one that knew «vinagre de Módena» held the wine ones, and the balsamic ones went
        # straight to the type. «Leche sin lactosa» had its own, and is not the evaporated one.
        said = _line_says(item, category, brands)
        meant = [row for row in item_rows if _meant(row, category)]
        if said is not None:
            named_so = {id(row) for row in item_rows if _named_as(row["name"], said)}
            own = {id(row) for row in meant}
            if len(named_so - own) > len(named_so & own):
                meant = [row for row in item_rows if id(row) in own or id(row) in named_so]
        item_rows = meant
    if size_label := requested_diaper_size(item.category_key, item.text):
        item_rows = [row for row in item_rows if diaper_size(row["name"]) == size_label]
    if kind := _banana_kind(item):
        item_rows = [row for row in item_rows if _matches_banana(row["name"], kind)]
        if kind == "canary":
            # Avoid a second literal filter that would discard 'canario' for
            # 'de Canarias' (or the reverse) after confirming the origin.
            label = " ".join(w for w in words(item.text) if w not in _CANARY_ORIGIN)
            item = replace(item, text=label)
    if item.family is None and not card:
        item_rows = _of_the_part_named(item_rows, category, item.text)
        item_rows = _with_numbers(item_rows, _numbers_said(item))
    if category.gathers and item.family is None and not card:
        item_rows = _with_line_words(
            item_rows, _content_words(item, category, brands), brands, synonyms
        )
    if item.brand:
        # The brand narrows first: the plain canonicals are chosen among its own products, or
        # a brand sold only in flavours ("bombones lindor") would lose to other brands' plain ones.
        brand_terms = brands.terms(item.brand)
        item_rows = [row for row in item_rows if matches_brand(row["name"], brand_terms)]
    if item.family is not None:
        # A navigation view already names the canonicals: no variants, no ordinary shelf and
        # no words from the text, which is only a readable label here.
        sections = navigation_sections() if item.nav is not None else None
        chosen_ids = _view_canonical_ids(item_rows, item, sections)
        item_rows = [row for row in item_rows if row["canonical_id"] in chosen_ids]
    elif not card:
        terms = _term_by_key()
        nothing = _line_words().adds_nothing.get(item.category_key or "", ())
        requested = frozenset(
            key
            for key in _requested_variants(item)
            if not any(_contains_any((word,), terms[key].forms) for word in nothing)
        )
        claims = requested & _CHECKED_CLAIMS
        if claims:
            item_rows = [row for row in item_rows if _declares(row, claims)]
        # Variants that do not change the canonical filter products by name, and before the
        # ordinary ones are chosen: light mayonnaise is not an ordinary one.
        # «Guisantes congelados» on the shelf of frozen peas asks for nothing more.
        own_name = words(category.name)
        name_variants = [
            key
            for key in requested
            if not terms[key].canonical and not _contains_any(own_name, terms[key].forms)
        ]
        item_rows = _with_variant_names(item_rows, name_variants)
        item_rows = _in_the_container(item_rows, item)
        canonical_keys = frozenset(key for key in requested if terms[key].canonical)
        groups: dict[int, frozenset[str]] = {}
        ordinary: dict[int, bool | None] = {}
        unusual: dict[int, frozenset[int] | None] = {}
        for row in item_rows:
            keys = _variant_keys(row["variant_key"])
            if claims:
                # A legacy card can mix declarations. The products have already been checked.
                if claims & _SUGAR_CLAIMS:
                    keys -= _SUGAR_CLAIMS
                keys |= claims
            groups.setdefault(row["canonical_id"], keys)
            ordinary.setdefault(row["canonical_id"], row["ordinary"])
            unusual.setdefault(
                row["canonical_id"],
                None if row.get("unusual") is None else frozenset(row["unusual"]),
            )
        # A variant word of the category's own name that no canonical is keyed by asks for
        # nothing: «dulce de membrillo» is not the sweet kind, as «pimentón dulce» is.
        carried = frozenset[str]().union(*groups.values())
        own_words = words(category.name)
        canonical_keys = frozenset(
            key
            for key in canonical_keys
            if key in carried or not _contains_any(own_words, terms[key].forms)
        )
        # A value the category's own name says («chorizo» on the chorizo shelf) is what every
        # product there is, not something a line asks for: it is left out before choosing.
        held_ordinary = dict(ordinary)
        if category.translated:
            # The values the leaf's name implied are what it sold: a canonical of the type whose
            # only unusual values are those is a plain one of its line (decision 0036). A verdict
            # not known yet stays unknown, so the variant key still decides, as on the leaf.
            ordinary = {
                canonical_id: True
                if verdict
                or (
                    unusual[canonical_id] is not None
                    and unusual[canonical_id] <= category.own_value_ids
                )
                else verdict
                for canonical_id, verdict in ordinary.items()
            }
            unusual = {
                canonical_id: None if values is None else values - category.own_value_ids
                for canonical_id, values in unusual.items()
            }
        own_words = _category_words(category, item.text)
        # Not ordinary only for what both the line and the shelf are called («forma: bizcocho»)
        # is the plain article. «Zumo» on the shelf of juices and drinks does not mean a drink.
        said = tuple(word for word in words(item.text) if word in own_words)
        beyond = _without_own_values(unusual, forms, said)
        ordinary = {
            canonical_id: True if unusual[canonical_id] and not beyond[canonical_id] else verdict
            for canonical_id, verdict in ordinary.items()
        }
        unusual = _without_own_values(unusual, forms, own_words)
        # The line may name a value that is not ordinary itself («nata para cocinar»): such a
        # line wants the canonicals whose non-ordinary values are the ones it named, not the
        # ordinary ones.
        named = _named_values(item.text, unusual, forms)
        unusual = _saying_the_named(item.text, item_rows, unusual, named, forms)
        without_plain: list[Mapping[str, Any]] = []
        if canonical_keys:
            chosen_ids = {
                canonical_id for canonical_id, keys in groups.items() if keys == canonical_keys
            }
            if not chosen_ids:
                # The ones that carry it among other variants, by their key or by their name.
                wanted = [terms[key].forms for key in canonical_keys]
                chosen_ids = {
                    canonical_id for canonical_id, keys in groups.items() if canonical_keys <= keys
                }
                if chosen_ids:
                    chosen_ids |= {
                        row["canonical_id"]
                        for row in item_rows
                        if all(_contains_any(words(row["name"]), forms) for forms in wanted)
                    }
            if named and _values_say(canonical_keys, named, forms):
                # A regrouped canonical carries a `regroup:N:i` variant key that no line variant
                # equals, and «Huevos ecológicos M/L» one with its size: the non-ordinary values
                # say that they are what the line asks for.
                chosen_ids |= _named_choice(unusual, named)
                chosen_ids |= _closest_elsewhere(item_rows, unusual, named, chosen_ids)
            if not chosen_ids:
                # Neither key nor value says it, but the products do: «Atún claro al natural».
                chosen_ids = {
                    row["canonical_id"]
                    for row in item_rows
                    if all(_contains_any(words(row["name"]), forms) for forms in wanted)
                }
        elif item.accept == "any":
            # A general product line ("yogur") accepts every canonical of the category, flavours
            # and presentations included; explicit variants still narrow it above.
            chosen_ids = set(groups)
        else:
            # A line naming a non-ordinary value takes the canonicals whose non-ordinary values
            # are exactly the ones it named, and skips the ordinary shelf: it asked for that
            # value, not for the plain article, and its products are not the minority to leave
            # out.
            chosen_ids = _named_choice(unusual, named) if named else set()
            if chosen_ids:
                chosen_ids |= _closest_elsewhere(item_rows, unusual, named, chosen_ids)
                # The line may be a canonical's very name, which also carries values that the
                # line did not mean to ask for («turrón imperial de cacahuete», gluten-free).
                chosen_ids |= _called(item.text, item_rows)
            else:
                # Without a requested variant, the plain canonicals are the ordinary products:
                # one with no variant at all, or only variants that do not really change it. The
                # written criterion is now the characteristics of the family
                # (`canonical.ordinary`); the variant key only decides while the family has no
                # schema, since a regroup key names nothing.
                chosen_ids = {
                    canonical_id
                    for canonical_id, keys in groups.items()
                    if _plain_canonical(keys, ordinary[canonical_id])
                }
                held = category.members if category.translated else frozenset()
                if _held_no_plain(groups, held_ordinary, held):
                    # What the leaf held, and not what only its type has: «arroz basmati» is
                    # every one the leaf had and no cup of cooked rice.
                    chosen_ids |= held & groups.keys()
                elif not _keeps_plain(_measured(item_rows, category.base_unit), chosen_ids, held):
                    chosen_ids = set(groups)
                plain_rows = _without_other_equivalences(
                    [row for row in item_rows if row["canonical_id"] in chosen_ids], groups, held
                )
                without_plain = _least_unusual(item_rows, plain_rows, unusual)
                without_plain += _beside_the_particular(item_rows, plain_rows, unusual)
                item_rows = plain_rows
        item_rows = [row for row in item_rows if row["canonical_id"] in chosen_ids]
        item_rows += without_plain
        # Words beyond the category (and the variants) narrow the canonicals the same way.
        item_rows = _with_line_words(
            item_rows, _content_words(item, category, brands), brands, synonyms
        )
        item_rows = _called_as_the_line(item_rows, item, brands)
        item_rows = _without_offcuts(_without_lookalikes(item_rows, item), item)
        item_rows = _without_meat(item_rows, item)
        if item.accept != "any":
            item_rows = _the_common_ones(item_rows, item.text, category.name)
    return item_rows


#: Share of a shop's shelf that its common kind must hold to leave the particular ones out.
_COMMON_SHARE = 0.1


def _the_common_ones(
    rows: Sequence[Mapping[str, Any]], line: str, category: str
) -> list[Mapping[str, Any]]:
    """In each shop, the common article before the particular ones a bare line also accepts.

    A line that names no species takes any, but «chorizo» in a shop that sells the pork one is
    not the wild boar, however cheap. The canonicals called what the line says are not
    particular for it («mortadela de pavo»), and a shop with nothing else keeps them.
    """
    kind = words(category)
    said = [*words(line), *kind]
    # What the line adds to its category, article by article: a grated mix is no stand-in for
    # «queso gouda».
    extra = {word for word in words(line) if not any(same_word(word, own) for own in kind)}
    names = {row["canonical_name"] or "" for row in rows}
    answered = {
        name: frozenset(word for word in extra if any(same_word(word, own) for own in words(name)))
        for name in names
    }

    def shelf(row: Mapping[str, Any]) -> tuple[Any, Any]:
        # Only a product measured alike replaces another: a line is compared by the kilo or by
        # the litre, and what is measured otherwise can end up out of it.
        return row["zone_id"], row["base_unit"]

    common = [
        row
        for row in rows
        if not row.get("particular") or _contains_all(said, words(row["canonical_name"] or ""))
    ]
    kept = {id(row) for row in common}
    held = Counter(shelf(row) for row in rows)
    plain = Counter((shelf(row), answered[row["canonical_name"] or ""]) for row in common)

    def replaced(row: Mapping[str, Any]) -> bool:
        # Where the common kind is a small part of the shelf, it is not what the shop calls so:
        # most sausages mix meats.
        own = answered[row["canonical_name"] or ""]
        alike = sum(
            count for (where, said_), count in plain.items() if where == shelf(row) and said_ >= own
        )
        return alike >= max(1, _COMMON_SHARE * held[shelf(row)])

    return [row for row in rows if id(row) in kept or not replaced(row)]


def _contains_all(line: Sequence[str], name: Sequence[str]) -> bool:
    """Whether the line says every word of a name that is not a link."""
    return all(
        any(same_word(word, own) for own in line) for word in name if word not in _LINK_WORDS
    )


#: The size a container means where a drink comes in several: litres of one, or units together.
_CASES = frozenset({"caja", "cajas"})
_JUGS = frozenset({"garrafa", "garrafas", "bidon", "bidones"})
_JARS = frozenset({"bote", "botes", "tarro", "tarros", "frasco", "frascos"})
_COOKED = (("cocido",), ("cocida",), ("bote",), ("tarro",), ("frasco",), ("frc",), ("lata",))
_CASE_UNITS = 6
_JUG_LITRES = 3


def _in_the_container(rows: Sequence[Mapping[str, Any]], item: Item) -> list[Mapping[str, Any]]:
    """«2 cajas de cerveza» are not two cans, nor a «garrafa de agua» a small bottle.

    Nor are «2 botes de garbanzos» two bags of dry ones.
    """
    said = set(words(item.text)[:2])

    def fits(row: Mapping[str, Any]) -> bool:
        if said & _JARS:
            return _contains_any(words(f"{row['name']} {row.get('packaging') or ''}"), _COOKED)
        if row["base_unit"] != BaseUnit.L.value:
            return False
        if said & _CASES:
            return int(row["pack_count"] or 1) >= _CASE_UNITS
        return row["base_quantity"] >= _JUG_LITRES

    if not said & (_CASES | _JUGS | _JARS):
        return list(rows)
    zones = {row["zone_id"] for row in rows if fits(row)}
    return [row for row in rows if row["zone_id"] not in zones or fits(row)]


#: What the counter sells of an animal under its name that nobody means by it.
_OFFCUTS = tuple(
    (word,)
    for word in (
        "higado",
        "rinon",
        "corazon",
        "callo",
        "hueso",
        "espina",
        "espinazo",
        "recorte",
        "carcasa",
    )
)
#: Who writes one of these does not want the ordinary product in its place.
_VEGAN = tuple((word,) for word in ("vegano", "vegana", "vegetariano", "vegetariana", "vegetal"))
#: How the name of a product says that it stands in for the meat or the cheese of its shelf.
_MEATLESS = (*_VEGAN[:4], ("proteina", "vegetal"), ("proteinas", "vegetales"))


def _without_offcuts(rows: Sequence[Mapping[str, Any]], item: Item) -> list[Mapping[str, Any]]:
    """Leave out the livers and the bones where a shop sells what the line named."""
    if _contains_any(words(item.text), _OFFCUTS):
        return list(rows)
    kept = [row for row in rows if not _contains_any(words(row["name"])[:1], _OFFCUTS)]
    return kept or list(rows)


def _without_lookalikes(rows: Sequence[Mapping[str, Any]], item: Item) -> list[Mapping[str, Any]]:
    """Leave out what a general line does not mean, in the shops that sell what it does.

    «Pan integral» is not a bag of «Picos de pan integrales», though it is the cheapest.
    """
    others = tuple((word,) for word in _line_words().not_meant.get(item.category_key or "", ()))
    if not others or _contains_any(words(item.text), others):
        return list(rows)
    left = list(rows)
    # The least alike first: sliced bread gives way to a loaf, and breadsticks to sliced bread.
    for other in others:
        kept = [row for row in left if not _contains_any(words(row["name"]), (other,))]
        served = {row["zone_id"] for row in kept}
        left = [row for row in left if row["zone_id"] not in served] + kept
    return left


def _without_meat(rows: Sequence[Mapping[str, Any]], item: Item) -> list[Mapping[str, Any]]:
    """A vegan line buys what says so or nothing: «chorizo vegano» is not a chorizo."""
    if not _contains_any(words(item.text), _VEGAN):
        # And the other way round: «salchichas» are not the ones of vegetable protein.
        meat = [row for row in rows if not _contains_any(words(row["name"]), _MEATLESS)]
        served = {row["zone_id"] for row in meat}
        return [row for row in rows if row["zone_id"] not in served] + meat
    if not _contains_any(words(item.text), _VEGAN[:4]):
        return list(rows)
    return [row for row in rows if _contains_any(words(row["name"]), _VEGAN)]


#: Share of a shop's products that must say the line's words for the others to be left out.
_CALLED_SHARE = 0.2


def _called_as_the_line(
    rows: Sequence[Mapping[str, Any]], item: Item, brands: Brands
) -> list[Mapping[str, Any]]:
    """In each shop, the products called what the line says before the others of the shelf.

    A shelf holds neighbours under one name: bananas with the «plátanos», wraps and rolls with
    the «pan». A shop where few or none are called so keeps them all.
    """
    said = " ".join(_said_words(item, brands))
    if not said:
        return list(rows)
    zones: dict[int, list[Mapping[str, Any]]] = {}
    for row in rows:
        zones.setdefault(row["zone_id"], []).append(row)
    narrowed = {
        zone_id
        for zone_id, held in zones.items()
        if sum(_named_as(row["name"], said) for row in held) >= _CALLED_SHARE * len(held)
    }
    return [row for row in rows if row["zone_id"] not in narrowed or _named_as(row["name"], said)]


def _concrete_entry(
    index: int,
    item: Item,
    rows: _RowIndex,
    brands: Brands,
    header: Mapping[str, Any],
    zone_ids: set[int],
) -> CatalogEntry:
    if item.variety_key != header.get("variety_key"):
        # A stale saved selection cannot silently become the whole assortment.
        return CatalogEntry(index, item.text, None, {}, {}, {}, {}, {}, True, True)
    canonical = _canonical_of(item, header)
    if canonical is not None:
        item_rows = rows.by_canonical.get(canonical, [])
        if header.get("canonical_leaf") == "panales":
            # A saved choice may predate a catalog regroup. Never substitute a
            # different size, or silently drop a plus when the shelf changes.
            size_label = diaper_size(_reviewed_name(header))
            if size_label:
                item_rows = [row for row in item_rows if diaper_size(row["name"]) == size_label]
    else:
        item_rows = rows.by_product.get(item.product_id, [])
    if item.variety_key is not None:
        # Project only this line. Neither siblings nor a generic request on the same list
        # can see this as a separate catalog product or apply the offer a second time.
        own = [
            {
                **row,
                "name": header["name"],
                "image_url": header["image_url"],
                "canonical_id": header["canonical_id"],
                "pack_count": header["pack_count"],
            }
            for row in rows.by_product.get(item.product_id, ())
            if row["zone_id"] == header["variety_zone"] and row["canonical_id"] is None
        ]
        item_rows = own + [row for row in item_rows if row["product_id"] != item.product_id]
    canonical_id = -(index + 1)
    candidates = _candidates(item_rows, item, brands, None, canonical_id)
    quantity, unit = _concrete_quantity(item, header)
    preferences = LinePreferences(private_label_ok=item.private_label_ok)
    if canonical is not None:
        if counts_packets(header):
            # The requested size counts pocket packets. Compare with declared
            # multipacks by packet count, without guessing tissues per packet.
            comparable = [
                (row, replace(product, base_quantity=Decimal(1)))
                for row, product in candidates
                if product.base_unit is BaseUnit.UD
                and product.pack_count > 1
                and row.get("canonical_leaf") == "panuelos"
                and not ({"caja", "cajas", "cubo", "cubos"} & set(words(row["name"])))
            ]
        elif header.get("canonical_leaf") in {"panuelos", "lima_de_unas"}:
            comparable = [(row, p) for row, p in candidates if not counts_packets(row)]
        else:
            comparable = candidates
        chosen = _in_pack_unit(comparable, unit, _pack_size(header) or Decimal(1))
        if not any(row["zone_id"] in zone_ids for row, _ in chosen):
            # A label such as «36 lavados, 648 ml» provides a second way to compare.
            # Use one common unit for all stores. Never infer ml per wash.
            for other in (Unit.KG, Unit.L):
                amount = header.get(f"stated_{other.value}")
                if unit == other or not amount or amount <= 0:
                    continue
                alternatives = _in_pack_unit(
                    comparable,
                    other,
                    amount,
                    from_multipack=(header.get("stated_pack_count") or 1) > 1,
                )
                if any(row["zone_id"] in zone_ids for row, _ in alternatives):
                    chosen, quantity, unit = alternatives, item.quantity * amount, other
                    break
    else:
        chosen = candidates
        preferences = LinePreferences(
            pack_quantity=_pack_size(header),
            private_label_ok=item.private_label_ok,
        )
    products_by_zone, names, canonicals, brand_names, images = _collect(chosen, brands)
    line = Line(
        line_id=str(index),
        canonical_id=canonical_id,
        quantity=quantity,
        unit=unit,
        preferences=preferences,
        default_quantity=None,
    )
    return CatalogEntry(
        index,
        item.text,
        line,
        products_by_zone,
        names,
        canonicals,
        brand_names,
        images,
        item.accept == "exact" and not header["exact_only"],
        header["exact_only"],
        incompatible_sizes=(
            canonical is not None
            and not zone_ids.intersection(products_by_zone)
            and any(row["zone_id"] in zone_ids for row, _ in candidates)
        ),
    )


def _matching_packs(
    products: Sequence[tuple[Mapping[str, Any], Product]],
    pieces: Decimal,
    base: BaseUnit,
    size: Decimal,
) -> list[tuple[Mapping[str, Any], Product]]:
    """Require both the declared count and any explicitly stated weight or volume."""
    matching = []
    for row, product in products:
        count = listed_pieces(
            row, product.base_quantity, product.base_unit.value, product.pack_count
        )
        if count != pieces:
            continue
        if base is BaseUnit.UD and product.base_unit is not BaseUnit.UD:
            product = replace(product, base_unit=base, base_quantity=pieces, pack_count=1)
        matching.append((row, product))
    return [
        (row, product)
        for row, product in _in_pack_unit(matching, Unit(base.value), size)
        if product.net_quantity == size
    ]


def _in_pack_unit(
    products: Sequence[tuple[Mapping[str, Any], Product]],
    unit: Unit,
    pack_size: Decimal,
    *,
    from_multipack: bool = False,
) -> list[tuple[Mapping[str, Any], Product]]:
    """Keep only products with an explicit size in the requested pack's unit (ADR 0029).

    The optimizer's pack-count fallback is for generic requests like «two loaves». A
    concrete product's 32 washes must never become 32 bottles sold only by volume.
    """
    result = []
    for row, product in products:
        primary = product.base_unit.value == unit.value
        key = "stated_pieces" if unit == Unit.UD else f"stated_{unit.value}"
        amount = product.net_quantity if primary else row.get(key)
        if not amount or amount <= 0:
            continue
        # A secondary size on a label like «20 uds x 104 g» may have counted the
        # whole box 20 times. Do not use it to buy dozens of ordinary boxes.
        if from_multipack and amount * _MOST_FOR_EACH < pack_size:
            continue
        if primary:
            result.append((row, product))
            continue
        # «1 ud» may describe a whole bag, not one sweet. A small secondary count
        # can likewise refer to inner bags. Do not multiply those by the dozen.
        unsafe_count = amount <= 1 or amount * _MOST_FOR_EACH < pack_size
        if unit == Unit.UD and pack_size > 1 and unsafe_count:
            continue
        if (row.get("stated_pack_count") or 1) > 1 and amount > pack_size * _MOST_FOR_EACH:
            continue
        comparable = replace(
            product, base_unit=BaseUnit(unit.value), base_quantity=amount, pack_count=1
        )
        result.append((row, comparable))
    return result


def _pack_size(header: Mapping[str, Any]) -> Decimal | None:
    if header["base_quantity"] is None:
        return None
    return header["base_quantity"] * header["pack_count"]


def _concrete_quantity(item: Item, header: Mapping[str, Any]) -> tuple[Decimal, Unit]:
    """Quantity in the base unit of the requested product, so the optimizer buys those packs."""
    size = _pack_size(header)
    if size is None or header["base_unit"] is None:
        return item.quantity, Unit.UD
    return item.quantity * size, Unit(header["base_unit"])


_ZERO = re.compile(r"\b0 ?%")


def _unsaid(line: str, name: str) -> str:
    """The words of the line that the name of a product leaves out, as they were written.

    What it comes in («24 latas») is told only when nothing else is missing.
    """
    units = {term.form for term in R.UNITS}
    said = words(name.replace("-", " "))
    missing = [
        token for token in _telling(line) if not any(same_word(token.key, word) for word in said)
    ]
    kinds = [token.text for token in missing if token.key not in units]
    if (zero := _ZERO.search(line)) and not _ZERO.search(name):
        kinds.append(zero[0])
    held = [token.text for token in missing if any(same_word(token.key, w) for w in _CONTAINERS)]
    return " ".join(kinds or held)


def _lacking(marks: Marks, line: str, name: str) -> str:
    """What the shopper is told a product does not say: first, what the line has to have."""
    unmet = [must.says for must in marks.musts if not must.met_by(name)]
    return ", ".join(unmet) or _unsaid(line, name)


def _saying_the_most(line: str, rows: Sequence[Mapping[str, Any]]) -> set[int]:
    """The products of a shop, all as good for the line, whose names say the most of it.

    «Pimentón de la Vera dulce» takes the tin that says so before a cheaper one that does not,
    unless saying it costs far more. How it comes («el paquete grande») is no such word: the pack
    is chosen by its size and its price.
    """
    units = {term.form for term in R.UNITS}
    asked = {
        word.key
        for word in _telling(line)
        if word.key not in units and not any(same_word(word.key, w) for w in _HOW_IT_COMES)
    }
    # What it goes without is not said by «con sal marina».
    without = {left.key for sin, left in pairwise(tokenize(line)) if sin.key == "sin"}
    said = {row["product_id"]: _said_of(asked, without, row["name"]) for row in rows}
    most = max(said.values(), default=0)

    def cheapest(those: Iterable[Mapping[str, Any]]) -> Decimal | None:
        sized = [row for row in those if row.get("price") and row.get("base_quantity")]
        return min((row["price"] / row["base_quantity"] for row in sized), default=None)

    kept = [row for row in rows if said[row["product_id"]] == most]
    usual, dear = cheapest(rows), cheapest(kept)
    same_unit = len({row.get("base_unit") for row in rows}) == 1
    if same_unit and usual and dear and dear > _DEAR_WORDS * usual:
        kept = list(rows)
    return {row["product_id"] for row in kept}


def _said_of(asked: Collection[str], without: Collection[str], name: str) -> int:
    said = words(name.replace("-", " "))
    free = [left for sin, left in pairwise(said) if sin == "sin"]
    return sum(
        any(same_word(word, other) for other in (free if word in without else said))
        for word in asked
    )


#: «Queso s/lactosa», as many write it.
_SLASHED = re.compile(r"\bs/ ?(?=[a-zñ])", re.IGNORECASE)


def _telling(line: str) -> list[Token]:
    """The words of a line that say which product: no amounts, no «de», no «para»."""
    skipped = {*R.CONNECTORS, *R.FILLERS, *R.NUMBER_WORDS}
    return [
        token
        for token in tokenize(_SLASHED.sub("sin ", line.replace("-", " ")))
        if token.key.isalpha() and token.key not in skipped
    ]


def _as_read(
    line: str,
    marks: Marks,
    rows: _RowIndex,
    by_the_rules: Sequence[Mapping[str, Any]],
    *,
    claims: frozenset[str] | None = None,
) -> list[Mapping[str, Any]]:
    """The products the reader of the shelves marked for the line, the best of each shop.

    A product it was not shown has the mark of its article when all those shown share one, unless
    it is good and the product is not of the brand the line names. A shop where nothing was marked
    keeps what the rules chose if it stands on a shelf the reader bought from and it did not turn
    down most of what they chose elsewhere: otherwise they had read the line as something else.
    """

    required = _line_claims(line) if claims is None else claims

    def mark_of(row: Mapping[str, Any]) -> int | None:
        # A cached score, even a unanimous one for a whole card, cannot supply a missing label.
        if required and not _declares(row, required):
            return 0
        own = marks.by_product.get(row["product_id"])
        if own is not None:
            return own
        mark = marks.by_canonical.get(row["canonical_id"])
        return mark if (mark or 0) <= CLOSE or may_be_of(marks.brand, row["name"]) else None

    articles = (rows.by_canonical.get(key, ()) for key, mark in marks.by_canonical.items() if mark)
    alone = (rows.by_product.get(product_id, ()) for product_id in marks.wanted)
    best: dict[int, list[tuple[int, Mapping[str, Any]]]] = {}
    for row in (row for group in (*articles, *alone) for row in group):
        if mark := mark_of(row):
            best.setdefault(row["zone_id"], []).append((mark, row))
    chosen: dict[tuple[int, int], Mapping[str, Any]] = {}
    for zone_id, found in best.items():
        top = max(mark for mark, _ in found)
        kept = _saying_the_most(line, [row for mark, row in found if mark == top])
        for mark, row in found:
            if mark == top and row["product_id"] in kept:
                near = {**row, "near": _lacking(marks, line, row["name"])}
                chosen[row["product_id"], zone_id] = row if mark > CLOSE else near
    shelves = {
        frozenset(row["ancestor_ids"] or ())
        for found in best.values()
        for mark, row in found
        if mark > CLOSE
    }
    judged = [row for row in by_the_rules if mark_of(row) is not None]
    accepted = sum((row["product_id"], row["zone_id"]) in chosen for row in judged)
    if 2 * accepted >= len(judged) and chosen:
        for row in by_the_rules:
            same_shelf = frozenset(row["ancestor_ids"] or ()) in shelves
            if not same_shelf or not may_be_of(marks.brand, row["name"]):
                continue
            if row["zone_id"] not in best and mark_of(row) is None:
                met = all(must.met_by(row["name"]) for must in marks.musts)
                near = {**row, "near": _lacking(marks, line, row["name"])}
                chosen[row["product_id"], row["zone_id"]] = row if met else near
    return [chosen[place] for place in sorted(chosen)]


def _collect(
    chosen: Sequence[tuple[Mapping[str, Any], Product]], brands: Brands
) -> tuple[
    dict[int, list[Product]],
    dict[int, str],
    dict[int, int | None],
    dict[int, str | None],
    dict[int, str | None],
]:
    products: dict[int, list[Product]] = {}
    names: dict[int, str] = {}
    canonicals: dict[int, int | None] = {}
    brand_names: dict[int, str | None] = {}
    images: dict[int, str | None] = {}
    for row, product in chosen:
        products.setdefault(row["zone_id"], []).append(product)
        product_id = row["product_id"]
        names[product_id] = row["name"]
        canonicals[product_id] = row["canonical_id"]
        brand_names[product_id] = brands.brand_for(row["name"])
        images[product_id] = row["image_url"]
    return (
        {zone: tuple(items) for zone, items in products.items()},
        names,
        canonicals,
        brand_names,
        images,
    )


def _candidates(
    rows: Sequence[Mapping[str, Any]],
    item: Item,
    brands: Brands,
    dimension_unit: str | None,
    canonical_id: int,
) -> list[tuple[Mapping[str, Any], Product]]:
    brand_terms = brands.terms(item.brand) if item.brand else None
    chosen: list[tuple[Mapping[str, Any], Product]] = []
    for row in rows:
        product = _product(row, canonical_id, dimension_unit, brands)
        if product is None:
            continue
        if not item.private_label_ok and product.is_private_label:
            continue
        if brand_terms is not None and not matches_brand(row["name"], brand_terms):
            continue
        chosen.append((row, product))
    return chosen


def _product_rows(
    session: Session,
    zone_ids: set[int],
    category_ids: set[int],
    canonical_ids: set[int],
    product_ids: set[int],
    dietary_rules: Sequence[str] = (),
) -> list[Mapping[str, Any]]:
    """Active products with a current price in each zone, with their canonical category.

    Only the products under `category_ids` (descendants through the closure, or a leaf their
    canonical is linked to), of the `canonical_ids` or with one of the `product_ids`.
    `ancestor_ids` are the categories above the product's own; `link_ancestor_ids` those above
    the leaves its canonical is linked to (decision 0030), which only widen the generic lines:
    a promotion on a category still reaches the products of its own subtree alone.
    """
    if not zone_ids or not (category_ids or canonical_ids or product_ids):
        return []
    result = session.execute(
        text(
            """
                with recursive frozen_aisles as (
                    select id, chain_id, code from chain_category where name ~* 'congelad'
                    union
                    select below.id, below.chain_id, below.code
                    from chain_category below
                    join frozen_aisles above
                      on above.chain_id = below.chain_id and above.code = below.parent_code
                ),
                wanted as (
                    select descendant_id from category_closure
                    where ancestor_id = any(cast(:category_ids as bigint[]))
                ),
                -- The products a line can use, each side through its own index: a condition over
                -- the joined rows would read the whole catalog for a list of six lines.
                usable as materialized (
                    select cp.id
                    from canonical_product canon
                    join chain_product cp on cp.canonical_id = canon.id and cp.is_active
                    where canon.category_id in (select descendant_id from wanted)
                    union
                    select cp.id
                    from chain_category cc
                    join chain_product cp on cp.chain_category_id = cc.id and cp.is_active
                    where cp.canonical_id is null
                      and cc.category_id in (select descendant_id from wanted)
                    union
                    select cp.id
                    from canonical_category_link link
                    join chain_product cp on cp.canonical_id = link.canonical_id and cp.is_active
                    where link.accepted
                      and link.category_id in (select descendant_id from wanted)
                    union
                    select cp.id from chain_product cp
                    where cp.is_active and cp.canonical_id = any(cast(:canonical_ids as bigint[]))
                    union
                    select cp.id from chain_product cp
                    where cp.is_active and cp.id = any(cast(:product_ids as bigint[]))
                ),
                matched as (
                    select cp.id as product_id, cp.chain_id, cp.name, cp.packaging, cp.image_url,
                           cp.chain_sku,
                           cp.base_quantity, cp.base_unit, cp.pack_count, cp.stated_pack_count,
                           (cp.measures->>'ud')::numeric as stated_pieces,
                           case when canon_category.key is distinct from 'panales'
                                then (cp.measures->>'kg')::numeric end as stated_kg,
                           (cp.measures->>'l')::numeric as stated_l,
                           cp.canonical_id, canon.variant_key, canon.name as canonical_name,
                           canon.ordinary, canon.unusual, canon.particular,
                           canon_category.key as canonical_leaf,
                           coalesce(canon.category_id, cc.category_id) as category_id,
                           cp.chain_category_id in (select id from frozen_aisles) as frozen,
                           pc.zone_id, pc.price, pc.last_seen_at, fp.store_ids as only_store_ids
                    from usable
                    join chain_product cp on cp.id = usable.id
                    left join canonical_product canon on canon.id = cp.canonical_id
                    left join category canon_category on canon_category.id = canon.category_id
                    left join chain_category cc on cc.id = cp.chain_category_id
                    left join flyer_product fp on fp.chain_product_id = cp.id
                    join chain_product_zone cpz
                      on cpz.chain_product_id = cp.id and cpz.is_available
                    join price_current pc
                      on pc.chain_product_id = cp.id and pc.zone_id = cpz.zone_id
                    where cpz.zone_id in :zones
                      and cp.dietary_tags @> cast(:dietary as text[])
                ),
                ancestors as (
                    select descendant_id, array_agg(ancestor_id) as ancestor_ids
                    from category_closure
                    where descendant_id in (select category_id from matched)
                    group by descendant_id
                ),
                link_ancestors as (
                    select link.canonical_id,
                           array_agg(distinct closure.ancestor_id) as ancestor_ids
                    from canonical_category_link link
                    join category_closure closure on closure.descendant_id = link.category_id
                    where link.accepted
                      and link.canonical_id in (select canonical_id from matched)
                    group by link.canonical_id
                )
                select m.product_id, m.chain_id, m.name, m.packaging, m.image_url,
                       m.chain_sku, ch.code as chain_code,
                       m.base_quantity, m.base_unit, m.pack_count, m.stated_pieces,
                       m.stated_kg, m.stated_l, m.stated_pack_count,
                       m.canonical_id, m.variant_key, m.canonical_name, m.ordinary, m.unusual,
                       m.particular,
                       m.canonical_leaf, chosen_category.name as category_name,
                       m.zone_id, m.price, m.last_seen_at, m.only_store_ids,
                       coalesce(anc.ancestor_ids, '{}') as ancestor_ids,
                       coalesce(lanc.ancestor_ids, '{}') as link_ancestor_ids,
                       coalesce(anc.ancestor_ids && array(
                           select id from category where key = any(:fresh_roots)
                       ), false) as fresh,
                       coalesce(m.frozen, false) as frozen
                from matched m
                join chain ch on ch.id = m.chain_id
                left join category chosen_category on chosen_category.id = m.category_id
                left join ancestors anc on anc.descendant_id = m.category_id
                left join link_ancestors lanc on lanc.canonical_id = m.canonical_id
                order by m.product_id, m.zone_id
                """
        ).bindparams(bindparam("zones", expanding=True)),
        {
            "zones": sorted(zone_ids),
            "dietary": list(dietary_rules),
            "category_ids": sorted(category_ids),
            "canonical_ids": sorted(canonical_ids),
            "product_ids": sorted(product_ids),
            "fresh_roots": list(_FRESH_ROOTS),
        },
    )
    # Plain dictionaries: a row mapping reads the names of its columns again on every copy.
    names = tuple(result.keys())
    rows = [dict(zip(names, row, strict=True)) for row in result]
    # The values of a canonical are read once and not with every product and zone it is sold in.
    facets: dict[int, Mapping[str, Any]] = {
        found.id: found.facets
        for found in session.execute(
            text("select id, facets from canonical_product where id = any(:ids)"),
            {"ids": sorted({row["canonical_id"] for row in rows if row["canonical_id"]})},
        )
    }
    for row in rows:
        row["canonical_facets"] = facets.get(row["canonical_id"])
    return rows


def _product(
    row: Mapping[str, Any],
    canonical_id: int,
    line_base_unit: str | None,
    brands: Brands,
) -> Product | None:
    """Optimizer product, or None when it cannot satisfy the line or has no size to compare by."""
    quantity, unit = row["base_quantity"], row["base_unit"]
    if quantity is None or unit is None:
        return None
    line_dimension = _DIMENSIONS.get(line_base_unit or "")
    product_dimension = _DIMENSIONS.get(unit)
    if line_dimension and product_dimension and line_dimension != product_dimension:
        return None
    ancestors = row["ancestor_ids"] or []
    return Product(
        product_id=row["product_id"],
        canonical_id=canonical_id,
        price=row["price"],
        base_quantity=quantity,
        base_unit=BaseUnit(unit),
        pack_count=row["pack_count"],
        is_private_label=brands.is_private_label(row["chain_id"], row["name"]),
        category_ids=frozenset(ancestors),
        store_ids=(
            frozenset(int(store) for store in row["only_store_ids"])
            if row.get("only_store_ids") is not None
            else None
        ),
        near="near" in row,
    )


def _line_measure(
    item: Item,
    category_unit: str | None,
    rows: Sequence[tuple[Mapping[str, Any], Product]],
) -> str | None:
    """The measure a generic line compares its products by: `kg`, `l`, or None for any.

    A line that states a measure (`500 g`, `1 l`) keeps it. Otherwise a leaf sold by weight or
    volume takes the measure most chains sell its products in (then the one most products use,
    then its own): sauces, ice creams or soy sauce come in grams at some chains and millilitres
    at others, and the leaf's unit must not leave a line without the products on sale. A leaf
    counted in units mixes nothing and keeps every product, as the optimizer picks per store.
    """
    if item.unit is not Unit.UD:
        return "kg" if _DIMENSIONS[item.unit.value] == "mass" else "l"
    if category_unit is None:
        category_unit = _measure_of_nearly_all(item, rows)
    if category_unit not in ("kg", "l"):
        return None
    chains: dict[str, set[int]] = {"kg": set(), "l": set()}
    products: dict[str, set[int]] = {"kg": set(), "l": set()}
    for row, product in rows:
        dimension = _DIMENSIONS.get(product.base_unit.value)
        if dimension is None:
            continue
        measure = "kg" if dimension == "mass" else "l"
        chains[measure].add(row["chain_id"])
        products[measure].add(row["product_id"])
    return max(
        ("kg", "l"),
        key=lambda m: (len(chains[m]), len(products[m]), m == category_unit),
    )


#: This share of the products of a family with no unit of its own gives it theirs.
_NEARLY_ALL = 0.8


def _measure_of_nearly_all(
    item: Item, rows: Sequence[tuple[Mapping[str, Any], Product]]
) -> str | None:
    """`kg` or `l` when nearly every product of the family comes in it.

    «Vino» holds every wine and has no unit: the one bottle of a shop whose label does not say
    its size, at 28.50 €, was then «one» wine and the cartons by the litre were not. What is
    bought by the piece is left alone: a loaf without its weight is one loaf.
    """
    if item.category_key in _line_words().by_piece:
        return None
    units = {row["product_id"]: _DIMENSIONS.get(product.base_unit.value) for row, product in rows}
    for measure in ("kg", "l"):
        same = sum(unit == _DIMENSIONS[measure] for unit in units.values())
        if same and same >= _NEARLY_ALL * len(units):
            return measure
    return None


#: Words that count the piece whatever the shelf sells: «2 latas de atún».
_PIECE_WORDS = frozenset({"lata", "latas", "unidad", "unidades", "ud", "uds"})
#: A piece this much smaller than the usual one is another thing: a 52 g tin next to one of 80 g.
_PIECE_MIN = Decimal("0.75")
#: One sold alone this much larger is another thing too: a litre next to cartons of 200 ml.
_PIECE_MAX = Decimal("1.6")
#: And one this many times what the packs count is not what they count.
_ANOTHER_PIECE = 3
#: More than this share of a shelf must come in packs of several for a number to count the pieces.
_PACKED_SHARE = 0.4
#: Nobody fills a line with more packs than these, nor with so many when no amount was written.
_MOST_PACKS = 24
_MOST_UNASKED_PACKS = 5
#: Six or eight loose cans are the pack a line counts; ten jars of salt are not a packet of it.
_MOST_FOR_EACH = 8
#: A pack without a count that costs this many times a piece of the others is no single piece.
_PIECE_DEAR = 3


#: Words that measure or name a container: «2 paquetes de salchichas» counts packs.
_UNIT_WORDS = {unit.form: unit for unit in R.UNITS}
_DOZENS = {
    form for form, unit in _UNIT_WORDS.items() if unit.unit == Unit.UD.value and unit.factor > 1
}
#: The products and the share of the shelf that must say how many pieces their pack brings.
_PIECE_PRODUCTS = 3
_PIECE_SHARE = Decimal("0.10")
#: From this number on nobody means packs, so half that share is enough and any pack may be larger:
#: «6 magdalenas» are pieces too, of what always comes in packs of several.
_SEVERAL_PIECES = 4
#: «12 langostinos» and «20 nuggets» are pieces.
_MANY_PIECES = 10


#: A word that counts pieces and nothing else.
_PIECE_WORD = "unidades"


def _written_count(line: str) -> tuple[int, str] | None:
    """The number a line starts with and the word after it: «8 yogures» is (8, "yogures").

    The number may be a word, and a dozen counts its pieces: «una docena de croissants» is
    (12, "croissants") and «media docena de manzanas» (6, "manzanas").
    """
    said = words(line)
    if len(said) < 2:
        return None
    if said[0] in _DOZENS:
        said = ("una", *said)
    count = int(said[0]) if said[0].isdigit() else R.NUMBER_WORDS.get(said[0])
    if count is None and said[1] in _DOZENS:
        count = R.FRACTION_WORDS.get(said[0])
    if count is None:
        # «yogures naturales x8», «magdalenas x 12», «cerveza en lata, 12».
        after = re.search(r"(?:\sx\s?|,\s*)(\d{1,2})$", line.strip().lower())
        return (int(after[1]), said[0]) if after is not None else None
    if said[1] in _DOZENS:
        count *= _UNIT_WORDS[said[1]].factor
        said = [said[0], *(word for word in said[2:] if word != "de")]
        if len(said) < 2:
            return None
    return int(count), said[1]


def _retail_container(item: Item) -> str | None:
    """Two boxes of eggs are two boxes even when one already holds twelve eggs.

    The stepper can change the number after the line was read. Only use the text
    to identify the container, leaving the current quantity as the pack count.
    """
    if item.unit is not Unit.UD:
        return None
    written = _written_count(item.text)
    if written is not None:
        return written[1] if written[1] in CONTAINERS else None
    tokens = words(item.text)
    return tokens[0] if tokens and tokens[0] in CONTAINERS else None


def _pieces_asked(item: Item) -> tuple[int, str] | None:
    """How many pieces a line counts and the word it counts them with.

    The reader of the shelves already told the pieces from the packs; without it, what the line
    has written says so.
    """
    if item.unit is not Unit.UD:
        return None
    if item.marks is None:
        return _written_count(item.text)
    if item.marks.piece is None:
        return None
    return int(item.quantity.to_integral_value(ROUND_HALF_UP)), _PIECE_WORD


def _count_at_the_end(line: str) -> tuple[int, str] | None:
    """The number a line ends with and its first word: «manzanas x4» is (4, "manzanas")."""
    said = words(line)
    if len(said) > 2 and said[-1] in _PIECE_WORDS:
        said = said[:-1]
    if len(said) < 2 or not said[-1].isdigit() or said[0].isdigit():
        return None
    return int(said[-1]), said[0]


@cache
def _usual_weights() -> tuple[dict[str, Decimal], ...]:
    """Kilos of one piece of fresh food, by the word that counts it and by taxonomy leaf."""
    data = json.loads(PIECE_WEIGHTS_FILE.read_text(encoding="utf-8"))
    kilos = [
        {key: Decimal(grams) / 1000 for key, grams in data[group].items()}
        for group in ("words", "leaves", "packed")
    ]
    return tuple(kilos)


def _piece_weight(
    item: Item, measure: str | None, rows: Sequence[tuple[Mapping[str, Any], Product]]
) -> Decimal | None:
    """What one piece weighs, for a line that counts the pieces inside a pack sold by weight.

    «10 salchichas» is ten sausages, not ten packs, and most chains only print the grams. The
    ones that print both («5 piezas, 200 g») say what a piece weighs, and the line asks for that
    many times it. Like `_by_the_piece`, the number has to be written and be at least what a
    small pack brings: «2 magdalenas» is still two packs. A large number is always of pieces.
    Fresh food is counted by the piece from the first one, at its usual weight, and wherever the
    number is: «manzanas 4» is four apples too.
    """
    written = _pieces_asked(item)
    at_the_end = written is None and item.marks is None and item.unit is Unit.UD
    if at_the_end:
        written = _count_at_the_end(item.text)
    if measure != BaseUnit.KG.value or written is None or written[0] < 1:
        return None
    named = _UNIT_WORDS.get(written[1])
    if named is not None and (named.container or named.unit != Unit.UD.value):
        return None
    counted, leaves, packed = _usual_weights()
    # A fillet of a tin of anchovies or a peach in syrup is not the one of the fresh counter.
    if any(row.get("fresh") for row, _ in rows):
        for word, weight in counted.items():
            if same_word(written[1], word):
                return weight
    if item.category_key in leaves:
        return leaves[item.category_key]
    if at_the_end or written[0] < 2:
        return None
    stated: dict[int, tuple[Decimal, Decimal]] = {}
    for row, product in rows:
        pieces = row.get("stated_pieces")
        # «4 x 160 g» are four packs of sausages, not four sausages.
        if pieces and pieces > 1 and product.pack_count == 1:
            stated[row["product_id"]] = (pieces, product.net_quantity / pieces)
    shelf = len({row["product_id"] for row, _ in rows})
    many = written[0] >= _MANY_PIECES
    if len(stated) < max(_PIECE_PRODUCTS, _PIECE_SHARE * shelf / (2 if many else 1)):
        # The shelf does not say; a number nobody buys packs by is of pieces all the same.
        usual = (weight for word, weight in packed.items() if same_word(written[1], word))
        return next(usual, None) if written[0] >= _SEVERAL_PIECES else None
    counts = sorted(pieces for pieces, _ in stated.values())
    if not many and 2 * written[0] <= counts[(len(counts) - 1) // 4]:
        return None
    weights = sorted(weight for _, weight in stated.values())
    return weights[(len(weights) - 1) // 2].quantize(Decimal("0.0001"))


def _without_the_uncompared(
    rows: Sequence[tuple[Mapping[str, Any], Product]], measure: str
) -> list[tuple[Mapping[str, Any], Product]]:
    """Leave out what only says its units where the zone sells the thing by its measure.

    Sixteen capsules of cocoa cost less «per unit» than a jar per kilo, and won every line that
    said «cacao». They stay in a zone that sells nothing else.
    """
    measured = {
        row["zone_id"]
        for row, product in rows
        if _DIMENSIONS.get(product.base_unit.value) == _DIMENSIONS[measure]
    }
    return [
        (row, product)
        for row, product in rows
        if row["zone_id"] not in measured or product.base_unit is not BaseUnit.UD
    ]


def _packs_of_packs(rows: Sequence[tuple[Mapping[str, Any], Product]], weight: Decimal) -> bool:
    """Whether the shelf's multipacks are of packs and not of pieces of this weight.

    «Salchichas 4 x 160 g» are four packs: ten sausages are not two and a half of them.
    """
    sizes = sorted(
        product.base_quantity
        for _, product in rows
        if product.pack_count > 1 and product.base_unit is not BaseUnit.UD
    )
    return bool(sizes) and sizes[(len(sizes) - 1) // 2] > weight / _PIECE_MIN


def _with_guessed_counts(
    rows: Sequence[tuple[Mapping[str, Any], Product]],
) -> list[tuple[Mapping[str, Any], Product]]:
    """A pack that does not say how many it brings, on a shelf of counted packs.

    Twelve eggs whose name was cut at «Docen» look like one egg for 4,30 €: at several times the
    price of a piece it is a pack, and is taken for one of the small ones of the shelf.
    """
    counted = {
        row["product_id"]: (product.price / product.net_quantity, product.net_quantity)
        for row, product in rows
        if product.base_unit is BaseUnit.UD and product.net_quantity > 1
    }
    if not counted or 2 * len(counted) < len({row["product_id"] for row, _ in rows}):
        return list(rows)
    prices = sorted(price for price, _ in counted.values())
    counts = sorted(count for _, count in counted.values())
    dear = _PIECE_DEAR * prices[(len(prices) - 1) // 2]
    usual = counts[(len(counts) - 1) // 4]
    return [
        (row, replace(product, base_quantity=usual))
        if product.base_unit is BaseUnit.UD and product.net_quantity == 1 and product.price >= dear
        else (row, product)
        for row, product in rows
    ]


def _most_packs(item: Item, piece: Decimal | None) -> int:
    """How many packs may stand for what a line asks: a few for each one it counts."""
    if piece is not None and item.quantity > 1:
        return max(_MOST_PACKS, int(item.quantity))
    if item.unit is not Unit.UD:
        return _MOST_PACKS
    if item.quantity <= 1:
        return _MOST_UNASKED_PACKS
    return min(_MOST_PACKS, int(item.quantity) * _MOST_FOR_EACH)


def _without_the_tiny(
    rows: Sequence[tuple[Mapping[str, Any], Product]],
    requested: Decimal | None,
    most: int = _MOST_PACKS,
) -> list[tuple[Mapping[str, Any], Product]]:
    """Leave out the packs that would have to be bought by the dozens, while others remain."""
    if requested is None:
        return list(rows)
    kept = [
        (row, product)
        for row, product in rows
        if product.base_unit is BaseUnit.UD or product.net_quantity * most >= requested
    ]
    return kept or list(rows)


def _pieces_of(row: Mapping[str, Any], product: Product) -> tuple[Decimal, Decimal | None] | None:
    """How many pieces a pack brings and what each measures; None when it does not say."""
    if product.pack_count > 1:
        return Decimal(product.pack_count), product.base_quantity
    if product.base_unit is BaseUnit.UD:
        return (product.base_quantity, None) if product.base_quantity > 1 else None
    stated = row.get("stated_pieces")
    if stated and stated > 1:
        return Decimal(stated), product.net_quantity / stated
    return None


def _by_the_piece(
    item: Item, rows: Sequence[tuple[Mapping[str, Any], Product]]
) -> list[tuple[Mapping[str, Any], Product]]:
    """The packs a line counts by the piece, sized in pieces; empty when it counts packs.

    «8 yogures» is one pack of eight, not eight packs of four, and «4 panes de hamburguesa» one
    bag. The shopper says so by writing the number, on a shelf that sells packs of several
    pieces and with packs that small. What is sold one by one is one piece when it is as large
    as those of the packs. A line from the catalog has no number written and its stepper keeps
    adding packs.
    """
    written = _pieces_asked(item)
    if written is None or written[0] < 2:
        return []
    known = {
        row["product_id"]: found for row, product in rows if (found := _pieces_of(row, product))
    }
    if not known:
        return []
    counts = sorted(count for count, _ in known.values())
    if written[1] not in _PIECE_WORDS:
        named = _UNIT_WORDS.get(written[1])
        if named is not None and (named.container or named.unit != Unit.UD.value):
            return []
        # The lower quartile: yoghurts come in fours and eights, and «4 yogures» is one pack;
        # more than half of it is still pieces, and «2 yogures» two packs.
        share = len(known) / len({row["product_id"] for row, _ in rows})
        if share <= _PACKED_SHARE or 2 * written[0] <= counts[(len(counts) - 1) // 4]:
            return []
    sizes = sorted(size for _, size in known.values() if size is not None)
    usual = sizes[(len(sizes) - 1) // 2] if sizes else None
    read = item.marks.piece if item.marks is not None else None
    if read and usual is not None and usual * _ANOTHER_PIECE < read:
        # Two pizzas are not two of the nine mini pizzas of the only box that counts them.
        usual = read
    prices = sorted(
        product.price / known[row["product_id"]][0]
        for row, product in rows
        if row["product_id"] in known
    )
    piece_price = prices[(len(prices) - 1) // 2]
    counted = {row.get("zone_id") for row, _ in rows if row["product_id"] in known}
    out = []
    for row, product in rows:
        found = known.get(row["product_id"])
        if found is None and (each := read or usual) and _is_loose(row, product):
            out.append((row, _cut(product, written[0], each)))
            continue
        if found is not None:
            count, size = found
            if size is not None and usual is not None and size < usual * _PIECE_MIN:
                continue
        elif product.base_unit is BaseUnit.UD:
            # A pack that does not say how many it brings shows it in its price: twelve rolls
            # for 4,70 € are not one roll.
            count = Decimal(1)
            if product.price >= _PIECE_DEAR * piece_price:
                count = counts[(len(counts) - 1) // 4]
        elif usual is not None and usual * _PIECE_MIN <= product.net_quantity:
            count = Decimal(1)
            if product.net_quantity > usual * _PIECE_MAX:
                count = (product.net_quantity / usual).to_integral_value(ROUND_HALF_UP)
            if count > 1 and row.get("zone_id") in counted:
                # A half-kilo tub is not four yoghurts where there are yoghurts; where no pack
                # says its pieces, its weight does: 300 g of buns are four.
                continue
        else:
            continue
        out.append(
            (
                row,
                replace(
                    product, base_quantity=Decimal(1), base_unit=BaseUnit.UD, pack_count=int(count)
                ),
            )
        )
    return out


def _requested(item: Item, measure: str | None, default: Decimal | None) -> Decimal | None:
    """The quantity of the line in its measure: the one asked, or units of the usual one."""
    if measure not in (BaseUnit.KG.value, BaseUnit.L.value):
        return None
    if item.unit is Unit.UD:
        return item.quantity * default if default is not None else None
    base, factor = UNIT_TO_BASE[item.unit]
    return item.quantity * factor if base.value == measure else None


def _weighed_to_order(
    rows: Sequence[tuple[Mapping[str, Any], Product]], requested: Decimal | None
) -> list[tuple[Mapping[str, Any], Product]]:
    """Products sold loose by the kilo, as the amount the line asks for.

    A counter or loose product of the fresh departments priced per kilogram (`"Pechuga de
    pollo el kilo"`, `"Pepino kg"`) is not a one-kilogram pack: the shopper asks for the weight
    the line needs and pays it at the price per kilo. It enters the line as a pack of exactly
    that weight, so 630 g of breast at 7,25 €/kg costs 4,57 €, not the 7,25 € of a whole kilo.
    """
    if requested is None or requested <= 0:
        return list(rows)
    weight = requested.quantize(Decimal("0.001"))
    out = []
    for row, product in rows:
        if (
            (row.get("fresh") or "el kilo" in row["name"].lower())
            and product.base_unit is BaseUnit.KG
            and product.net_quantity == 1
            and sold_by_the_kilo(row["name"], row.get("packaging"))
        ):
            price = (product.price * weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            product = replace(
                product, price=price, base_quantity=weight, pack_count=1, offer_scale=weight
            )
        out.append((row, product))
    return out


#: A usual pack this many times the small ones is the whole piece of what is also sold cut.
_WHOLE_PIECE_TIMES = 5
#: A leg of ham next to its slices: no other shelf sells one size and thirty times that size.
_LEG_TIMES = 30


def _default_quantity(
    item: Item,
    usual: Decimal | None,
    measure: str | None,
    rows: Sequence[tuple[Mapping[str, Any], Product]],
) -> Decimal | None:
    """The leaf's usual quantity, or the median pack for a counted line of a weighed leaf.

    A line without a quantity ("atún") counts units of a product sold by kg or l: the packs on
    sale give the usual purchase, and the optimizer takes the pack with the lowest price per
    kilo within the normal band around it (decision 0010), one pack per unit asked and never
    two in its place, unless they are loose pieces of half the usual quantity or less.
    A pack is what the shopper takes from the shelf: three tins of 80 g are one pack of
    240 g, so the tin alone is not the usual purchase.
    Products sized only by count say nothing about the weight and are left out, and so are the
    ones sold loose by the kilo (`"Pepino kg"`, `"Plátano de Canarias kilo"`): their kilogram is
    the unit of the price, not a pack, unless nothing else on sale says what the usual pack is.
    """
    if usual is not None:
        return usual
    if item.unit is not Unit.UD or measure not in (BaseUnit.KG.value, BaseUnit.L.value):
        return None
    weighed = {
        row["product_id"]: (
            product.net_quantity,
            sold_by_the_kilo(row["name"], row.get("packaging")),
        )
        for row, product in rows
        if product.base_unit.value == measure
    }
    packed = [size for size, loose in weighed.values() if not loose]
    sizes = sorted(packed or [size for size, _ in weighed.values()])
    if not sizes:
        return None
    # The lower median is one of the sizes actually on sale when the count is even.
    middle, small = sizes[(len(sizes) - 1) // 2], sizes[(len(sizes) - 1) // 4]
    # A shelf of whole legs and of sliced packs: a bare line is the pack, not the leg.
    whole = sizes[-1] >= _LEG_TIMES * small and middle >= 2 * small
    return small if whole or middle > _WHOLE_PIECE_TIMES * small else middle


_SUGAR_CLAIMS = frozenset({"sin_azucar", "sin_azucar_anadido"})
_CHECKED_CLAIMS = _SUGAR_CLAIMS | {"sin_gluten", "sin_lactosa"}
_EXCLUDE_IN_LINE = re.compile(
    r"\b(?:(?:mirar\s+)?(?:(?:que|q)\s+)?no\s+(?:lleve|lleva|llevar|tenga|contenga|contiene)"
    r"|sin(?:\s+nada\s+de)?)\s+(gluten|lactosa)(?:\s+ni\s+(gluten|lactosa))?\b",
    re.IGNORECASE,
)


def _label_request(text: str) -> str:
    """Search the shelf with the wording on labels, keeping the original line for display."""
    return _EXCLUDE_IN_LINE.sub(
        lambda m: " ".join(f"sin {name.lower()}" for name in m.groups() if name), text
    )


def _line_claims(text: str, variants: tuple[str, ...] | None = None) -> frozenset[str]:
    """The chain declarations explicitly requested by the shopper."""
    saved = frozenset(variants or ()) & _CHECKED_CLAIMS
    found = _CHECKED_CLAIMS.intersection(extract_dietary_tags(_label_request(text)))
    if found & _SUGAR_CLAIMS:
        saved -= _SUGAR_CLAIMS
    return saved | found


def _declares(row: Mapping[str, Any], claims: frozenset[str]) -> bool:
    return claims.issubset(extract_dietary_tags(row["name"], row.get("packaging")))


def _requested_variants(item: Item) -> frozenset[str]:
    """The variant keys of the line: explicit ones, or the variants its text names."""
    if item.variants is not None:
        requested = frozenset(item.variants)
    else:
        line_words = words(item.text)
        if line_words[-1:] == (_WITHOUT,) and any(same_word(w, "cerveza") for w in line_words):
            # «Una cerveza sin» is said of the alcohol.
            line_words = (*line_words, "alcohol")
        requested = frozenset(
            term.key for term in _variant_terms() if _contains_any(line_words, term.forms)
        )
    # Long forms include the short form. Older saved lines can also carry the old, shared key.
    return (requested - _CHECKED_CLAIMS) | _line_claims(item.text, item.variants)


_FRESH = "fresco"
_FROZEN = "congelado"


def _with_variant_names(
    rows: Sequence[Mapping[str, Any]], requested: Sequence[str]
) -> list[Mapping[str, Any]]:
    """Keep the products matching every non-canonical variant named in the line, when sold.

    "pasta integral" keeps the wholemeal pasta; a variant no product carries ("huevos eco")
    filters nothing. Fish or meat of the fresh departments is fresh whether its name says so
    or not, so «atún fresco» does not leave out «Lomo de atún», and what a shop keeps in its
    frozen aisle is frozen.
    """
    terms = _term_by_key()
    kept = list(rows)
    for key in sorted(requested):
        forms = terms[key].forms
        matching = [
            row
            for row in kept
            if (key == _FRESH and row.get("fresh"))
            or (key == _FROZEN and row.get("frozen"))
            or _contains_any(words(row["name"]), forms)
        ]
        kept = matching or kept
    return kept


#: A line word after it asks for the product without that thing ("pan de molde sin corteza").
_WITHOUT = "sin"
#: The same word after it names the opposite product ("pan de molde con corteza").
_WITH = "con"


#: Said first, they are the aisle and not the product: «carne hamburguesa», «pescado merluza».
_AISLE_WORDS = frozenset({"carne", "pescado", "marisco", "fruta", "verdura", "bebida", "comida"})


def _content_words(
    item: Item, category: CategoryInfo, brands: Brands
) -> tuple[tuple[str, ...], ...]:
    """What the line says beyond its category, its variants and its brand, as word forms.

    Short words, numbers, units, connectors and the words already handled by the category
    name, the variant filter or the brand filter cannot narrow the products of the category.
    A word after «sin» is kept with it ("sin corteza"): alone it would also pick «con corteza».
    """
    return _extra_words(item, _category_words(category, item.text), brands)


def _extra_words(
    item: Item, category_words: tuple[str, ...], brands: Brands
) -> tuple[tuple[str, ...], ...]:
    excluded = set(category_words)
    if requested_diaper_size(item.category_key, item.text):
        # A T4+ label already says "talla 4+". The word need not appear twice.
        excluded.add("talla")
    if _banana_kind(item):
        # The cooking use and origin have already been checked on the label.
        excluded.update(_COOKING_FRUIT | _CANARY_ORIGIN | {"banana", "bananas"})
    excluded.update(R.CONNECTORS)
    excluded.update(R.NUMBER_WORDS)
    excluded.update(R.FRACTION_WORDS)
    excluded.update(term.form for term in R.UNITS)
    excluded.update(_line_words().adds_nothing.get(item.category_key or "", ()))
    line_words = words(item.text)
    for term in _variant_terms():
        for form in term.forms:
            # Only a variant the line asks for: «con sal» does not ask for «sin sal».
            if _contains_form(line_words, form):
                excluded.update(form)
    if item.brand:
        for brand_term in brands.terms(item.brand):
            excluded.update(words(brand_term))
    content: list[tuple[str, ...]] = []
    for index, word in enumerate(line_words):
        if word == _WITHOUT:
            continue
        if index == 0 and word in _AISLE_WORDS:
            continue
        if (len(word) < 3 and word not in _SHORT_WORDS) or any(char.isdigit() for char in word):
            continue
        if not any(char.isalpha() for char in word):
            continue
        if any(same_word(word, excluded_word) for excluded_word in excluded):
            continue
        negated = index > 0 and line_words[index - 1] == _WITHOUT
        content.append((_WITHOUT, word) if negated else (word,))
    return tuple(content)


@dataclass(frozen=True, slots=True)
class PhotoCandidate:
    name: str
    image_url: str
    pieces: int | None
    base_unit: str
    pack_quantity: Decimal | None


def draft_photo(
    item: Item,
    category_name: str,
    brands: Brands,
    candidates: Sequence[PhotoCandidate],
    default: str | None,
) -> str | None:
    """Illustrate a list before choosing stores, without picturing a different request.

    The list has no chosen product yet. Keep the usual illustration for a bare
    category. For an explicit brand or variety, require evidence in the photo's
    own label. Unlike the optimizer, an illustration need not relax a constraint.
    """
    item = _milk_request(_origin_request(item))
    brand = brands.terms(item.brand) if item.brand else None
    tokens = words(item.text)
    pack = retail_format(tokens)
    description = item
    if pack:
        description = replace(item, text=" ".join(tokens[i] for i in pack.product))
    extra = _extra_words(description, words(category_name), brands)
    named = _term_by_key()
    variants = [named[key].forms for key in _requested_variants(item)]
    numbers = _numbers_said(description)
    size_label = requested_diaper_size(item.category_key, item.text)
    kind = _banana_kind(item)
    if not (brand or extra or variants or numbers or pack or size_label or kind):
        return default
    for candidate in candidates:
        if kind and not _matches_banana(candidate.name, kind):
            continue
        if size_label and diaper_size(candidate.name) != size_label:
            continue
        if pack:
            if candidate.pieces != pack.pieces:
                continue
            if pack.each is not None:
                unit, factor = UNIT_TO_BASE[Unit(pack.unit)]
                if candidate.base_unit != unit.value:
                    continue
                if candidate.pack_quantity != pack.pieces * pack.each * factor:
                    continue
        if brand and not matches_brand(candidate.name, brand):
            continue
        label = words(candidate.name)
        if not all(_contains_any(label, forms) for forms in numbers):
            continue
        if not all(_contains_any(label, forms) for forms in variants):
            continue
        if all(
            _contains_form(label, form)
            and (form[0] == _WITHOUT or not _contains_form(label, (_WITHOUT, *form)))
            for form in extra
        ):
            return candidate.image_url
    return None


#: Words before a number that make it a size or a stage: «pañales talla 5», «leche fase 2».
_SIZE_WORDS = {
    "talla": ("talla", "t"),
    "t": ("talla", "t"),
    "fase": ("fase", "etapa"),
    "etapa": ("etapa", "fase"),
    "numero": ("numero", "n"),
}
#: Units that say what a thing is and not how much of it: a 24 cm pan, a 9 V battery.
_TRAIT_UNITS = {"cm": ("cm",), "v": ("v",), "w": ("w",), "%": ("",)}
_CAPACITY = {"l": ("l", "litros", "litro"), "litros": ("litros", "l"), "litro": ("litro", "l")}
#: Two-letter words that name a size; any other is noise.
_SHORT_WORDS = frozenset({"aa", "xl"})


def _numbers_said(item: Item) -> tuple[tuple[tuple[str, ...], ...], ...]:
    """The numbers of the line that say which product it wants, each as alternative forms.

    «Pañales talla 5», «sartén 24 cm», «pila CR2032», «chocolate negro 85 %» or «bolsas de basura
    30 litros»; the amount to buy is not one of them.
    """
    tokens = tokenize(item.text)
    found: list[tuple[tuple[str, ...], ...]] = []
    for index, token in enumerate(tokens):
        if token.kind != "num" or index == 0:
            continue
        before = tokens[index - 1].key
        after = tokens[index + 1].key if index + 1 < len(tokens) else ""
        if before in _SIZE_WORDS:
            found.append(tuple((word, token.key) for word in _SIZE_WORDS[before]))
        elif after in _TRAIT_UNITS:
            units = _TRAIT_UNITS[after]
            found.append(tuple((token.key, unit) if unit else (token.key,) for unit in units))
        elif after in _CAPACITY and item.unit is Unit.UD:
            found.append(tuple((token.key, unit) for unit in _CAPACITY[after]))
        elif after == "" and token.key.isdigit() and int(token.key) > MOST_COUNTED:
            found.append(((token.key,),))
    return tuple(found)


def _with_numbers(
    rows: Sequence[Mapping[str, Any]], numbers: Sequence[tuple[tuple[str, ...], ...]]
) -> list[Mapping[str, Any]]:
    """Keep the products that say the numbers of the line, when any does."""
    kept = list(rows)
    for forms in numbers:
        kept = [row for row in kept if _contains_any(words(row["name"]), forms)] or kept
    return kept


def _with_line_words(
    rows: Sequence[Mapping[str, Any]],
    content_words: Sequence[tuple[str, ...]],
    brands: Brands,
    synonyms: Sequence[tuple[tuple[str, ...], ...]] = (),
) -> list[Mapping[str, Any]]:
    """Keep the products whose name contains a line word, when only some of them do.

    A word no product or every product names narrows nothing, so a line never loses its
    candidates to a word that is not on the shelf ("yogur grande"). The words of a product's
    brand are not on the shelf either: «Casa Grande de Xanceda» says nothing about the size.
    A line asking for a product without something ("sin corteza") that no product states
    still leaves out the ones that state they have it ("con corteza"). A line word that is a
    form of a characteristic value also finds the products named with its other forms:
    «trozos» finds «taquitos».
    """
    if not content_words:
        return list(rows)
    described: dict[str, tuple[str, ...]] = {}

    def description(name: str) -> tuple[str, ...]:
        if name not in described:
            brand = brands.brand_for(name)
            brand_words = set(words(brand)) if brand else set()
            described[name] = tuple(word for word in words(name) if word not in brand_words)
        return described[name]

    def says(name: str, forms: Sequence[tuple[str, ...]]) -> bool:
        said = description(name)
        return any(
            _contains_form(said, form)
            and (form[0] == _WITHOUT or not _contains_form(said, (_WITHOUT, *form)))
            for form in forms
        )

    asked = [
        (*_with_synonyms(form, synonyms), *(_said_otherwise(form[0]) if len(form) == 1 else ()))
        for form in content_words
    ]
    if len(asked) > 1:
        # The products that say it all, before a first word leaves them out: «la vaca que ríe»
        # is not any cheese of cow.
        # The brand counts here: «La Vaca que ríe» is all of it.
        whole = [
            row
            for row in rows
            if all(
                any(_contains_form(words(row["name"]), form) for form in forms) for forms in asked
            )
        ]
        if whole:
            return whole
    kept = list(rows)
    for form, alternatives in zip(content_words, asked, strict=True):
        matching = [row for row in kept if says(row["name"], alternatives)]
        if not matching and form[0] == _WITHOUT:
            opposite = (_WITH, *form[1:])
            matching = [
                row for row in kept if not _contains_form(description(row["name"]), opposite)
            ]
        if matching and len(matching) < len(kept):
            kept = matching
    return kept


def _with_synonyms(
    form: tuple[str, ...], synonyms: Sequence[tuple[tuple[str, ...], ...]]
) -> tuple[tuple[str, ...], ...]:
    """The form and the other forms of every value it is a form of, plural tolerated.

    A form with «sin» stays alone: what a product lacks is not named by its synonyms.
    """
    if not form or form[0] == _WITHOUT:
        return (form,)
    found = [form]
    for value_forms in synonyms:
        if any(_same_form(other, form) for other in value_forms):
            found.extend(other for other in value_forms if other not in found)
    return tuple(found)


def _same_form(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    """Whether two forms are the same words, plural and gender tolerated."""
    return len(first) == len(second) and all(
        same_word(a, b) for a, b in zip(first, second, strict=True)
    )


#: Prefix of the token a unit split adds to a card's variant key ("formato:peso",
#: "formato:volumen", "formato:unidades"): how the product is measured, not a variant of it.
FORMAT_MARKER = "formato:"


def _ordinary_shelf(rows: Sequence[Mapping[str, Any]], plain_ids: set[int]) -> bool:
    """Whether the plain canonicals are the ordinary product of the shelf a bare line sees.

    They are when they hold at least as many products as any single canonical with a variant.
    In a leaf where nearly everything carries one (petit suisse comes in flavours, apples in
    varieties), the few plain products are not what a shopper means by the bare name, and
    taking only them would make the line pay for one odd product, or leave out every chain
    that does not sell it: the line then takes the whole shelf. Counting products, not
    canonicals, keeps a leaf's many small variants from outvoting its main product. Where every
    product is its own variant (lip balms) none is large, so the plain ones must also be sold by
    most of the chains selling the shelf.
    """
    if not plain_ids:
        return False
    products = {row["product_id"]: row["canonical_id"] for row in rows}
    per_canonical: dict[int, int] = {}
    for canonical_id in products.values():
        per_canonical[canonical_id] = per_canonical.get(canonical_id, 0) + 1
    plain = sum(n for canonical_id, n in per_canonical.items() if canonical_id in plain_ids)
    largest_variant = max(
        (n for canonical_id, n in per_canonical.items() if canonical_id not in plain_ids),
        default=0,
    )
    if plain < largest_variant:
        return False
    chains = {row["chain_id"] for row in rows}
    with_plain = {row["chain_id"] for row in rows if row["canonical_id"] in plain_ids}
    return 5 * len(with_plain) >= 3 * len(chains)


def _measured(
    rows: Sequence[Mapping[str, Any]], category_unit: str | None
) -> Sequence[Mapping[str, Any]]:
    """The rows that say what a shelf sells: those with a weight or volume where it goes by one.

    A product taken as one package because its chain states no size («Atún entero fresco») cannot
    be compared by the kilo, so on such a shelf it does not decide what the ordinary product is.
    A shelf where nothing states a measure keeps every row.
    """
    if category_unit not in ("kg", "l"):
        return rows
    return [row for row in rows if row["base_unit"] in ("kg", "l")] or rows


def _held_no_plain(
    groups: Mapping[int, frozenset[str]],
    ordinary: Mapping[int, bool | None],
    held: frozenset[int],
) -> bool:
    """Whether a consolidated leaf held canonicals and none was plain by its own verdict.

    On such a leaf every product carried what its name says (every breast on «Pechuga de
    pollo», every instant coffee on «Café soluble»), so its line took the whole shelf. Counting
    the name's values as plain (decision 0036) would now narrow it to the few with nothing
    else; the line keeps taking everything it meant instead, as it did on the leaf.
    """
    own = [canonical_id for canonical_id in groups if canonical_id in held]
    return bool(own) and not any(
        _plain_canonical(groups[canonical_id], ordinary.get(canonical_id)) for canonical_id in own
    )


def _keeps_plain(
    rows: Sequence[Mapping[str, Any]], plain_ids: set[int], held: frozenset[int]
) -> bool:
    """Whether a bare line keeps to its plain canonicals instead of the whole shelf.

    A consolidated leaf's line (decision 0036) sees its whole article type, where the variants
    of other leaves can outnumber its own plain products («queso rallado» among every grated
    cheese, mozzarella and pecorino included). The leaf it came from still decides, with the
    canonicals it `held`, as it did before; the type then supplies every plain canonical that
    carries its values, or all of them when the leaf took its whole shelf.
    """
    if held:
        own = [row for row in rows if row["canonical_id"] in held]
        if own:
            return _ordinary_shelf(own, plain_ids & held)
    return _ordinary_shelf(rows, plain_ids)


def _without_other_equivalences(
    rows: Sequence[Mapping[str, Any]],
    groups: Mapping[int, frozenset[str]],
    held: frozenset[int] = frozenset(),
) -> list[Mapping[str, Any]]:
    """The rows a bare line takes, without the products of a minority equivalence.

    A variant that changes what the product is (sin lactosa, descafeinado, integral, en
    tomate), stated in the canonical's key or in its name, keeps its products out of a line
    that did not ask for it, even under a canonical keyed as plain ("Atún en salsa de tomate").
    It distinguishes only when it is a minority of the shelf: cocoa powder is mostly sugar-free
    and tiger-nut milk lactose-free, and there it is what the product is. On a consolidated leaf
    (decision 0036) the shelf is what the leaf `held`: protein yogurt is mostly sugar-free, and
    the type's other canonicals do not make that a minority.
    """
    marks: dict[int, frozenset[str]] = {}
    products: dict[int, frozenset[str]] = {}
    for row in rows:
        canonical_id = row["canonical_id"]
        if canonical_id not in marks:
            marks[canonical_id] = _equivalence_marks(
                groups.get(canonical_id, frozenset()), row.get("canonical_name")
            )
        products.setdefault(row["product_id"], marks[canonical_id])
    own = {row["product_id"] for row in rows if row["canonical_id"] in held}
    shelf = [keys for product_id, keys in products.items() if not own or product_id in own]
    counts: dict[str, int] = {}
    for keys in shelf:
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
    minority = {key for key, n in counts.items() if 2 * n < len(shelf)}
    if not minority:
        return list(rows)
    kept = [row for row in rows if not marks[row["canonical_id"]] & minority]
    return kept or list(rows)


@lru_cache(maxsize=65_536)
def _equivalence_marks(keys: frozenset[str], canonical_name: str | None) -> frozenset[str]:
    """The variants changing equivalence that a canonical carries in its key or states in its
    name (canonical names are curated, unlike chain product names, where "sin gluten" is often
    only a label)."""
    terms = _term_by_key()
    marks = {
        key
        for key in keys
        if (term := terms.get(key)) is not None and term.canonical and not term.plain
    }
    if canonical_name:
        name_words = words(canonical_name)
        marks.update(
            term.key
            for term in _variant_terms()
            if term.canonical and not term.plain and _contains_any(name_words, term.forms)
        )
    return frozenset(marks)


#: Parts of a compound name that are the same article under two names.
_SAME_ARTICLE = tuple(
    frozenset(pair)
    for pair in (
        ("batata", "boniato"),
        ("clementina", "mandarina"),
        ("confitura", "mermelada"),
        ("col", "repollo"),
        ("cognac", "conac"),
        ("desmaquillador", "desmaquillante"),
    )
)


def _part_named(category_name: str, text: str) -> tuple[str, ...]:
    """The part a line names of a category that sells several things («Limón y lima»).

    Its words, or none when the category is one thing, the line names no whole part or it names
    them all: «lima» is limes, and «vendas y gasas» is either.
    """
    if "(" in category_name:
        return ()
    parts = [
        tuple(word for word in words(part) if word not in _LINK_WORDS)
        for part in re.split(r",| [ye] ", category_name.lower())
    ]
    parts = [part for part in parts if part]
    line_words = words(text)

    def in_line(word: str) -> bool:
        return any(same_word(word, other) for other in line_words)

    named = [part for part in parts if all(in_line(word) for word in part)]
    touched = [part for part in parts if any(in_line(word) for word in part)]
    if len(parts) < 2 or len(named) != 1 or len(touched) != 1:
        return ()
    return named[0]


def _of_the_part_named(
    rows: Sequence[Mapping[str, Any]], category: CategoryInfo, text: str
) -> list[Mapping[str, Any]]:
    """Keep what the line named of a category that sells several things.

    «Porras» on the shelf of churros and porras buys no churros. When no product of the shelf is
    of the part named by a single word, the line finds nothing: a lemon is not a dear lime, nor
    ammonia a cheap hydrochloric acid.
    """
    named = _part_named(category.name, text)
    if not named:
        return list(rows)
    same = next((pair for pair in _SAME_ARTICLE if set(named) & pair), frozenset(named))
    wanted = [(word,) for word in same] if len(named) == 1 else [(word,) for word in named]

    def is_named(row: Mapping[str, Any]) -> bool:
        said = words(f"{row['name']} {row.get('canonical_name') or ''}")
        found = (_contains_form(said, form) for form in wanted)
        return any(found) if len(named) == 1 else all(found)

    kept = [row for row in rows if is_named(row)]
    return kept if kept or len(named) == 1 else list(rows)


def _category_words(category: CategoryInfo, text: str) -> tuple[str, ...]:
    """The words of the category's name that a line repeats instead of asking for something.

    A line that names none of its category's words was written for a category above it and
    refined to this one («Embutido» to «Jamón cocido»): the words of the names above repeat
    that category too. A line naming the category itself keeps them as its own: «Turrón de
    chocolate» asks for chocolate, though its family is «Azúcar, chocolate y dulces».
    """
    own = words(category.name)
    line_words = words(text)
    if any(same_word(word, category_word) for word in line_words for category_word in own):
        return tuple(own)
    return tuple(own) + tuple(word for name in category.ancestor_names for word in words(name))


def _affirmed(line_words: Sequence[str], positions: frozenset[int]) -> frozenset[int]:
    """The positions, unless the line denies them: «sin sal» does not name the salted ones."""
    if any(at and at - 1 not in positions and line_words[at - 1] == _WITHOUT for at in positions):
        return frozenset()
    return positions


#: The value of a canonical whose verdict is not known: it has something nobody could settle.
_UNREAD = 0


def _named_values(
    text: str,
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
) -> tuple[frozenset[int], ...]:
    """The non-ordinary values the line itself names, as groups of alternatives.

    A value is named when one of its forms appears as whole words of the line («cocinar» in «nata
    d cocinar»), plurals included. A canonical with no known verdict has no values, and a value
    with no forms names nothing. Values named by the same words of the line are alternatives:
    «trozos» names a piece («trozo») and diced («tacos»), and either will do. Values named by
    different words are all asked for: «nata ligera para cocinar» wants light and for cooking.
    """
    line_words = words(text)
    covered: dict[int, frozenset[int]] = {}
    for unusual in unusual_by_canonical.values():
        for value_id in unusual or ():
            if value_id not in covered:
                covered[value_id] = _affirmed(
                    line_words, _form_positions(line_words, forms.get(value_id, ()))
                )
    groups: list[tuple[set[int], set[int]]] = []
    for value_id, positions in sorted(covered.items()):
        if not positions:
            continue
        values, spans = {value_id}, set(positions)
        apart = []
        for group_values, group_spans in groups:
            if group_spans & spans:
                values |= group_values
                spans |= group_spans
            else:
                apart.append((group_values, group_spans))
        groups = [*apart, (values, spans)]
    return tuple(frozenset(values) for values, spans in sorted(groups, key=lambda g: min(g[1])))


def _without_own_values(
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
    category_words: Sequence[str],
) -> dict[int, frozenset[int] | None]:
    """Each canonical's non-ordinary values, less those the category's own name says.

    A value with a form made only of the words of the category or of the categories above it
    («chorizo» on the chorizo shelf, «chocolate» filling on the chocolate shelf) is what the
    shelf sells, so a line repeating the category neither names it nor has to match it.
    """

    def own(form: tuple[str, ...]) -> bool:
        return bool(form) and all(
            any(same_word(word, category_word) for category_word in category_words) for word in form
        )

    # The canonicals of a category repeat the same few values: each one is read once.
    values = {value_id for unusual in unusual_by_canonical.values() for value_id in unusual or ()}
    own_ids = {
        value_id for value_id in values if any(own(form) for form in forms.get(value_id, ()))
    }
    return {
        canonical_id: None if unusual is None else unusual - own_ids
        for canonical_id, unusual in unusual_by_canonical.items()
    }


def _called(line: str, rows: Sequence[Mapping[str, Any]]) -> set[int]:
    """The canonicals whose name is the line itself, link words and plurals aside."""

    def said(name: str) -> list[str]:
        return [word for word in words(name) if word not in _LINK_WORDS]

    def within(some: Sequence[str], others: Sequence[str]) -> bool:
        return all(any(same_word(word, other) for other in others) for word in some)

    asked = said(line)
    names = {row["canonical_id"]: row.get("canonical_name") or "" for row in rows}
    return {
        canonical_id
        for canonical_id, name in names.items()
        if (own := said(name)) and within(own, asked) and within(asked, own)
    }


def _values_say(
    keys: Collection[str],
    named: Sequence[frozenset[int]],
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
) -> bool:
    """Whether the values that the line names stand for every variant it asks for."""
    terms = _term_by_key()
    said = tuple(form for group in named for value_id in group for form in forms.get(value_id, ()))
    return all(any(_contains_any(form, terms[key].forms) for form in said) for key in keys)


def _saying_the_named(
    text: str,
    rows: Sequence[Mapping[str, Any]],
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
    named: Sequence[frozenset[int]],
    forms: Mapping[int, tuple[tuple[str, ...], ...]],
) -> dict[int, frozenset[int] | None]:
    """The non-ordinary values, with the named ones that most products of a canonical write.

    «Molletes de pan» and «Lavavajillas todo en 1 en pastillas» are what «molletes» and
    «pastillas» ask for, though nobody has given those canonicals the value. One with no known
    verdict that says it carries something else as well, so it only counts where a chain has
    nothing closer.
    """
    known = dict(unusual_by_canonical)
    if not named:
        return known
    line_words = words(text)
    asked: dict[frozenset[int], tuple[tuple[str, ...], ...]] = {}
    for group in named:
        found = {form for value_id in group for form in forms.get(value_id, ())}
        found = {form for form in found if _contains_any(line_words, (form,))}
        # The whole of what it asks: «en aceite de oliva», and not any «en aceite».
        longest = max((len(form) for form in found), default=0)
        asked[group] = tuple(form for form in found if len(form) == longest)
    names: dict[int, list[tuple[str, ...]]] = {}
    for row in rows:
        names.setdefault(row["canonical_id"], []).append(words(row["name"]))
    for canonical_id, said in names.items():
        for group in named:
            unusual = known.get(canonical_id)
            if unusual is not None and unusual & group:
                continue
            says = [bool(_affirmed(name, _form_positions(name, asked[group]))) for name in said]
            if 2 * sum(says) > len(says):
                known[canonical_id] = group | {_UNREAD} if unusual is None else unusual | group
    return known


def _named_choice(
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
    named: Sequence[frozenset[int]],
) -> set[int]:
    """The canonicals a line naming some non-ordinary values takes, or none.

    They are the canonicals whose non-ordinary values are exactly named ones, one of each group
    of alternatives: a line saying «nata para cocinar» wants «Nata para cocinar», not «Nata
    ligera para cocinar», and «trozos de chorizo» takes a piece or diced. When no canonical is
    exact, the ones carrying a value of every group are the closest the shelf has. A canonical
    with no known verdict never counts.
    """
    if not named:
        return set()
    every = frozenset().union(*named)

    def carries_each(unusual: frozenset[int]) -> bool:
        return all(unusual & group for group in named)

    exact = {
        canonical_id
        for canonical_id, unusual in unusual_by_canonical.items()
        if unusual is not None and unusual <= every and carries_each(unusual)
    }
    if exact:
        return exact
    return {
        canonical_id
        for canonical_id, unusual in unusual_by_canonical.items()
        if unusual is not None and carries_each(unusual)
    }


def _least_unusual(
    rows: Sequence[Mapping[str, Any]],
    plain: Sequence[Mapping[str, Any]],
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
) -> list[Mapping[str, Any]]:
    """What the zones without a plain product have closest to one, marked `near`.

    The only courgette of a shop is a green one and its only plain ice cream a vanilla one: they
    are what the shop has for «calabacín» and «helado», though others sell it with no surname.
    """
    served = {row["zone_id"] for row in plain}
    left: dict[int, list[tuple[int, Mapping[str, Any]]]] = {}
    for row in rows:
        if row["zone_id"] not in served:
            unusual = unusual_by_canonical.get(row["canonical_id"])
            left.setdefault(row["zone_id"], []).append(
                (1 if unusual is None else len(unusual), row)
            )
    return [
        {**row, "near": ""}
        for found in left.values()
        for count, row in found
        if count == min(other for other, _ in found)
    ]


def _beside_the_particular(
    rows: Sequence[Mapping[str, Any]],
    plain: Sequence[Mapping[str, Any]],
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
) -> list[Mapping[str, Any]]:
    """What says a single thing more, in the zones whose only plain products are particular.

    The only plain chorizo of a shop is the wild boar one, and the pork ones say «extra» or «de
    León»: they are as close to «chorizo», and `_the_common_ones` then chooses among them all.
    """
    zones: dict[int, bool] = {}
    for row in plain:
        zones[row["zone_id"]] = zones.get(row["zone_id"], True) and bool(row.get("particular"))
    chosen = {id(row) for row in plain}
    return [
        {**row, "near": ""}
        for row in rows
        if zones.get(row["zone_id"])
        and id(row) not in chosen
        and not row.get("particular")
        and len(unusual_by_canonical.get(row["canonical_id"]) or ()) == 1
    ]


def _closest_elsewhere(
    rows: Sequence[Mapping[str, Any]],
    unusual_by_canonical: Mapping[int, frozenset[int] | None],
    named: Sequence[frozenset[int]],
    chosen: Collection[int],
) -> set[int]:
    """What the chains that sell none of the `chosen` canonicals have closest to the line.

    «Queso manchego» is the plain one where it is sold, and the cured one in the chain that only
    has that: of the canonicals carrying every named value, those with the fewest others.
    """
    served = {row["chain_id"] for row in rows if row["canonical_id"] in chosen}
    every = frozenset().union(*named)
    extra: dict[int, dict[int, int]] = {}
    for row in rows:
        unusual = unusual_by_canonical.get(row["canonical_id"])
        if row["chain_id"] in served or unusual is None:
            continue
        if all(unusual & group for group in named):
            extra.setdefault(row["chain_id"], {})[row["canonical_id"]] = len(unusual - every)
    return {
        canonical_id
        for found in extra.values()
        for canonical_id, count in found.items()
        if count == min(found.values())
    }


def _plain_canonical(keys: frozenset[str], ordinary: bool | None) -> bool:
    """Whether a line that requests no variant accepts the canonical.

    The characteristics of the canonical's family are the written criterion of what a bare line
    takes, so a known verdict decides whatever the variant key says: a canonical keyed as plain
    that is not ordinary is left out, and so is a `regroup:N:i` one that is. While a family has
    no schema the verdict is unknown and the variant key decides, as it always did.
    """
    if ordinary is not None:
        return ordinary
    return all(_is_plain(key) for key in keys)


def _is_plain(key: str) -> bool:
    """Whether a canonical variant key is accepted by a line that requests no variant.

    The format token of a unit split («formato:volumen») says how the product is measured,
    not what it is: the line's measure chooses among formats.
    """
    if key.startswith(FORMAT_MARKER):
        return True
    term = _term_by_key().get(key)
    return term is not None and term.plain


def _variant_keys(raw: str | None) -> frozenset[str]:
    """The variant keys stored in a canonical product, sorted and `|`-joined."""
    return frozenset(key for key in (raw or "").split("|") if key)


@lru_cache(maxsize=1)
def _variant_terms() -> tuple[VariantTerm, ...]:
    """Every general variant, read from the seed once per process."""
    data = json.loads(VARIANTS_FILE.read_text(encoding="utf-8"))
    return tuple(
        VariantTerm(
            key=variant["key"],
            forms=tuple(
                words(form)
                for form in variant.get("forms") or [variant.get("name", variant["key"])]
            ),
            canonical=bool(variant.get("canonical", False)),
            plain=bool(variant.get("plain", False)),
        )
        for variant in data.get("variants", [])
    )


@lru_cache(maxsize=1)
def _term_by_key() -> dict[str, VariantTerm]:
    return {term.key: term for term in _variant_terms()}


def variant_keys() -> frozenset[str]:
    """The keys of every shipped general variant, for request validation."""
    return frozenset(term.key for term in _variant_terms())


def _contains_any(haystack: tuple[str, ...], forms: Iterable[tuple[str, ...]]) -> bool:
    """True when any form appears as whole words of `haystack`, plural tolerated."""
    return any(_contains_form(haystack, form) for form in forms)


def _form_positions(haystack: tuple[str, ...], forms: Iterable[tuple[str, ...]]) -> frozenset[int]:
    """The positions of the words of `haystack` that any of the forms covers, plural tolerated."""
    covered: set[int] = set()
    for form in forms:
        if not form or len(form) > len(haystack):
            continue
        for start in range(len(haystack) - len(form) + 1):
            if all(same_word(haystack[start + offset], word) for offset, word in enumerate(form)):
                covered.update(range(start, start + len(form)))
    return frozenset(covered)


@lru_cache(maxsize=131_072)
def _contains_form(haystack: tuple[str, ...], form: tuple[str, ...]) -> bool:
    """True when `form` appears as a run of whole words of `haystack`."""
    if not form or len(form) > len(haystack):
        return False
    return any(
        all(same_word(haystack[start + offset], word) for offset, word in enumerate(form))
        for start in range(len(haystack) - len(form) + 1)
    )
