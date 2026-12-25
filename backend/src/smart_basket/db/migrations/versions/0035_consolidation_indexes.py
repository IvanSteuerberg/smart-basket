"""Indexes to translate the leaves of a request to article types (I24, decision 0036).

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-23

Every recommendation asks which canonicals its leaves meant. The keys of the consolidation
tables start with the consolidation, so those questions read whole tables.
"""

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

_INDEXES = {
    "category_consolidation_canonical_old_idx": "category_consolidation_canonical (old_category_id)",
    "category_consolidation_canonical_new_idx": (
        "category_consolidation_canonical (new_category_id, canonical_id)"
    ),
    "category_consolidation_leaf_new_idx": "category_consolidation_leaf (new_category_id)",
    "category_consolidation_link_category_idx": "category_consolidation_link (category_id)",
}


def upgrade() -> None:
    for name, target in _INDEXES.items():
        op.execute(f"create index if not exists {name} on {target}")


def downgrade() -> None:
    for name in _INDEXES:
        op.execute(f"drop index if exists {name}")
