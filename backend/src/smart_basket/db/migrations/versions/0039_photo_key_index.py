"""Find a product photo by the key of its small copy.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-23

`/api/photos` names each copy by the md5 of the photo's address and has to find the address.
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "create index chain_product_photo_key_idx on chain_product (md5(image_url)) "
        "where image_url is not null"
    )


def downgrade() -> None:
    op.execute("drop index chain_product_photo_key_idx")
