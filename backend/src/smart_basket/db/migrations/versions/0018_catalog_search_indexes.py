"""Trigram indexes on the folded names the catalog search matches (iteration 21).

The catalog searches products and canonical products by whole words over the name folded the
way `smart_basket.api.products._fold_sql` does (lower case, without accents). Without an index
each search ran the regular expressions over every name. The expressions below must stay equal
to the one `_fold_sql` builds, or the planner stops using the indexes (the search stays correct,
only slower).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-07
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

UPGRADE = r"""
create index chain_product_folded_name_trgm_idx on chain_product using gin (
    translate(lower(name), 'áàäâãéèëêíìïîóòöôõúùüûñç', 'aaaaaeeeeiiiiooooouuuunc') gin_trgm_ops
);
create index canonical_product_folded_name_trgm_idx on canonical_product using gin (
    translate(lower(name), 'áàäâãéèëêíìïîóòöôõúùüûñç', 'aaaaaeeeeiiiiooooouuuunc') gin_trgm_ops
);
"""

DOWNGRADE = r"""
drop index if exists canonical_product_folded_name_trgm_idx;
drop index if exists chain_product_folded_name_trgm_idx;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
