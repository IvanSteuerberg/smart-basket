"""A model client that answers from a book of saved answers (decision 0034).

The catalog's batch work (the backlog of the entry agent) is answered outside the app, by the
author's subscription, instead of the API that production pays for. A run with an `AnswerBook`
in place of the Anthropic client answers every question the book holds and writes down the
ones it lacks; they are answered outside, appended to the book, and the run is repeated until
nothing is missing. A question is its model, system prompt and message, so a question asked
again in the same words takes the same answer.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from smart_basket.llm.base import LLMError

ANSWERS = "answers.jsonl"
PENDING = "pending.jsonl"


class MissingAnswer(LLMError):
    """The book holds no answer to this question yet; it was written down."""


def question_key(model: str, system: str, prompt: str) -> str:
    raw = json.dumps([model, system, prompt], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class AnswerBook:
    """Stands in for `anthropic.Anthropic`: `messages.create` answers from the book."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.answers: dict[str, str] = {}
        path = folder / ANSWERS
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entry = json.loads(line)
                    self.answers[entry["key"]] = entry["text"]
        self.missing: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        model = str(request["model"])
        system = str(request.get("system") or "")
        prompt = str(request["messages"][0]["content"])
        key = question_key(model, system, prompt)
        text = self.answers.get(key)
        if text is None:
            fmt = request.get("output_config", {}).get("format") or {}
            with self._lock:
                self.missing[key] = {
                    "key": key,
                    "model": model,
                    "system": system,
                    "prompt": prompt,
                    "schema": fmt.get("schema"),
                }
            raise MissingAnswer(f"no saved answer yet ({key})")
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)], usage=None, stop_reason="end_turn"
        )

    def write_missing(self, *, keep: bool = False) -> int:
        """Write the questions the run lacked to `pending.jsonl`; with `keep`, also those other
        runs wrote that are still unanswered (several flyers, one book). Returns how many."""
        self.folder.mkdir(parents=True, exist_ok=True)
        pending: dict[str, dict[str, Any]] = {}
        path = self.folder / PENDING
        if keep and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    entry = json.loads(line)
                    pending[entry["key"]] = entry
        pending.update(self.missing)
        lines = [
            json.dumps(entry, ensure_ascii=False)
            for key, entry in pending.items()
            if key not in self.answers
        ]
        (self.folder / PENDING).write_text(
            "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
        )
        return len(lines)
