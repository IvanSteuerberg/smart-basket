"""Small copies of the product photos, served from the app.

The chains publish photos for their own pages: 800 px files that take seconds to start, or PNGs
of two megabytes. A card shows them at about 160 px, so a screen of thirty cards waited for the
slowest site. The app keeps a 320 px WebP of each one, made the first time it is asked for or
beforehand by `smart-basket-photos`, and never holds a request for it: until the copy exists the
browser is sent to the original.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from PIL import Image
from pydantic import PlainSerializer

log = logging.getLogger(__name__)

PATH_PREFIX = "/api/photos"
SIDE = 320
QUALITY = 78
MAX_BYTES = 12 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
#: How long a photo that failed is left alone.
RETRY_AFTER = 6 * 3600.0
#: Photos copied at once on request, and how many may wait: a slow photo server must not take the
#: threads that answer the rest of the API.
COPYING = 4
WAITING = 200

#: The photo servers the app copies from. The others stay as they are, loaded by the browser:
#: Aldi's `robots.txt` disallows its photos, and Dia and Lupa refuse anything but a browser.
HOSTS = frozenset(
    {
        "cdn.grupoelcorteingles.es",
        "froiz.com",
        "prod-mercadona.imgix.net",
        "radarsuper.com",
        "storage.gadisline.com",
        "www.alimerkaonline.es",
    }
)

#: The same servers for a query (`cp.image_url ~ '{COPIED_SQL}'`): a card shows a photo the app
#: has a copy of, from whatever chain sells the article, and any other only when there is none.
COPIED_SQL = "^https://(" + "|".join(sorted(HOSTS)).replace(".", "[.]") + ")/"

_KEY = re.compile(r"[0-9a-f]{32}")


def photo_key(url: str) -> str:
    """The name of a photo's copy. A new photo has a new address, so a copy never goes stale."""
    return hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()


def copied(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in HOSTS


def photo_path(url: str | None) -> str | None:
    """Where the web asks for a photo: the app's copy, or the original where it keeps none."""
    if not url or not copied(url):
        return url
    key = photo_key(url)
    return f"{PATH_PREFIX}/{key[:2]}/{key}.webp"


#: An `image_url` of an API answer.
PhotoUrl = Annotated[str | None, PlainSerializer(photo_path, return_type=str | None)]


def shrink(content: bytes) -> bytes:
    """The 320 px WebP of a photo, over white where it is transparent."""
    with Image.open(io.BytesIO(content)) as image:
        image.draft("RGB", (SIDE * 2, SIDE * 2))
        small = image.convert("RGBA")
    small.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
    flat = Image.new("RGB", small.size, "white")
    flat.paste(small, mask=small.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, "WEBP", quality=QUALITY, method=4)
    return out.getvalue()


class PhotoStore:
    """The copies on disk, one file per photo address."""

    def __init__(self, root: Path, client: httpx.Client | None = None) -> None:
        self.root = root
        self._client = client
        self._lock = threading.Lock()
        self._making: set[str] = set()
        self._failed: dict[str, float] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._asked: set[str] = set()

    def file(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError("not a photo key")
        return self.root / key[:2] / f"{key}.webp"

    def client(self) -> httpx.Client:
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(
                    timeout=TIMEOUT,
                    # A redirect could leave the servers above.
                    follow_redirects=False,
                    headers={
                        "User-Agent": "Mozilla/5.0 (compatible; SmartBasket/0.1)",
                        "Accept": "image/webp,image/*",
                    },
                )
            return self._client

    def ask(self, url: str) -> None:
        """Copy a photo in the background, unless it is already waiting or too many are."""
        with self._lock:
            if url in self._asked or len(self._asked) >= WAITING:
                return
            self._asked.add(url)
            if self._pool is None:
                self._pool = ThreadPoolExecutor(COPYING, thread_name_prefix="photo")
            pool = self._pool

        def copy() -> None:
            try:
                self.make(url)
            finally:
                with self._lock:
                    self._asked.discard(url)

        pool.submit(copy)

    def make(self, url: str) -> bool:
        """Copy one photo; whether its copy exists afterwards."""
        key = photo_key(url)
        target = self.file(key)
        if target.exists():
            return True
        with self._lock:
            recent = time.monotonic() - self._failed.get(key, float("-inf")) < RETRY_AFTER
            if key in self._making or recent:
                return False
            self._making.add(key)
        try:
            self._write(target, shrink(self._fetch(url)))
        except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError) as error:
            log.info("photo %s not copied: %s", key, type(error).__name__)
            with self._lock:
                self._failed[key] = time.monotonic()
            return False
        finally:
            with self._lock:
                self._making.discard(key)
        return True

    def _fetch(self, url: str) -> bytes:
        if not copied(url):
            raise ValueError("photo server not copied")
        with self.client().stream("GET", url) as response:
            response.raise_for_status()
            if response.is_redirect:
                raise ValueError("photo moved")
            content = bytearray()
            for chunk in response.iter_bytes():
                content += chunk
                if len(content) > MAX_BYTES:
                    raise ValueError("photo too large")
        return bytes(content)

    @staticmethod
    def _write(target: Path, content: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The web server reads the folder: it must never see half a file.
        handle, name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(content)
            Path(name).chmod(0o644)
            Path(name).replace(target)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise


def warm(
    store: PhotoStore,
    urls: Iterable[str],
    *,
    delay: float = 0.3,
    give_up_after: int = 20,
) -> dict[str, tuple[int, int]]:
    """Copy the photos that are missing, one at a time per server; (made, failed) of each.

    A server that fails `give_up_after` times in a row is left for another day.
    """
    by_host: dict[str, list[str]] = defaultdict(list)
    for url in dict.fromkeys(urls):
        if copied(url) and not store.file(photo_key(url)).exists():
            by_host[urlsplit(url).hostname or ""].append(url)

    def one_server(host: str) -> tuple[int, int]:
        made = failed = in_a_row = 0
        for url in by_host[host]:
            if store.make(url):
                made, in_a_row = made + 1, 0
            else:
                failed, in_a_row = failed + 1, in_a_row + 1
                if in_a_row >= give_up_after:
                    log.warning("photos of %s: stopped after %d failures in a row", host, in_a_row)
                    break
            if made and made % 500 == 0:
                log.info("photos of %s: %d of %d", host, made, len(by_host[host]))
            time.sleep(delay)
        return made, failed

    if not by_host:
        return {}
    with ThreadPoolExecutor(max_workers=len(by_host)) as pool:
        return dict(zip(by_host, pool.map(one_server, by_host), strict=True))
