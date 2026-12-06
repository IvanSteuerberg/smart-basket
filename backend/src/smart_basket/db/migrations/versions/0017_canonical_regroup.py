"""Reversible canonical regroup from a verified product grouping (iteration 21 E7).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-06
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

UPGRADE = r"""
create table canonical_regroup (
    id          bigint generated always as identity primary key,
    run_id      uuid references agent_run(id) on delete set null,
    source      text not null,
    summary     jsonb not null default '{}'::jsonb,
    created_at  timestamptz not null default now(),
    undone_at   timestamptz
);

create table canonical_regroup_move (
    regroup_id        bigint not null references canonical_regroup(id) on delete cascade,
    chain_product_id  bigint not null references chain_product(id) on delete cascade,
    from_canonical_id bigint not null references canonical_product(id),
    to_canonical_id   bigint not null references canonical_product(id),
    primary key (regroup_id, chain_product_id)
);
create index canonical_regroup_move_product_idx on canonical_regroup_move (chain_product_id);

create table canonical_regroup_canonical (
    regroup_id       bigint not null references canonical_regroup(id) on delete cascade,
    canonical_id     bigint not null references canonical_product(id),
    action           text not null check (action in ('created', 'updated', 'retired')),
    old_name         text,
    old_category_id  bigint,
    old_variant_key  text,
    old_merged_into  bigint,
    primary key (regroup_id, canonical_id)
);

create or replace view bi.v_catalog_regroup as
select
    r.id,
    r.run_id,
    (select count(*) from public.canonical_regroup_move m
      where m.regroup_id = r.id)::integer as products_moved,
    (select count(*) from public.canonical_regroup_canonical c
      where c.regroup_id = r.id and c.action = 'created')::integer as canonicals_created,
    (select count(*) from public.canonical_regroup_canonical c
      where c.regroup_id = r.id and c.action = 'updated')::integer as canonicals_updated,
    (select count(*) from public.canonical_regroup_canonical c
      where c.regroup_id = r.id and c.action = 'retired')::integer as canonicals_retired,
    r.created_at,
    r.undone_at,
    r.undone_at is null as active
from public.canonical_regroup r;

grant select on bi.v_catalog_regroup to bi_reader;
"""

DOWNGRADE = r"""
drop view if exists bi.v_catalog_regroup;
drop table if exists canonical_regroup_canonical;
drop table if exists canonical_regroup_move;
drop table if exists canonical_regroup;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
