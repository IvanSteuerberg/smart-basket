"""A provider that answers from files, for batch curation judged outside the app (I21).

Offline curation of the catalog (merge and absorb judging, verification, attribute
classification) must not spend the app's paid API. With `OfflineProvider` a command runs twice:

1. The first run writes every request it would send to `<key>.request.json` in a directory
   and treats it as a failed call, so nothing is accepted and, with `--dry-run`, nothing changes.
2. Someone else answers each request (a coding agent, by hand, any model) and writes the JSON
   object the schema asks for to `<key>.answer.json`.
3. The second run sends the same requests, since the prompts are deterministic, and reads the
   answers. A command with several stages (judge, then verify) needs one round per stage.

The key is a hash of the system and user messages, so a changed prompt never reuses an answer.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from smart_basket.llm.base import LLMError


def request_key(system: str, user: str) -> str:
    """The file name stem of one request: the first 20 hex digits of its SHA-256."""
    digest = hashlib.sha256(f"{system}\n\x1e\n{user}".encode()).hexdigest()
    return digest[:20]


class OfflineProvider:
    """`LLMProvider` that reads answers from `directory` and records the missing requests."""

    name = "offline"

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pending = 0
        self.answered = 0
        self._lock = threading.Lock()

    def generate_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        key = request_key(system, user)
        answer_path = self.directory / f"{key}.answer.json"
        if answer_path.exists():
            try:
                answer = json.loads(answer_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise LLMError(f"offline answer {key} is not JSON: {error}") from error
            if not isinstance(answer, dict):
                raise LLMError(f"offline answer {key} is not a JSON object")
            with self._lock:
                self.answered += 1
            return answer
        request_path = self.directory / f"{key}.request.json"
        if not request_path.exists():
            request = {"key": key, "system": system, "user": user, "schema": schema}
            request_path.write_text(
                json.dumps(request, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        with self._lock:
            self.pending += 1
        raise LLMError(f"offline answer pending: {key}")

    def generate_text(self, prompt: str) -> str:
        raise LLMError("the offline provider only answers JSON requests")
