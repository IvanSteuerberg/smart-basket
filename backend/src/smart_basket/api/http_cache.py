"""HTTP caching of the catalog reads.

The catalog changes overnight, so a browser may show the same page for a minute without asking
and revalidate it with an entity tag afterwards. Only the paths listed here are touched: the
plan, the agent, the health check and anything that is not a GET keep their own headers.
"""

from __future__ import annotations

import hashlib
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or _CATALOG_PATH.fullmatch(scope["path"]) is None
        ):
            await self.app(scope, receive, send)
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
            if _matches(Headers(scope=scope).get("if-none-match"), etag):
                del headers["Content-Length"]
                del headers["Content-Type"]
                start["status"] = 304
                body = b""
            start["headers"] = headers.raw
            await send(start)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, tagged)
