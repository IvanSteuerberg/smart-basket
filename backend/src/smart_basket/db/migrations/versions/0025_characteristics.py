"""Characteristics that define a canonical, per family (decision 0031).

A canonical becomes its leaf plus the values of the characteristics that separate articles in
its family (flavour, variety, diet, shade…). This migration adds the contracts only: the
characteristics of each level-2 family («family»), their closed values, and the values extracted
for each product, kept apart from the rules that extract them.

* `characteristic`: one per family and key, with its role (`separates`, `filter` or `price`) and
  how a line without a variant reads it (`plain`): only `ordinary` values, or any value.
* `characteristic_value`: the closed values of a characteristic, with the written forms that
  name them and whether a plain list line accepts them.
* `product_characteristic`: the value a product has for a characteristic, or the fact that it is
  `not_applicable` or still `unknown`, with its source and the model that decided it.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-12
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table characteristic (
            id bigserial primary key,
            family_category_id bigint not null references category (id) on delete cascade,
            key text not null,
            name text not null,
            role text not null check (role in ('separates', 'filter', 'price')),
            plain text not null default 'listed' check (plain in ('listed', 'any')),
            leaf_keys text[] not null default '{}',
            position smallint not null default 0,
            schema_version integer not null,
            unique (family_category_id, key)
        );
        create table characteristic_value (
            id bigserial primary key,
            characteristic_id bigint not null references characteristic (id) on delete cascade,
            key text not null,
            name text not null,
            forms text[] not null default '{}',
            ordinary boolean not null default false,
            position smallint not null default 0,
            unique (characteristic_id, key)
        );
        create table product_characteristic (
            chain_product_id bigint not null references chain_product (id) on delete cascade,
            characteristic_id bigint not null references characteristic (id) on delete cascade,
            value_key text,
            status text not null check (status in ('value', 'not_applicable', 'unknown')),
            source text not null check (source in ('rule', 'agreed', 'tiebreak', 'author')),
            models text[] not null default '{}',
            schema_version integer not null,
            created_at timestamptz not null default now(),
            primary key (chain_product_id, characteristic_id),
            check ((status = 'value') = (value_key is not null)),
            foreign key (characteristic_id, value_key)
                references characteristic_value (characteristic_id, key) on delete cascade
        );
        create index product_characteristic_value_idx
            on product_characteristic (characteristic_id, value_key);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        drop table product_characteristic;
        drop table characteristic_value;
        drop table characteristic;
        """
    )
