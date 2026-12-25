"""What a line asks for that the label of a product has to say (decision 0042).

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-25

`musts` keeps, for each article, the words of the line and the ways a label has of saying them
(«posparto»: postparto, maternidad). A product whose name says none is sold with a notice.
`brand` is the one the line names: a product of another does not take the mark of its article.
"""

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table article_reading add column musts jsonb not null default '[]'")
    op.execute("alter table article_reading add column brand text")


def downgrade() -> None:
    op.execute("alter table article_reading drop column brand")
    op.execute("alter table article_reading drop column musts")
