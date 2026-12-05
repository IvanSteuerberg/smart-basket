"""LLM-proposed segment splits for broad canonicals that units alone cannot separate (I20)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from smart_basket.agent.catalog_split import SplitResult
from smart_basket.llm.base import LLMProvider


def run_segment_splits(
    session: Session,
    provider: LLMProvider,
    *,
    limit: int | None = None,
    dry_run: bool = False,
) -> list[SplitResult]:
    """Ask the model to group a broad canonical's products into comparable segments."""
    raise NotImplementedError("I20 E3")
