"""DeepSeek API transport (`deepseek-flash`, DeepSeek-V4.1-Flash), OpenAI chat format.

The API only offers `response_format = {"type": "json_object"}`: it guarantees a JSON object
but not a schema, so the schema travels in the system prompt and every caller still validates
the answer in code (an action key outside the offered enum is an `LLMError`). Thinking is off
by default: the agents choose one closed action and a longer answer only costs time and tokens.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from smart_basket.llm.base import LLMError, LLMQuotaError
from smart_basket.llm.usage import LlmUsage, current_component, record_usage, timed

API = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"


def _error_label(exc: BaseException, response: httpx.Response | None) -> str:
    label = type(exc).__name__
    return f"{label}: HTTP {response.status_code}" if response is not None else label


def deepseek_usage_fields(raw: object) -> dict[str, int]:
    """Token fields of a DeepSeek `usage` object; reasoning is split out of completion."""
    usage = raw if isinstance(raw, Mapping) else {}
    completion = int(usage.get("completion_tokens") or 0)
    details = usage.get("completion_tokens_details")
    reasoning = int(details.get("reasoning_tokens") or 0) if isinstance(details, Mapping) else 0
    output = completion - reasoning if reasoning > 0 else completion
    return {
        "input_tokens": int(usage.get("prompt_tokens") or 0),
        "cached_input_tokens": int(usage.get("prompt_cache_hit_tokens") or 0),
        "output_tokens": max(output, 0),
        "thinking_tokens": reasoning,
    }


def json_instruction(schema: Mapping[str, Any]) -> str:
    """Spanish instruction that carries the schema the JSON mode cannot enforce."""
    return (
        "FORMATO DE RESPUESTA: responde solo con un objeto JSON válido que cumpla este "
        "esquema JSON, sin texto antes ni después. Los valores con `enum` deben ser "
        "exactamente uno de los listados.\n"
        f"{json.dumps(schema, ensure_ascii=False)}"
    )


def chat(
    client: httpx.Client,
    api_key: str,
    model: str,
    messages: Sequence[Mapping[str, str]],
    *,
    json_mode: bool = True,
    max_tokens: int = 512,
    thinking: bool = False,
    component: str | None = None,
) -> str:
    """One chat completion; returns the message content or raises `LLMError`."""
    body: dict[str, Any] = {
        "model": model,
        "messages": list(messages),
        "temperature": 0,
        "max_tokens": max_tokens,
        "thinking": {"type": "enabled" if thinking else "disabled"},
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    response: httpx.Response | None = None
    tokens: dict[str, int] = {}
    error: str | None = None
    with timed() as elapsed:
        try:
            response = client.post(
                f"{API}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            if response.status_code == 402:
                raise LLMQuotaError("deepseek: insufficient balance (402)")
            response.raise_for_status()
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
            tokens = deepseek_usage_fields(payload.get("usage"))
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            error = _error_label(exc, response)
            raise LLMError(f"deepseek request failed: {exc}") from exc
        except Exception as exc:
            error = _error_label(exc, response)
            raise
        finally:
            record_usage(
                LlmUsage(
                    component=component or current_component(),
                    provider="deepseek",
                    model=model,
                    latency_ms=elapsed(),
                    error=error,
                    **tokens,
                )
            )
    if not isinstance(content, str) or not content.strip():
        # The JSON mode may answer blank content with finish_reason "stop".
        raise LLMError("deepseek returned empty content")
    return content


class DeepSeekProvider:
    """`LLMProvider` over the DeepSeek API (interpretation, catalog verifier, expansion)."""

    name = "deepseek"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        *,
        thinking: bool = False,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout)
        #: Reasoning before the JSON answer: slower and dearer, for strict verifications only.
        self.thinking = thinking

    def with_thinking(self, timeout: float = 180.0) -> DeepSeekProvider:
        """The same model and key, reasoning before answering, with a longer timeout."""
        return DeepSeekProvider(self._api_key, self.model, timeout=timeout, thinking=True)

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        text = chat(
            self._client,
            self._api_key,
            self.model,
            [
                {"role": "system", "content": f"{system}\n\n{json_instruction(schema)}"},
                {"role": "user", "content": user},
            ],
            max_tokens=16384 if self.thinking else 8192,
            thinking=self.thinking,
        )
        try:
            answer = json.loads(text)
        except ValueError as exc:
            raise LLMError("deepseek returned invalid JSON") from exc
        if not isinstance(answer, dict):
            raise LLMError("deepseek returned no JSON object")
        return answer

    def generate_text(self, prompt: str) -> str:
        return chat(
            self._client,
            self._api_key,
            self.model,
            [{"role": "user", "content": prompt}],
            json_mode=False,
            max_tokens=2048,
        )
