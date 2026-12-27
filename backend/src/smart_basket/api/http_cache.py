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

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from smart_basket.api.kept_answers import Answer, KeptAnswers
from smart_basket.navigation.freshness import catalog_time, refresh_started, watch

CACHE_CONTROL = "private, max-age=60, stale-while-revalidate=60"

_CATALOG_PATH = re.compile(
    r"/api/(sections|categories|chains|search|(families|canonicals|products)(/[^/]+)?)"
)


def _matches(if_none_match: str | None, etag: str) -> bool:
    """Weak comparison (RFC 9110): `W/` does not count."""
    if if_none_match is None:
        return False
    tags = [tag.strip().removeprefix("W/") for tag in if_none_match.split(",")]
    return "*" in tags or etag.removeprefix("W/") in tags


class CatalogHttpCache:
    """Adds `Cache-Control` and a weak `ETag` to the 200 answers of the catalog, or a 304."""

    def __init__(self, app: ASGIApp, answers: KeptAnswers) -> None:
        self.app = app
        self._answers = answers

    @staticmethod
    async def _send(scope: Scope, send: Send, answer: Answer) -> None:
        headers = MutableHeaders(raw=list(answer.headers))
        # A cached body can be reissued just before midnight. Neither its fresh
        # nor its stale-while-revalidate window may span two offer periods.
        now = catalog_time()
        watch.observe_day(now.date())
        if answer.generation != watch.generation:
            # A request started yesterday must not populate today's browser cache.
            headers["Cache-Control"] = "private, no-store"
        elif now.hour == 23 and now.minute >= 58:
            headers["Cache-Control"] = "private, no-cache"
        else:
            headers["Cache-Control"] = CACHE_CONTROL
        status, body = 200, answer.body
        if _matches(Headers(scope=scope).get("if-none-match"), answer.etag):
            del headers["Content-Length"]
            del headers["Content-Type"]
            status, body = 304, b""
        await send({"type": "http.response.start", "status": status, "headers": headers.raw})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            watch.observe_day(catalog_time().date())
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or _CATALOG_PATH.fullmatch(scope["path"]) is None
        ):
            await self.app(scope, receive, send)
            return
        query: bytes = scope.get("query_string", b"")
        # The same listing asked with its filters in another order is the same answer.
        key = (scope["path"], b"&".join(sorted(query.split(b"&"))))
        generation = watch.generation
        keep = watch.active and refresh_started.get() is None and b"near_l" not in query
        if keep:
            kept = self._answers.get(key, generation)
            if kept is not None:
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
            headers["ETag"] = etag
            answer = Answer(generation, etag, headers.raw, body)
            if keep and generation == watch.generation:
                self._answers.keep(key, answer)
            await self._send(scope, send, answer)

        await self.app(scope, receive, tagged)
