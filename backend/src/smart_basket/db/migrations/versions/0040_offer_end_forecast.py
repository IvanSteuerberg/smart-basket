"""What was foreseen of each offer with a published last day, and what its price did (FR-45).

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-24

A row is written while the offer is on, so the forecast cannot know the answer, and it is filled in
with the first price read once the offer is over. `backfilled` marks the offers that ended before
the table existed.
"""

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table offer_end_forecast (
            id bigint generated always as identity primary key,
            chain_product_id bigint not null references chain_product (id) on delete cascade,
            zone_id bigint not null references zone (id) on delete cascade,
            ends_on date not null,
            made_on date not null,
            price numeric(10, 2) not null check (price > 0),
            price_per_unit numeric(12, 4),
            expected_share numeric(4, 3),
            backfilled boolean not null default false,
            checked_on date,
            later_price numeric(10, 2),
            outcome text check (outcome in ('rose', 'same', 'fell', 'gone', 'unread')),
            unique (chain_product_id, zone_id, ends_on),
            check (made_on <= ends_on),
            check ((outcome is null) = (checked_on is null)),
            check ((outcome in ('rose', 'same', 'fell')) = (later_price is not null))
        )
        """
    )
    op.execute(
        "create index offer_end_forecast_open on offer_end_forecast (ends_on) where outcome is null"
    )
    op.execute(
        """
        create view bi.v_offer_end_outcome as
        select c.name as chain, f.ends_on, f.backfilled,
               count(*) as offers,
               count(*) filter (where f.outcome in ('rose', 'same', 'fell')) as compared,
               count(*) filter (where f.outcome = 'rose') as rose,
               count(*) filter (where f.outcome = 'same') as same,
               count(*) filter (where f.outcome = 'fell') as fell,
               count(*) filter (where f.outcome in ('gone', 'unread')) as not_compared,
               count(*) filter (where f.outcome is null) as pending,
               round(avg(f.expected_share), 3) as expected_share,
               round(avg(f.later_price / f.price - 1), 4) as average_change
        from offer_end_forecast f
        join chain_product cp on cp.id = f.chain_product_id
        join chain c on c.id = cp.chain_id
        group by c.name, f.ends_on, f.backfilled
        """
    )
    op.execute("grant select on bi.v_offer_end_outcome to bi_reader")


def downgrade() -> None:
    op.execute("drop view bi.v_offer_end_outcome")
    op.execute("drop table offer_end_forecast")
