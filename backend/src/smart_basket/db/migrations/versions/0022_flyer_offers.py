"""Offers read from the chains' official flyers, and the store formats they apply to.

Carrefour and Alcampo publish no offer a plain request can read: their shops sit behind bot
walls, and the official flyers that RadarSuper serves print the mechanics (3x2, 2ª unidad
-50 %, Club Alcampo) as pictures. The flyer reader looks at each page with a vision model,
matches every offer to the chain's products and stores them as promotions.

* `flyer`: one official flyer of a chain, with its dates, the store formats it is for
  (`store_formats`: a hypermarket flyer is not a supermarket's), the towns its last page lists
  (`centers`, valid `only` there or everywhere `except` there) and the stores of ours it
  applies to (`store_ids`, `applies` when there is one).
* `flyer_page`: the reading of each page, kept with the hash of its picture and the reader
  (`model`: model and prompt version) so an unchanged page is never read twice.
* `flyer_offer`: every offer read, with the products it was matched to (`choices`: product
  and printed option) or why it was not, for audit; an offer read again unchanged keeps its
  decision while the matcher (`matcher`: model and prompt version) is the same.
* `promotion.flyer_id`: promotions owned by a flyer; the catalog crawl that replaces a
  product's own offers leaves them alone. `promotion.store_ids`: the stores an offer applies
  in (NULL: every store of its zones).
* `store.municipality`: the town a store is in (OpenStreetMap, admin level 8), to read a
  flyer's list of towns.
* `store_format_class(format)`: the class of a store's format (hypermarket, supermarket,
  convenience, department_store), shared by the recommender and the flyer reader.
* A `second_unit` promotion may set `buy_n`: the discounted unit is then the n-th of each
  group («3ª unidad al 15 %», Alimerka and the flyers), so `buy_n` no longer pairs with `pay_m`
  outside an n×m.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-11
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


# The price view of 0021 with Claude Opus 5.5 added: it decides which stores a flyer is for.
PRICES_0015 = """\
        ('deepseek-flash',          0.30::numeric, 0.006::numeric, 1.20::numeric),
        ('gemini-3.5-flash-lite',   0.30,          0.03,           2.50),
        ('gemini-embedding-001',    0.15,          0.15,           0),
        ('gemini-embedding-2',      0.20,          0.20,           0),
        ('text-embedding-3-small',  0.02,          0.02,           0),
        ('qwen3-embedding-8b',      0.01,          0.01,           0)"""

PRICES_0021 = (
    PRICES_0015
    + """,
        ('claude-haiku-5-5',        0.10,          0.01,           0.50)"""
)


PRICES_0022 = (
    PRICES_0021
    + """,
        ('claude-opus-5-5',         4.00,          0.20,          20.00)"""
)


def _view(prices: str) -> str:
    """The view of 0015 with the given price rows (USD per million tokens)."""
    return f"""
create or replace view bi.v_llm_usage_daily as
with prices (model, input_usd, cached_usd, output_usd) as (
    values
{prices}
)
select
    (u.created_at at time zone 'Europe/Madrid')::date as day,
    u.component,
    u.provider,
    u.model,
    count(*)::integer as calls,
    count(*) filter (where u.error is not null)::integer as errors,
    sum(u.input_tokens)::bigint as input_tokens,
    sum(u.cached_input_tokens)::bigint as cached_input_tokens,
    sum(u.output_tokens)::bigint as output_tokens,
    sum(u.thinking_tokens)::bigint as thinking_tokens,
    round(
        (sum(greatest(u.input_tokens - u.cached_input_tokens, 0)) * p.input_usd
         + sum(u.cached_input_tokens) * p.cached_usd
         + sum(u.output_tokens + u.thinking_tokens) * p.output_usd) / 1000000.0,
        6
    ) as estimated_cost_usd
from public.llm_usage u
left join prices p on p.model = u.model
group by 1, 2, 3, 4, p.input_usd, p.cached_usd, p.output_usd;
"""


def upgrade() -> None:
    op.execute(_view(PRICES_0022))
    op.execute(
        """
        create function store_format_class(format text) returns text
        language sql immutable as $$
            select case
                when lower(coalesce(format, '')) in (
                    'planet', 'hypermarket', 'hipermercado', 'hiper froiz', 'hipercor', 'mall'
                ) then 'hypermarket'
                when lower(coalesce(format, '')) in (
                    'express', 'dia&go', 'supercor', 'supercor exprés', 'convenience'
                ) then 'convenience'
                when lower(coalesce(format, '')) = 'department_store' then 'department_store'
                else 'supermarket'
            end
        $$
        """
    )
    op.execute(
        """
        create table flyer (
            id bigint generated always as identity primary key,
            chain_id bigint not null references chain(id),
            source text not null,
            slug text not null,
            title text not null,
            valid daterange not null check (not isempty(valid) and not lower_inf(valid)),
            pages smallint not null check (pages > 0),
            applies boolean,
            store_formats text[],
            centers text[],
            centers_rule text check (centers_rule in ('only', 'except')),
            card_accumulates boolean not null default false,
            scoped_by text,
            store_ids bigint[],
            scope_note text,
            first_seen timestamptz not null default now(),
            matched_at timestamptz,
            unique (chain_id, source, slug)
        )
        """
    )
    op.execute(
        """
        create table flyer_page (
            flyer_id bigint not null references flyer(id) on delete cascade,
            page smallint not null check (page > 0),
            image_url text not null,
            image_sha256 text not null,
            model text not null,
            reading jsonb not null,
            read_at timestamptz not null default now(),
            primary key (flyer_id, page)
        )
        """
    )
    op.execute(
        """
        create table flyer_offer (
            id bigint generated always as identity primary key,
            flyer_id bigint not null references flyer(id) on delete cascade,
            page smallint not null,
            position smallint not null,
            offer jsonb not null,
            status text not null check (status in ('matched', 'unmatched', 'skipped')),
            matcher text not null,
            choices jsonb not null default '[]',
            note text,
            decided_at timestamptz not null default now(),
            unique (flyer_id, page, position)
        )
        """
    )
    op.execute(
        "alter table promotion add column flyer_id bigint references flyer(id) on delete cascade"
    )
    op.execute("alter table promotion add column store_ids bigint[]")
    op.execute("alter table store add column municipality text")
    op.execute("alter table store add column directory_ref text unique")
    op.execute(
        "create index promotion_flyer_idx on promotion (flyer_id) where flyer_id is not null"
    )
    op.execute("alter table promotion drop constraint promotion_second_unit")
    op.execute(
        "alter table promotion add constraint promotion_second_unit check ("
        "kind <> 'second_unit' or (percent is not null and promo_price is null "
        "and pay_m is null and (buy_n is null or buy_n >= 2) and tiers is null))"
    )
    op.execute("alter table promotion drop constraint promotion_nxm_pair")
    op.execute(
        "alter table promotion add constraint promotion_nxm_pair check ("
        "kind = 'second_unit' or (buy_n is null) = (pay_m is null))"
    )
    # The hypermarket of Carrefour in León was stored with the OSM shop of its mall.
    op.execute(
        "update store set format = 'Planet' "
        "where format = 'mall' and name ilike 'carrefour planet%'"
    )


def downgrade() -> None:
    op.execute(_view(PRICES_0021))
    op.execute(
        "update store set format = 'mall' "
        "where format = 'Planet' and name ilike 'carrefour planet%'"
    )
    op.execute("delete from promotion where flyer_id is not null")
    op.execute("delete from promotion where kind = 'second_unit' and buy_n is not null")
    op.execute("alter table promotion drop constraint promotion_nxm_pair")
    op.execute(
        "alter table promotion add constraint promotion_nxm_pair check "
        "((buy_n is null) = (pay_m is null))"
    )
    op.execute("alter table promotion drop constraint promotion_second_unit")
    op.execute(
        "alter table promotion add constraint promotion_second_unit check ("
        "kind <> 'second_unit' or (percent is not null and promo_price is null "
        "and buy_n is null and tiers is null))"
    )
    op.execute("drop index promotion_flyer_idx")
    op.execute("delete from store where osm_id is null and directory_ref is not null")
    op.execute("alter table store drop column directory_ref")
    op.execute("alter table store drop column municipality")
    op.execute("alter table promotion drop column store_ids")
    op.execute("alter table promotion drop column flyer_id")
    op.execute("drop table flyer_offer")
    op.execute("drop table flyer_page")
    op.execute("drop table flyer")
    op.execute("drop function store_format_class(text)")
