"""Account for OpenAI usage and share a spending reservation across services.

Revision ID: 0045
Revises: 0044
Prices in USD per million tokens from https://developers.openai.com/api/docs/pricing
on 2026-12-29. Other model IDs retain a null estimate.
"""

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None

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


PRICES_0045 = (
    PRICES_0022
    + """,
        ('gpt-6.1-terra',           1.00,          0.05,           5.00),
        ('gpt-6-luna',              0.10,          0.01,           0.50)"""
)


def _view(prices: str) -> str:
    """The view of 0015 with the given price rows (USD per million tokens)."""
    long = (
        "u.model in ('gpt-6.1-terra', 'gpt-6-luna') and u.input_tokens > 272000"
        if prices == PRICES_0045
        else "false"
    )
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
        (sum(greatest(u.input_tokens - u.cached_input_tokens, 0) * case when {long} then 2 else 1 end) * p.input_usd
         + sum(u.cached_input_tokens * case when {long} then 2 else 1 end) * p.cached_usd
         + sum((u.output_tokens + u.thinking_tokens) * case when {long} then 1.5 else 1 end) * p.output_usd) / 1000000.0,
        6
    ) as estimated_cost_usd
from public.llm_usage u
left join prices p on p.model = u.model
group by 1, 2, 3, 4, p.input_usd, p.cached_usd, p.output_usd;
"""


def upgrade() -> None:
    op.execute("""
        create table openai_budget (
            id integer primary key check (id = 1),
            spent_usd numeric not null default 0 check (spent_usd >= 0),
            reserved_usd numeric not null default 0 check (reserved_usd >= 0)
        )
    """)
    op.execute("insert into openai_budget (id) values (1)")
    op.execute(_view(PRICES_0045))


def downgrade() -> None:
    op.execute(_view(PRICES_0022))
    op.execute("drop table openai_budget")
