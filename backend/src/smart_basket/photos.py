"""Small copies of the product photos, served from the app.

The chains publish photos for their own pages: 800 px files that take seconds to start, or PNGs
of two megabytes. A card shows them at about 160 px, so a screen of thirty cards waited for the
slowest site. The app keeps a 320 px WebP of each one, made the first time it is asked for or
beforehand by `smart-basket-photos`, and never holds a request for it: until the copy exists the
browser is sent to the original.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

PATH_PREFIX = "/api/photos"
SIDE = 320
QUALITY = 78
MAX_BYTES = 12 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
#: How long a photo that failed is left alone.
RETRY_AFTER = 6 * 3600.0
_DENIED = {401, 403, 429}
#: Photos copied at once on request, and how many may wait: a slow photo server must not take the
#: threads that answer the rest of the API.
COPYING = 4
WAITING = 200

#: The photo servers that only answer a browser, and the page it opens first: the copies are made
#: beforehand with the kind of browser that already reads those catalogs (decision 0006).
BROWSER_HOSTS = {
    "www.dia.es": "https://www.dia.es/",
    "www.lupaonline.com": "https://www.lupaonline.com/santander/",
}

#: The photo servers the app copies from. Aldi's is not one: its `robots.txt` disallows it, so the
#: person's browser loads those photos, at the size of a card (`ALDI_HOST`).
HOSTS = frozenset(
    {
        "cdn.grupoelcorteingles.es",
        "froiz.com",
        "prod-mercadona.imgix.net",
        "radarsuper.com",
        "storage.gadisline.com",
        "www.alimerkaonline.es",
        *BROWSER_HOSTS,
    }
)

#: Aldi publishes originals of up to 4000 px and megabytes; its own pages ask the same server for
#: these reduced versions.
ALDI_HOST = "prd.an-pcm.com"
CARD_SIDE = 360
LARGE_SIDE = 1024

#: The same servers for a query (`cp.image_url ~ '{COPIED_SQL}'`): a card shows a photo the app
#: has a copy of, from whatever chain sells the article, and any other only when there is none.
COPIED_SQL = "^https://(" + "|".join(sorted(HOSTS)).replace(".", "[.]") + ")/"

_KEY = re.compile(r"[0-9a-f]{32}")

# Verified by decoding the local copies on 2026-12-27. Only these versioned assets
# were entirely white. A new asset for the same product is a new candidate.
_FROIZ_CDN = "https://froiz.com/cdn-cgi/imagedelivery/laxGYDNZyT04iZVpzPzryw/"
_WHITE_ASSETS = frozenset(
    {
        f"{_FROIZ_CDN}bb40cbd5-17d9-4b05-ae3e-ed7ed7107300/public",
        f"{_FROIZ_CDN}2ad97f6b-f35a-40aa-a6a3-006932f9da00/public",
        f"{_FROIZ_CDN}c9890046-e419-4f86-f5d1-ba96fdd81300/public",
        f"{_FROIZ_CDN}3b7a9840-9fa5-4ec3-d694-1deb397d5e00/public",
        f"{_FROIZ_CDN}396a995d-5663-405c-d3a6-87535c23a900/public",
        f"{_FROIZ_CDN}c38abef8-7acb-4d9e-fcc9-321d6084b400/public",
        f"{_FROIZ_CDN}5fc3e918-5a26-45f6-743e-fa9307f4dc00/public",
        "https://www.alimerkaonline.es/on/demandware.static/-/Sites-base-catalog/"
        "default/dw65cd11df/principal/5/00760695.000.png",
    }
)
# Two missing files moved together through 16 timestamp prefixes. This is
# not evidence of new artwork. Leave other paths, including dw revisions,
# eligible for normal loading. Share the anchored pattern with PostgreSQL.
_ALIMERKA_BASE = "https://www.alimerkaonline.es/on/demandware.static/-/Sites-base-catalog/default/"
_ROTATING = re.compile(
    "^" + _ALIMERKA_BASE.replace(".", "[.]") + "v[0-9]{13}/principal/"
    "(0/10030300|8/10032768)[.]000[.]png$"
)
# Unreadable PNGs and confirmed 404s at these exact addresses.
_UNREADABLE = frozenset(
    {
        _ALIMERKA_BASE + "v1798630844164/principal/0/10030300.000.png",
        _ALIMERKA_BASE + "v1798630844164/principal/8/10032768.000.png",
        _ALIMERKA_BASE + "dw483c6b50/principal/2/00765152.000.png",
        _ALIMERKA_BASE + "dwfc519902/principal/8/10001868.000.png",
    }
)

# Laundry pods for dishwasher tablets, marinated pork belly for a cut of beef,
# mayo for chicken sauce, classic for senior, regular toast for unsalted,
# and ink remover for grease. The correct variants use different image URLs.
# Match only the reviewed revisions so a new product photo becomes eligible.
_WRONG_PACKS = frozenset(
    {
        # Chispas 250 ml with refillable atomizer. This revision shows the 100 ml bottle.
        "https://cdn.grupoelcorteingles.es/SGFM/dctm/MEDIA03/"
        "202501/16/00155760501456____1__325x325.jpg",
        # The two 45 g Mads thumbnails in revision 5 show each other's flavour.
        "https://radarsuper.com/img/p/chupa-chups-caramelo-mads-berries-45-g-alcampo?v=5",
        "https://radarsuper.com/img/p/chupa-chups-caramelo-mads-fruits-45-g-alcampo?v=5",
        "https://www.lupaonline.com/media/catalog/product/cache/"
        "981da5780e3a100e798e576c90a12135/7/2/722160_3.jpg",
        "https://www.lupaonline.com/media/catalog/product/cache/"
        "981da5780e3a100e798e576c90a12135/1/4/14223_5.jpg",
        "https://www.lupaonline.com/media/catalog/product/cache/"
        "981da5780e3a100e798e576c90a12135/1/6/160027_4.jpg",
        "https://www.lupaonline.com/media/catalog/product/cache/"
        "981da5780e3a100e798e576c90a12135/1/5/153305_3.jpg",
        "https://www.alimerkaonline.es/on/demandware.static/-/Sites-base-catalog/"
        "default/dwf99070f3/principal/1/00760221.000.png",
        "https://cdn.grupoelcorteingles.es/SGFM/dctm/MEDIA03/"
        "202612/21/00128011300101____4__325x325.jpg",
        # Portomar in brine on the pickled 8/12 listing. Verified in nine captures.
        "https://cdn.grupoelcorteingles.es/SGFM/dctm/MEDIA03/"
        "202003/09/00118015100714____3__325x325.jpg",
    }
)
_ECI_CAMERA = (
    "https://cdn.grupoelcorteingles.es/statics/front-msh2-food-eci-es/assets/"
    "stylesheets/public/images/no-data-image-medium.jpg"
)

# Alimerka Castilla y León, flyer 3684 p.41. The bonus pack is pictured only
# for this campaign. Never retire a replacement provided by a later listing.
_CAMPAIGN_END = {
    "/api/photos/0f/0f3e70d6881509108c5a38d56992f9af.webp": date(2027, 1, 6),
}


def expire_campaign_photos(session: Session, today: date) -> None:
    """Release reviewed covers after their last day, keeping the archived image."""
    for url, end in _CAMPAIGN_END.items():
        if today > end:
            session.execute(
                text("update chain_product set image_url=null where image_url=:url"),
                {"url": url},
            )


# Use the same reviewed constants before ranking photos in PostgreSQL. Filtering
# after LIMIT 1 would discard a real photo ranked just below a placeholder.
_EXCLUDED = ", ".join(
    f"'{url}'" for url in sorted(_WHITE_ASSETS | _WRONG_PACKS | _UNREADABLE | {_ECI_CAMERA, ""})
)
_CURRENT_COVER = (
    " and ".join(
        f"(cp.image_url <> '{url}' or (now() at time zone 'Europe/Madrid')::date <= date '{end}')"
        for url, end in _CAMPAIGN_END.items()
    )
    or "true"
)
USABLE_PHOTO_SQL = (
    f"(cp.image_url is not null and cp.image_url not in ({_EXCLUDED}) "
    f"and cp.image_url !~ '{_ROTATING.pattern}' "
    f"and not starts_with(cp.image_url, '{_ECI_CAMERA}?') and {_CURRENT_COVER})"
)


def placeholder(url: str) -> bool:
    """A known unusable asset. Only the generic camera icon may have a version query."""
    if end := _CAMPAIGN_END.get(url):
        return datetime.now(ZoneInfo("Europe/Madrid")).date() > end
    return (
        url in _WHITE_ASSETS
        or url in _WRONG_PACKS
        or url in _UNREADABLE
        or _ROTATING.fullmatch(url) is not None
        or url == _ECI_CAMERA
        or url.startswith(_ECI_CAMERA + "?")
    )


def listing_photo(url: str | None) -> str | None:
    """Use a verified local copy if a rotating address ever yields a real photo."""
    if not url or not _ROTATING.fullmatch(url) or url in _UNREADABLE:
        return url
    from smart_basket.config import get_settings

    key = photo_key(url)
    path = PhotoStore(get_settings().photos_dir).file(key)
    try:
        with Image.open(path) as image:
            _validate_thumbnail(image)
    except FileNotFoundError:
        return url
    except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
        log.warning("Ignoring invalid cached photo %s", key)
        return url
    return f"{PATH_PREFIX}/{key[:2]}/{key}.webp"


def photo_key(url: str) -> str:
    """The name of a photo's copy. A new photo has a new address, so a copy never goes stale."""
    return hashlib.md5(url.encode(), usedforsecurity=False).hexdigest()


def local_photo_key(url: str) -> str | None:
    """Only addresses minted by our photo store, including reviewed flyer photos."""
    match = re.fullmatch(r"/api/photos/([a-f0-9]{2})/([a-f0-9]{32})[.]webp", url)
    return match[2] if match and match[2].startswith(match[1]) else None


class VariantPhoto(BaseModel):
    """One labelled alternative photographed in a reviewed offer."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(min_length=1, max_length=90)
    image_url: str

    @field_validator("image_url")
    @classmethod
    def require_local_image(cls, value: str) -> str:
        if local_photo_key(value) is None:
            raise ValueError("a variant must use a reviewed photo")
        return value

    @field_validator("label")
    @classmethod
    def check_label(cls, value: str) -> str:
        if not value.isprintable() or value != value.strip():
            raise ValueError("expected a short plain label")
        return value


def _gallery_path(data_dir: Path, product: Mapping[str, Any]) -> Path:
    """Bind the gallery to one listing and pack, even if a retailer reuses its SKU."""
    fields = (
        "chain_code",
        "chain_sku",
        "name",
        "packaging",
        "base_unit",
        "base_quantity",
        "pack_count",
        "image_url",
    )
    identity = json.dumps([product[key] for key in fields], default=str)
    key = hashlib.sha256(identity.encode()).hexdigest()
    return data_dir / "reviewed-galleries" / key[:2] / f"{key}.json"


def _validated_photos(product: Mapping[str, Any], photos: list[VariantPhoto]) -> list[VariantPhoto]:
    if not 2 <= len(photos) <= 12 or photos[0].image_url != product["image_url"]:
        raise ValueError("expected a gallery starting with the item's cover")
    if len({p.image_url for p in photos}) != len(photos):
        raise ValueError("repeated variant photo")
    if len({p.label.casefold() for p in photos}) != len(photos):
        raise ValueError("repeated variant label")
    return photos


def variant_photos(data_dir: Path, product: Mapping[str, Any]) -> list[VariantPhoto]:
    """Only product detail reads this small file. A missing gallery leaves the cover usable."""
    if local_photo_key(product["image_url"] or "") is None:
        return []
    path = _gallery_path(data_dir, product)
    try:
        if path.stat().st_size > 8192:
            return []
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list):
            return []
        return _validated_photos(product, [VariantPhoto.model_validate(row) for row in rows])
    except OSError, ValueError:
        return []


def copied(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in HOSTS and not placeholder(url)


def _resized(url: str, side: int) -> str:
    """Aldi's photo at the size its own pages ask for; any other address as it is."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != ALDI_HOST or parts.query:
        return url
    size = f"width={side}&height={side}&fit=bounds&canvas={side}%2C{side}"
    return f"{url}?quality=95&format=webply&{size}"


def large_photo(url: str | None) -> str | None:
    """The photo as the chain publishes it, for a page that shows it large."""
    return _resized(url, LARGE_SIDE) if url and not placeholder(url) else None


def photo_path(url: str | None) -> str | None:
    """Where the web asks for a photo: the app's copy, or the chain's where it keeps none."""
    if not url:
        return url
    if not copied(url):
        return None if placeholder(url) else _resized(url, CARD_SIDE)
    key = photo_key(url)
    return f"{PATH_PREFIX}/{key[:2]}/{key}.webp"


#: An `image_url` of an API answer.
PhotoUrl = Annotated[str | None, PlainSerializer(photo_path, return_type=str | None)]


class FlyerWindow(BaseModel):
    """Location of a single reviewed pack in an archived multi-offer page."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    width: int = Field(strict=True, gt=0, le=8192)
    height: int = Field(strict=True, gt=0, le=8192)
    box: tuple[int, int, int, int]

    @field_validator("box", mode="before")
    @classmethod
    def require_pixels(cls, value: object) -> object:
        if not isinstance(value, (tuple, list)) or not all(type(p) is int for p in value):
            raise ValueError("use integer coordinates in the original page")
        return value

    def thumbnail(self, source: bytes) -> bytes:
        """Decode only the selected product for the cache. Never use a whole page."""
        left, top, right, bottom = self.box
        if not (0 <= left < right <= self.width and 0 <= top < bottom <= self.height):
            raise ValueError("photo is outside the page")
        if (right - left) * (bottom - top) > self.width * self.height // 2:
            raise ValueError("expected an individual product")
        with Image.open(io.BytesIO(source)) as page:
            if page.size != (self.width, self.height) or page.n_frames != 1:
                raise ValueError("unexpected page dimensions")
            if page.getexif().get(274, 1) != 1:
                raise ValueError("unexpected page orientation")
            return _thumbnail(page.crop(self.box).convert("RGBA"))


def shrink(content: bytes) -> bytes:
    """The 320 px WebP of a photo, over white where it is transparent."""
    with Image.open(io.BytesIO(content)) as image:
        image.draft("RGB", (SIDE * 2, SIDE * 2))
        return _thumbnail(image.convert("RGBA"))


def _thumbnail(small: Image.Image) -> bytes:
    small.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
    flat = Image.new("RGB", small.size, "white")
    flat.paste(small, mask=small.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, "WEBP", quality=QUALITY, method=4)
    return out.getvalue()


class PhotoRefused(ValueError):
    """The host refused access or rate-limited the browser."""

    def __init__(self, status: int) -> None:
        super().__init__(f"photo refused: HTTP {status}")
        self.status = status


def _validate_thumbnail(image: Image.Image) -> None:
    if image.format != "WEBP" or max(image.size) > SIDE or image.n_frames != 1:
        raise ValueError("expected one small WebP photo")
    if image.mode != "RGB" or image.getextrema() == ((255, 255),) * 3:
        raise ValueError("expected a nonblank RGB photo")


class PhotoStore:
    """The copies on disk, one file per photo address."""

    def __init__(self, root: Path, client: httpx.Client | None = None) -> None:
        self.root = root
        self._client = client
        self._lock = threading.Lock()
        self._making: set[str] = set()
        self._failed: dict[str, tuple[float, int | None]] = {}
        self._refused: dict[str, float] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._asked: set[str] = set()

    def file(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError("not a photo key")
        return self.root / key[:2] / f"{key}.webp"

    def install_reviewed(self, content: bytes) -> str:
        """Publish an already reviewed WebP from an archive under an immutable local URL."""
        if not content or len(content) > MAX_BYTES:
            raise ValueError("invalid photo size")
        with Image.open(io.BytesIO(content)) as image:
            _validate_thumbnail(image)
        key = hashlib.sha256(content).hexdigest()[:32]
        path = self.file(key)
        if path.exists():
            if path.read_bytes() != content:
                raise ValueError("inconsistent cached photo")
        else:
            self._write(path, content)
        return f"{PATH_PREFIX}/{key[:2]}/{key}.webp"

    def install_variants(
        self, data_dir: Path, product: Mapping[str, Any], photos: list[VariantPhoto]
    ) -> None:
        """Publish the manifest only after every reviewed photo is installed."""
        _validated_photos(product, photos)
        for option in photos:
            key = local_photo_key(option.image_url)
            if key is None or not self.file(key).is_file():
                raise ValueError("missing reviewed photo")
        path = _gallery_path(data_dir, product)
        content = json.dumps([p.model_dump() for p in photos], ensure_ascii=False).encode()
        if path.exists():
            previous = variant_photos(data_dir, product)
            if not previous or photos[: len(previous)] != previous:
                raise ValueError("existing variants cannot be replaced or removed")
            if previous == photos:
                return
        self._write(path, content)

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

    def refused(self, host: str) -> bool:
        """Avoid opening another connection to a host that just refused this store."""
        with self._lock:
            return time.monotonic() - self._refused.get(host, float("-inf")) < RETRY_AFTER

    def missing(self, key: str) -> bool:
        """Do not redirect shoppers to an original known to be gone during the retry delay."""
        with self._lock:
            when, status = self._failed.get(key, (0.0, None))
            return status in {404, 410} and time.monotonic() - when < RETRY_AFTER

    def ask(self, url: str) -> None:
        """Copy a photo in the background, unless it is already waiting or too many are.

        One that needs a browser waits for the nightly copy: the API has none.
        """
        host = urlsplit(url).hostname or ""
        if host in BROWSER_HOSTS or self.refused(host):
            return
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

    def make(self, url: str, fetch: Callable[[str], bytes] | None = None) -> bool:
        """Copy one photo, read with `fetch` if given; whether its copy exists afterwards."""
        key = photo_key(url)
        target = self.file(key)
        if target.exists():
            return True
        host = urlsplit(url).hostname or ""
        if self.refused(host):
            return False
        with self._lock:
            failure = self._failed.get(key)
            if key in self._making or (failure and time.monotonic() - failure[0] < RETRY_AFTER):
                return False
            self._failed.pop(key, None)
            self._making.add(key)
        try:
            self._write(target, shrink((fetch or self._fetch)(url)))
        except Exception as error:
            # A missing or corrupt image is local to the item. An access refusal
            # stops automatic requests to the whole host, including queued copies.
            log.info("photo %s not copied: %s", key, type(error).__name__)
            status = None
            if isinstance(error, httpx.HTTPStatusError):
                status = error.response.status_code
            elif isinstance(error, PhotoRefused):
                status = error.status
            with self._lock:
                when = time.monotonic()
                self._failed[key] = when, status
                if status in _DENIED:
                    self._refused[host] = when
                    log.warning("photos of %s: HTTP %s, stopping automatic copies", host, status)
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


class PhotoFetcher(Protocol):
    """Reads the photos of one server and is closed at the end."""

    def fetch(self, url: str) -> bytes: ...

    def close(self) -> None: ...


_FETCH_PHOTO_JS = """async (url) => {
    const response = await fetch(url);
    if (!response.ok) return [response.status, ""];
    const bytes = new Uint8Array(await response.arrayBuffer());
    let text = "";
    for (let i = 0; i < bytes.length; i += 32768)
        text += String.fromCharCode(...bytes.subarray(i, i + 32768));
    return [response.status, btoa(text)];
}"""


class BrowserPhotos:
    """Reads the photos of one site from a page of that site, open in Chromium.

    Stop on an access refusal, including on the landing page. Use from one thread.
    """

    def __init__(self, host: str) -> None:
        self._home = BROWSER_HOSTS[host]
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None

    def _open(self) -> Any:
        if self._page is None:
            # Only the worker's image has a browser.
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            headed = bool(os.environ.get("DISPLAY")) or sys.platform == "win32"
            self._browser = self._playwright.chromium.launch(headless=not headed)
            page = self._browser.new_context(locale="es-ES").new_page()
            landing = page.goto(self._home, wait_until="domcontentloaded", timeout=60_000)
            if landing and landing.status in _DENIED:
                raise PhotoRefused(landing.status)
            self._page = page
        return self._page

    def fetch(self, url: str) -> bytes:
        try:
            status, content = self._open().evaluate(_FETCH_PHOTO_JS, url)
        except PhotoRefused:
            self.close()
            raise
        except Exception as error:
            # The next photo starts from a new browser.
            self.close()
            raise ValueError("the browser could not read the photo") from error
        if status in _DENIED:
            raise PhotoRefused(status)
        if status != 200:
            raise ValueError(f"photo failed: HTTP {status}")
        if len(content) > MAX_BYTES * 4 // 3:
            raise ValueError("photo too large")
        return base64.b64decode(content)

    def close(self) -> None:
        browser, playwright = self._browser, self._playwright
        self._page = self._browser = self._playwright = None
        for stop in (browser and browser.close, playwright and playwright.stop):
            if stop:
                with contextlib.suppress(Exception):
                    stop()


def warm(
    store: PhotoStore,
    urls: Iterable[str],
    *,
    delay: float = 0.3,
    give_up_after: int = 20,
    browser: Callable[[str], PhotoFetcher] = BrowserPhotos,
) -> dict[str, tuple[int, int]]:
    """Copy the photos that are missing, one at a time per server; (made, failed) of each.

    An access refusal or `give_up_after` other failures in a row end the batch. The servers of
    `BROWSER_HOSTS` are read with a `browser` of their own.
    """
    by_host: dict[str, list[str]] = defaultdict(list)
    for url in dict.fromkeys(urls):
        if copied(url) and not store.file(photo_key(url)).exists():
            by_host[urlsplit(url).hostname or ""].append(url)

    def one_server(host: str) -> tuple[int, int]:
        fetcher = browser(host) if host in BROWSER_HOSTS else None
        try:
            return copy_all(host, fetcher.fetch if fetcher else None)
        finally:
            if fetcher:
                fetcher.close()

    def copy_all(host: str, fetch: Callable[[str], bytes] | None) -> tuple[int, int]:
        made = failed = in_a_row = 0
        for url in by_host[host]:
            if store.make(url, fetch):
                made, in_a_row = made + 1, 0
            else:
                failed, in_a_row = failed + 1, in_a_row + 1
                if store.refused(host):
                    break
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
