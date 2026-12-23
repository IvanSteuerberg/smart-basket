"""HTTP caching of the catalog reads.

The catalog changes overnight, so a browser may show the same page for a minute without asking
and revalidate it with an entity tag afterwards. Only the paths listed here are touched: the
plan, the agent, the health check and anything that is not a GET keep their own headers.

While the API watches the catalog, a whole answer is also kept in memory and sent again as it is
until the catalog changes. A request that says where the shopper is, is never kept.
"""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from typing import NamedTuple

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from smart_basket.navigation.freshness import refresh_started, watch

CACHE_CONTROL = "private, max-age=60, stale-while-revalidate=60"

#: Answers kept at most; one is about 10 KB, and the oldest unused one leaves first.
MAX_ANSWERS = 2000

_CATALOG_PATH = re.compile(
    r"/api/(sections|categories|chains|search|(families|canonicals|products)(/[^/]+)?)"
)


def _matches(if_none_match: str | None, etag: str) -> bool:
    """Weak comparison (RFC 9110): `W/` does not count."""
    if if_none_match is None:
        return False
    tags = [tag.strip().removeprefix("W/") for tag in if_none_match.split(",")]
    return "*" in tags or etag.removeprefix("W/") in tags


class _Answer(NamedTuple):
    generation: int
    etag: str
    headers: list[tuple[bytes, bytes]]
    body: bytes


class CatalogHttpCache:
    """Adds `Cache-Control` and a weak `ETag` to the 200 answers of the catalog, or a 304."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # Only the event loop of the server touches it: the refresh does not store its answers.
        self._answers: OrderedDict[tuple[str, bytes], _Answer] = OrderedDict()

    @staticmethod
    async def _send(scope: Scope, send: Send, answer: _Answer) -> None:
        headers = MutableHeaders(raw=list(answer.headers))
        status, body = 200, answer.body
        if _matches(Headers(scope=scope).get("if-none-match"), answer.etag):
            del headers["Content-Length"]
            del headers["Content-Type"]
            status, body = 304, b""
        await send({"type": "http.response.start", "status": status, "headers": headers.raw})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or _CATALOG_PATH.fullmatch(scope["path"]) is None
        ):
            await self.app(scope, receive, send)
            return
        query: bytes = scope.get("query_string", b"")
        key = (scope["path"], query)
        generation = watch.generation
        keep = watch.active and refresh_started.get() is None and b"near_l" not in query
        if keep:
            kept = self._answers.get(key)
            if kept is not None and kept.generation == generation:
                self._answers.move_to_end(key)
                await self._send(scope, send, kept)
                return
        start: Message | None = None
        chunks: list[bytes] = []

        async def tagged(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start" and message["status"] == 200:
                start = message
                return
            if start is None or message["type"] != "http.response.body":
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(chunks)
            etag = f'W/"{hashlib.blake2b(body, digest_size=12).hexdigest()}"'
            headers = MutableHeaders(raw=start["headers"])
            headers["Cache-Control"] = CACHE_CONTROL
            headers["ETag"] = etag
            answer = _Answer(generation, etag, headers.raw, body)
            if keep:
                self._answers[key] = answer
                self._answers.move_to_end(key)
                while len(self._answers) > MAX_ANSWERS:
                    self._answers.popitem(last=False)
            await self._send(scope, send, answer)

        await self.app(scope, receive, tagged)
