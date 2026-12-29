"""Exercise the worker's persistent ECI guest against a loopback-only fake store.

Run this script in the worker image with --network none. It never uses the live
profile. The server simulates a saved postcode and its subsequent expiry.
"""

import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from check_eci_delivery import DELIVERY, LISTING, PAGE, SECTION

from smart_basket.ingestion import elcorteingles as eci
from smart_basket.ingestion.base import CrawlError, collect

CATEGORY = "/supermercado/alimentacion-general/"
SYNTHETIC_SETUP = "/api/food-firefly/cart/summary"


class Store(BaseHTTPRequestHandler):
    refusal = None
    listings = 0
    submissions = 0
    expired = False
    listing_zone = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        saved = self.headers.get("Cookie") == "test_area=24001" and not Store.expired
        zone = "24001" if saved else "28224"
        refused = self.path.partition("?")[0] == Store.refusal
        self.send_response(403 if refused else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if refused:
            body = "Access Denied. You don't have permission. Reference #test"
        elif self.path == CATEGORY:
            body = PAGE.split("  fetch(")[0].replace("28224", zone)
            if Store.refusal == SYNTHETIC_SETUP:
                body += f"xhr('GET', '{SYNTHETIC_SETUP}?private=test');"
            body += "</script>"
        elif self.path == DELIVERY:
            Store.submissions += 1
            Store.expired = False
            self.send_header("Set-Cookie", "test_area=24001; Max-Age=600; Path=/")
            body = "24001"
        elif self.path == SECTION:
            Store.listings += 1
            body = LISTING.format(zone=Store.listing_zone or zone)
        else:
            body = ""
        self.end_headers()
        self.wfile.write(body.encode())


def check(profile: Path, expected: int, *, exact: bool = True, source: str = "24001") -> None:
    adapter = eci.ElCorteInglesAdapter(
        exact_delivery=exact, profile_dir=profile, delay=0, sections=(("frescos", "Frescos"),)
    )
    try:
        result = collect(adapter, "24001")
        assert Store.submissions == expected, Store.submissions
        if Store.refusal:
            reason = "Initial navigation HTTP 403" if Store.refusal == CATEGORY else "HTTP 403"
            assert result.errors == (CrawlError(eci.BASE_URL + Store.refusal, reason),), result.errors
            assert not result.products and not result.complete
            print(f"OK: refused {Store.refusal}, no products or form submissions")
            return
        listing = result.raw[-1]
        assert listing.url == SECTION
        area = eci.eci_delivery_postcode(listing.body.decode("utf-8"))
        if Store.listing_zone and Store.listing_zone != source:
            assert area == Store.listing_zone and not result.complete and not result.products
            assert len(result.errors) == 1 and "differs from zone" in result.errors[0].error
            print("OK: mixed areas rejected before accepting any product")
            return
        assert area == source and result.complete and len(result.products) == 1, result.errors
        print(f"OK: verified {area}, cumulative form submissions: {expected}")
    finally:
        adapter.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with ThreadingHTTPServer(("127.0.0.1", 0), Store) as server, TemporaryDirectory() as tmp:
        base = f"http://127.0.0.1:{server.server_port}"
        Thread(target=server.serve_forever, daemon=True).start()
        with patch.multiple(
            eci,
            BASE_URL=base,
            INITIAL_URL=base + CATEGORY,
            _STOREFRONT=base + "/supermercado/",
            _FOOD_API=base + "/api/food-firefly/",
            _CONFIRMATION_PAGES={base + CATEGORY},
            _DELIVERY_PATH=base + DELIVERY.partition("?")[0],
        ):
            profile = Path(tmp) / "24001"
            # The scheduled adapter uses the existing online market, even after expiry.
            check(profile, 0, exact=False, source="28224")
            check(profile, 1)
            check(profile, 1, exact=False)
            check(profile, 1)
            Store.expired = True
            check(profile, 1, exact=False, source="28224")
            Store.listing_zone = "24001"
            check(profile, 1, exact=False, source="28224")
            Store.listing_zone = None
            check(profile, 2)
            Store.expired = True
            assert Store.listings == 7
            for Store.refusal in (CATEGORY, SYNTHETIC_SETUP):
                check(profile, 2, exact=False, source="28224")
                check(profile, 2)
                assert Store.listings == 7
        server.shutdown()
