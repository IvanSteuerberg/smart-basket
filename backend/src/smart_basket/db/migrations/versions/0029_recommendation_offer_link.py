"""A saved recommendation lets go of an offer that is replaced or ends.

Each ingestion run replaces the web offers of the products it sees, and the flyer reader replaces
the offers of a flyer, by deleting the old rows. A recommendation item that used one of them kept
a plain reference, so the delete failed and the whole run of that chain was lost (Dia, the night
of 2026-12-12). The item keeps its own price and line total, so it now only drops the link.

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
        alter table recommendation_item
            drop constraint recommendation_item_promotion_id_fkey,
            add constraint recommendation_item_promotion_id_fkey
                foreign key (promotion_id) references promotion on delete set null;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        alter table recommendation_item
            drop constraint recommendation_item_promotion_id_fkey,
            add constraint recommendation_item_promotion_id_fkey
                foreign key (promotion_id) references promotion;
        """
    )
