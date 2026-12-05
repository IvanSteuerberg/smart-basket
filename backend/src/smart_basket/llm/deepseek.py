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

API = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"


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
    try:
        response = client.post(
            f"{API}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if response.status_code == 402:
            raise LLMQuotaError("deepseek: insufficient balance (402)")
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise LLMError(f"deepseek request failed: {exc}") from exc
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
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout)

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        text = chat(
            self._client,
            self._api_key,
            self.model,
            [
                {"role": "system", "content": f"{system}\n\n{json_instruction(schema)}"},
                {"role": "user", "content": user},
            ],
            max_tokens=8192,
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
