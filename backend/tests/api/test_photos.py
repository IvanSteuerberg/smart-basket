"""The small copies of the product photos."""

from __future__ import annotations

import io
import os
import time

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel
from sqlalchemy import text

from smart_basket.api.photos import get_photo_store
from smart_basket.photos import PhotoStore, PhotoUrl, large_photo, photo_key, photo_path, warm

RADAR = "https://radarsuper.com/img/p/leche?v=5"
ALDI = "https://prd.an-pcm.com/dam/leche.png"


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
            raise ValueError("photo refused: HTTP 403")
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

    assert done == {"www.dia.es": (2, 0), "www.lupaonline.com": (0, 3), "radarsuper.com": (1, 0)}
    assert asked == [RADAR]
    assert opened["www.dia.es"].asked == dia
    assert all(one.closed for one in opened.values())
    # The API has no browser: asked for one, it leaves it to the nightly copy.
    store.ask(lupa[5])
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
