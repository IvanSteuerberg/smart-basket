"""A stand-in for the Anthropic SDK client: records each request and answers a fixed message."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def claude_message(
    text: str,
    *,
    stop_reason: str = "end_turn",
    input_tokens: int = 100,
    cached: int = 0,
    written: int = 0,
    output_tokens: int = 10,
) -> SimpleNamespace:
    """A Messages API answer with one text block, shaped like the SDK's `Message`."""
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=input_tokens,
            cache_read_input_tokens=cached,
            cache_creation_input_tokens=written,
            output_tokens=output_tokens,
        ),
    )


class FakeClaude:
    """`client.messages.create(**request)` returns `answer`, or raises it when it is an error."""

    def __init__(self, answer: Any) -> None:
        self.requests: list[dict[str, Any]] = []
        self._answer = answer
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> Any:
        self.requests.append(request)
        if isinstance(self._answer, BaseException):
            raise self._answer
        return self._answer
