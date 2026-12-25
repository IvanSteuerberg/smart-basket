"""Whether a canonical is the ordinary article of its leaf, from its family's characteristics.

A list line without a variant («yogur») takes the canonicals that are the ordinary article: the
ones whose separating values are the natural ones, with gluten, whole… The characteristics of
the family (decision 0031) are that written criterion and `canonical_product.ordinary` keeps the
verdict, so the recommender only reads a column instead of comparing variant keys.

The verdict of one canonical, computed from the values of its active products:

* no separating characteristic applies to its leaf (its family has no schema) → null;
* each characteristic is settled when four in five of its products agree: ordinary, when they
  state an ordinary value or `not_applicable` («mermelada» and «confitura» are both what a bare
  line means, so that mix is plain), or were read and say nothing of it (`unknown`: a hand soap
  whose name gives no scent is what «jabón de manos» asks for); not ordinary, when they state
  values that are not («lonchas» and «lonchas extrafinas»). A canonical of over a hundred
  products always holds a misread one, and it must not take the plain article of the shelf
  out of the bare line. With up to four products they all have to agree;
* one characteristic settled as not ordinary makes the canonical `false`, whatever the others say;
* all of them settled as ordinary, or with a `plain` of `any` (a bare line accepts every value of
  it), make it `true`;
* a value that only repeats the name of the canonical's category («tipo: molde» on «Pan de molde»)
  counts as ordinary there;
* otherwise → null: the products disagree, or nobody has read them.

Apart from that verdict, some characteristics say what the article is (`KINDS`: species, flavour,
alcohol). A canonical that states a value of them other than the common one is `particular`: a bare
line may still take it, after the common ones of the same shop. «Chorizo» is pork before wild
boar and a beer has alcohol, though the characteristic accepts any value or the leaf the canonical
came from sold nothing else.

A line may name a value that is not ordinary itself («nata para cocinar»): such a line wants the
canonicals whose non-ordinary values are exactly the ones it named. That is why the verdict also
writes `canonical_product.unusual`, the ids of the agreed values that are not ordinary, of the
separating characteristics whose `plain` is `listed`. A value of a characteristic whose `plain` is
`any` never makes a canonical unusual, since a line without variants already accepts it.

`unusual` keeps the values that settle it («recambio eléctrico» in several scents is electric and
a refill), so the line naming them finds it. When one of the characteristics that make it not
ordinary has two values («fresa» and «chocolate»), neither stands for it and `unusual` is null.
"""

from __future__ import annotations

import argparse
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.db import session_scope

#: The characteristics that say what an article is, and not how it is sold or what it adds.
KINDS = (
    "cereal",
    "especie",
    "ingrediente_base",
    "ingrediente_principal",
    "picante",
    "preparacion",
    "publico",
    "rebozado",
    "relleno",
    "sabor",
    "sabor_estilo",
    "sabor_principal",
    "segunda_fruta",
    "sin_alcohol",
    "tipo_articulo",
    "tipo_de_queso",
    "tipo_producto",
    "variedad",
)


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
        "kinds": list(KINDS),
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


#: A name in lower case and without accents, as names and forms are compared.
_FOLDED = "translate(lower({}), 'áàäâãéèëêíìïîóòöôõúùüûñç', 'aaaaaeeeeiiiiooooouuuunc')"

#: The verdict of every canonical in scope, in one statement. Each product of the canonical is
#: joined once per separating characteristic that applies to its leaf, and `states` counts how
#: many products state each side of it. A characteristic whose `plain` is `any` settles nothing,
#: since a bare line already accepts its values. `unusual` collects, of the characteristics that
#: make the canonical not ordinary, the value that nearly all its products share.
_REFRESH = text(
    r"""
    with scope as (
        -- While its family is consolidated (decision 0036), a canonical moved to an article type
        -- is judged by the characteristics of the leaf it came from: the lines and sections of
        -- that leaf still read the verdict, and a value only the type separates («molida» on
        -- every ground coffee, a `reserva` read from the name) would change what they take.
        -- One that arrived from elsewhere belongs to the type and is judged by all of it.
        select canon.id, shelf.name as shelf_name,
               case when moved.arrived then canon.category_id
                    else coalesce(moved.old_category_id, canon.category_id) end as category_id,
               moved.old_category_id is not null as moved
        from canonical_product canon
        join category shelf on shelf.id = canon.category_id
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
        select scope.id as canonical_id, characteristic.id as characteristic_id, scope.shelf_name,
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
    shelf as materialized (
        select distinct shelf_name, characteristic_id, ' ' || __shelf__ || ' ' as folded
        from applicable
        where shelf_name !~ '( y | e |,|/)'
    ),
    own as materialized (
        -- What the shelf is called is no distinction on it: «molde» on «Pan de molde». A name that
        -- joins two articles («Zumo y bebida multifrutas») does not say which one is the plain.
        select shelf.shelf_name, value.id as value_id
        from shelf
        join characteristic_value value on value.characteristic_id = shelf.characteristic_id
         and not value.ordinary
         and exists (
            select 1 from unnest(value.forms) form
            where form ~ '^[[:alpha:]]'
              and (strpos(shelf.folded, ' ' || __form__ || ' ') > 0
                   or strpos(shelf.folded, ' ' || __form__ || 's ') > 0
                   or strpos(shelf.folded, ' ' || __form__ || 'es ') > 0)
        )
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
               count(*) as products,
               count(*) filter (where state.status in ('not_applicable', 'unknown')
                                   or value.ordinary or own.value_id is not null) as ordinary,
               count(*) filter (where state.status = 'value' and not value.ordinary
                                  and own.value_id is null) as unusual,
               mode() within group (order by value.id)
                   filter (where not value.ordinary and own.value_id is null) as unusual_id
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
        left join own on own.shelf_name = applicable.shelf_name and own.value_id = value.id
        group by applicable.canonical_id, applicable.characteristic_id, applicable.accepts_any
    ),
    settled as (
        select states.canonical_id, states.accepts_any, states.unusual_id,
               5 * states.ordinary >= 4 * states.products as ordinary,
               not states.accepts_any and 5 * states.unusual >= 4 * states.products as unusual,
               5 * shared.products >= 4 * states.products as same_value
        from states
        left join lateral (
            select count(*) as products
            from chain_product product
            join product_characteristic state
              on state.chain_product_id = product.id
             and state.characteristic_id = states.characteristic_id and state.status = 'value'
            join characteristic_value value
              on value.id = states.unusual_id and value.key = state.value_key
            where product.canonical_id = states.canonical_id and product.is_active
        ) shared on states.unusual > 0
    ),
    verdicts as (
        select canonical_id,
               case when bool_or(unusual) then false
                    when bool_and(ordinary or accepts_any) then true
               end as ordinary,
               coalesce(bool_or(unusual and not same_value), false) as several_unusual,
               coalesce(array_agg(unusual_id order by unusual_id)
                            filter (where unusual and same_value), '{}') as unusual
        from settled
        group by canonical_id
    ),
    kinds as (
        -- What the article is (its species, its flavour, whether it has alcohol) judged by the
        -- type it is in now, whatever leaf it came from: the alcohol-free beers fill a leaf where
        -- having none is no distinction, and a line for a beer still means one that has it.
        select scope.id as canonical_id, scope.shelf_name, characteristic.id as characteristic_id
        from scope
        join canonical_product canon on canon.id = scope.id
        join category leaf on leaf.id = canon.category_id
        join category_closure closure on closure.descendant_id = leaf.id
        join category family on family.id = closure.ancestor_id and family.level = 2
        join characteristic on characteristic.family_category_id = family.id
                           and characteristic.role = 'separates'
                           and characteristic.key = any(cast(:kinds as text[]))
        where (cardinality(characteristic.leaf_keys) = 0
               or leaf.key = any(characteristic.leaf_keys))
          and (characteristic.plain <> 'any' or exists (
              select 1 from characteristic_value common
              where common.characteristic_id = characteristic.id and common.ordinary
                and common.key <> 'sin_especificar'
          ))
    ),
    particulars as (
        select distinct canonical_id
        from (
            select kinds.canonical_id
            from kinds
            join chain_product product
              on product.canonical_id = kinds.canonical_id and product.is_active
            left join product_characteristic state
                   on state.chain_product_id = product.id
                  and state.characteristic_id = kinds.characteristic_id
            left join characteristic_value value
                   on value.characteristic_id = kinds.characteristic_id
                  and value.key = state.value_key
            left join own on own.shelf_name = kinds.shelf_name and own.value_id = value.id
            group by kinds.canonical_id, kinds.characteristic_id
            having 5 * count(*) filter (
                where state.status = 'value' and not value.ordinary and own.value_id is null
            ) >= 4 * count(*)
        ) odd
    ),
    verdict as (
        -- One `verdicts` row per canonical; a canonical with no applicable characteristic gets
        -- none, which leaves both columns null.
        select scope.id as canonical_id,
               verdicts.ordinary,
               particulars.canonical_id is not null as particular,
               case when verdicts.ordinary is not null and not verdicts.several_unusual
                    then verdicts.unusual end as unusual
        from scope
        left join verdicts on verdicts.canonical_id = scope.id
        left join particulars on particulars.canonical_id = scope.id
    )
    update canonical_product canon
    set ordinary = verdict.ordinary,
        unusual = verdict.unusual,
        particular = verdict.particular
    from verdict
    where canon.id = verdict.canonical_id
    returning canon.ordinary
    """.replace("__shelf__", _FOLDED.format("shelf_name")).replace(
        "__form__", _FOLDED.format("form")
    )
)


#: The canonicals out of scope of a full run that still hold a verdict, `unusual` included.
_CLEAR = text(
    """
    update canonical_product canon
    set ordinary = null,
        unusual = null,
        particular = false
    where (canon.ordinary is not null or canon.unusual is not null or canon.particular)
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
