"""What the bare word of a vague category usually means.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-23

«Queso» used to buy the cheapest of any cheese, and «pollo» a chicken carcass. The seed now says
which leaves a bare word stands for (sliced cheese, breast), so the line needs no question.
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table category add column usual text[] not null default '{}'")


def downgrade() -> None:
    op.execute("alter table category drop column usual")
