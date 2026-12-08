"""Every measure a product states, and the stated size of a product compared in another one.

Chains give the size of the same product by weight, by volume or by count, so the canonicals of
one product were kept apart by unit (decision 0027). A canonical now holds them together and
compares its products in one unit (decision 0029). `measures` holds every measure a product
states for its whole package (`{"kg": "0.1840", "ud": "16.0000"}`). `base_quantity`, `base_unit`
and `pack_count` stay the size a product is compared by: the size the chain states, or that
size in the unit of its canonical. Only in the second case `stated_quantity`, `stated_unit` and
`stated_pack_count` keep the size the chain states; they are null for every other product, so
whoever writes a size without knowing about them writes a stated size.
`smart_basket.matching.comparable.sync_comparable_sizes` derives all of it. The downgrade
restores the stated sizes and their unit prices.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

UPGRADE = r"""
alter table chain_product
    add column stated_quantity numeric(12, 4),
    add column stated_unit text,
    add column stated_pack_count integer,
    add column measures jsonb not null default '{}',
    add constraint chain_product_stated_quantity_check check (stated_quantity > 0),
    add constraint chain_product_stated_unit_check check (stated_unit in ('kg', 'l', 'ud')),
    add constraint chain_product_stated_pack_count_check check (stated_pack_count >= 1),
    add constraint chain_product_stated_check check (
        (stated_quantity is null) = (stated_unit is null)
        and (stated_quantity is null) = (stated_pack_count is null)
    ),
    add constraint chain_product_stated_sized_check check (
        stated_quantity is null or base_quantity is not null
    );
"""

DOWNGRADE = r"""
update price_current pc
set price_per_unit = round(pc.price / (p.stated_quantity * p.stated_pack_count), 4)
from chain_product p
where p.id = pc.chain_product_id and p.stated_quantity is not null;
update chain_product
set base_quantity = stated_quantity, base_unit = stated_unit, pack_count = stated_pack_count
where stated_quantity is not null;
alter table chain_product
    drop column measures,
    drop column stated_pack_count,
    drop column stated_unit,
    drop column stated_quantity;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
