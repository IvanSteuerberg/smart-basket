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
* except that values which are all ordinary (`not_applicable` counts as one) agree for the
  verdict: «mermelada» and «confitura» are both what a bare line means, so the mix leaves the
  canonical plain; and a characteristic whose `plain` is `any` never blocks the agreement, since a
  bare line accepts every value of it;
* except that a characteristic every product states with a value that is not ordinary makes it
  `false` whatever the others say: agreed or mixed, none of those values is the plain article
  («lonchas» and «lonchas extrafinas»), and a null verdict would let a bare line take it;
* otherwise `true` when every agreed value is ordinary, `not_applicable`, or belongs to a
  characteristic whose `plain` is `any`; `false` when any agreed value is not ordinary.

A line may name a value that is not ordinary itself («nata para cocinar»): such a line wants the
canonicals whose non-ordinary values are exactly the ones it named. That is why the verdict also
writes `canonical_product.unusual`, the ids of the agreed values that are not ordinary, of the
separating characteristics whose `plain` is `listed`. A value of a characteristic whose `plain` is
`any` never makes a canonical unusual, since a line without variants already accepts it.

A mixed canonical that is not ordinary anyway keeps in `unusual` the values every product of it
states («recambio eléctrico» in several scents is electric and a refill), so the line naming them
finds it. When one of the characteristics that make it not ordinary has two values («fresa» and
«chocolate»), no value stands for it and `unusual` stays null.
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
    """Write `canonical_product.ordinary` and `unusual` for the canonicals in scope.

    In scope are the canonicals with a leaf, not merged away and with at least one active product,
    all of them or only `canonical_ids`. A full run also clears the verdict of every canonical out
    of scope; a scoped run leaves them as they were. The report counts the canonicals written
    with each verdict, null included. `unusual` travels with the verdict in the same statement:
    the ids of its non-ordinary values, empty for an ordinary canonical and null for an unknown
    one.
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
#: ordinary only when every agreed value is. A characteristic that every product states with a
#: value that is not ordinary (`surely_unusual`) settles it as not ordinary even then. Each
#: characteristic also keeps the id of its agreed value when that value is not ordinary, and the
#: canonical collects them in `unusual`; a
#: characteristic whose `plain` is `any` is left out, since a bare line already accepts its values.
_REFRESH = text(
    """
    with scope as (
        -- While its family is consolidated (decision 0036), a canonical moved to an article type
        -- is judged by the characteristics of the leaf it came from: the lines and sections of
        -- that leaf still read the verdict, and a value only the type separates («molida» on
        -- every ground coffee, a `reserva` read from the name) would change what they take.
        -- One that arrived from elsewhere belongs to the type and is judged by all of it.
        select canon.id,
               case when moved.arrived then canon.category_id
                    else coalesce(moved.old_category_id, canon.category_id) end as category_id,
               moved.old_category_id is not null as moved
        from canonical_product canon
        left join lateral (
            select m.old_category_id, m.arrived
            from category_consolidation_canonical m
            join category_consolidation k on k.id = m.consolidation_id and k.undone_at is null
            where m.canonical_id = canon.id
              and (m.arrived or m.old_category_id <> m.new_category_id)
            order by k.id desc
            limit 1
        ) moved on true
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
           -- One that reached a kept leaf with the leaves that joined it says nothing about
           -- what the leaf already held.
           or (leaf.key = any(characteristic.leaf_keys)
               and (scope.moved or not leaf.key = any(characteristic.widened_keys)))
    ),
    stated as (
        -- A product whose name nobody has read yet (new, or back on sale after months away) says
        -- nothing: without this, one of them turns its canonical's verdict unknown, the variant
        -- key decides, and the bare line keeps only that canonical. It counts once most of its
        -- characteristics are stated; while no product of the canonical is, all of them do.
        select per_product.*,
               bool_or(per_product.known) over (partition by canonical_id) as any_known
        from (
            select applicable.canonical_id, product.id as product_id,
                   2 * count(state.status) >= count(*) as known
            from applicable
            join chain_product product
              on product.canonical_id = applicable.canonical_id and product.is_active
            left join product_characteristic state
                   on state.chain_product_id = product.id
                  and state.characteristic_id = applicable.characteristic_id
            group by applicable.canonical_id, product.id
        ) per_product
    ),
    states as (
        select applicable.canonical_id, applicable.characteristic_id, applicable.accepts_any,
               count(distinct product.id) as products,
               count(state.status) filter (where state.status <> 'unknown') as known,
               count(distinct state.value_key) filter (where state.status = 'value')
                   as values_seen,
               coalesce(bool_or(state.status = 'not_applicable'), false) as without_value,
               coalesce(bool_and(value.ordinary) filter (where state.status = 'value'), true)
                   as all_ordinary,
               coalesce(bool_or(value.ordinary) filter (where state.status = 'value'), false)
                   as any_ordinary,
               min(value.id) filter (where state.status = 'value' and not value.ordinary)
                   as unusual_id
        from applicable
        join (
            select canonical_id, product_id as id from stated where known or not any_known
        ) product
          on product.canonical_id = applicable.canonical_id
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
               bool_and(
                   accepts_any
                   or (known = products and (values_seen + without_value::int <= 1 or all_ordinary))
               ) as agreed,
               bool_and(without_value or accepts_any or all_ordinary) as ordinary,
               bool_or(
                   not accepts_any and known = products and not without_value
                   and values_seen >= 1 and not any_ordinary
               ) as surely_unusual,
               bool_or(
                   not accepts_any and known = products and not without_value
                   and values_seen > 1 and not any_ordinary
               ) as several_unusual,
               coalesce(
                   array_agg(unusual_id order by unusual_id) filter (
                       where not accepts_any and known = products and not without_value
                         and values_seen = 1 and not any_ordinary and unusual_id is not null
                   ),
                   '{}'
               ) as sure_values,
               coalesce(
                   array_agg(unusual_id order by unusual_id)
                       filter (where unusual_id is not null and not accepts_any),
                   '{}'
               ) as unusual
        from states
        group by canonical_id
    ),
    verdict as (
        -- One `verdicts` row per canonical; a canonical with no applicable characteristic gets
        -- none, so its null `agreed` leaves both columns null.
        select scope.id as canonical_id,
               case
                   when verdicts.agreed then verdicts.ordinary
                   when verdicts.surely_unusual then false
               end as ordinary,
               case
                   when verdicts.agreed then verdicts.unusual
                   when verdicts.surely_unusual and not verdicts.several_unusual
                       then verdicts.sure_values
               end as unusual
        from scope
        left join verdicts on verdicts.canonical_id = scope.id
    )
    update canonical_product canon
    set ordinary = verdict.ordinary,
        unusual = verdict.unusual
    from verdict
    where canon.id = verdict.canonical_id
    returning canon.ordinary
    """
)


#: The canonicals out of scope of a full run that still hold a verdict, `unusual` included.
_CLEAR = text(
    """
    update canonical_product canon
    set ordinary = null,
        unusual = null
    where (canon.ordinary is not null or canon.unusual is not null)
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
