"""Price of Claude Haiku 5.5 in the daily model-usage view.

The app can call Claude through the Anthropic API (`LLM_PROVIDER=anthropic`, the
`anthropic_chat` policies). Without a price the view shows its cost as NULL, as for any unknown
model. Haiku 5.5 costs $0.10 / $0.50 per million input / output tokens for prompts of 100K
tokens or fewer, and a cache read costs a tenth of an input token.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-10
"""

from alembic import op

revision = "0021"
down_revision = "0020"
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
    op.execute(_view(PRICES_0021))


def downgrade() -> None:
    op.execute(_view(PRICES_0015))
