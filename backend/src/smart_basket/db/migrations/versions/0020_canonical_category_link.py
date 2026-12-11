"""A canonical listed under a sibling leaf as well as its own (decision 0030).

A canonical lives in one leaf, but the leaves of a group cut the same products two ways: by
variety («Queso gouda») and by format or another trait («Queso en lonchas»). «Queso gouda en
lonchas» lives in «Queso gouda» and is also a «Queso en lonchas». `canonical_category_link` says
so: with `accepted` true the canonical is listed under that leaf too, a generic line of that leaf
accepts it and the leaf's counts include it. A row with `accepted` false records a candidate that
was reviewed and turned down, so it is not asked again and the coverage check counts it as seen.
`batch` names the run that wrote the row, so a run can be taken back.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-09
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

UPGRADE = r"""
create table canonical_category_link (
    canonical_id bigint not null references canonical_product (id) on delete cascade,
    category_id  bigint not null references category (id) on delete cascade,
    accepted     boolean not null,
    source       text not null check (source in ('rule', 'llm', 'author')),
    model        text,
    batch        text,
    created_at   timestamptz not null default now(),
    primary key (canonical_id, category_id)
);
create index canonical_category_link_category_idx
    on canonical_category_link (category_id, canonical_id) where accepted;
"""

DOWNGRADE = r"""
drop table if exists canonical_category_link;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
