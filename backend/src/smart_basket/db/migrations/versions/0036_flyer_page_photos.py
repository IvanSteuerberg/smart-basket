"""A whole flyer page or a «no picture» drawing is not the photo of a product.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-23

The products read from Lidl's flyer kept the picture of their page, so a shelf showed a leaflet
where the cheapest cheese should be. The reader no longer writes it; a downgrade cannot know
which page each product was on and leaves them without a photo, as the reader does. Alimerka's
`default.png` is its drawing for a product without a picture.
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "update chain_product set image_url = null "
        "where image_url like 'https://imgproxy.leaflets.schwarz/%' "
        "or image_url like '%/images/general/default.png'"
    )


def downgrade() -> None:
    pass
