"""The characteristic values of each canonical, for the navigation filters (decision 0031).

The new navigation filters the canonicals by the values of their characteristics, and it needs
them in one column instead of aggregating `product_characteristic` on every page.
`canonical_product.facets` keeps an object `{"<characteristic key>": ["<value key>", …]}`: the
distinct values, sorted, of the active products of the canonical, of every role (`separates`,
`filter` and `price`), since a filter may narrow by any of them. Only the characteristics of the
canonical's own family count: one that moved keeps the values its products had in the old family,
whose words for the same thing differ («rodajas» and «rodaja»).

A canonical out of scope (`merged_into` set, or no active product left) carries the empty object
instead, so a stale value never outlives the products that wrote it.
"""

from __future__ import annotations

import argparse
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope


@dataclass(frozen=True, slots=True)
class FacetsReport:
    """How many canonicals the refresh wrote."""

    written: int = 0

    def message(self) -> str:
        """The summary a CLI prints."""
        return f"canonical facets: {self.written} canonicals"


def refresh_canonical_facets(
    session: Session, canonical_ids: Collection[int] | None = None
) -> FacetsReport:
    """Write `canonical_product.facets` for the canonicals in scope.

    In scope are the canonicals not merged away and with at least one active product, all of
    them or only `canonical_ids`. A full run also clears the facets of every canonical out of
    scope; a scoped run leaves them as they were.
    """
    params = {
        "canonical_ids": None if canonical_ids is None else sorted(set(canonical_ids)),
    }
    written = len(session.execute(_REFRESH, params).all())
    if canonical_ids is None:
        # A full run is the whole truth: a canonical merged away or left without active products
        # loses the facets it had, so no stale value waits for its products to come back.
        session.execute(_CLEAR)
    return FacetsReport(written=written)


#: The facets of every canonical in scope, in one statement. Each active product contributes the
#: values it holds, and each characteristic collects its distinct ones sorted; a canonical with
#: no such row still gets the empty object, since it is in scope with active products.
_REFRESH = text(
    """
    with scope as (
        select canon.id, canon.category_id
        from canonical_product canon
        where canon.merged_into is null
          and (cast(:canonical_ids as bigint[]) is null
               or canon.id = any(cast(:canonical_ids as bigint[])))
          and exists (
              select 1 from chain_product product
              where product.canonical_id = canon.id and product.is_active
          )
    ),
    per_characteristic as (
        select product.canonical_id, characteristic.key,
               jsonb_agg(distinct state.value_key order by state.value_key) as values
        from chain_product product
        join product_characteristic state
          on state.chain_product_id = product.id
         and state.status = 'value'
        join characteristic on characteristic.id = state.characteristic_id
        join scope on scope.id = product.canonical_id
        where product.is_active
          and exists (
              select 1 from category_closure closure
              where closure.descendant_id = scope.category_id
                and closure.ancestor_id = characteristic.family_category_id
          )
        group by product.canonical_id, characteristic.key
    ),
    computed as (
        select scope.id as canonical_id,
               coalesce(
                   jsonb_object_agg(per_characteristic.key, per_characteristic.values)
                       filter (where per_characteristic.key is not null),
                   '{}'::jsonb
               ) as facets
        from scope
        left join per_characteristic on per_characteristic.canonical_id = scope.id
        group by scope.id
    )
    update canonical_product canon
    set facets = computed.facets
    from computed
    where canon.id = computed.canonical_id
    returning canon.id
    """
)


#: The canonicals out of scope of a full run that still hold facets.
_CLEAR = text(
    """
    update canonical_product canon
    set facets = '{}'::jsonb
    where canon.facets <> '{}'::jsonb
      and (canon.merged_into is not null
           or not exists (
               select 1 from chain_product product
               where product.canonical_id = canon.id and product.is_active
           ))
    """
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m smart_basket.matching.canonical_facets",
        description="Write the characteristic values of each canonical.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compute and print the counts, then roll the writes back",
    )
    args = parser.parse_args(argv)
    with session_scope() as session:
        report = refresh_canonical_facets(session)
        if args.dry_run:
            session.rollback()
    print(report.message())


if __name__ == "__main__":
    main()
