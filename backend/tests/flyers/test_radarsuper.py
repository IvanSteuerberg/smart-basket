"""RadarSuper flyer lists and pages, on synthetic markup shaped like the site's."""

from datetime import date

import httpx
import pytest

from smart_basket.flyers import radarsuper
from smart_basket.flyers.radarsuper import RadarSuperFlyers, parse_index, parse_page, parse_range
from smart_basket.ingestion.http import Fetcher, FetchError

TODAY = date(2026, 12, 11)


def card(chain: str, slug: str, badge: str, title: str, pages: int, dates: str) -> str:
    return (
        f'<a href="/folletos/{chain}/{slug}" class="folletos_folleto"><span class="tapa">'
        f'<img src="/img/s/chain-leaflets/{chain}/1/page-001.jpg?width=480&amp;quality=80"/>'
        f'<span class="tapaPag">{pages}<!-- --> pág.</span></span>'
        f'<span class="cad">{badge}</span><h3 class="tit">{title}</h3><small>{dates}</small></a>'
    )


INDEX = (
    '<a href="/folletos/alcampo/super-a" class="hero">Ver último folleto</a>'
    + card("alcampo", "super-a", "Folleto oficial Alcampo", "Folleto · Super A", 8, "01/12 → 14/12")
    + card("alcampo", "radar-semana", "RadarSuper", "Editorial de la semana", 3, "08/12 → 14/12")
    + card("carrefour", "otra-cadena", "Folleto oficial Carrefour", "Otra", 20, "01/12 → 14/12")
    + card("alcampo", "fin-de-ano", "Folleto oficial Alcampo", "Fin de año", 12, "28/12 → 03/01")
)


def test_the_index_keeps_the_chains_official_flyers_with_their_dates() -> None:
    flyers = parse_index(INDEX, "alcampo", TODAY)

    assert [(f.slug, f.title, f.pages) for f in flyers] == [
        ("super-a", "Folleto · Super A", 8),
        ("fin-de-ano", "Fin de año", 12),
    ]
    assert (flyers[0].valid_from, flyers[0].valid_until) == (date(2026, 12, 1), date(2026, 12, 14))
    # A range that crosses the new year ends in the next one.
    assert (flyers[1].valid_from, flyers[1].valid_until) == (date(2026, 12, 28), date(2027, 1, 3))


def test_a_short_range_takes_the_year_nearest_to_today() -> None:
    flyers = parse_index(
        card("alcampo", "enero", "Folleto oficial Alcampo", "Enero", 4, "02/01 → 15/01"),
        "alcampo",
        TODAY,
    )

    assert flyers[0].valid_from == date(2027, 1, 2)


def test_long_ranges_read_with_and_without_years() -> None:
    assert parse_range("Del 1 al 14 de diciembre de 2026", TODAY) == (
        date(2026, 12, 1),
        date(2026, 12, 14),
    )
    assert parse_range("del 24 de noviembre al 10 de diciembre de 2026", TODAY) == (
        date(2026, 11, 24),
        date(2026, 12, 10),
    )
    assert parse_range("del 2 de diciembre de 2026 al 7 de enero de 2027", TODAY) == (
        date(2026, 12, 2),
        date(2027, 1, 7),
    )
    assert parse_range("del 28 de diciembre al 3 de enero", TODAY) == (
        date(2026, 12, 28),
        date(2027, 1, 3),
    )
    assert parse_range("ofertas de la semana", TODAY) is None


def test_a_page_gives_its_picture_page_count_and_printed_dates() -> None:
    page = parse_page(
        '<div class="visor"><span>3<!-- --> / <!-- -->8</span>'
        '<p class="visor_fechas__a1">Válido del 1 al 14 de diciembre de 2026</p>'
        '<img src="/img/s/chain-leaflets/alcampo/1/page-003.jpg?width=1200&amp;quality=80"/>'
        "</div>",
        3,
        TODAY,
    )

    assert page.pages == 8
    assert page.image_url == (
        "https://radarsuper.com/img/s/chain-leaflets/alcampo/1/page-003.jpg?width=1200&quality=80"
    )
    assert (page.valid_from, page.valid_until) == (date(2026, 12, 1), date(2026, 12, 14))


@pytest.mark.parametrize("retries", [0, 1])
def test_pace_documents_across_chains_after_a_rate_limit(monkeypatch, retries):
    now = 0.0
    calls = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def handle(request):
        calls.append(now)
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After": "9"})
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(radarsuper, "monotonic", lambda: now)
    monkeypatch.setattr("smart_basket.ingestion.http.time.monotonic", lambda: now)
    monkeypatch.setattr(radarsuper, "sleep", advance)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        reader = RadarSuperFlyers(Fetcher(client, delay=0, retries=retries, sleep=advance))
        reader.index("carrefour", "leon", TODAY)
        if retries:
            reader.page("carrefour", "offers", 1, TODAY)
            assert calls == [0, 0, 9]
        else:
            with pytest.raises(FetchError, match="HTTP 429"):
                reader.page("carrefour", "offers", 1, TODAY)
            assert calls == [0, 0]
            with pytest.raises(FetchError, match="Retry-After"):
                reader.picture(f"{radarsuper.BASE_URL}/img/s/chain-leaflets/1.jpg")
            advance(9)
        start = now
        reader.picture(f"{radarsuper.BASE_URL}/img/s/chain-leaflets/1.jpg")
        advance(4)
        reader.index("alcampo", "leon", TODAY)
        advance(30)
        reader.page("alcampo", "offers", 1, TODAY)
        assert calls[-3:] == [start, 34 if retries else 25, 64 if retries else 55]


def test_a_page_without_a_picture_says_so() -> None:
    page = parse_page("<div>nada</div>", 2, TODAY)

    assert page.image_url is None
    assert page.valid_from is None
