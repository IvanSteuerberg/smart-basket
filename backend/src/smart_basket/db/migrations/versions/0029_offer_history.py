"""Keep the history of web offers and the previous price a chain announces (I22 C0).

A dated web offer used to be deleted from `promotion` as soon as a run saw the product without
it, so the price watcher could not tell an ended offer from a spike. The offer rows now stay
with their dates, and `price_current` remembers the previous price Mercadona announces when it
lowers one.

`promotion_target` and `promotion_zone` are separate tables, so «at most one window covering a
day per product and zone» is enforced in the store; the partial index only speeds up finding a
product's price windows.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-12
"""

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table price_current add column announced_previous_price numeric(10, 2)
            check (announced_previous_price >= 0);
        create index promotion_price_window_lookup_idx
            on promotion (source, chain_id, source_ref) where applied_in_price;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        drop index if exists promotion_price_window_lookup_idx;
        alter table price_current drop column if exists announced_previous_price;
        """
    )
