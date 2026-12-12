"""The values that make a canonical not ordinary (decision 0031).

A list line without a variant takes the canonicals whose separating values are the ordinary
ones. A line that names a value which is not ordinary («nata para cocinar») wants instead the
canonicals whose non-ordinary values are exactly the ones it named: «Nata para cocinar», but not
«Nata ligera para cocinar» nor «Nata de soja», unless no exact one is sold.

The column keeps the ids of the `characteristic_value` rows that make the canonical not ordinary,
so the recommender reads them and matches them against the words of the line. It is null when
`ordinary` is null (nothing is known yet) and empty when the canonical is ordinary.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-12
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table canonical_product add column unusual bigint[];
        """
    )


def downgrade() -> None:
    op.execute(
        """
        alter table canonical_product drop column unusual;
        """
    )
