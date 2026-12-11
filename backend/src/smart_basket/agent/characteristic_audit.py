"""Audit and regroup the canonicals that the characteristics of their family define (0031 E3a).

A canonical («ficha») is its leaf plus the values of the separating characteristics that apply
to that leaf. Two canonicals of one leaf with the same values are duplicates, and a canonical
whose active products differ in a separating value is mixed. This module reads the stored
characteristics and reports both, together with the canonicals that are incomplete (some product
still `unknown`) and those listed under another leaf (decision 0030), which need a person's
review. A canonical with an accepted link to another leaf, of its family or not, is never merged
nor split: it is reported apart. It then writes the regroup JSON that fixes the rest, listing a
split part that equals a canonical that already exists so a second pass merges them: applying
that file stays a separate, manual and reversible step, so nothing here writes to the catalog.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_regroup import load_grouping, plan_regroup
from smart_basket.db import session_scope

#: A characteristic value as seen by one canonical: a value key, or `None` for `not_applicable`.
CharacteristicValue = str | None

#: `not_applicable` as the aggregation sums it up in SQL; a value key is `^[a-z0-9_]+$`, so this
#: sentinel never names a value.
_NOT_APPLICABLE = "∅"


@dataclass(frozen=True, slots=True)
class Signature:
    """The separating values of one canonical, read from its active products."""

    canonical_id: int
    leaf_id: int
    #: Separating key -> the only value its products share; `None` is `not_applicable`. A key is
    #: absent when it is mixed or some product still has no value.
    values: Mapping[str, CharacteristicValue]
    #: Every applicable separating characteristic has a value or `not_applicable` in every
    #: product; a missing or `unknown` product value makes it incomplete.
    complete: bool
    #: Key -> value -> product ids, only for keys whose products hold more than one value.
    mixed: Mapping[str, Mapping[CharacteristicValue, list[int]]]
    #: Keys with a product in status `unknown` or without a `product_characteristic` row.
    unknown: tuple[str, ...]
    #: Every value present is `ordinary` or `not_applicable`; `None` when not complete.
    ordinary: bool | None


@dataclass(frozen=True, slots=True)
class DuplicateGroup:
    """Complete canonicals of one leaf whose separating values are equal and name a value.

    All `not_applicable` values say nothing about the article, so those canonicals never group.
    """

    leaf_id: int
    values: Mapping[str, CharacteristicValue]
    canonical_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SiblingListing:
    """A canonical also listed under another leaf: a sibling of its family, or of another."""

    canonical_id: int
    leaf_id: int
    linked_leaf_id: int


@dataclass(frozen=True, slots=True)
class AuditReport:
    """Everything the audit found, split into the sections a person reviews or the regroup fixes."""

    signatures: tuple[Signature, ...] = ()
    mixed: tuple[Signature, ...] = ()
    duplicate_groups: tuple[DuplicateGroup, ...] = ()
    incomplete: tuple[Signature, ...] = ()
    #: Canonicals listed under another leaf of their family (decision 0030).
    siblings: tuple[SiblingListing, ...] = ()
    #: Canonicals listed under a leaf of another family: reported here, never merged or split.
    linked: tuple[SiblingListing, ...] = ()

    @property
    def duplicates(self) -> tuple[DuplicateGroup, ...]:
        """Alias of `duplicate_groups` for callers that read the section by its short name."""
        return self.duplicate_groups

    @property
    def sibling_listings(self) -> tuple[SiblingListing, ...]:
        """Alias of `siblings` for callers that prefer the explicit name."""
        return self.siblings

    @property
    def linked_ids(self) -> frozenset[int]:
        """Every canonical with an accepted link, whatever the family of the linked leaf."""
        return frozenset(listing.canonical_id for listing in (*self.siblings, *self.linked))


@dataclass(frozen=True, slots=True)
class _Readings:
    """What the active products of one canonical hold for one characteristic."""

    #: Every value the products hold -> its product ids, `None` being `not_applicable`; more
    #: than one value makes the characteristic mixed.
    values: Mapping[CharacteristicValue, tuple[int, ...]]
    #: Products in status `unknown` or without a `product_characteristic` row.
    unknown: int


_NO_READINGS = _Readings({}, 0)


@dataclass(frozen=True, slots=True)
class _ValueInfo:
    name: str
    ordinary: bool


@dataclass(frozen=True, slots=True)
class _CharacteristicInfo:
    id: int
    key: str
    name: str
    leaf_keys: frozenset[str]
    position: int
    values: Mapping[str, _ValueInfo]

    def applies_to(self, leaf_key: str) -> bool:
        return not self.leaf_keys or leaf_key in self.leaf_keys


_CANONICALS_SQL = (
    "select cp.id, cp.category_id from canonical_product cp "
    "where cp.merged_into is null "
    "  and exists (select 1 from chain_product product "
    "              where product.canonical_id = cp.id and product.is_active) "
    "{scope} "
    "order by cp.id"
)

_FAMILY_SQL = text(
    "with recursive up as ("
    "  select id as leaf_id, id, parent_id, level from category where id = any(:ids)"
    "  union all"
    "  select up.leaf_id, parent.id, parent.parent_id, parent.level"
    "  from category parent join up on parent.id = up.parent_id"
    ") select leaf_id, id as family_id from up where level = 2"
)

_CHARACTERISTICS_SQL = text(
    "select characteristic.id, characteristic.family_category_id, characteristic.key, "
    "  characteristic.name, characteristic.position, characteristic.leaf_keys, "
    "  characteristic_value.key as value_key, characteristic_value.name as value_name, "
    "  characteristic_value.ordinary "
    "from characteristic "
    "left join characteristic_value on characteristic_value.characteristic_id = characteristic.id "
    "where characteristic.family_category_id = any(:family_ids) "
    "  and characteristic.role = 'separates' "
    "order by characteristic.family_category_id, characteristic.position, characteristic.id, "
    "  characteristic_value.position, characteristic_value.key"
)

#: One row per canonical and characteristic: the values its active products hold, each with its
#: products, and the products still `unknown` or without a row. The join and the aggregation stay
#: in the database so Python never receives one row per product.
_PRODUCT_CHARACTERISTICS_SQL = text(
    "with recursive up as ("
    "  select category.id as leaf_id, category.id, category.parent_id, category.level "
    "  from category where category.id = any(:leaf_ids)"
    "  union all"
    "  select up.leaf_id, parent.id, parent.parent_id, parent.level "
    "  from category parent join up on parent.id = up.parent_id"
    "), leaves as ("
    "  select leaf_id, id as family_id from up where level = 2"
    "), applicable as ("
    "  select leaves.leaf_id, characteristic.id as characteristic_id "
    "  from leaves join characteristic on characteristic.family_category_id = leaves.family_id "
    "  where characteristic.id = any(:characteristic_ids)"
    "), active as ("
    "  select product.id as product_id, product.canonical_id, canonical.category_id as leaf_id "
    "  from chain_product product "
    "  join canonical_product canonical on canonical.id = product.canonical_id "
    "  where product.is_active and product.canonical_id = any(:canonical_ids)"
    "), pairs as ("
    "  select active.canonical_id, applicable.characteristic_id, active.product_id "
    "  from active join applicable on applicable.leaf_id = active.leaf_id"
    "), valued as ("
    "  select pairs.canonical_id, pairs.characteristic_id, pairs.product_id, "
    "    case "
    "      when product_characteristic.status = 'value' "
    "        then product_characteristic.value_key "
    "      when product_characteristic.status = 'not_applicable' then :not_applicable "
    "    end as value_key "
    "  from pairs "
    "  left join product_characteristic "
    "    on product_characteristic.chain_product_id = pairs.product_id "
    "   and product_characteristic.characteristic_id = pairs.characteristic_id"
    ") select canonical_id, characteristic_id, jsonb_agg("
    "  jsonb_build_object('value', value_key, 'product_ids', product_ids) "
    "  order by value_key nulls first) as value_products "
    "from ("
    "  select canonical_id, characteristic_id, value_key, "
    "    array_agg(product_id order by product_id) as product_ids "
    "  from valued "
    "  group by canonical_id, characteristic_id, value_key"
    ") grouped "
    "group by canonical_id, characteristic_id"
)


def signatures(
    session: Session,
    *,
    family_key: str | None = None,
    canonical_ids: Collection[int] | None = None,
) -> list[Signature]:
    """Read the separating values of every canonical with active products, optionally scoped."""
    scoped_ids = None if canonical_ids is None else sorted(set(canonical_ids))
    if scoped_ids is not None and not scoped_ids:
        return []

    family_id = _family_id(session, family_key) if family_key is not None else None
    if scoped_ids is not None:
        statement = text(_CANONICALS_SQL.format(scope="and cp.id = any(:ids)"))
        params: dict[str, Any] = {"ids": scoped_ids}
    else:
        statement = text(_CANONICALS_SQL.format(scope=""))
        params = {}
    canonicals = session.execute(statement, params).all()
    if not canonicals:
        return []

    families = _family_map(session, {row.category_id for row in canonicals})
    selected = [row for row in canonicals if families.get(row.category_id) is not None]
    if family_id is not None:
        selected = [row for row in selected if families[row.category_id] == family_id]
    if not selected:
        return []

    characteristics = _characteristics(session, {families[row.category_id] for row in selected})
    selected = [row for row in selected if characteristics.get(families[row.category_id])]
    if not selected:
        return []

    leaf_keys = _leaf_keys(session, {row.category_id for row in selected})
    readings = _product_characteristics(
        session,
        [row.id for row in selected],
        {row.category_id for row in selected},
        {info.id for family in characteristics.values() for info in family.values()},
    )

    result: list[Signature] = []
    for canonical in selected:
        family = characteristics[families[canonical.category_id]]
        applicable = [
            info
            for info in family.values()
            if info.applies_to(leaf_keys.get(canonical.category_id, ""))
        ]
        if not applicable:
            # Without a separating characteristic the leaf defines no identity to audit.
            continue
        result.append(
            _signature(
                canonical.id,
                canonical.category_id,
                applicable,
                readings.get(canonical.id, {}),
            )
        )
    return result


def audit(session: Session, *, family_key: str | None = None) -> AuditReport:
    """Report mixed, duplicated, incomplete and sibling-listed canonicals of a family."""
    found = signatures(session, family_key=family_key)
    siblings, linked = _split_links(session, _accepted_links(session, found))
    linked_ids = {listing.canonical_id for listing in (*siblings, *linked)}

    # A canonical listed under another leaf is reported apart: never merged, never split.
    mixed = tuple(
        signature
        for signature in found
        if signature.mixed and signature.canonical_id not in linked_ids
    )
    incomplete = tuple(signature for signature in found if not signature.complete)

    buckets: dict[tuple[int, tuple[tuple[str, CharacteristicValue], ...]], list[Signature]] = {}
    for signature in found:
        # A mixed canonical is split, never merged; an incomplete one has no settled identity.
        if not signature.complete or signature.mixed or not signature.values:
            continue
        if not any(value is not None for value in signature.values.values()):
            # Every value is `not_applicable`: the values carry no identity to merge on.
            continue
        if signature.canonical_id in linked_ids:
            continue
        key = (signature.leaf_id, _values_key(signature.values))
        buckets.setdefault(key, []).append(signature)

    duplicate_groups = tuple(
        DuplicateGroup(
            leaf_id=leaf_id,
            values=dict(values),
            canonical_ids=tuple(sorted(signature.canonical_id for signature in members)),
        )
        for (leaf_id, values), members in sorted(buckets.items(), key=_bucket_order)
        if len(members) > 1
    )
    return AuditReport(
        signatures=tuple(found),
        mixed=mixed,
        duplicate_groups=duplicate_groups,
        incomplete=incomplete,
        siblings=siblings,
        linked=linked,
    )


def grouping(session: Session, report: AuditReport) -> dict:
    """Turn the report into the regroup JSON that fixes duplicates and splits mixed canonicals.

    A duplicate group keeps the canonical with most active products; a complete mixed canonical
    keeps its card in the largest of its value groups and the rest get a generated name. A
    canonical with an accepted link is neither merged nor split, and a split part that equals a
    canonical that already exists is listed under `split_duplicates` for a second audit pass.
    """
    linked = report.linked_ids
    duplicated = {
        canonical_id
        for group in report.duplicate_groups
        for canonical_id in group.canonical_ids
        if canonical_id not in linked
    }
    split = tuple(
        signature
        for signature in report.mixed
        if signature.complete and signature.canonical_id not in linked
    )
    canonicals = _canonical_rows(
        session, duplicated | {signature.canonical_id for signature in split}
    )
    # One query each for the leaves, the families and the value names, never one per canonical.
    leaf_keys = _leaf_keys(session, {row.category_id for row in canonicals.values()})
    families = _family_map(session, {row.category_id for row in canonicals.values()})
    value_names = _value_names(
        session, families.values(), {key for signature in split for key in signature.mixed}
    )

    groups: list[dict[str, Any]] = []
    names_to_review: list[str] = []
    split_duplicates: list[dict[str, Any]] = []
    survivors: dict[int, int] = {}

    if report.duplicate_groups:
        active = _active_products(
            session,
            {
                canonical_id
                for group in report.duplicate_groups
                for canonical_id in group.canonical_ids
            },
        )
        for group in report.duplicate_groups:
            if any(canonical_id in linked for canonical_id in group.canonical_ids):
                # An accepted link keeps a canonical out of every automatic merge.
                continue
            product_ids = sorted(
                product_id
                for canonical_id in group.canonical_ids
                for product_id in active.get(canonical_id, ())
            )
            if not product_ids:
                continue
            keep = min(
                group.canonical_ids,
                key=lambda canonical_id: (-len(active.get(canonical_id, ())), canonical_id),
            )
            survivors.update(dict.fromkeys(group.canonical_ids, keep))
            row = canonicals[keep]
            groups.append(
                {
                    "product_ids": product_ids,
                    "name": row.name,
                    "category_key": leaf_keys.get(row.category_id, ""),
                    "keep_canonical_id": keep,
                }
            )

    settled = _settled_canonicals(report, survivors, linked)
    for signature in split:
        row = canonicals.get(signature.canonical_id)
        if row is None:
            continue
        produced, duplicates = _mixed_groups(
            signature,
            row,
            leaf_keys.get(row.category_id, ""),
            value_names.get(families.get(row.category_id), {}),
            names_to_review,
            settled,
        )
        groups.extend(produced)
        split_duplicates.extend(duplicates)

    return {
        "groups": groups,
        "names_to_review": names_to_review,
        "split_duplicates": split_duplicates,
    }


def _mixed_groups(
    signature: Signature,
    canonical: Any,
    category_key: str,
    value_names: Mapping[str, Mapping[str, str]],
    names_to_review: list[str],
    settled: Mapping[tuple[int, tuple[tuple[str, CharacteristicValue], ...]], int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One group per combination of the separating values its active products hold."""
    keys = sorted(signature.mixed)
    owner = {
        key: {
            product_id: value
            for value, product_ids in signature.mixed[key].items()
            for product_id in product_ids
        }
        for key in keys
    }
    product_ids = sorted(
        {product_id for key in keys for ids in signature.mixed[key].values() for product_id in ids}
    )
    partitions: dict[tuple[CharacteristicValue, ...], list[int]] = defaultdict(list)
    for product_id in product_ids:
        partitions[tuple(owner[key].get(product_id) for key in keys)].append(product_id)

    ordered = sorted(
        partitions.items(),
        key=lambda item: (
            -len(item[1]),
            tuple("" if value is None else value for value in item[0]),
        ),
    )
    groups: list[dict[str, Any]] = []
    split_duplicates: list[dict[str, Any]] = []
    for position, (values, ids) in enumerate(ordered):
        part = {**signature.values, **dict(zip(keys, values, strict=True))}
        existing = settled.get((signature.leaf_id, _values_key(part)))
        if existing is not None and existing != signature.canonical_id:
            # The part is a canonical that already exists: a second audit pass merges them.
            split_duplicates.append(
                {
                    "canonical_id": signature.canonical_id,
                    "values": part,
                    "existing_canonical_id": existing,
                }
            )
        if position == 0:
            # The card stays on the largest part; a later count never renames the canonical.
            name = canonical.name
        else:
            suffix = " / ".join(
                _value_label(value_names, key, value)
                for key, value in zip(keys, values, strict=True)
            )
            name = f"{canonical.name} ({suffix})"
            names_to_review.append(name)
        group: dict[str, Any] = {
            "product_ids": sorted(ids),
            "name": name,
            "category_key": category_key,
        }
        if position == 0:
            group["keep_canonical_id"] = signature.canonical_id
        groups.append(group)
    return groups, split_duplicates


def _settled_canonicals(
    report: AuditReport, survivors: Mapping[int, int], linked: Collection[int]
) -> dict[tuple[int, tuple[tuple[str, CharacteristicValue], ...]], int]:
    """The canonicals with settled values, by leaf and values, to spot a part that repeats one."""
    settled: dict[tuple[int, tuple[tuple[str, CharacteristicValue], ...]], int] = {}
    for signature in report.signatures:
        if not signature.complete or signature.mixed or signature.canonical_id in linked:
            continue
        canonical_id = survivors.get(signature.canonical_id, signature.canonical_id)
        key = (signature.leaf_id, _values_key(signature.values))
        known = settled.get(key)
        if known is None or canonical_id < known:
            settled[key] = canonical_id
    return settled


def _values_key(
    values: Mapping[str, CharacteristicValue],
) -> tuple[tuple[str, CharacteristicValue], ...]:
    """The values as a hashable key: sorted by characteristic, so equal values give one key."""
    return tuple(sorted(values.items(), key=lambda item: item[0]))


def _signature(
    canonical_id: int,
    leaf_id: int,
    applicable: Sequence[_CharacteristicInfo],
    readings: Mapping[int, _Readings],
) -> Signature:
    values: dict[str, CharacteristicValue] = {}
    mixed: dict[str, dict[CharacteristicValue, list[int]]] = {}
    unknown: list[str] = []
    ordinary = True
    for info in applicable:
        reading = readings.get(info.id, _NO_READINGS)
        has_unknown = reading.unknown > 0
        known = {value: list(ids) for value, ids in reading.values.items()}
        if has_unknown:
            unknown.append(info.key)
        if len(known) > 1:
            mixed[info.key] = known
        if not has_unknown and len(known) == 1:
            values[info.key] = next(iter(known))
        for value in known:
            if value is None:
                continue
            info_value = info.values.get(value)
            if info_value is None or not info_value.ordinary:
                ordinary = False
    complete = not unknown
    return Signature(
        canonical_id=canonical_id,
        leaf_id=leaf_id,
        values=values,
        complete=complete,
        mixed=mixed,
        unknown=tuple(sorted(unknown)),
        ordinary=ordinary if complete else None,
    )


def _family_id(session: Session, family_key: str) -> int:
    found = session.execute(
        text("select id from category where key = :key and level = 2"),
        {"key": family_key},
    ).scalar()
    if found is None:
        raise ValueError(f"unknown family {family_key!r}")
    return int(found)


def _family_map(session: Session, category_ids: Collection[int]) -> dict[int, int]:
    ids = sorted(set(category_ids))
    if not ids:
        return {}
    return {row.leaf_id: row.family_id for row in session.execute(_FAMILY_SQL, {"ids": ids}).all()}


def _leaf_keys(session: Session, category_ids: Collection[int]) -> dict[int, str]:
    ids = sorted(set(category_ids))
    if not ids:
        return {}
    rows = session.execute(
        text("select id, key from category where id = any(:ids)"), {"ids": ids}
    ).all()
    return {row.id: row.key for row in rows}


def _characteristics(
    session: Session, family_ids: Collection[int]
) -> dict[int, dict[str, _CharacteristicInfo]]:
    ids = sorted(set(family_ids))
    if not ids:
        return {}
    families: dict[int, dict[str, _CharacteristicInfo]] = defaultdict(dict)
    for row in session.execute(_CHARACTERISTICS_SQL, {"family_ids": ids}).all():
        family = families[row.family_category_id]
        info = family.get(row.key)
        if info is None:
            info = _CharacteristicInfo(
                id=row.id,
                key=row.key,
                name=row.name,
                leaf_keys=frozenset(row.leaf_keys or ()),
                position=row.position,
                values={},
            )
            family[row.key] = info
        if row.value_key is not None:
            info.values[row.value_key] = _ValueInfo(row.value_name, row.ordinary)
    return dict(families)


def _active_products(session: Session, canonical_ids: Collection[int]) -> dict[int, list[int]]:
    ids = sorted(set(canonical_ids))
    if not ids:
        return {}
    rows = session.execute(
        text(
            "select canonical_id, id from chain_product "
            "where canonical_id = any(:ids) and is_active order by id"
        ),
        {"ids": ids},
    ).all()
    products: dict[int, list[int]] = defaultdict(list)
    for row in rows:
        products[row.canonical_id].append(row.id)
    return dict(products)


def _product_characteristics(
    session: Session,
    canonical_ids: Collection[int],
    leaf_ids: Collection[int],
    characteristic_ids: Collection[int],
) -> dict[int, dict[int, _Readings]]:
    """Read the values of every canonical and characteristic, aggregated by the database."""
    canonicals = sorted(set(canonical_ids))
    leaves = sorted(set(leaf_ids))
    characteristics = sorted(set(characteristic_ids))
    if not canonicals or not leaves or not characteristics:
        return {}
    rows = session.execute(
        _PRODUCT_CHARACTERISTICS_SQL,
        {
            "canonical_ids": canonicals,
            "leaf_ids": leaves,
            "characteristic_ids": characteristics,
            "not_applicable": _NOT_APPLICABLE,
        },
    ).all()
    readings: dict[int, dict[int, _Readings]] = {}
    for row in rows:
        values: dict[CharacteristicValue, tuple[int, ...]] = {}
        unknown = 0
        for entry in row.value_products:
            product_ids = tuple(entry["product_ids"])
            value = entry["value"]
            if value is None:
                unknown += len(product_ids)
            elif value == _NOT_APPLICABLE:
                values[None] = product_ids
            else:
                values[value] = product_ids
        readings.setdefault(row.canonical_id, {})[row.characteristic_id] = _Readings(
            values, unknown
        )
    return readings


def _canonical_rows(session: Session, canonical_ids: Collection[int]) -> dict[int, Any]:
    ids = sorted(set(canonical_ids))
    if not ids:
        return {}
    rows = session.execute(
        text("select id, name, category_id from canonical_product where id = any(:ids)"),
        {"ids": ids},
    ).all()
    return {row.id: row for row in rows}


def _value_names(
    session: Session, family_ids: Collection[int], keys: Collection[str]
) -> dict[int, dict[str, dict[str, str]]]:
    """The names of the values of every family at once: family -> key -> value -> name."""
    families = sorted(set(family_ids))
    wanted = sorted(set(keys))
    if not families or not wanted:
        return {}
    rows = session.execute(
        text(
            "select characteristic.family_category_id as family_id, "
            "  characteristic.key as characteristic_key, "
            "  characteristic_value.key as value_key, "
            "  characteristic_value.name as value_name "
            "from characteristic "
            "join characteristic_value "
            "  on characteristic_value.characteristic_id = characteristic.id "
            "where characteristic.family_category_id = any(:families) "
            "  and characteristic.key = any(:keys)"
        ),
        {"families": families, "keys": wanted},
    ).all()
    names: dict[int, dict[str, dict[str, str]]] = {}
    for row in rows:
        names.setdefault(row.family_id, {}).setdefault(row.characteristic_key, {})[
            row.value_key
        ] = row.value_name
    return names


def _value_label(
    value_names: Mapping[str, Mapping[str, str]], key: str, value: CharacteristicValue
) -> str:
    if value is None:
        return "not applicable"
    return value_names.get(key, {}).get(value, value)


def _accepted_links(session: Session, found: Sequence[Signature]) -> tuple[SiblingListing, ...]:
    """Every accepted link of an audited canonical to another leaf, whatever the family."""
    if not found:
        return ()
    exists = session.execute(
        text("select to_regclass('public.canonical_category_link') is not null")
    ).scalar()
    if not exists:
        return ()
    ids = sorted({signature.canonical_id for signature in found})
    rows = session.execute(
        text(
            "select link.canonical_id, canonical.category_id as leaf_id, "
            "  link.category_id as linked_leaf_id "
            "from canonical_category_link link "
            "join canonical_product canonical on canonical.id = link.canonical_id "
            "where link.accepted and link.canonical_id = any(:ids) "
            "  and link.category_id <> canonical.category_id"
        ),
        {"ids": ids},
    ).all()
    return tuple(
        sorted(
            (SiblingListing(row.canonical_id, row.leaf_id, row.linked_leaf_id) for row in rows),
            key=lambda listing: (listing.canonical_id, listing.linked_leaf_id),
        )
    )


def _split_links(
    session: Session, links: Sequence[SiblingListing]
) -> tuple[tuple[SiblingListing, ...], tuple[SiblingListing, ...]]:
    """Split the accepted links into those to a sibling leaf and those to another family."""
    if not links:
        return (), ()
    leaf_family = _family_map(session, {listing.leaf_id for listing in links})
    linked_family = _family_map(session, {listing.linked_leaf_id for listing in links})
    siblings: list[SiblingListing] = []
    elsewhere: list[SiblingListing] = []
    for listing in links:
        family = leaf_family.get(listing.leaf_id)
        if family is not None and linked_family.get(listing.linked_leaf_id) == family:
            siblings.append(listing)
        else:
            elsewhere.append(listing)
    return tuple(siblings), tuple(elsewhere)


def _bucket_order(item: tuple[tuple[int, Any], list[Signature]]) -> tuple[int, tuple[Any, ...]]:
    leaf_id, values = item[0]
    return leaf_id, tuple((key, "" if value is None else value) for key, value in values)


def _signature_payload(signature: Signature) -> dict[str, Any]:
    return {
        "canonical_id": signature.canonical_id,
        "leaf_id": signature.leaf_id,
        "values": dict(signature.values),
        "complete": signature.complete,
        "mixed": [
            {
                "key": key,
                "values": [
                    {"value": value, "product_ids": product_ids}
                    for value, product_ids in sorted(
                        signature.mixed[key].items(),
                        key=lambda item: (item[0] is not None, item[0] or ""),
                    )
                ],
            }
            for key in sorted(signature.mixed)
        ],
        "unknown": list(signature.unknown),
        "ordinary": signature.ordinary,
    }


def _listing_payload(listing: SiblingListing) -> dict[str, Any]:
    return {
        "canonical_id": listing.canonical_id,
        "leaf_id": listing.leaf_id,
        "linked_leaf_id": listing.linked_leaf_id,
    }


def _report_payload(report: AuditReport) -> dict[str, Any]:
    return {
        "counts": {
            "mixed": len(report.mixed),
            "duplicate_groups": len(report.duplicate_groups),
            "incomplete": len(report.incomplete),
            "sibling_listings": len(report.siblings),
            "linked": len(report.linked),
        },
        "mixed": [_signature_payload(signature) for signature in report.mixed],
        "duplicate_groups": [
            {
                "leaf_id": group.leaf_id,
                "values": dict(group.values),
                "canonical_ids": list(group.canonical_ids),
            }
            for group in report.duplicate_groups
        ],
        "incomplete": [_signature_payload(signature) for signature in report.incomplete],
        "sibling_listings": [_listing_payload(listing) for listing in report.siblings],
        "linked": [_listing_payload(listing) for listing in report.linked],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m smart_basket.agent.characteristic_audit",
        description="Audit canonical characteristics and write the regroup that fixes them (0031).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    audit_parser = commands.add_parser("audit", help="report mixed, duplicate and incomplete")
    audit_parser.add_argument("--family", default=None, help="only this level-2 family key")
    audit_parser.add_argument("--json", type=Path, default=None, help="write the details here")

    grouping_parser = commands.add_parser("grouping", help="write the regroup JSON")
    grouping_parser.add_argument("--family", default=None, help="only this level-2 family key")
    grouping_parser.add_argument("--out", type=Path, required=True, help="grouping JSON file")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit":
        with session_scope() as session:
            report = audit(session, family_key=args.family)
        print(f"mixed canonicals: {len(report.mixed)}")
        print(f"duplicate groups: {len(report.duplicate_groups)}")
        print(f"incomplete canonicals: {len(report.incomplete)}")
        print(f"sibling listings: {len(report.siblings)}")
        print(f"linked canonicals: {len(report.linked)}")
        if args.json is not None:
            _write_json(args.json, _report_payload(report))
    else:
        with session_scope() as session:
            report = audit(session, family_key=args.family)
            payload = grouping(session, report)
            _write_json(args.out, payload)
            # Check the file the way the apply step will read and plan it, without writing.
            loaded = load_grouping(args.out)
            plan = plan_regroup(session, loaded)
        print(
            f"groups: {len(payload['groups'])}; names to review: {len(payload['names_to_review'])}"
        )
        print(f"split duplicates: {len(payload['split_duplicates'])}")
        print(f"planned groups: {len(plan.groups)}; rejected: {len(plan.rejected)}")
    return 0


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover - console entry point
    raise SystemExit(main())
