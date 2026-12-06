"""Build the preprocessor lexicon from the seeded catalog and export it as JSON.

The preprocessor stays pure: this module reads the database and the packaged general
variants, and hands the result over as an `InMemoryLexicon` (decision 0014).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor import (
    BrandTerm,
    GenericTerm,
    InMemoryLexicon,
    VariantTerm,
)
from smart_basket.seed import DEFAULT_DATA_DIR

#: General Spanish variants shipped with the seed; they are not personal vocabulary.
VARIANTS_FILE = DEFAULT_DATA_DIR / "variants_es.json"

_CATEGORIES_SQL = text(
    "select c.key, c.name, c.forms, c.base_unit, c.default_quantity, c.is_vague, "
    "  (select ancestor.key from category_closure cc "
    "   join category ancestor on ancestor.id = cc.ancestor_id "
    "   where cc.descendant_id = c.id order by cc.depth desc limit 1) as root_key "
    "from category c where cardinality(c.forms) > 0 order by c.key"
)

_BRANDS_SQL = text(
    "select id, name, is_private_label, aliases, implies_category, match_name "
    "from brand order by name, id"
)


_WEIGHT_SQL = text(
    "select c.key, (select count(*) from category_closure cc "
    "  join canonical_product cp on cp.category_id = cc.descendant_id and cp.merged_into is null "
    "  join chain_product p on p.canonical_id = cp.id and p.is_active "
    "  where cc.ancestor_id = c.id or (c.is_vague and cc.ancestor_id in ("
    "    select o.id from category o where o.key = any(c.options)))) as products "
    "from category c where c.key = any(:keys)"
)


def build_lexicon(session: Session) -> InMemoryLexicon:
    """One generic term per seeded category with forms, plus brands and general variants."""
    rows = list(session.execute(_CATEGORIES_SQL))
    owners = _form_owners(session, rows)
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
        if (forms := tuple(form for form in row.forms if row.key in owners.get(form, {row.key})))
    ]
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


def _form_owners(session: Session, rows: Sequence[Any]) -> dict[str, set[str]]:
    """For every form two or more categories claim, the one whose products it should reach.

    The catalog agent added thousands of leaves (I20), and some repeat a seeded form: «queso»
    on the vague node «Quesos» and on a leaf «Queso» with three canonicals, «desatascador» on
    an empty seeded leaf and on the leaf that holds the products. A shopping line then landed on
    whichever the matcher met first. The form stays with the category with the most active
    products under it (a vague node counts its refinements too); a tie keeps every claimant.
    """
    claims: dict[str, list[str]] = {}
    for row in rows:
        for form in row.forms:
            claims.setdefault(form, []).append(row.key)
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
