"""Synthetic supermarket editions. No browser, retailer or live HTTP."""

import json
from datetime import date
from urllib.parse import urlsplit

import httpx
import pytest

from smart_basket.flyers.eci_source import Edition, fetch_edition, parse_edition, valid_viewer_url

PATH = "2026/eci/gc/ofertivos/supermercado/1216/"
VIEWER = f"https://viewer.ipaper.io/el-corte-ingles/{PATH}ecisupermercado1226q2/"
WRAPPER = f"https://eci.contebio.com/catalogos/{PATH}"
START, END = date(2026, 12, 16), date(2027, 1, 6)
TERMS = "Precios válidos del 16 de diciembre de 2026 al 6 de enero de 2027 en Península y Baleares."
PAGES = (TERMS, "Huevos 2 ,50 €", "Consulta disponibilidad en tienda.")


def _viewer(**changes):
    settings = {
        "url": urlsplit(VIEWER).path,
        "paperCompleteUrl": VIEWER,
        "pages": [1, 2, 3],
        "pageTexts": PAGES,
        **changes,
    }
    return f"<script>window.staticSettings ={json.dumps(settings)};window.dataStore={{}};</script>"


def _frame(url):
    return f'<iframe id="catalogoiframe" src="{url}"></iframe>'


@pytest.mark.parametrize("day", [START, END])
def test_current_edition_preserves_text_and_inclusive_dates(day):
    assert parse_edition(_viewer(), url=VIEWER, today=day) == Edition(VIEWER, START, END, PAGES)
    pages = tuple(reversed(PAGES))
    assert parse_edition(_viewer(pageTexts=pages), url=VIEWER, today=day).pages == pages


def test_another_general_edition_with_a_shared_month():
    url = VIEWER.replace("2026", "2027").replace("1216", "0107").replace("1226q2", "0127q1")
    settings = {
        "url": urlsplit(url).path,
        "paperCompleteUrl": url,
        "pageTexts": [
            "A",
            "B",
            "Precios válidos del 7 al 20 de enero de 2027 en Península y Baleares.",
        ],
    }
    assert valid_viewer_url(url)
    assert parse_edition(_viewer(**settings), url=url, today=date(2027, 1, 7)).valid_until == date(
        2027, 1, 20
    )


@pytest.mark.parametrize("day", [date(2026, 12, 15), date(2027, 1, 7)])
def test_future_or_expired_edition(day):
    with pytest.raises(ValueError, match="inactive"):
        parse_edition(_viewer(), url=VIEWER, today=day)


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<!--" + _viewer() + "-->",
        _viewer() * 2,
        _viewer(pageTexts=[]),
        _viewer(pageTexts=[TERMS, " ", "End"]),
        _viewer(pages=[1, 3, 4]),
        _viewer(paperCompleteUrl=WRAPPER),
        _viewer(pageTexts=["Cover", TERMS, "End"]),
        _viewer(pageTexts=[TERMS.replace("Península y Baleares", "Canarias"), "A", "B"]),
        _viewer(pageTexts=[TERMS, "A", "Excepto León."]),
        _viewer(pageTexts=[TERMS, "A", "Solo en centros de Madrid."]),
        _viewer(pageTexts=[TERMS, "A", TERMS.replace("6 de enero", "8 de enero")]),
        _viewer(pageTexts=[TERMS, "A", "Precios válidos solo en Madrid."]),
        _viewer(pageTexts=[TERMS.replace("16 de", "17 de"), "A", "B"]),
    ],
)
def test_requires_one_complete_edition_for_the_mainland(html):
    with pytest.raises(ValueError, match=r"edition|pages|territorial"):
        parse_edition(html, url=VIEWER, today=START)


@pytest.fixture
def requests(monkeypatch):
    calls = []
    responses = {
        WRAPPER: httpx.Response(200, text=_frame(VIEWER)),
        VIEWER: httpx.Response(200, text=_viewer()),
    }

    def get(url, *, timeout, follow_redirects):
        assert not follow_redirects
        calls.append(url)
        return responses[url]

    monkeypatch.setattr(httpx, "get", get)
    return calls, responses


@pytest.mark.parametrize("url", [VIEWER, WRAPPER])
def test_fetches_only_the_public_html(requests, url):
    calls, _ = requests
    assert fetch_edition(url, today=START) == Edition(VIEWER, START, END, PAGES)
    assert calls == ([WRAPPER, VIEWER] if url == WRAPPER else [VIEWER])


@pytest.mark.parametrize("status", [302, 403, 429, 503])
def test_no_redirect_or_retry(requests, status):
    calls, responses = requests
    responses[WRAPPER] = httpx.Response(status, headers={"Location": VIEWER})
    with pytest.raises(ValueError, match=str(status)):
        fetch_edition(WRAPPER, today=START)
    assert calls == [WRAPPER]


@pytest.mark.parametrize(
    "url",
    [
        VIEWER.replace("viewer.ipaper.io", "viewer.ipaper.io.example.org"),
        VIEWER.replace("https:", "http:"),
        VIEWER.replace("1216", "1232"),
        VIEWER.replace("q2", "q3"),
        VIEWER.replace("1226", "1225"),
        VIEWER + "?page=1",
        VIEWER + "../",
        WRAPPER + "#anchor",
    ],
)
def test_rejects_unknown_urls_before_any_request(requests, url):
    calls, _ = requests
    assert not valid_viewer_url(url)
    with pytest.raises(ValueError, match="edition"):
        fetch_edition(url, today=START)
    assert not calls


@pytest.mark.parametrize("frame", [WRAPPER, VIEWER.replace("1216", "1217"), "https://example.org"])
def test_never_follows_an_unrelated_frame(requests, frame):
    calls, responses = requests
    responses[WRAPPER] = httpx.Response(200, text=_frame(frame))
    with pytest.raises(ValueError, match="frame"):
        fetch_edition(WRAPPER, today=START)
    assert calls == [WRAPPER]
