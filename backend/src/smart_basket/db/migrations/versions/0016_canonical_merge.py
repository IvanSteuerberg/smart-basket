"""Canonical merges, variant attribute classes and hybrid search (iteration 21 E0a).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-06
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

UPGRADE = r"""
create extension if not exists pg_trgm;
create index canonical_product_name_trgm_idx on canonical_product using gin (name gin_trgm_ops);

create table canonical_merge (
    id                  bigint generated always as identity primary key,
    target_canonical_id bigint not null references canonical_product(id),
    kind                text not null check (kind in ('key', 'judged')),
    run_id              uuid references agent_run(id) on delete set null,
    -- [{"canonical_id": 123, "product_ids": [1, 2]}, ...]
    sources             jsonb not null check (jsonb_typeof(sources) = 'array'),
    target_created      boolean not null default false,
    reason              text,
    created_at          timestamptz not null default now(),
    undone_at           timestamptz
);
create index canonical_merge_target_idx on canonical_merge (target_canonical_id);
create index canonical_merge_run_idx on canonical_merge (run_id);

-- Class of each variant_key token: only identity and unit tokens separate canonicals.
create table variant_attribute (
    token         text primary key,
    class         text not null check (class in ('identity', 'unit', 'preference', 'size')),
    -- Canonical spelling of an identity token ('chocolate' -> 'sabor:chocolate'); NULL keeps it.
    normalized_to text,
    source        text not null check (source in ('rule', 'llm', 'author')),
    model         text,
    updated_at    timestamptz not null default now()
);

alter table chain_product add column preference_tags text[] not null default '{}';
alter table canonical_product add column name_embedding vector(768);
update canonical_product set name_embedding = embedding where embedding is not null;

create table catalog_auto_audit (
    id          bigint generated always as identity primary key,
    day         date not null,
    sample_size integer not null check (sample_size > 0),
    correct     integer not null check (correct >= 0 and correct <= sample_size),
    tau         numeric(5, 4) not null check (tau >= 0 and tau <= 1),
    judge_model text not null,
    -- [{"product_id": 1, "canonical_id": 2, "verdict": "correct" | "wrong" | "unsure", "reason": "..."}]
    details     jsonb not null default '[]'::jsonb check (jsonb_typeof(details) = 'array'),
    created_at  timestamptz not null default now()
);
create index catalog_auto_audit_day_idx on catalog_auto_audit (day);

create table agent_threshold (
    name       text primary key,
    value      numeric(5, 4) not null check (value >= 0 and value <= 1),
    reason     text,
    updated_at timestamptz not null default now()
);

create or replace view bi.v_catalog_merge as
select
    m.id,
    m.target_canonical_id,
    m.kind,
    m.run_id,
    jsonb_array_length(m.sources) as sources_count,
    coalesce((
        select sum(jsonb_array_length(source -> 'product_ids'))
        from jsonb_array_elements(m.sources) as source
        -- A malformed source must not break the whole view.
        where jsonb_typeof(source -> 'product_ids') = 'array'
    ), 0)::integer as products_moved,
    m.target_created,
    m.created_at,
    m.undone_at,
    m.undone_at is null as active
from public.canonical_merge m;

grant select on bi.v_catalog_merge to bi_reader;
"""

DOWNGRADE = r"""
drop view if exists bi.v_catalog_merge;
drop table if exists agent_threshold;
drop table if exists catalog_auto_audit;
alter table canonical_product drop column if exists name_embedding;
alter table chain_product drop column if exists preference_tags;
drop table if exists variant_attribute;
drop table if exists canonical_merge;
drop index if exists canonical_product_name_trgm_idx;
drop extension if exists pg_trgm;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
