"""Whether a canonical is the ordinary article of its leaf (decision 0031).

A list line without a variant («yogur») takes the canonicals whose separating values are the
ordinary ones (natural, with gluten, whole…). The characteristics of the canonical's family
write that verdict down:

* `true`: every separating characteristic that applies to its leaf holds, in all its active
  products, the same ordinary value — or `not_applicable`, or any value when the characteristic
  reads every value a line without a variant accepts (`plain = 'any'`);
* `false`: some applicable characteristic holds a value that is not ordinary;
* null: not known yet. Either the leaf's family has no schema, a product has no value or an
  `unknown` one, or its products disagree. A mixed canonical is a fact of the data that the
  audit fixes with a regroup, so the recommender is not left to choose for it.

The column is written by `smart_basket.matching.canonical_ordinary`.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-12
"""

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table canonical_product add column ordinary boolean;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        alter table canonical_product drop column ordinary;
        """
    )
