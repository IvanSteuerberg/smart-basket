"""Whether a canonical is the ordinary article of its leaf, from its family's characteristics.

A list line without a variant («yogur») takes the canonicals that are the ordinary article: the
ones whose separating values are the natural ones, with gluten, whole… The characteristics of
the family (decision 0031) are that written criterion and `canonical_product.ordinary` keeps the
verdict, so the recommender only reads a column instead of comparing variant keys.

The verdict of one canonical, computed from the values of its active products:

* no separating characteristic applies to its leaf (its family has no schema) → null;
* a product has no value or an `unknown` one → null, since an unknown never merges or splits;
* the products disagree (two values, or a value and `not_applicable`) → null: a mixed canonical
  is a fact the audit fixes with a regroup, not something the recommender should decide;
* otherwise `true` when every agreed value is ordinary, `not_applicable`, or belongs to a
  characteristic whose `plain` is `any`; `false` when any agreed value is not ordinary.
"""

from __future__ import annotations

import argparse
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope


@dataclass(frozen=True, slots=True)
class OrdinaryReport:
    """How many canonicals the refresh wrote with each verdict."""

    ordinary: int = 0
    not_ordinary: int = 0
    #: Canonicals left (or made) null: mixed, incomplete or of a family with no schema.
    unknown: int = 0

    def message(self) -> str:
        """The summary a CLI prints."""
        return (
            f"canonical ordinary: {self.ordinary} ordinary, {self.not_ordinary} not ordinary, "
            f"{self.unknown} unknown"
        )


def refresh_canonical_ordinary(
    session: Session, canonical_ids: Collection[int] | None = None
) -> OrdinaryReport:
    """Write `canonical_product.ordinary` for the canonicals in scope.

    In scope are the canonicals with a leaf, not merged away and with at least one active product,
    all of them or only `canonical_ids`. A full run also clears the verdict of every canonical out
    of scope; a scoped run leaves them as they were. The report counts the canonicals written
    with each verdict, null included.
    """
    params = {
        "canonical_ids": None if canonical_ids is None else sorted(set(canonical_ids)),
    }
    values = list(session.execute(_REFRESH, params).scalars())
    if canonical_ids is None:
        # A full run is the whole truth: a canonical merged away or left without active products
        # loses the verdict it had, so no stale `true` waits for its products to come back.
        values += [None] * session.execute(_CLEAR).rowcount
    return OrdinaryReport(
        ordinary=values.count(True),
        not_ordinary=values.count(False),
        unknown=values.count(None),
    )


#: The verdict of every canonical in scope, in one statement. Each product of the canonical is
#: joined once per separating characteristic that applies to its leaf, and the aggregates of that
#: characteristic say whether every product states it (`known = products`), whether the products
#: agree on one state (`values_seen + without_value <= 1`) and whether the agreed value is
#: ordinary. The canonical is null when any characteristic is unknown or mixed, and otherwise
#: ordinary only when every agreed value is.
_REFRESH = text(
    """
    with scope as (
        select canon.id, canon.category_id
        from canonical_product canon
        where canon.category_id is not null
          and canon.merged_into is null
          and (cast(:canonical_ids as bigint[]) is null
               or canon.id = any(cast(:canonical_ids as bigint[])))
          and exists (
              select 1 from chain_product p
              where p.canonical_id = canon.id and p.is_active
          )
    ),
    applicable as (
        select scope.id as canonical_id, characteristic.id as characteristic_id,
               characteristic.plain = 'any' as accepts_any
        from scope
        join category leaf on leaf.id = scope.category_id
        join category_closure closure on closure.descendant_id = leaf.id
        join category family on family.id = closure.ancestor_id and family.level = 2
        join characteristic on characteristic.family_category_id = family.id
                           and characteristic.role = 'separates'
        where cardinality(characteristic.leaf_keys) = 0
           or leaf.key = any(characteristic.leaf_keys)
    ),
    states as (
        select applicable.canonical_id, applicable.characteristic_id, applicable.accepts_any,
               count(distinct product.id) as products,
               count(state.status) filter (where state.status <> 'unknown') as known,
               count(distinct state.value_key) filter (where state.status = 'value')
                   as values_seen,
               coalesce(bool_or(state.status = 'not_applicable'), false) as without_value,
               coalesce(bool_and(value.ordinary) filter (where state.status = 'value'), true)
                   as all_ordinary
        from applicable
        join chain_product product
          on product.canonical_id = applicable.canonical_id and product.is_active
        left join product_characteristic state
               on state.chain_product_id = product.id
              and state.characteristic_id = applicable.characteristic_id
        left join characteristic_value value
               on value.characteristic_id = applicable.characteristic_id
              and value.key = state.value_key
        group by applicable.canonical_id, applicable.characteristic_id, applicable.accepts_any
    ),
    verdicts as (
        select canonical_id,
               bool_and(known = products and values_seen + without_value::int <= 1)
                   as agreed,
               bool_and(without_value or accepts_any or all_ordinary) as ordinary
        from states
        group by canonical_id
    ),
    verdict as (
        select scope.id as canonical_id,
               case
                   when bool_and(verdicts.agreed) then bool_and(verdicts.ordinary)
               end as ordinary
        from scope
        left join verdicts on verdicts.canonical_id = scope.id
        group by scope.id
    )
    update canonical_product canon
    set ordinary = verdict.ordinary
    from verdict
    where canon.id = verdict.canonical_id
    returning canon.ordinary
    """
)


#: The canonicals out of scope of a full run that still hold a verdict.
_CLEAR = text(
    """
    update canonical_product canon
    set ordinary = null
    where canon.ordinary is not null
      and (canon.category_id is null
           or canon.merged_into is not null
           or not exists (
               select 1 from chain_product p where p.canonical_id = canon.id and p.is_active
           ))
    """
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m smart_basket.matching.canonical_ordinary",
        description="Write whether each canonical is the ordinary article of its leaf.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compute and print the counts, then roll the writes back",
    )
    args = parser.parse_args(argv)
    with session_scope() as session:
        report = refresh_canonical_ordinary(session)
        if args.dry_run:
            session.rollback()
    print(report.message())


if __name__ == "__main__":
    main()
