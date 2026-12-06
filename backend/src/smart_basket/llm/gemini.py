"""Gemini API fallback (decision 0005). It only ever receives the list text (NFR-06)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from smart_basket.llm.base import LLMError, LLMQuotaError, is_quota_429
from smart_basket.llm.usage import LlmUsage, current_component, record_usage, timed

API = "https://generativelanguage.googleapis.com/v1beta"


def apply_generation_limits(
    config: dict[str, Any], thinking_level: str | None, max_output_tokens: int | None
) -> None:
    """Add the optional Gemini generation limits only when they are configured."""
    if thinking_level is not None:
        config["thinkingConfig"] = {"thinkingLevel": thinking_level}
    if max_output_tokens is not None:
        config["maxOutputTokens"] = max_output_tokens


def _error_label(exc: BaseException, response: httpx.Response | None) -> str:
    label = type(exc).__name__
    return f"{label}: HTTP {response.status_code}" if response is not None else label


def gemini_usage_fields(data: object) -> dict[str, int]:
    """Token fields of a Gemini `usageMetadata` object (thoughts are already split out)."""
    meta = data if isinstance(data, dict) else {}
    return {
        "input_tokens": int(meta.get("promptTokenCount") or 0),
        "cached_input_tokens": int(meta.get("cachedContentTokenCount") or 0),
        "output_tokens": int(meta.get("candidatesTokenCount") or 0),
        "thinking_tokens": int(meta.get("thoughtsTokenCount") or 0),
    }


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        *,
        thinking_level: str | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self.model = model
        self._client = client or httpx.Client(
            base_url=API, timeout=timeout, headers={"x-goog-api-key": api_key}
        )
        self._thinking_level = thinking_level
        self._max_output_tokens = max_output_tokens

    def _generate(self, body: dict[str, Any]) -> str:
        apply_generation_limits(
            body.setdefault("generationConfig", {}),
            self._thinking_level,
            self._max_output_tokens,
        )
        response: httpx.Response | None = None
        tokens: dict[str, int] = {}
        error: str | None = None
        with timed() as elapsed:
            try:
                response = self._client.post(f"/models/{self.model}:generateContent", json=body)
                if response.status_code in (402, 403):
                    raise LLMQuotaError(f"gemini refused: HTTP {response.status_code}")
                if is_quota_429(response):
                    raise LLMQuotaError("gemini chat quota exhausted (429)")
                response.raise_for_status()
                data = response.json()
                parts = data["candidates"][0]["content"]["parts"]
                content = "".join(p.get("text", "") for p in parts)
                tokens = gemini_usage_fields(data.get("usageMetadata"))
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                error = _error_label(exc, response)
                raise LLMError(f"gemini request failed: {exc}") from exc
            except Exception as exc:
                error = _error_label(exc, response)
                raise
            finally:
                record_usage(
                    LlmUsage(
                        component=current_component(),
                        provider="gemini",
                        model=self.model,
                        latency_ms=elapsed(),
                        error=error,
                        **tokens,
                    )
                )
        return content

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        text = self._generate(
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {
                    "temperature": 0,
                    "responseMimeType": "application/json",
                    "responseJsonSchema": schema,
                },
            }
        )
        try:
            return json.loads(text)
        except ValueError as exc:
            raise LLMError("gemini returned invalid JSON") from exc

    def generate_text(self, prompt: str) -> str:
        return self._generate(
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0},
            }
        )
