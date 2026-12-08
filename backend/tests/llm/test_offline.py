"""The offline file provider: requests written once, answers read back (I21)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from smart_basket.llm.base import LLMError
from smart_basket.llm.offline import OfflineProvider, request_key

SCHEMA = {"type": "object"}


def test_a_missing_answer_records_the_request_and_fails(tmp_path: Path) -> None:
    provider = OfflineProvider(tmp_path)

    with pytest.raises(LLMError, match="pending"):
        provider.generate_json("sistema", "usuario", SCHEMA)
    with pytest.raises(LLMError):
        provider.generate_json("sistema", "usuario", SCHEMA)  # the same request again

    key = request_key("sistema", "usuario")
    request = json.loads((tmp_path / f"{key}.request.json").read_text(encoding="utf-8"))
    assert request == {"key": key, "system": "sistema", "user": "usuario", "schema": SCHEMA}
    assert provider.pending == 2
    assert len(list(tmp_path.glob("*.request.json"))) == 1


def test_an_answer_file_is_returned(tmp_path: Path) -> None:
    key = request_key("sistema", "usuario")
    (tmp_path / f"{key}.answer.json").write_text('{"cases": []}', encoding="utf-8")
    provider = OfflineProvider(tmp_path)

    assert provider.generate_json("sistema", "usuario", SCHEMA) == {"cases": []}
    assert provider.answered == 1
    assert provider.pending == 0


@pytest.mark.parametrize("content", ["no es json", "[1, 2]"])
def test_a_broken_answer_is_an_llm_error(tmp_path: Path, content: str) -> None:
    key = request_key("s", "u")
    (tmp_path / f"{key}.answer.json").write_text(content, encoding="utf-8")

    with pytest.raises(LLMError):
        OfflineProvider(tmp_path).generate_json("s", "u", SCHEMA)


def test_the_key_depends_on_both_messages() -> None:
    assert request_key("a", "b") != request_key("a", "c")
    assert request_key("a", "b") != request_key("b", "a")
    assert len(request_key("a", "b")) == 20


def test_text_generation_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LLMError):
        OfflineProvider(tmp_path).generate_text("hola")
