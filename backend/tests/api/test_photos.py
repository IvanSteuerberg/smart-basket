"""The small copies of the product photos."""

from __future__ import annotations

import io
import os
import sys
import time
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel
from sqlalchemy import text

from smart_basket.api.canonicals import _representative_photo
from smart_basket.api.photos import get_photo_store, photo
from smart_basket.photos import (
    RETRY_AFTER,
    BrowserPhotos,
    PhotoRefused,
    PhotoStore,
    PhotoUrl,
    copied,
    large_photo,
    photo_key,
    photo_path,
    warm,
)
from smart_basket.photos_cli import audit

RADAR = "https://radarsuper.com/img/p/leche?v=5"
ALDI = "https://prd.an-pcm.com/dam/leche.png"
CAMERA = (
    "https://cdn.grupoelcorteingles.es/statics/front-msh2-food-eci-es/assets/"
    "stylesheets/public/images/no-data-image-medium.jpg"
)
WHITE = (
    "https://froiz.com/cdn-cgi/imagedelivery/laxGYDNZyT04iZVpzPzryw/"
    "c9890046-e419-4f86-f5d1-ba96fdd81300/public"
)


def _png(size: tuple[int, int] = (900, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", size, (200, 0, 0, 0)).save(out, "PNG")
    return out.getvalue()


def _store(tmp_path, answer, asked: list[str] | None = None) -> PhotoStore:
    def handler(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(str(request.url))
        return answer(request)

    return PhotoStore(tmp_path, httpx.Client(transport=httpx.MockTransport(handler)))


def test_offline_audit_counts_products_without_assuming_external_images_load(tmp_path):
    requests = []
    store = _store(tmp_path, lambda _: httpx.Response(404), requests)
    broken = RADAR + "1"
    missing = RADAR + "2"
    for url in (RADAR, broken):
        store.file(photo_key(url)).parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (4, 4), "red").save(store.file(photo_key(RADAR)), "WEBP")
    store.file(photo_key(broken)).write_bytes(b"bad")
    rows = [
        ("carrefour", 1, RADAR),
        ("carrefour", 2, RADAR),
        ("carrefour", 3, missing),
        ("carrefour", 4, broken),
        ("aldi", 5, ALDI),
        ("lidl", 6, None),
    ]
    assert audit(store, rows, decode=False)["totals"]["local"] == 3
    result = audit(store, rows, decode=True)
    assert result["products"] == 6
    assert result["chains"]["carrefour"] == {"local": 2, "missing_copy": 1, "damaged": 1}
    assert result["totals"]["external"] == 1
    assert result["totals"]["no_url"] == 1
    assert result["failed_product_ids"] == {"missing_copy": [3], "damaged": [4]}
    assert requests == []
    assert not store.file(photo_key(missing)).exists()


def test_reviewed_photo_is_local_immutable_and_auditable(tmp_path):
    store = PhotoStore(tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (110, 150), "navy").save(buf, "WEBP")
    url = store.install_reviewed(buf.getvalue())
    assert url == store.install_reviewed(buf.getvalue()) == photo_path(url) == large_photo(url)
    assert not copied(url)
    rows = [("lidl", 1, url)]
    assert audit(store, rows, decode=True)["totals"] == {"local": 1}
    store.file(url.split("/")[-1][:-5]).unlink()
    assert audit(store, rows, decode=True)["totals"] == {"missing_copy": 1}
    with pytest.raises(ValueError, match="small WebP"):
        store.install_reviewed(_png())
    buf = io.BytesIO()
    Image.new("RGB", (60, 75), "white").save(buf, "WEBP")
    with pytest.raises(ValueError, match="nonblank"):
        store.install_reviewed(buf.getvalue())


def test_answers_name_the_copy_only_where_the_app_keeps_one():
    class Card(BaseModel):
        image_url: PhotoUrl

    key = photo_key(RADAR)
    assert Card(image_url=RADAR).model_dump(mode="json") == {
        "image_url": f"/api/photos/{key[:2]}/{key}.webp"
    }
    # Aldi's robots.txt says no: its photo stays where it is, at the size of a card.
    small = f"{ALDI}?quality=95&format=webply&width=360&height=360&fit=bounds&canvas=360%2C360"
    assert photo_path(ALDI) == small
    assert photo_path(small) == small
    assert "width=1024" in large_photo(ALDI)
    assert large_photo(RADAR) == RADAR
    assert large_photo(None) is None
    assert photo_path(None) is None
    assert photo_path("https://radarsuper.com.evil.test/x") == "https://radarsuper.com.evil.test/x"


def test_verified_placeholders_are_neither_shown_nor_requested(tmp_path):
    urls = [CAMERA, CAMERA + "?new", WHITE]
    store = PhotoStore(tmp_path)
    for url in urls:
        assert not copied(url)
        assert photo_path(url) is None
        assert large_photo(url) is None
    assert warm(store, urls) == {}
    rows = [("eci", 1, CAMERA), ("eci", 2, CAMERA + "?new"), ("froiz", 3, WHITE)]
    assert audit(store, rows, decode=False)["failed_product_ids"] == {"placeholder": [1, 2, 3]}
    for url in (CAMERA + ".new", WHITE.replace("c9890046", "99999999"), RADAR + CAMERA):
        assert copied(url)
        assert photo_path(url).startswith("/api/photos/")
        assert large_photo(url) == url


def test_a_placeholder_cannot_hide_a_real_external_alternative():
    assert _representative_photo([CAMERA, WHITE, ALDI]) == ALDI
    assert _representative_photo([WHITE, CAMERA, None]) is None
    assert _representative_photo([WHITE, ALDI, RADAR]) == RADAR


def test_decode_detects_new_blank_images_but_keeps_nearly_white_ones(tmp_path):
    store = PhotoStore(tmp_path)
    rows = [("a", 1, RADAR), ("a", 2, RADAR + "1")]
    for _, number, url in rows:
        path = store.file(photo_key(url))
        path.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("RGB", (16, 16), "white")
        if number == 2:
            image.putpixel((1, 1), (255, 254, 255))
        image.save(path, "WEBP", lossless=True)
    assert audit(store, rows, decode=False)["totals"] == {"local": 2}
    assert audit(store, rows, decode=True)["failed_product_ids"] == {"placeholder": [1]}


def test_a_copy_is_small_and_white_where_the_photo_is_transparent(tmp_path):
    asked: list[str] = []
    store = _store(tmp_path, lambda _: httpx.Response(200, content=_png()), asked)
    assert store.make(RADAR)
    assert store.make(RADAR)
    assert asked == [RADAR]
    with Image.open(store.file(photo_key(RADAR))) as copy:
        assert (copy.format, copy.size) == ("WEBP", (320, 213))
        assert min(copy.convert("RGB").getpixel((5, 5))) > 250


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404),
        httpx.Response(200, content=b"<html>"),
        httpx.Response(302, headers={"location": "http://db:5432/"}),
    ],
)
def test_what_is_not_a_photo_leaves_no_file_and_is_not_asked_again(tmp_path, answer):
    asked: list[str] = []
    store = _store(tmp_path, lambda _: answer, asked)
    assert not store.make(RADAR)
    assert not store.make(RADAR)
    assert len(asked) == 1
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusal_stops_only_that_host_and_prevents_queued_downloads(tmp_path, status):
    asked: list[str] = []

    def answer(req):
        if req.url.host == "froiz.com":
            return httpx.Response(status)
        return httpx.Response(200, content=_png((10, 10)))

    store = _store(tmp_path, answer, asked)
    urls = [f"https://froiz.com/{i}" for i in range(4)]
    assert warm(store, [*urls, RADAR], delay=0) == {"froiz.com": (0, 1), "radarsuper.com": (1, 0)}
    store.ask(urls[2])
    assert store._asked == set()
    assert not store.make(urls[3])
    assert sorted(asked) == sorted([urls[0], RADAR])


def test_not_found_is_specific_to_the_photo(tmp_path):
    asked: list[str] = []
    store = _store(tmp_path, lambda _: httpx.Response(404), asked)
    urls = [f"https://froiz.com/{i}" for i in range(3)]
    assert warm(store, urls, delay=0) == {"froiz.com": (0, 3)}
    assert asked == urls


@pytest.mark.parametrize("status", [404, 410])
def test_known_missing_original_is_not_redirected_until_retry(tmp_path, monkeypatch, status):
    clock = Mock(return_value=100)
    monkeypatch.setattr("smart_basket.photos.time", Mock(monotonic=clock))
    replies = iter([httpx.Response(status), httpx.Response(200, content=_png((10, 10)))])
    store = _store(tmp_path, lambda _: next(replies))
    key = photo_key(RADAR)
    assert not store.make(RADAR)
    session = Mock()
    response = photo(key[:2], key, session, store)
    assert response.status_code == 404
    assert "location" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    session.execute.assert_not_called()
    assert not store.missing(photo_key(RADAR + "2"))
    clock.return_value += RETRY_AFTER
    assert not store.missing(key)
    assert store.make(RADAR)
    assert photo(key[:2], key, session, store).status_code == 200


def test_browser_propagates_a_rate_limit(monkeypatch):
    class Page:
        def evaluate(self, script, url):
            return 429, ""

    photos = BrowserPhotos("www.dia.es")
    monkeypatch.setattr(photos, "_open", Page)
    with pytest.raises(PhotoRefused, match="429"):
        photos.fetch("https://www.dia.es/photo.png")


def test_refused_landing_page_prevents_the_first_photo_request(tmp_path, monkeypatch):
    module = Mock()
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    runtime = module.sync_playwright.return_value.start.return_value
    browser = runtime.chromium.launch.return_value
    page = browser.new_context.return_value.new_page.return_value
    page.goto.return_value.status = 403
    urls = [f"https://www.dia.es/photos/{n}.jpg" for n in range(3)]
    assert warm(PhotoStore(tmp_path), urls, delay=0) == {"www.dia.es": (0, 1)}
    page.goto.assert_called_once()
    page.evaluate.assert_not_called()
    browser.close.assert_called_once()
    runtime.stop.assert_called_once()


def test_a_server_that_only_fails_is_left_alone(tmp_path):
    asked: list[str] = []
    store = _store(tmp_path, lambda _: httpx.Response(503), asked)
    urls = [f"https://froiz.com/{n}" for n in range(9)]
    assert warm(store, [*urls, ALDI], delay=0, give_up_after=3) == {"froiz.com": (0, 3)}
    assert len(asked) == 3


def test_a_photo_cut_short_does_not_stop_the_rest_of_its_server(tmp_path):
    out = io.BytesIO()
    Image.effect_noise((200, 150), 60).convert("RGB").save(out, "AVIF")
    # Pillow answers a broken AVIF with a SyntaxError, not with an OSError.
    broken = out.getvalue()[:-2000]
    store = _store(
        tmp_path,
        lambda request: httpx.Response(
            200, content=broken if request.url.path == "/0" else _png((20, 20))
        ),
    )
    urls = [f"https://froiz.com/{n}" for n in range(3)]
    assert warm(store, urls, delay=0) == {"froiz.com": (2, 1)}


class _Browser:
    """Stands in for Chromium: answers a photo, or fails like a refusal."""

    def __init__(self, host: str, refuses: bool = False) -> None:
        self.host, self.refuses = host, refuses
        self.asked: list[str] = []
        self.closed = False

    def fetch(self, url: str) -> bytes:
        self.asked.append(url)
        if self.refuses:
            raise PhotoRefused(403)
        return _png()

    def close(self) -> None:
        self.closed = True


def test_a_server_that_only_answers_a_browser_is_read_with_one(tmp_path):
    asked: list[str] = []
    store = _store(tmp_path, lambda _: httpx.Response(200, content=_png()), asked)
    opened: dict[str, _Browser] = {}

    def browser(host: str) -> _Browser:
        opened[host] = _Browser(host, refuses=host == "www.lupaonline.com")
        return opened[host]

    dia = [f"https://www.dia.es/product_images/{n}.jpg?imwidth=384" for n in range(2)]
    lupa = [f"https://www.lupaonline.com/media/{n}.jpg" for n in range(9)]
    done = warm(store, [*dia, *lupa, RADAR], delay=0, give_up_after=3, browser=browser)

    assert done == {"www.dia.es": (2, 0), "www.lupaonline.com": (0, 1), "radarsuper.com": (1, 0)}
    assert opened["www.lupaonline.com"].asked == lupa[:1]
    assert asked == [RADAR]
    assert opened["www.dia.es"].asked == dia
    assert all(one.closed for one in opened.values())
    # The API has no browser: asked for one, it leaves it to the nightly copy.
    store.ask(lupa[5])
    assert store._asked == set()


@pytest.mark.db
@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")
def test_route_does_not_redirect_to_a_refusing_server(client, session, tmp_path):
    store = _store(tmp_path, lambda _: httpx.Response(403))
    client.app.dependency_overrides[get_photo_store] = lambda: store
    session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, image_url) "
            "select id, 'photo-refused', 'Leche', :url from chain where code = 'alcampo'"
        ),
        {"url": RADAR},
    )
    assert not store.make(RADAR + "1")
    response = client.get(photo_path(RADAR), follow_redirects=False)
    assert response.status_code == 503
    assert "location" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    assert store._asked == set()


@pytest.mark.db
@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")
def test_the_route_sends_the_browser_to_the_original_until_the_copy_exists(
    client, session, tmp_path
):
    store = _store(tmp_path, lambda _: httpx.Response(200, content=_png()))
    client.app.dependency_overrides[get_photo_store] = lambda: store
    session.execute(
        text(
            "insert into chain_product (chain_id, chain_sku, name, image_url) "
            "select id, 'photo-1', 'Leche', :url from chain where code = 'alcampo'"
        ),
        {"url": RADAR},
    )
    path = photo_path(RADAR)

    first = client.get(path, follow_redirects=False)
    assert (first.status_code, first.headers["location"]) == (302, RADAR)
    assert first.headers["cache-control"] == "no-store"

    copied = store.file(photo_key(RADAR))
    deadline = time.monotonic() + 10
    while not copied.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    copy = client.get(path, follow_redirects=False)
    assert copy.status_code == 200
    assert "immutable" in copy.headers["cache-control"]

    # An address that is not in the catalog is nobody's photo.
    assert client.get(photo_path(RADAR + "9"), follow_redirects=False).status_code == 404
