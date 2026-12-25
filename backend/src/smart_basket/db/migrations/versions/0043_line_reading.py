"""What the reader of the shelves understood, line by line (decision 0042).

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-25

A line is read once: `line_reading` keeps the articles its words ask for and `article_reading`
the marks of the products shown for each, so the next list that says the same buys at once and
the same way. The words are kept without who wrote them.
"""

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table line_reading (
            words text primary key,
            articles jsonb not null,
            model text not null,
            read_at timestamptz not null default now()
        )
        """
    )
    op.execute(
        """
        create table article_reading (
            id bigint generated always as identity primary key,
            words text not null unique,
            line text not null,
            means text not null,
            names text[] not null default '{}',
            category_key text,
            piece numeric,
            large boolean not null default false,
            model text not null,
            asked_at timestamptz not null default now(),
            judged_at timestamptz,
            failed boolean not null default false,
            uses integer not null default 1,
            used_at timestamptz not null default now()
        )
        """
    )
    op.execute(
        """
        create table article_mark (
            article_id bigint not null references article_reading (id) on delete cascade,
            chain_product_id bigint not null references chain_product (id) on delete cascade,
            mark smallint not null check (mark between 0 and 3),
            primary key (article_id, chain_product_id)
        )
        """
    )
    op.execute("create index article_mark_product_idx on article_mark (chain_product_id)")


def downgrade() -> None:
    op.execute("drop table if exists article_mark")
    op.execute("drop table if exists article_reading")
    op.execute("drop table if exists line_reading")
