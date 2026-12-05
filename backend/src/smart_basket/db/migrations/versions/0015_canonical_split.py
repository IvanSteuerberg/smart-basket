"""Canonical splits, LLM token usage and embedding model (iteration 20 E0a).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-05
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

UPGRADE = r"""
create table canonical_split (
    id                  bigint generated always as identity primary key,
    source_canonical_id bigint not null references canonical_product(id),
    kind                text not null check (kind in ('unit', 'segment')),
    run_id              uuid references agent_run(id) on delete set null,
    -- [{"canonical_id": 123, "created": true, "product_ids": [1, 2]}, ...]
    children            jsonb not null check (jsonb_typeof(children) = 'array'),
    reason              text,
    created_at          timestamptz not null default now(),
    undone_at           timestamptz
);
create index canonical_split_source_idx on canonical_split (source_canonical_id);
create index canonical_split_run_idx on canonical_split (run_id);

create table llm_usage (
    id                  bigint generated always as identity primary key,
    component           text not null,
    provider            text not null,
    model               text not null,
    input_tokens        integer not null default 0 check (input_tokens >= 0),
    cached_input_tokens integer not null default 0 check (cached_input_tokens >= 0),
    output_tokens       integer not null default 0 check (output_tokens >= 0),
    thinking_tokens     integer not null default 0 check (thinking_tokens >= 0),
    batch               boolean not null default false,
    latency_ms          integer not null default 0 check (latency_ms >= 0),
    error               text,
    created_at          timestamptz not null default now()
);
create index llm_usage_created_idx on llm_usage (created_at);

alter table canonical_product add column embedding_model text;
alter table chain_product add column embedding_model text;
update canonical_product set embedding_model = 'gemini-embedding-001' where embedding is not null;
update chain_product set embedding_model = 'gemini-embedding-001' where embedding is not null;

create or replace view bi.v_catalog_split as
select
    s.id,
    s.source_canonical_id,
    s.kind,
    s.run_id,
    jsonb_array_length(s.children) as children_count,
    coalesce((
        select sum(jsonb_array_length(child -> 'product_ids'))
        from jsonb_array_elements(s.children) as child
        -- a malformed child (null or scalar product_ids) must not break the whole view
        where jsonb_typeof(child -> 'product_ids') = 'array'
    ), 0)::integer as products_moved,
    s.created_at,
    s.undone_at,
    s.undone_at is null as active
from public.canonical_split s;

-- Estimated cost in USD per million tokens. DeepSeek at its peak price (conservative);
-- embeddings through OpenCode Go at list price. Unknown models cost NULL, not 0.
create or replace view bi.v_llm_usage_daily as
with prices (model, input_usd, cached_usd, output_usd) as (
    values
        ('deepseek-flash',          0.30::numeric, 0.006::numeric, 1.20::numeric),
        ('gemini-3.5-flash-lite',   0.30,          0.03,           2.50),
        ('gemini-embedding-001',    0.15,          0.15,           0),
        ('gemini-embedding-2',      0.20,          0.20,           0),
        ('text-embedding-3-small',  0.02,          0.02,           0),
        ('qwen3-embedding-8b',      0.01,          0.01,           0)
)
select
    (u.created_at at time zone 'Europe/Madrid')::date as day,
    u.component,
    u.provider,
    u.model,
    count(*)::integer as calls,
    count(*) filter (where u.error is not null)::integer as errors,
    sum(u.input_tokens)::bigint as input_tokens,
    sum(u.cached_input_tokens)::bigint as cached_input_tokens,
    sum(u.output_tokens)::bigint as output_tokens,
    sum(u.thinking_tokens)::bigint as thinking_tokens,
    round(
        (sum(greatest(u.input_tokens - u.cached_input_tokens, 0)) * p.input_usd
         + sum(u.cached_input_tokens) * p.cached_usd
         + sum(u.output_tokens + u.thinking_tokens) * p.output_usd) / 1000000.0,
        6
    ) as estimated_cost_usd
from public.llm_usage u
left join prices p on p.model = u.model
group by 1, 2, 3, 4, p.input_usd, p.cached_usd, p.output_usd;

grant select on bi.v_catalog_split, bi.v_llm_usage_daily to bi_reader;
"""

DOWNGRADE = r"""
drop view if exists bi.v_llm_usage_daily;
drop view if exists bi.v_catalog_split;
alter table chain_product drop column if exists embedding_model;
alter table canonical_product drop column if exists embedding_model;
drop table if exists llm_usage;
drop table if exists canonical_split;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
