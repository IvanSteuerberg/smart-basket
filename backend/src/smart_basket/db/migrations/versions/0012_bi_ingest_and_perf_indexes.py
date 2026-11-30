"""BI views over ingest runs and canonical prices, plus read-path performance indexes.

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UPGRADE = r"""
create index if not exists chain_product_zone_zone_avail_idx
    on public.chain_product_zone (zone_id, chain_product_id) where is_available;

create index if not exists price_current_zone_product_idx
    on public.price_current (zone_id, chain_product_id);

create or replace view bi.v_ingest_run as
select
    ir.id,
    ir.chain_id,
    c.code as chain_code,
    c.name as chain_name,
    ir.zone_id,
    z.code as zone_code,
    ir.kind,
    ir.started_at,
    ir.finished_at,
    ir.status,
    ir.products_seen,
    ir.prices_changed,
    case
        when jsonb_typeof(ir.errors) = 'array' then jsonb_array_length(ir.errors)
        else 0
    end as error_count,
    round(extract(epoch from (now() - coalesce(ir.finished_at, ir.started_at))) / 3600.0, 2) as age_hours
from public.ingest_run ir
join public.chain c on c.id = ir.chain_id
left join public.zone z on z.id = ir.zone_id;

create or replace view bi.v_price_current_canonical as
select
    cp.canonical_id,
    canon.name as canonical_name,
    canon.variant_key,
    canon.category_id,
    cat.key as category_key,
    cat.name as category_name,
    cp.chain_id,
    c.code as chain_code,
    c.name as chain_name,
    pc.zone_id,
    cp.base_unit,
    min(pc.price) as min_price,
    min(pc.price_per_unit) as min_price_per_unit,
    avg(pc.price_per_unit)::numeric(12, 4) as mean_price_per_unit,
    count(distinct cp.id)::integer as products,
    max(pc.last_seen_at) as last_seen_at
from public.chain_product cp
join public.canonical_product canon on canon.id = cp.canonical_id
join public.category cat on cat.id = canon.category_id
join public.chain c on c.id = cp.chain_id
join public.chain_product_zone cpz
  on cpz.chain_product_id = cp.id and cpz.is_available
join public.price_current pc
  on pc.chain_product_id = cp.id and pc.zone_id = cpz.zone_id
where cp.is_active
  and cp.canonical_id is not null
  and pc.price_per_unit is not null
group by
    cp.canonical_id, canon.name, canon.variant_key, canon.category_id,
    cat.key, cat.name, cp.chain_id, c.code, c.name, pc.zone_id, cp.base_unit;

grant select on bi.v_ingest_run, bi.v_price_current_canonical to bi_reader;
"""

DOWNGRADE = r"""
drop view if exists bi.v_price_current_canonical;
drop view if exists bi.v_ingest_run;
drop index if exists public.price_current_zone_product_idx;
drop index if exists public.chain_product_zone_zone_avail_idx;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
