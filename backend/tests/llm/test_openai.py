"""Exercise the actual agents through an offline Responses API double."""

import json
from unittest.mock import Mock

import httpx
import pytest

from smart_basket.agent import policies, watcher_policies
from smart_basket.agent.catalog_entry import ask_review
from smart_basket.api import reader
from smart_basket.config import Settings
from smart_basket.flyers.reader import read_page
from smart_basket.llm import usage
from smart_basket.llm.base import LLMError, LLMQuotaError, provider_from_settings
from smart_basket.llm.interpret import ITEM_SCHEMA
from smart_basket.llm.openai import openai_provider, response_schema
from smart_basket.worker import jobs

from ..agent import test_policies as shopper
from ..agent import test_watcher_policies as watcher


def settings(**overrides):
    defaults = {
        "llm_provider": "openai",
        "openai_api_key": "test-key",
        "agent_policy": "openai_chat",
        "watcher_policy": "openai_chat",
        "watcher_model": "gpt-6-luna",
        "line_reader": True,
    }
    return Settings(_env_file=None, **{**defaults, **overrides})


def reply(answer="{}", **kwargs):
    payload = {
        "status": "completed",
        "output": [
            {"type": "reasoning"},
            {
                "role": "assistant",
                "type": "message",
                "content": [{"type": "output_text", "text": answer}],
            },
        ],
        "usage": {
            "input_tokens": 44,
            "input_tokens_details": {"cached_tokens": 10},
            "output_tokens": 18,
            "output_tokens_details": {"reasoning_tokens": 3},
        },
    }
    return httpx.Response(200, json={**payload, **kwargs})


@pytest.fixture
def wire(monkeypatch):
    calls = []
    replies = []
    sink = usage.InMemoryUsageSink()
    monkeypatch.setattr(usage, "record_usage", sink.record)
    monkeypatch.setattr("smart_basket.llm.openai.record_usage", sink.record)

    def send(request):
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        assert not body["store"]
        assert body["reasoning"] == {"effort": "none"}
        assert "test-key" not in request.content.decode()
        calls.append(body)
        return replies.pop(0)

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        yield client, calls, replies, sink.records


def test_two_agents_are_separate_and_constrained(wire):
    client, calls, replies, records = wire
    replies.extend(
        [
            reply('{"action_key":"cambiar_modo"}'),
            reply(watcher._answer()),
            reply('{"action_key":"inventada"}'),
        ]
    )
    shop = policies.policy_from_settings(settings(), client=client)
    watch = watcher_policies.watcher_policy_from_settings(settings(), client=client)
    decision = shop.choose(shopper._state(), shopper._observation(), shopper._candidates())
    assert decision.action_key == "cambiar_modo"
    action = watch.choose(watcher.WatcherState(), watcher._observation(), watcher._candidates())
    assert action.action_key == "registrar_alerta"
    assert action.confidence == 0.9
    assert [(x.model, x.component) for x in records] == [
        ("gpt-6.1-terra", "recommender"),
        ("gpt-6-luna", "watcher"),
    ]
    assert records[0].output_tokens == 15
    assert records[0].thinking_tokens == 3
    assert records[0].cached_input_tokens == 10
    assert all(c["text"]["format"]["strict"] for c in calls)
    with pytest.raises(LLMError, match="not offered"):
        shop.choose(shopper._state(), shopper._observation(), shopper._candidates())


def test_flyer_catalog_and_chat(wire):
    client, calls, replies, records = wire
    provider = openai_provider(settings(), client=client)
    replies.extend(
        [
            reply('{"ofertas":[]}'),
            reply('{"mismo":"si","motivo":"ok"}'),
            reply('{"items":[]}'),
            reply("Explanation"),
        ]
    )
    assert read_page(provider, provider.model, b"picture", year=2026, effort="low") == {
        "ofertas": []
    }
    assert calls[0]["input"][0]["content"][0]["image_url"].startswith("data:image/")
    assert ask_review(provider, provider.model, "review", effort="low").same
    shop = policies.policy_from_settings(settings(), client=client)
    answer, model = shop.read_request("orders", "list", ITEM_SCHEMA)
    assert json.loads(answer) == {"items": []}
    assert model == provider.model
    assert provider.generate_text("explain") == "Explanation"
    assert [r.component for r in records[:3]] == ["flyer_reader", "catalog_entry", "recommender"]


def test_schema_closes_every_object_without_mutating_prompts():
    schema = response_schema(ITEM_SCHEMA)
    field = schema["properties"]["items"]["items"]
    assert field["additionalProperties"] is False
    assert set(field["required"]) == set(field["properties"])
    assert "attributes" not in ITEM_SCHEMA["properties"]["items"]["items"]["required"]
    assert field["properties"]["attributes"]["anyOf"][-1] == {"type": "null"}


def test_missing_key_degrades_without_anthropic(monkeypatch):
    cfg = settings(openai_api_key=None, anthropic_api_key="old")
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        provider_from_settings(cfg)
    assert isinstance(policies.policy_from_settings(cfg), policies.DefaultPolicy)
    assert isinstance(
        watcher_policies.watcher_policy_from_settings(cfg), watcher_policies.DefaultWatcherPolicy
    )
    monkeypatch.setattr(reader, "get_settings", lambda: cfg)
    assert reader.shelf_reader(Mock()) is None


def test_worker_limits_paid_catalog_and_keeps_model_routing(monkeypatch):
    cfg = settings(
        catalog_entry_enabled=True,
        catalog_entry_limit=25,
        catalog_entry_model="gpt-6.1-terra",
        catalog_entry_escalation_model="gpt-6.1-terra",
    )
    monkeypatch.setattr(jobs, "get_settings", lambda: cfg)
    run = Mock()
    run.return_value.errors = []
    run.return_value.lines = []
    monkeypatch.setattr(jobs, "run_entry", run)
    jobs.enter_products()
    run.assert_called_once()
    assert run.call_args.args[1].name == "openai"
    assert run.call_args.kwargs["model"] == cfg.catalog_entry_model
    assert run.call_args.kwargs["limit"] == 25


def test_shelf_reader_uses_openai(monkeypatch):
    monkeypatch.setattr(reader, "get_settings", settings)
    monkeypatch.setattr(reader, "_reader", None)
    monkeypatch.setattr(reader, "load_shelves", Mock())
    constructor = Mock()
    monkeypatch.setattr(reader, "ShelfReader", constructor)
    reader.shelf_reader(Mock())
    assert [provider.name for provider in constructor.call_args.args[:2]] == ["openai", "openai"]


@pytest.mark.parametrize(
    "response",
    [
        reply("bad"),
        reply(status="incomplete"),
        reply(output=[]),
        reply(output=[{"type": "message", "role": "assistant", "content": [{"type": "refusal"}]}]),
        httpx.Response(500, text="test-key"),
    ],
)
def test_bad_answer_does_not_expose_payload(response, wire):
    client, _, replies, records = wire
    replies.append(response)
    with pytest.raises(LLMError) as error:
        openai_provider(settings(), client=client).generate_json("", "item", ITEM_SCHEMA)
    assert "test-key" not in str(error.value)
    assert records[0].error
    assert "test-key" not in records[0].error


def test_budget_reconciles_usage_and_never_sends_when_exhausted(wire, monkeypatch):
    from decimal import Decimal

    from smart_basket.llm import openai_budget as budget

    client, calls, replies, _ = wire
    replies.extend([reply("hello"), reply("missing", usage={})])
    guard = Mock()
    monkeypatch.setattr(budget, "adjust", guard)
    provider = openai_provider(settings(openai_budget_usd=90), client=client)
    assert provider.generate_text("one") == "hello"
    reservation, settlement = guard.call_args_list
    assert reservation.args[1] > 2
    assert settlement.args == (90, -reservation.args[1], Decimal("0.0001245"))
    with pytest.raises(LLMQuotaError, match="retained"):
        provider.generate_text("two")
    assert guard.call_count == 3
    guard.side_effect = LLMQuotaError("exhausted")
    with pytest.raises(LLMQuotaError, match="exhausted"):
        provider.generate_text("three")
    assert len(calls) == 2
    with pytest.raises(LLMQuotaError, match="no budget rate"):
        budget.cost("unknown", 1, 0, 1)


def test_activation_check_exercises_all_four_roles(monkeypatch, capsys):
    import runpy
    from pathlib import Path

    cfg = settings(
        openai_budget_usd=90,
        match_after_ingest=False,
        catalog_entry_enabled=True,
        catalog_entry_limit=25,
        catalog_entry_model="gpt-6.1-terra",
        catalog_entry_escalation_model="gpt-6.1-terra",
        flyer_reader_enabled=True,
        flyer_model="gpt-6.1-terra",
        flyer_scope_model="gpt-6.1-terra",
    )
    monkeypatch.setattr("smart_basket.config.get_settings", lambda: cfg)
    monkeypatch.setattr("sys.argv", ["check_openai_agents.py", "--live"])
    monkeypatch.setattr("smart_basket.llm.openai_budget.adjust", Mock())
    fake = Mock(
        side_effect=[
            reply('{"items":[{"item":"leche"}]}'),
            reply(watcher._answer()),
            reply('{"mismo":"si","motivo":"ok"}'),
            reply('{"ofertas":[]}'),
        ]
    )
    monkeypatch.setattr(httpx, "post", fake)
    script = Path(__file__).resolve().parents[3] / "scripts" / "check_openai_agents.py"
    runpy.run_path(str(script), run_name="__main__")
    assert fake.call_count == 4
    assert "OK: flyer image" in capsys.readouterr().out


def test_quota_stops_repeated_calls(wire):
    client, calls, replies, records = wire
    replies.append(httpx.Response(429, json={"error": {"code": "insufficient_quota"}}))
    provider = openai_provider(settings(), client=client)
    for _ in range(2):
        with pytest.raises(LLMQuotaError):
            provider.generate_text("one")
    assert len(calls) == len(records) == 1
