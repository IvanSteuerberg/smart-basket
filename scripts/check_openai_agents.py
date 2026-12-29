"""Check the OpenAI override without using a real basket. Live calls reserve budget."""

import argparse
import io
import json
from decimal import Decimal

from PIL import Image, ImageDraw

from smart_basket.agent.catalog_entry import ask_review
from smart_basket.agent.policies import OpenAIChatPolicy, policy_from_settings
from smart_basket.agent.watcher_agent import (
    WatcherObservation,
    WatcherObservationKind,
    WatcherSeverity,
    WatcherState,
    valid_watcher_actions,
)
from smart_basket.agent.watcher_policies import OpenAIWatcherPolicy, watcher_policy_from_settings
from smart_basket.config import get_settings
from smart_basket.flyers.reader import read_page
from smart_basket.llm.base import LLMError
from smart_basket.llm.interpret import ITEM_SCHEMA
from smart_basket.llm.openai import openai_provider


def check(ok: bool, label: str) -> None:
    if not ok:
        raise SystemExit(f"FAILED: {label}")
    print(f"OK: {label}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make billable synthetic API calls.")
    args = parser.parse_args()
    cfg = get_settings()
    check(cfg.llm_provider == "openai" and bool((cfg.openai_api_key or "").strip()), "provider")
    check(cfg.openai_budget_usd is not None and cfg.openai_budget_usd > 0, "spend guard")
    shop = policy_from_settings(cfg)
    watcher = watcher_policy_from_settings(cfg)
    check(isinstance(shop, OpenAIChatPolicy) and cfg.line_reader, "shopping and shelf policies")
    check(isinstance(watcher, OpenAIWatcherPolicy), "watcher policy")
    check(
        cfg.catalog_entry_enabled
        and not cfg.catalog_entry_queue_only
        and not cfg.match_after_ingest
        and cfg.catalog_entry_answers is None,
        "curated catalog entry",
    )
    check(cfg.flyer_reader_enabled and not cfg.anthropic_api_key, "flyers and provider isolation")
    models = {
        cfg.openai_model,
        shop.model,
        watcher.model,
        cfg.catalog_entry_model,
        cfg.catalog_entry_escalation_model,
        cfg.flyer_model,
        cfg.flyer_scope_model,
    }
    check(all(m.startswith("gpt-") for m in models), "model routing")
    if not args.live:
        print("Configuration only. API access and model availability are unverified.")
        return

    result, _ = shop.read_request(
        "Interpreta la lista de compra con el formato indicado.", "Leche entera", ITEM_SCHEMA
    )
    check(len(json.loads(result).get("items") or []) == 1, "typed shopping request")
    state = WatcherState()
    observation = WatcherObservation(
        kind=WatcherObservationKind.PRICE_SPIKE,
        summary="precio sobre la mediana",
        chain_code="test",
        severity=WatcherSeverity.MEDIUM,
        product_name="Aceite de oliva 1 l",
        canonical_name="Aceite de oliva",
        observed_value=Decimal("12.50"),
        baseline_value=Decimal("10.00"),
        delta_pct=Decimal("25.00"),
        details={},
    )
    choices = valid_watcher_actions(state, observation)
    action = watcher.choose(state, observation, choices)
    check(action.action_key in {c.key for c in choices}, "price alert")
    client = openai_provider(cfg)
    for model in sorted({cfg.catalog_entry_model, cfg.catalog_entry_escalation_model}):
        decision = ask_review(
            client,
            model,
            "Producto: leche entera UHT 1 l. Ficha: leche entera UHT 1 l.",
            effort="low",
        )
        check(decision.same, f"catalog review ({model})")
    page = Image.new("RGB", (480, 240), "white")
    ImageDraw.Draw(page).text((40, 100), "Sin ofertas", fill="black", font_size=32)
    image = io.BytesIO()
    page.save(image, format="PNG")
    for model in sorted({cfg.flyer_model, cfg.flyer_scope_model}):
        result = read_page(client, model, image.getvalue(), year=2026, effort="low")
        check(result.get("ofertas") == [], f"flyer image ({model})")


if __name__ == "__main__":
    try:
        main()
    except LLMError as error:
        raise SystemExit(f"OpenAI preflight failed: {error}") from None
