"""Products a chain sells only as its flyer shows them.

RadarSuper mirrors the online shop of Alcampo and Carrefour, and Alcampo's has almost no
household brands: a flyer offer of Dixan or Finish has no product to attach to. When another
chain sells the same item (same brand, product and size, in one canonical of the curated
catalog), the flyer reader adds the product to the chain from the flyer, priced as printed,
sold only in the flyer's stores and only on its page's dates.

* `flyer_product`: the chain products made from a flyer offer, with the offer they come from,
  the dates they are on sale (`valid`, the page's) and the stores (`store_ids`, the flyer's).
  Their `chain_sku` starts with `flyer:`, so a catalog crawl that does not see them does not
  take them off sale, and the flyer matcher does not offer them as the chain's own products.
* `match_method = 'flyer'` (and `product_match.method`): a canonical chosen by the flyer
  reader from the other chains' products, with code guards; the rule matcher leaves it alone.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-11
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table chain_product drop constraint chain_product_match_method_check;
        alter table chain_product add constraint chain_product_match_method_check
            check (match_method in ('ean', 'rule', 'embedding', 'review', 'flyer'));
        alter table product_match drop constraint product_match_method_check;
        alter table product_match add constraint product_match_method_check
            check (method in ('ean', 'rule', 'embedding', 'review', 'merge', 'flyer'));

        create table flyer_product (
            chain_product_id bigint primary key
                references chain_product (id) on delete cascade,
            flyer_id bigint not null references flyer (id) on delete cascade,
            page smallint not null,
            position smallint not null,
            valid daterange not null,
            store_ids bigint[] not null,
            decided_at timestamptz not null default now()
        );
        create index flyer_product_flyer_idx on flyer_product (flyer_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        delete from chain_product where chain_sku like 'flyer:%';
        drop table flyer_product;
        delete from product_match where method = 'flyer';
        alter table product_match drop constraint product_match_method_check;
        alter table product_match add constraint product_match_method_check
            check (method in ('ean', 'rule', 'embedding', 'review', 'merge'));
        alter table chain_product drop constraint chain_product_match_method_check;
        alter table chain_product add constraint chain_product_match_method_check
            check (match_method in ('ean', 'rule', 'embedding', 'review'));
        """
    )
