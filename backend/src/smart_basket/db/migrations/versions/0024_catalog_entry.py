"""The way new products enter the curated catalog (decision 0034).

The rule matcher is off since the catalog was regrouped (its canonicals duplicate the curated
ones), so a product a crawl brings, or a flyer item no chain sells online, waited without a
canonical. The catalog entry agent places it: in the canonical of the same item, or in a new
canonical in the leaf it belongs to.

* `match_method = 'entry'` (and `product_match.method`): a canonical chosen by the entry agent,
  with code guards; the rule matcher leaves it alone.
* `catalog_entry`: every decision, with the run it belongs to, so a run can be audited and
  undone: the product or flyer offer placed, the canonical, whether the agent created it, the
  model that decided and its reason.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-11
"""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table chain_product drop constraint chain_product_match_method_check;
        alter table chain_product add constraint chain_product_match_method_check
            check (match_method in ('ean', 'rule', 'embedding', 'review', 'flyer', 'entry'));
        alter table product_match drop constraint product_match_method_check;
        alter table product_match add constraint product_match_method_check
            check (method in ('ean', 'rule', 'embedding', 'review', 'merge', 'flyer', 'entry'));

        create table catalog_entry (
            id bigserial primary key,
            run_id uuid not null,
            chain_product_id bigint references chain_product (id) on delete cascade,
            flyer_ref text,
            item_name text not null,
            canonical_id bigint references canonical_product (id) on delete set null,
            created boolean not null,
            model text not null,
            reason text not null default '',
            decided_at timestamptz not null default now(),
            undone_at timestamptz,
            check ((chain_product_id is null) <> (flyer_ref is null))
        );
        create index catalog_entry_run_idx on catalog_entry (run_id);
        create index catalog_entry_product_idx on catalog_entry (chain_product_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        update chain_product set canonical_id = null, match_method = null,
            match_confidence = null
        where match_method = 'entry';
        delete from product_match where method = 'entry';
        drop table catalog_entry;
        alter table product_match drop constraint product_match_method_check;
        alter table product_match add constraint product_match_method_check
            check (method in ('ean', 'rule', 'embedding', 'review', 'merge', 'flyer'));
        alter table chain_product drop constraint chain_product_match_method_check;
        alter table chain_product add constraint chain_product_match_method_check
            check (match_method in ('ean', 'rule', 'embedding', 'review', 'flyer'));
        """
    )
