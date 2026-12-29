"""Reserve estimated OpenAI spend atomically across API and worker processes.

USD per million tokens, standard service without optional cache writes, 2026-12-29.
https://developers.openai.com/api/docs/pricing
"""

from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from smart_basket.db import session_scope
from smart_basket.llm.base import LLMQuotaError

# Both models have a 1,050,000-token context. Reserve the entire input at the
# uncached long rate, then reconcile against the reported usage of this request.
CONTEXT = 1_050_000
RATES = {
    "gpt-6.1-terra": (Decimal("1"), Decimal("0.05"), Decimal("5")),
    "gpt-6-luna": (Decimal("0.1"), Decimal("0.01"), Decimal("0.5")),
}


def cost(model: str, inputs: int, cached: int, outputs: int) -> Decimal:
    if model not in RATES:
        raise LLMQuotaError("OpenAI model has no budget rate")
    read, hit, write = RATES[model]
    if inputs > 272_000:
        read, hit, write = read * 2, hit * 2, write * Decimal("1.5")
    return ((inputs - cached) * read + cached * hit + outputs * write) / 1_000_000


def adjust(limit: Decimal, reserved: Decimal, spent: Decimal = Decimal(0)) -> None:
    """One transaction per reservation or settlement. No lock is held during HTTP."""
    try:
        with session_scope() as session:
            result = session.execute(
                text(
                    "update openai_budget set reserved_usd = reserved_usd + :delta, "
                    "spent_usd = spent_usd + :spent where id = 1 "
                    "and (:delta <= 0 or spent_usd + reserved_usd + :delta <= :cap)"
                ),
                {"delta": reserved, "cap": limit, "spent": spent},
            )
            if result.rowcount != 1:
                raise LLMQuotaError("OpenAI local budget unavailable or insufficient")
    except SQLAlchemyError:
        raise LLMQuotaError("OpenAI local budget unavailable") from None
