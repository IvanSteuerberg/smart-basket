"""The characteristic values of each canonical, for the new navigation (decision 0031).

The list filters canonicals by the values of their characteristics, and it needs them in one
column instead of aggregating `product_characteristic` on every page. `canonical_product.facets`
keeps an object `{"<characteristic key>": ["<value key>", …]}`: the distinct values, sorted, of
the active products of the canonical, of every role (`separates`, `filter`, `price`).

The column is written by `smart_basket.matching.canonical_facets`.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-12
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table canonical_product
            add column facets jsonb not null default '{}'::jsonb;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        alter table canonical_product drop column facets;
        """
    )
