"""What silence means for each characteristic (decision 0031).

A name that does not mention a characteristic still says something with its silence:

* a claim (sin lactosa, ahumado, mate) gets its ordinary value (no, natural, sin_efecto);
* a variety, a species or a can liquid of a food gets `sin_especificar`: an unspecified
  article is its own article and never equals a written value;
* a shade or a fragrance gets none: the chain may have cut the name, so the value is unknown.

The column stores the key of one of the characteristic's values, or null when silence is
unknown. The entry agent also records the run that inserted a product's values, so an undo
takes away only those rows and never a value that was already there.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-12
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table characteristic add column silent text;
        alter table product_characteristic add column entry_run_id uuid;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        alter table product_characteristic drop column if exists entry_run_id;
        alter table characteristic drop column if exists silent;
        """
    )
