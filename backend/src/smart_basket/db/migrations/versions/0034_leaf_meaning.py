"""What a leaf that went to an article type meant (I24, decision 0036).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-23

After the consolidation the old leaves are empty, but people still search for them («Bonito en
aceite») and saved links still open them. `leaf_meaning` answers which canonicals such a leaf
stands for: the ones it held and the ones that were linked to it. A category that gathers
articles of its own (a type) stands for what it holds and nothing else, so it is not here.
Families without a consolidation keep the links of decision 0030, which the view also serves:
the readers ask one place whatever the state of the family.
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

_LEAF_MEANING = """
create view leaf_meaning as
with active as (
    select id from category_consolidation where undone_at is null
),
type_category as (
    select distinct leaf.new_category_id as id
    from category_consolidation_leaf leaf
    join active on active.id = leaf.consolidation_id
)
select meaning.category_id, meaning.canonical_id
from (
    select held.old_category_id as category_id, held.canonical_id
    from category_consolidation_canonical held
    join active on active.id = held.consolidation_id
    where not held.arrived
    union
    select link.category_id, link.canonical_id
    from category_consolidation_link link
    join active on active.id = link.consolidation_id
    where link.accepted
    union
    select link.category_id, link.canonical_id
    from canonical_category_link link
    where link.accepted
) meaning
where not exists (select 1 from type_category where type_category.id = meaning.category_id)
"""


def upgrade() -> None:
    op.execute(_LEAF_MEANING)


def downgrade() -> None:
    op.execute("drop view leaf_meaning")
