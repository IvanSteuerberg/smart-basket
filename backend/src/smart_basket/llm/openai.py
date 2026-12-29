"""OpenAI Responses transport for structured decisions, explanations and flyer images."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from time import monotonic
from typing import Any

import httpx

from smart_basket.config import Settings
from smart_basket.llm import openai_budget as budget
from smart_basket.llm.base import LLMError, LLMQuotaError, is_quota_429
from smart_basket.llm.usage import LlmUsage, current_component, record_usage, timed

RESPONSES_URL = "https://api.openai.com/v1/responses"


def response_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Close each object. An optional field can still be omitted semantically via null."""
    out = dict(schema)
    out.pop("default", None)
    if "properties" in out or out.get("type") == "object":
        required = out.get("required", [])
        fields = {}
        for key, sub in out.get("properties", {}).items():
            field = response_schema(sub)
            if key not in required:
                field = {"anyOf": [field, {"type": "null"}]}
            fields[key] = field
        out.update(properties=fields, required=list(fields), additionalProperties=False)
    if "items" in out:
        out["items"] = response_schema(out["items"])
    if "anyOf" in out:
        out["anyOf"] = [response_schema(sub) for sub in out["anyOf"]]
    if "$defs" in out:
        out["$defs"] = {key: response_schema(sub) for key, sub in out["$defs"].items()}
    return out


def _content(content: Any) -> str | list[dict[str, str]]:
    if isinstance(content, str):
        return content
    blocks = []
    for block in content:
        if block["type"] == "text":
            blocks.append({"type": "input_text", "text": block["text"]})
        elif block["type"] == "image" and block["source"]["type"] == "base64":
            source = block["source"]
            uri = f"data:{source['media_type']};base64,{source['data']}"
            blocks.append({"type": "input_image", "image_url": uri})
        else:
            raise LLMError("Unsupported OpenAI input block")
    return blocks


def openai_provider(
    settings: Settings,
    *,
    model: str | None = None,
    timeout: float | None = None,
    client: httpx.Client | None = None,
) -> OpenAIProvider:
    return OpenAIProvider(
        settings.openai_api_key or "",
        model or settings.openai_model,
        timeout=timeout or settings.llm_timeout_seconds,
        effort=settings.openai_effort,
        budget_usd=settings.openai_budget_usd,
        client=client,
    )


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float = 30,
        *,
        effort: str = "none",
        budget_usd: Decimal | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise LLMError("OpenAI needs OPENAI_API_KEY")
        self._key = api_key.strip()
        self.model = model
        self.timeout = timeout
        self.effort = effort
        self._client = client
        self._budget = budget_usd
        self._pause_until = 0.0

    def complete(
        self,
        model: str,
        system: str | None,
        messages: Sequence[Mapping[str, Any]],
        *,
        schema: Mapping[str, Any] | None = None,
        max_tokens: int = 512,
        component: str | None = None,
    ) -> str:
        if monotonic() < self._pause_until:
            raise LLMQuotaError("OpenAI temporarily disabled after quota or key refusal")
        if not model.startswith("gpt-"):
            raise LLMError("An OpenAI GPT model is required")
        payload: dict[str, Any] = {
            "model": model,
            "store": False,
            "reasoning": {"effort": self.effort},
            "input": [
                {"role": msg["role"], "content": _content(msg["content"])} for msg in messages
            ],
            "max_output_tokens": max_tokens,
        }
        if system:
            payload["instructions"] = system
        if schema is not None:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "strict": True,
                    "name": "decision",
                    "schema": response_schema(schema),
                }
            }
        tokens: dict[str, int] = {}
        error = None
        reserved = None
        charge = None
        if self._budget is not None:
            reserved = budget.cost(model, budget.CONTEXT, 0, max_tokens)
            budget.adjust(self._budget, reserved)
        with timed() as elapsed:
            try:
                post = self._client.post if self._client else httpx.post
                response = post(
                    RESPONSES_URL,
                    headers={"Authorization": f"Bearer {self._key}"},
                    json=payload,
                    timeout=self.timeout,
                    follow_redirects=False,
                )
                status = response.status_code
                if status in (400, 401, 402, 403, 404, 422, 429):
                    charge = Decimal(0)
                if (
                    status in (401, 402, 403)
                    or is_quota_429(response)
                    or (status == 429 and "insufficient_quota" in response.text)
                ):
                    self._pause_until = monotonic() + 300
                    raise LLMQuotaError(f"OpenAI key or quota refused (HTTP {status})")
                if not response.is_success:
                    raise LLMError(f"OpenAI HTTP {status}")
                data = response.json()
                usage = data.get("usage") or {}
                # The BI view adds visible output and reasoning. Responses includes both.
                reasoning = (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)
                tokens = {
                    "input_tokens": usage.get("input_tokens", 0),
                    "cached_input_tokens": (usage.get("input_tokens_details") or {}).get(
                        "cached_tokens", 0
                    ),
                    "output_tokens": max(0, usage.get("output_tokens", 0) - reasoning),
                    "thinking_tokens": reasoning,
                }
                if reserved is not None:
                    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
                    cached = tokens["cached_input_tokens"]
                    if (
                        not all(type(n) is int and n >= 0 for n in (inputs, outputs, cached))
                        or cached > inputs
                    ):
                        raise LLMQuotaError("OpenAI usage unavailable, reservation retained")
                    charge = budget.cost(model, inputs, cached, outputs)
                if data.get("status") != "completed":
                    raise LLMError("OpenAI did not complete the response")
                parts = [
                    part
                    for message in data["output"]
                    if message["type"] == "message" and message.get("role") == "assistant"
                    for part in message["content"]
                ]
                if not parts or any(part["type"] != "output_text" for part in parts):
                    raise LLMError("OpenAI refused or returned no text")
                answer = "".join(part["text"] for part in parts).strip()
                if not answer or (schema is not None and not isinstance(json.loads(answer), dict)):
                    raise LLMError("Invalid OpenAI answer")
                return answer
            except LLMError as exc:
                error = str(exc)
                raise
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
                error = type(exc).__name__
                raise LLMError(f"OpenAI request failed ({error})") from None
            finally:
                # If delivery or usage is uncertain the hold remains for reconciliation.
                if self._budget is not None and reserved is not None and charge is not None:
                    budget.adjust(self._budget, -reserved, charge)
                record_usage(
                    LlmUsage(
                        component=component or current_component(),
                        provider=self.name,
                        model=model,
                        latency_ms=elapsed(),
                        error=error,
                        **tokens,
                    )
                )

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        return json.loads(
            self.complete(
                self.model,
                system,
                [{"role": "user", "content": user}],
                schema=schema,
                max_tokens=8192,
            )
        )

    def generate_text(self, prompt: str) -> str:
        return self.complete(
            self.model, None, [{"role": "user", "content": prompt}], max_tokens=2048
        )
