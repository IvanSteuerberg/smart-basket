"""What a kept leaf held before its consolidation, told apart from what reached it (0036).

When leaves join a leaf that is kept as an article type, the characteristics of the joining
leaves start applying to the type, so what arrives keeps its values. The products the kept leaf
already had were never described with them: «Pan tostado» on the toast leaf suddenly had the
`variante` of the breads that joined it and stopped being the plain article of its own line.
`characteristic.widened_keys` lists those leaves (a subset of `leaf_keys`), and the ordinary
verdict of a canonical that was already there leaves the characteristic out.

`category_consolidation_canonical.arrived` marks the canonicals a review regrouped into a type
from the leaf where they were misplaced. They are not what the leaf held, so its line does not
read them as such, and their verdict uses every characteristic of the type.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-23
"""

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table characteristic add column widened_keys text[] not null default '{}';
        alter table category_consolidation_canonical
            add column arrived boolean not null default false;
        alter table category_consolidation_canonical
            drop constraint category_consolidation_canonical_check;
        alter table category_consolidation_canonical
            add constraint category_consolidation_canonical_check
            check (arrived or old_category_id <> new_category_id
                   or old_variant_key <> new_variant_key);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        delete from category_consolidation_canonical
        where old_category_id = new_category_id and old_variant_key = new_variant_key;
        alter table category_consolidation_canonical
            drop constraint category_consolidation_canonical_check;
        alter table category_consolidation_canonical
            add constraint category_consolidation_canonical_check
            check (old_category_id <> new_category_id or old_variant_key <> new_variant_key);
        alter table category_consolidation_canonical drop column arrived;
        alter table characteristic drop column widened_keys;
        """
    )
