"""Which canonicals are a particular kind of what a bare line accepts (decision 0040).

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-25

A line that names no species accepts any, and the cheapest «chorizo» of a shop could be the wild
boar one. `canonical_ordinary` marks the canonicals whose species, flavour or variety is not the
common one, and the recommender offers them after the common ones of the same shop.
"""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table canonical_product add column particular boolean not null default false")


def downgrade() -> None:
    op.execute("alter table canonical_product drop column particular")
