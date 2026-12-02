"""Price watcher anomalies and their BI views (ADR 0022, iteration 19 E0a).

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

UPGRADE = r"""
create table price_anomaly (
    id              uuid primary key default uuidv7(),
    run_id          uuid references agent_run(id) on delete set null,
    chain_id        bigint not null references chain(id),
    zone_id         bigint references zone(id),
    product_id      bigint references chain_product(id) on delete set null,
    canonical_id    bigint references canonical_product(id) on delete set null,
    anomaly_kind    text not null check (anomaly_kind in ('price_spike', 'price_drop',
                    'unit_price_outlier', 'shrinkflation', 'promo_anomaly', 'ingest_drop')),
    classification  text not null check (classification in ('market_event', 'data_error',
                    'false_positive', 'needs_review')),
    severity        text not null check (severity in ('low', 'medium', 'high', 'critical')),
    status          text not null default 'open'
                    check (status in ('open', 'acknowledged', 'resolved', 'dismissed')),
    observed_value  numeric(12, 4),
    baseline_value  numeric(12, 4),
    delta_pct       numeric(10, 2),
    summary         text not null,
    evidence_json   jsonb not null default '{}'::jsonb,
    confidence      double precision check (confidence is null or (confidence >= 0 and confidence <= 1)),
    policy_name     text not null,
    model_name      text,
    detected_at     timestamptz not null default now(),
    last_seen_at    timestamptz not null default now(),
    resolved_at     timestamptz
);

-- One open anomaly per (kind, chain, product): the watcher updates it instead of duplicating.
create unique index price_anomaly_open_dedupe_idx
    on price_anomaly (anomaly_kind, chain_id, coalesce(product_id, 0)) where status = 'open';
create index price_anomaly_status_idx on price_anomaly (status, severity, detected_at desc);
create index price_anomaly_chain_idx on price_anomaly (chain_id, detected_at desc);
create index price_anomaly_run_idx on price_anomaly (run_id);

create view bi.v_price_anomaly as
select
    a.id,
    a.run_id,
    a.chain_id,
    chain.code as chain_code,
    chain.name as chain_name,
    a.zone_id,
    a.product_id,
    product.name as product_name,
    a.canonical_id,
    canonical.name as canonical_name,
    a.anomaly_kind,
    a.classification,
    a.severity,
    a.status,
    a.observed_value,
    a.baseline_value,
    a.delta_pct,
    a.summary,
    a.confidence,
    a.policy_name,
    a.model_name,
    a.detected_at,
    a.last_seen_at,
    a.resolved_at
from public.price_anomaly a
join public.chain on chain.id = a.chain_id
left join public.chain_product product on product.id = a.product_id
left join public.canonical_product canonical on canonical.id = a.canonical_id;

create view bi.v_watcher_summary as
select
    run.id as run_id,
    run.status,
    run.policy_name,
    run.model_name,
    run.steps_count,
    run.total_latency_ms,
    run.created_at,
    run.finished_at,
    count(a.id) as anomalies_count,
    count(*) filter (where a.classification = 'market_event') as market_event_count,
    count(*) filter (where a.classification = 'data_error') as data_error_count,
    count(*) filter (where a.classification = 'false_positive') as false_positive_count,
    count(*) filter (where a.classification = 'needs_review') as needs_review_count,
    count(*) filter (where a.severity = 'critical') as critical_count,
    count(*) filter (where a.severity = 'high') as high_count,
    round(
        count(*) filter (where a.classification = 'needs_review')::numeric
            / nullif(count(a.id), 0),
        4
    )::numeric(5, 4) as escalation_rate
from public.agent_run run
left join public.price_anomaly a on a.run_id = run.id
where run.agent_name = 'watcher'
group by
    run.id,
    run.status,
    run.policy_name,
    run.model_name,
    run.steps_count,
    run.total_latency_ms,
    run.created_at,
    run.finished_at;

create view bi.v_market_event as
select
    a.id,
    a.anomaly_kind,
    a.detected_at,
    (a.detected_at at time zone 'Europe/Madrid')::date as detected_date,
    a.status,
    chain.code as chain_code,
    chain.name as chain_name,
    a.product_id,
    product.name as product_name,
    canonical.name as canonical_name,
    coalesce(canonical_category.name, chain_category.name) as category_name,
    a.observed_value,
    a.baseline_value,
    a.delta_pct,
    a.summary,
    case when (a.evidence_json ->> 'previous_price') ~ '^-?[0-9]+(\.[0-9]+)?$'
        then (a.evidence_json ->> 'previous_price')::numeric end as previous_price,
    case when (a.evidence_json ->> 'current_price') ~ '^-?[0-9]+(\.[0-9]+)?$'
        then (a.evidence_json ->> 'current_price')::numeric end as current_price,
    case when (a.evidence_json ->> 'previous_net_content') ~ '^-?[0-9]+(\.[0-9]+)?$'
        then (a.evidence_json ->> 'previous_net_content')::numeric end as previous_net_content,
    case when (a.evidence_json ->> 'current_net_content') ~ '^-?[0-9]+(\.[0-9]+)?$'
        then (a.evidence_json ->> 'current_net_content')::numeric end as current_net_content,
    a.evidence_json ->> 'base_unit' as base_unit,
    case when (a.evidence_json ->> 'peer_chains_moved') ~ '^[0-9]{1,9}$'
        then (a.evidence_json ->> 'peer_chains_moved')::integer end as peer_chains_moved,
    case when (a.evidence_json ->> 'peer_chains_checked') ~ '^[0-9]{1,9}$'
        then (a.evidence_json ->> 'peer_chains_checked')::integer end as peer_chains_checked
from public.price_anomaly a
join public.chain on chain.id = a.chain_id
left join public.chain_product product on product.id = a.product_id
left join public.chain_category cc on cc.id = product.chain_category_id
left join public.category chain_category on chain_category.id = cc.category_id
left join public.canonical_product canonical on canonical.id = a.canonical_id
left join public.category canonical_category on canonical_category.id = canonical.category_id
where a.classification = 'market_event'
  and a.status in ('open', 'resolved');

grant select on bi.v_price_anomaly, bi.v_watcher_summary, bi.v_market_event to bi_reader;
"""

DOWNGRADE = r"""
drop view if exists bi.v_market_event;
drop view if exists bi.v_watcher_summary;
drop view if exists bi.v_price_anomaly;
drop table if exists price_anomaly;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
