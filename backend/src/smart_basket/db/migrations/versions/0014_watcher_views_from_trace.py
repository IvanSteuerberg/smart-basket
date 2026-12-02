"""Watcher BI views read each run's own trace steps (ADR 0022, iteration 19 E4).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

UPGRADE = r"""
-- An older run keeps its own counts: they come from its steps, not from the anomalies whose
-- `run_id` a later sweep moves.
create or replace view bi.v_watcher_summary as
with steps as (
    select
        run_id,
        count(*) filter (
            where error is null and chosen_action in ('registrar_alerta', 'marcar_error_dato',
                                                      'marcar_falso_positivo', 'escalar_revision')
        ) as anomalies_count,
        count(*) filter (where error is null and chosen_action = 'registrar_alerta')
            as market_event_count,
        count(*) filter (where error is null and chosen_action = 'marcar_error_dato')
            as data_error_count,
        count(*) filter (where error is null and chosen_action = 'marcar_falso_positivo')
            as false_positive_count,
        count(*) filter (where error is null and chosen_action = 'escalar_revision')
            as needs_review_count,
        count(*) filter (
            where error is null
              and chosen_action in ('registrar_alerta', 'marcar_error_dato',
                                    'marcar_falso_positivo', 'escalar_revision')
              and observation_json ->> 'severity' = 'critical'
        ) as critical_count,
        count(*) filter (
            where error is null
              and chosen_action in ('registrar_alerta', 'marcar_error_dato',
                                    'marcar_falso_positivo', 'escalar_revision')
              and observation_json ->> 'severity' = 'high'
        ) as high_count
    from public.agent_step
    group by run_id
)
select
    run.id as run_id,
    run.status,
    run.policy_name,
    run.model_name,
    run.steps_count,
    run.total_latency_ms,
    run.created_at,
    run.finished_at,
    coalesce(steps.anomalies_count, 0) as anomalies_count,
    coalesce(steps.market_event_count, 0) as market_event_count,
    coalesce(steps.data_error_count, 0) as data_error_count,
    coalesce(steps.false_positive_count, 0) as false_positive_count,
    coalesce(steps.needs_review_count, 0) as needs_review_count,
    coalesce(steps.critical_count, 0) as critical_count,
    coalesce(steps.high_count, 0) as high_count,
    round(
        coalesce(steps.needs_review_count, 0)::numeric
            / nullif(coalesce(steps.anomalies_count, 0), 0),
        4
    )::numeric(5, 4) as escalation_rate
from public.agent_run run
left join steps on steps.run_id = run.id
where run.agent_name = 'watcher';

-- Ingest incidents are data-health signals, not market information.
create or replace view bi.v_market_event as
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
  and a.status in ('open', 'resolved')
  and a.anomaly_kind in ('price_spike', 'price_drop', 'promo_anomaly', 'shrinkflation',
                         'unit_price_outlier');

grant select on bi.v_watcher_summary, bi.v_market_event to bi_reader;
"""

DOWNGRADE = r"""
create or replace view bi.v_watcher_summary as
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

create or replace view bi.v_market_event as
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

grant select on bi.v_watcher_summary, bi.v_market_event to bi_reader;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
