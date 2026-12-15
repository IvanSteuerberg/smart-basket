"""Reversible consolidation of a family's leaves into disjoint article types (decision 0036).

Iteration 24 replaces the fine leaves of a family («Queso gouda», «Queso en lonchas», «Queso de
oveja») by mutually exclusive article types («Queso») plus the values of its characteristics. A
consolidation moves every canonical of an old leaf to its new type and writes on its products the
values the old leaf's name implied (`presentacion = lonchas`), so nothing the leaf said is lost.
Everything it changes is recorded here, so one command takes a whole family back:

* `category_consolidation`: one row per applied table «old leaf → new type + implied values» of a
  family, with the table as read, its summary and `undone_at`.
* `category_consolidation_leaf`: the old leaves of the table, the type each goes to and the values
  it implies. It is also the translation a reader of old leaves (the preprocessor's lexicon, a
  section rule) uses while the iteration runs in hybrid mode.
* `category_consolidation_canonical`: each canonical moved, and each retired canonical whose
  `variant_key` was changed so it would not collide with a twin in the new type.
* `category_consolidation_value`: each characteristic value written on a product, with the row it
  replaced (none, or an `unknown` one) so undo restores it exactly.
* `category_consolidation_link`: the sibling-leaf links of decision 0030 the consolidation removed
  because their leaf no longer holds anything.

`product_characteristic` gains `source = 'leaf_migration'` and `consolidation_id`, so a value a
leaf implied is told apart from one a rule, the models or the author decided.

The downgrade refuses while a consolidation is active or a value it wrote is still in place: undo
them first (`smart-basket-catalog-agent undo-consolidation`).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-15
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

UPGRADE = r"""
create table category_consolidation (
    id                  bigint generated always as identity primary key,
    run_id              uuid references agent_run (id) on delete set null,
    family_category_id  bigint not null references category (id),
    source              text not null,
    mapping             jsonb not null,
    summary             jsonb not null default '{}'::jsonb,
    created_at          timestamptz not null default now(),
    undone_at           timestamptz
);
-- One active consolidation per family: a revised table is applied after undoing the old one.
create unique index category_consolidation_active_family_idx
    on category_consolidation (family_category_id) where undone_at is null;

create table category_consolidation_leaf (
    consolidation_id  bigint not null references category_consolidation (id) on delete cascade,
    old_category_id   bigint not null references category (id),
    new_category_id   bigint not null references category (id),
    implied_values    jsonb not null default '{}'::jsonb,
    primary key (consolidation_id, old_category_id),
    check (old_category_id <> new_category_id)
);
create index category_consolidation_leaf_old_idx
    on category_consolidation_leaf (old_category_id);

create table category_consolidation_canonical (
    consolidation_id  bigint not null references category_consolidation (id) on delete cascade,
    canonical_id      bigint not null references canonical_product (id),
    old_category_id   bigint not null references category (id),
    new_category_id   bigint not null references category (id),
    old_variant_key   text not null,
    new_variant_key   text not null,
    primary key (consolidation_id, canonical_id),
    check (old_category_id <> new_category_id or old_variant_key <> new_variant_key)
);
create index category_consolidation_canonical_idx
    on category_consolidation_canonical (canonical_id);

create table category_consolidation_value (
    consolidation_id    bigint not null references category_consolidation (id) on delete cascade,
    chain_product_id    bigint not null references chain_product (id) on delete cascade,
    characteristic_id   bigint not null references characteristic (id) on delete cascade,
    value_key           text,
    status              text not null default 'value'
                        check (status in ('value', 'not_applicable')),
    via_category_id     bigint not null references category (id),
    old_status          text check (old_status in ('value', 'not_applicable', 'unknown')),
    old_value_key       text,
    old_source          text,
    old_models          text[],
    old_schema_version  integer,
    old_entry_run_id    uuid,
    old_created_at      timestamptz,
    primary key (consolidation_id, chain_product_id, characteristic_id),
    check ((status = 'value') = (value_key is not null)),
    check ((old_status is null) = (old_source is null))
);

create table category_consolidation_link (
    consolidation_id  bigint not null references category_consolidation (id) on delete cascade,
    canonical_id      bigint not null references canonical_product (id) on delete cascade,
    category_id       bigint not null references category (id),
    accepted          boolean not null,
    source            text not null,
    model             text,
    batch             text,
    created_at        timestamptz not null,
    primary key (consolidation_id, canonical_id, category_id)
);

alter table product_characteristic drop constraint product_characteristic_source_check;
alter table product_characteristic add constraint product_characteristic_source_check
    check (source in ('rule', 'agreed', 'tiebreak', 'author', 'leaf_migration'));
alter table product_characteristic
    add column consolidation_id bigint
        references category_consolidation (id) on delete set null;
"""

DOWNGRADE = r"""
do $$
begin
    if exists (select 1 from category_consolidation where undone_at is null) then
        raise exception 'active category consolidations: undo them before downgrading 0032';
    end if;
    if exists (select 1 from product_characteristic where source = 'leaf_migration') then
        raise exception 'leaf_migration values left: undo their consolidation before downgrading 0032';
    end if;
end
$$;

alter table product_characteristic drop column if exists consolidation_id;
alter table product_characteristic drop constraint product_characteristic_source_check;
alter table product_characteristic add constraint product_characteristic_source_check
    check (source in ('rule', 'agreed', 'tiebreak', 'author'));
drop table if exists category_consolidation_link;
drop table if exists category_consolidation_value;
drop table if exists category_consolidation_canonical;
drop table if exists category_consolidation_leaf;
drop table if exists category_consolidation;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
