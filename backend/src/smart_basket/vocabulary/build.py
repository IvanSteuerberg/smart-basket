"""Build the preprocessor lexicon from the seeded catalog and export it as JSON.

The preprocessor stays pure: this module reads the database and the packaged general
variants, and hands the result over as an `InMemoryLexicon` (decision 0014).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor import (
    BrandTerm,
    GenericTerm,
    InMemoryLexicon,
    VariantTerm,
)
from smart_basket.preprocessor.text import fold
from smart_basket.seed import DEFAULT_DATA_DIR
from smart_basket.vocabulary.shelf_words import stem

#: General Spanish variants shipped with the seed; they are not personal vocabulary.
VARIANTS_FILE = DEFAULT_DATA_DIR / "variants_es.json"

#: Nothing linked: no canonical of another leaf listed under it (decision 0030) has a product on
#: sale. A leaf that offers only linked canonicals still has something to offer.
_NOTHING_LINKED = (
    "not exists (select 1 from category_closure cc "
    "            join canonical_category_link l on l.category_id = cc.descendant_id and l.accepted "
    "            join canonical_product cp on cp.id = l.canonical_id and cp.merged_into is null "
    "            join chain_product p on p.canonical_id = cp.id and p.is_active "
    "            where cc.ancestor_id = c.id)"
    # A leaf of an active consolidation (decision 0036) translates to its article type: what it
    # held, or had linked, and is on sale keeps its term while the families coexist.
    " and not exists (select 1 from category_consolidation k "
    "            join category_consolidation_canonical m on m.consolidation_id = k.id "
    "            join chain_product p on p.canonical_id = m.canonical_id and p.is_active "
    "            where k.undone_at is null and m.old_category_id = c.id)"
    " and not exists (select 1 from category_consolidation k "
    "            join category_consolidation_link m on m.consolidation_id = k.id and m.accepted "
    "            join chain_product p on p.canonical_id = m.canonical_id and p.is_active "
    "            where k.undone_at is null and m.category_id = c.id)"
)

#: Emptied: a regroup moved canonicals out of it, or one of its canonicals was merged into one
#: outside it, and no product on sale is left under it, its own or linked. A category that never
#: held a canonical is not emptied, and neither is one whose products are only off sale today.
_EMPTIED = (
    "(not c.is_vague "
    " and (exists (select 1 from canonical_regroup_canonical h "
    "              where h.old_category_id = c.id) "
    "      or exists (select 1 from category_closure cc "
    "                 join canonical_product gone on gone.category_id = cc.descendant_id "
    "                 join canonical_product target on target.id = gone.merged_into "
    "                 where cc.ancestor_id = c.id and not exists ("
    "                   select 1 from category_closure inside "
    "                   where inside.ancestor_id = c.id "
    "                     and inside.descendant_id = target.category_id))) "
    " and not exists (select 1 from category_closure cc "
    "                 join canonical_product cp on cp.category_id = cc.descendant_id "
    "                   and cp.merged_into is null "
    "                 join chain_product p on p.canonical_id = cp.id and p.is_active "
    f"                 where cc.ancestor_id = c.id) and {_NOTHING_LINKED})"
)

#: Never filled: a leaf the catalog agent proposed with no product on sale under it, its own or
#: linked. Most of the agent's leaves (I20) lost their canonicals to regroups and merges and
#: kept a long name («valja jamón gran reserva»), so their words sent a line where nothing is
#: found; without them the line lands on the leaf that sells it («Jamón serrano»). A vague node
#: offers its refinements and stays.
_NEVER_FILLED = (
    "(not c.is_vague "
    " and exists (select 1 from catalog_leaf_proposal lp "
    "         where lp.category_key = c.key and lp.status = 'applied') "
    " and not exists (select 1 from category_closure cc "
    "                 join canonical_product cp on cp.category_id = cc.descendant_id "
    "                   and cp.merged_into is null "
    "                 join chain_product p on p.canonical_id = cp.id and p.is_active "
    f"                 where cc.ancestor_id = c.id) and {_NOTHING_LINKED})"
)

_CATEGORIES_SQL = text(
    "select c.key, c.name, c.forms, c.base_unit, c.default_quantity, c.is_vague, "
    "  (select ancestor.key from category_closure cc "
    "   join category ancestor on ancestor.id = cc.ancestor_id "
    "   where cc.descendant_id = c.id order by cc.depth desc limit 1) as root_key, "
    f"  {_EMPTIED} as emptied, {_NEVER_FILLED} as never_filled "
    "from category c where cardinality(c.forms) > 0 order by c.key"
)

#: The article types of the consolidation (decision 0036) were born without forms, and only the
#: old leaves had words: 246 cocoa powders answered to nobody.
_WORDLESS_SQL = text(
    "select c.key, c.name, c.base_unit, c.default_quantity, "
    "  (select ancestor.key from category_closure cc "
    "   join category ancestor on ancestor.id = cc.ancestor_id "
    "   where cc.descendant_id = c.id order by cc.depth desc limit 1) as root_key "
    "from category c where cardinality(c.forms) = 0 and not c.exact_only and not c.is_vague "
    " and exists (select 1 from canonical_product cp "
    "             join chain_product p on p.canonical_id = cp.id and p.is_active "
    "             where cp.category_id = c.id and cp.merged_into is null) "
    "order by c.key"
)

#: Shapes and measures that name no article on their own: «crema» or «plato» is a question.
_SHAPES = frozenset(
    {
        "aroma",
        "bebida",
        "blonda",
        "bocadito",
        "bollo",
        "brocheta",
        "cabeza",
        "cana",
        "cepillo",
        "chapela",
        "cigarrillo",
        "copa",
        "crema",
        "cuchara",
        "cuchillo",
        "delicia",
        "lazo",
        "maca",
        "masa",
        "molde",
        "muslo",
        "pano",
        "pastelito",
        "plato",
        "postre",
        "preparado",
        "proteina",
        "rollo",
        "tarta",
        "teja",
        "tinta",
        "torta",
        "trenza",
    }
)
#: No name of an article ends in one of these.
_CUT_AT = frozenset({"con", "y", "de", "en", "a", "para", "al", "del", "sabor"})
#: What the aisle in a type's name adds to its line: «Maíz (conservas)» is the corn in a tin.
_AISLE = re.compile(r"^(?P<what>.+?) \((?P<aisle>[^)]+)\)$")
_AISLE_FORMS = {
    "conservas": (
        "{} en conserva",
        "{} en lata",
        "{} en bote",
        "lata de {}",
        "bote de {}",
        "tarro de {}",
        "conserva de {}",
    ),
    "congelados": ("{} congelado", "{} congelada", "{} ultracongelado"),
    "pescado congelado": ("{} congelado", "{} congelada", "{} ultracongelado"),
}

_HIDDEN_SQL = text(f"select c.id from category c where {_EMPTIED} or {_NEVER_FILLED}")

_BRANDS_SQL = text(
    "select id, name, is_private_label, aliases, implies_category, match_name "
    "from brand order by name, id"
)


#: The products under a category, vague options included. A canonical an active consolidation
#: moved weighs where it was (decision 0036): the old leaf keeps resolving its lines, and the type
#: it went to does not take over the lines of other families' leaves by gathering many.
_WEIGHT_SQL = text(
    """
    with moved as (
        select m.canonical_id, m.old_category_id
        from category_consolidation_canonical m
        join category_consolidation k on k.id = m.consolidation_id and k.undone_at is null
        where m.old_category_id <> m.new_category_id
    ),
    placed as (
        select coalesce(mv.old_category_id, cp.category_id) as category_id, count(*) as products
        from canonical_product cp
        join chain_product p on p.canonical_id = cp.id and p.is_active
        left join moved mv on mv.canonical_id = cp.id
        where cp.merged_into is null
        group by 1
    ),
    roots as (
        select c.key, c.id as root_id from category c where c.key = any(:keys)
        union
        select c.key, o.id from category c join category o on o.key = any(c.options)
        where c.key = any(:keys) and c.is_vague
    )
    select r.key, sum(pl.products) as products
    from roots r
    join category_closure cc on cc.ancestor_id = r.root_id
    join placed pl on pl.category_id = cc.descendant_id
    group by r.key
    """
)


#: The article types on sale, with their size, and what each old leaf may already buy: the type
#: it was consolidated into and those of the refinements it offers.
_TYPES_SQL = text(
    "select c.id, c.key, c.name, count(*) as products from category c "
    "join canonical_product cp on cp.category_id = c.id and cp.merged_into is null "
    "join chain_product p on p.canonical_id = cp.id and p.is_active "
    "where not c.is_vague and not c.exact_only "
    "group by c.id having count(*) >= :least order by count(*) desc, c.key"
)
_REACH_SQL = text(
    "with moved as ("
    "  select gl.old_category_id, gl.new_category_id from category_consolidation_leaf gl "
    "  join category_consolidation gk on gk.id = gl.consolidation_id and gk.undone_at is null) "
    "select c.key, m.new_category_id as type_id, true as itself from category c "
    "join moved m on m.old_category_id = c.id "
    "union select c.key, coalesce(m.new_category_id, o.id), false from category c "
    "join category o on o.key = any(c.options) left join moved m on m.old_category_id = o.id "
    "union select a.key, coalesce(m.new_category_id, d.id), false from category a "
    "join category_closure cc on cc.ancestor_id = a.id and cc.depth > 0 "
    "join category d on d.id = cc.descendant_id "
    "left join moved m on m.old_category_id = d.id where cardinality(a.forms) > 0"
)
#: Products an article type needs on sale to take its name from the shelf that had it.
_LEAST_ON_SALE = 5


def build_lexicon(session: Session) -> InMemoryLexicon:
    """One generic term per seeded category with forms, plus brands and general variants.

    A category a regroup or a merge emptied gives no term: what it held lives elsewhere and
    nothing is on sale under it, so its words would send the line where nothing is found for
    certain. Without the term the line matches a shorter known word or stays unresolved for
    the interpreter. A seeded category that never held a canonical keeps its term, so a
    catalog not yet ingested still has its whole lexicon, and so does one whose products are
    only off sale today. A leaf the catalog agent proposed gives no term while nothing is on
    sale under it: it is not part of the seed, and its words are the plural or the long name
    of a leaf that sells the product.
    """
    rows = [
        row for row in session.execute(_CATEGORIES_SQL) if not row.emptied and not row.never_filled
    ]
    moved = _words_of_their_own(session, rows)
    names: dict[str, list[str]] = {}
    for lent in moved.values():
        if not lent.keepers:
            names.setdefault(lent.key, []).append(lent.name)
    rows = [
        SimpleNamespace(**{**row._mapping, "forms": _forms_after(row, moved, names)})
        for row in rows
    ]
    owners = _form_owners(session, rows)
    taken = {_form_key(form) for row in rows for form in row.forms}
    generic = [
        GenericTerm(
            key=row.key,
            name=row.name,
            forms=forms,
            base_unit=row.base_unit,
            default_quantity=row.default_quantity,
            canonical_id=None,
            category=row.root_key,
            vague=row.is_vague,
        )
        for row in rows
        if (
            forms := tuple(
                form for form in row.forms if row.key in owners.get(_form_key(form), {row.key})
            )
        )
    ]
    for row in session.execute(_WORDLESS_SQL):
        forms = tuple(form for form in type_forms(row.name) if _form_key(form) not in taken)
        if forms:
            generic.append(
                GenericTerm(
                    key=row.key,
                    name=row.name,
                    forms=forms,
                    base_unit=row.base_unit,
                    default_quantity=row.default_quantity,
                    canonical_id=None,
                    category=row.root_key,
                    vague=False,
                )
            )
    brands = [
        BrandTerm(
            name=row.name,
            aliases=_brand_aliases(row.name, row.aliases, row.match_name),
            is_private_label=row.is_private_label,
            brand_id=row.id,
            implies=row.implies_category,
        )
        for row in session.execute(_BRANDS_SQL)
    ]
    return InMemoryLexicon(generic, brands, _load_variants())


def type_forms(name: str) -> tuple[str, ...]:
    """The words an article type without forms answers to, out of its own name.

    «Cacao en polvo» is its form; «Maíz (conservas)» answers to «maíz en lata» and «bote de
    maíz» and leaves the bare word to the fresh corn; a mere shape («Crema») answers to nothing.
    """
    found = _AISLE.match(name)
    if found is not None:
        what = found["what"].lower()
        return tuple(form.format(what) for form in _AISLE_FORMS.get(found["aisle"].lower(), ()))
    return () if fold(name) in _SHAPES else (name.lower(),)


def hidden_category_ids(session: Session) -> frozenset[int]:
    """Categories with nothing to offer: emptied by a regroup or a merge, or never filled.

    The same rules `build_lexicon` applies to its terms, for every category with forms or not:
    the category search leaves them out, so «atún en lata» no longer offers a leaf whose tuna
    a regroup moved to «Atún».
    """
    return frozenset(session.execute(_HIDDEN_SQL).scalars())


def _form_owners(session: Session, rows: Sequence[Any]) -> dict[str, set[str]]:
    """For every form two or more categories claim, the one whose products it should reach.

    The catalog agent added thousands of leaves (I20), and some repeat a seeded form: «queso»
    on the vague node «Quesos» and on a leaf «Queso» with three canonicals, «desatascador» on
    an empty seeded leaf and on the leaf that holds the products. A shopping line then landed on
    whichever the matcher met first. The form stays with the category with the most active
    products under it (a vague node counts its refinements too); a tie keeps every claimant.
    Forms are compared as the preprocessor reads them, so «azafran» and «azafrán» are one.
    """
    claims: dict[str, set[str]] = {}
    for row in rows:
        for form in row.forms:
            claims.setdefault(_form_key(form), set()).add(row.key)
    shared = {form: keys for form, keys in claims.items() if len(keys) > 1}
    if not shared:
        return {}
    keys = sorted({key for keys in shared.values() for key in keys})
    weight = {row.key: row.products for row in session.execute(_WEIGHT_SQL, {"keys": keys})}
    owners: dict[str, set[str]] = {}
    for form, claimants in shared.items():
        best = max(weight.get(key, 0) for key in claimants)
        owners[form] = {key for key in claimants if weight.get(key, 0) == best}
    return owners


@dataclass(frozen=True, slots=True)
class _Lent:
    """A word an article type claims: its type, and the shelves that keep it on purpose."""

    key: str
    name: str
    keepers: frozenset[str]


def _words_of_their_own(session: Session, rows: Sequence[Any]) -> dict[str, _Lent]:
    """The words an old shelf lends to an article that has its own type today.

    By word, without plurals: the shelves that had it lose it and the type answers to its name.
    «Polvorones» was a word of «Turrones, polvorones y mazapanes» and bought the cheapest nougat,
    and «clavo» one of «Otras especias» and bought turmeric. A shelf that already buys from the
    type keeps the word: «jamón» on the leaf of the serrano is a choice.
    """
    types: dict[str, Any] = {}
    for row in session.execute(_TYPES_SQL, {"least": _LEAST_ON_SALE}):
        if fold(row.name) not in _SHAPES:
            types.setdefault(_singular(row.name), row)
    reach: dict[str, set[int]] = {}
    # A shelf of several things gives each its own word even when it offers them as refinements.
    several = {row.key for row in rows if re.search(r",| y ", row.name)}
    for row in session.execute(_REACH_SQL):
        if row.key in several and not row.itself:
            continue
        reach.setdefault(row.key, set()).add(row.type_id)
    asked: set[str] = set()
    keepers: dict[str, set[str]] = {}
    for row in rows:
        for form in row.forms:
            word = _singular(form)
            found = types.get(word)
            if found is None:
                continue
            if row.key == found.key:
                keepers.setdefault(word, set())
            elif _singular(row.name) == word or found.id in reach.get(row.key, ()):
                keepers.setdefault(word, set()).add(row.key)
            else:
                asked.add(word)
    return {
        word: _Lent(types[word].key, types[word].name.lower(), frozenset(keepers.get(word, ())))
        for word in asked
    }


def _forms_after(
    row: Any, moved: Mapping[str, _Lent], names: Mapping[str, Sequence[str]]
) -> list[str]:
    """The forms of a category without the words it lent, with its own name if it gets it back."""
    forms = []
    for form in row.forms:
        # A name cut in the middle («yogur de fresa con») is the plain one without its link.
        if form.rsplit(" ", 1)[-1] in _CUT_AT:
            continue
        lent = moved.get(_singular(form))
        if lent is None or row.key == lent.key or row.key in lent.keepers:
            forms.append(form)
    return forms + [name for name in names.get(row.key, ()) if name not in forms]


def _singular(form: str) -> str:
    """A form without the plural of its words, to tell «polvorones» is the type «Polvorón»."""
    return " ".join(stem(word) for word in fold(form).split())


def _form_key(form: str) -> str:
    return " ".join(fold(form).split())


def _brand_aliases(name: str, aliases: list[str] | None, match_name: bool) -> tuple[str, ...]:
    """The matchable spellings: the lowercased name unless it must not be matched, plus the
    explicit aliases, without duplicates."""
    values = [name.strip().lower()] if match_name else []
    values.extend(alias.strip().lower() for alias in (aliases or []))
    unique: list[str] = []
    for value in values:
        if value and value not in unique:
            unique.append(value)
    return tuple(unique)


def variant_terms() -> list[VariantTerm]:
    """The packaged general variants alone, for callers that only name variants (no database)."""
    return _load_variants()


def _load_variants(path: Path = VARIANTS_FILE) -> list[VariantTerm]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        VariantTerm(
            key=variant["key"],
            name=variant.get("name", variant["key"]),
            forms=tuple(variant.get("forms", [variant.get("name", variant["key"])])),
            canonical=variant.get("canonical", False),
        )
        for variant in data.get("variants", [])
    ]


def export_lexicon(lexicon: InMemoryLexicon, path: str | Path) -> None:
    """Write the lexicon in the JSON format `InMemoryLexicon.from_json` reads."""
    data: dict[str, list[dict[str, Any]]] = {
        "generic": [_generic_entry(g) for g in lexicon.generic_terms()],
        "brands": [_brand_entry(b) for b in lexicon.brands()],
        "variants": [_variant_entry(v) for v in lexicon.variants()],
    }
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _generic_entry(term: GenericTerm) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "key": term.key,
        "name": term.name,
        "forms": list(term.forms),
        "vague": term.vague,
    }
    if term.base_unit is not None:
        entry["base_unit"] = term.base_unit
    if term.default_quantity is not None:
        entry["default_quantity"] = _json_number(term.default_quantity)
    if term.category is not None:
        entry["category"] = term.category
    if term.canonical_id is not None:
        entry["canonical_id"] = term.canonical_id
    return entry


def _brand_entry(brand: BrandTerm) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": brand.name,
        "aliases": list(brand.aliases),
        "is_private_label": brand.is_private_label,
    }
    if brand.brand_id is not None:
        entry["brand_id"] = brand.brand_id
    if brand.implies is not None:
        entry["implies"] = brand.implies
    return entry


def _variant_entry(variant: VariantTerm) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "key": variant.key,
        "name": variant.name,
        "forms": list(variant.forms),
    }
    if variant.canonical:
        entry["canonical"] = True
    return entry


def _json_number(value: Decimal) -> int | float:
    """Integral quantities as int, the rest as float; precision fits numeric(12, 4)."""
    if value == value.to_integral_value():
        return int(value)
    return float(value)
