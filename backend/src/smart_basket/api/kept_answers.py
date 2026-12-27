"""The catalog answers kept whole in memory, and their copy on disk.

A restarted API has empty caches and its first shoppers waited seconds for them. With the copy,
it opens with the answers it had when it was stopped, while the new ones are made behind.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import smart_basket

log = logging.getLogger(__name__)

#: Answers kept at most; one is about 10 KB, and the oldest unused one leaves first.
MAX_ANSWERS = 8000
#: The copy is shown for the seconds the refresh takes; one older than this is not shown at all.
MAX_COPY_AGE = timedelta(days=7)

type Key = tuple[str, bytes]


class Answer(NamedTuple):
    generation: int
    etag: str
    headers: list[tuple[bytes, bytes]]
    body: bytes


@lru_cache(maxsize=1)
def code_version() -> str:
    """Changes with any line of the package: other code may answer something else."""
    root = Path(smart_basket.__file__).parent
    digest = hashlib.blake2b(digest_size=12)
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


class KeptAnswers:
    def __init__(self) -> None:
        # The watcher fills it from its own thread while the server answers from another.
        self._lock = threading.Lock()
        self._answers: OrderedDict[Key, Answer] = OrderedDict()

    def __len__(self) -> int:
        return len(self._answers)

    def get(self, key: Key, generation: int) -> Answer | None:
        with self._lock:
            answer = self._answers.get(key)
            if answer is None or answer.generation != generation:
                return None
            self._answers.move_to_end(key)
            return answer

    def keep(self, key: Key, answer: Answer) -> None:
        with self._lock:
            self._answers[key] = answer
            self._answers.move_to_end(key)
            while len(self._answers) > MAX_ANSWERS:
                self._answers.popitem(last=False)

    def save(self, path: Path, generation: int, database: str, state: str) -> int:
        """Write the answers of this generation; how many. The old copy stays until it is done."""
        with self._lock:
            answers = [(k, a) for k, a in self._answers.items() if a.generation == generation]
        head = {
            "code": code_version(),
            "database": database,
            "state": state,
            "saved_at": datetime.now(UTC).isoformat(),
        }
        partial = path.with_suffix(".part")
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(partial, "wt", encoding="utf-8", compresslevel=1) as file:
            file.write(json.dumps(head) + "\n")
            for (asked, query), answer in answers:
                headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in answer.headers]
                row = [asked, query.decode("latin-1"), answer.etag, headers, answer.body.decode()]
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
        partial.replace(path)
        return len(answers)

    def restore(
        self, path: Path, generation: int, database: str, *, day: date | None = None
    ) -> str | None:
        """Read the copy back; the state of the catalog it was made with, or None without one."""
        if not path.is_file():
            return None
        try:
            with gzip.open(path, "rt", encoding="utf-8") as file:
                head: dict[str, Any] = json.loads(file.readline())
                age = datetime.now(UTC) - datetime.fromisoformat(head["saved_at"])
                if (
                    head["code"] != code_version()
                    or head["database"] != database
                    or age > MAX_COPY_AGE
                    or (day is not None and not str(head["state"]).startswith(f"{day}:"))
                ):
                    return None
                for line in file:
                    asked, query, etag, headers, body = json.loads(line)
                    raw = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers]
                    answer = Answer(generation, etag, raw, body.encode())
                    self.keep((asked, query.encode("latin-1")), answer)
                return str(head["state"])
        except OSError, EOFError, ValueError, KeyError, TypeError:
            log.warning("the copy of the answers cannot be read; starting without it")
            return None
