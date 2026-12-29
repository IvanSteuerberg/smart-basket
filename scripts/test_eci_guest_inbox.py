"""Standard-library tests for the loopback guest inbox."""
import io
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

if __package__:
    from . import eci_guest_inbox as inbox
else:
    import eci_guest_inbox as inbox


NOW = datetime(2026, 12, 29, 11, tzinfo=inbox.UTC)
BASE = "https://www.elcorteingles.es/supermercado/"


def listing(at=NOW, slug="frescos"):
    row = [
        BASE + "B00123-uva/", "Uva SIN PEP@S", "500 G", "2,50 €\n3,90 €",
        "5 € / Kg", ["Oferta"], "https://cdn.grupoelcorteingles.es/SGFM/a/b.jpg", False,
    ]
    return dict(zone="24001", section=inbox.SECTIONS[slug], count=1, total=1,
                url=BASE + slug + "/2/", rows=[row], at=at.isoformat())


def form(data):
    return urlencode({"cards": json.dumps(data)}).encode()


class InboxTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_online_catalog_requires_consistent_label(self):
        inbox.save(self.root, form(listing() | {"zone": "28224"}), NOW)
        inbox.save(self.root, form(listing()), NOW)
        self.assertEqual(inbox.check(next(self.root.iterdir())), 2)

    def test_strict_scope(self):
        for changed in (
            {"zone": "28001"}, {"cookie": "private"}, {"section": "Bebidas"},
            {"url": BASE + "frescos/?a=b"}, {"count": True}, {"count": 2},
            {"total": 0}, {"total": 10000}, {"total": 1.0}, {"rows": [listing()["rows"][0][:7]]},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                inbox.save(self.root, form(listing() | changed), NOW)
        for k, value in (
            (7, "false"), (7, 1), (7, None), (6, "https://other.invalid/image.jpg"),
            (0, BASE + "B00123-uva/?session=private"), (2, {"headers": {}}),
            (3, "session=private"), (4, "bad"), (5, ["Cookie: secret"]),
            (5, "promo"), (1, "Bearer secret"), (1, "a@b.example"),
        ):
            data = listing()
            data["rows"][0][k] = value
            with self.subTest(k=k, value=value), self.assertRaises(ValueError):
                inbox.save(self.root, form(data), NOW)
        for body in (form(listing()) + b"&cards=1", b"cards=%7B%22a%22:1,%22a%22:2%7D"):
            with self.assertRaises(ValueError):
                inbox.save(self.root, body, NOW)
        self.assertFalse(list(self.root.iterdir()))

    def test_pet_weight_ranges_are_plain_text(self):
        for label in ("Perros (< 4 kg)", "Perros (> 10 kg <25 kg)", "Perros >8 kg"):
            data = listing(slug="mascotas")
            data["rows"][0][1] = label
            inbox.save(self.root, form(data), NOW)
        for label in ("<script>", "Perros < 4 kg <img>", "Perros <4 kgx", "Perros >"):
            data["rows"][0][1] = label
            with self.subTest(label=label), self.assertRaises(ValueError):
                inbox.save(self.root, form(data), NOW)

    def test_dates(self):
        with patch.object(inbox, "MADRID", None):
            for stamp, day in (("2026-03-28T22:30", 28), ("2026-03-29T22:30", 30),
                               ("2026-10-24T22:30", 25), ("2026-10-25T22:30", 25)):
                self.assertEqual(inbox.madrid_day(datetime.fromisoformat(stamp + "+00:00")).day, day)
        now = NOW.replace(hour=23, minute=15)
        for stamp in (now + timedelta(seconds=1), now.replace(tzinfo=None),
                      now - timedelta(minutes=20), now - timedelta(hours=6)):
            with self.assertRaises(ValueError):
                inbox.save(self.root, form(listing(stamp)), now)
        data = listing(now)
        data["rows"][0][1] = "Rib Session"
        filename = inbox.save(self.root, form(data), now)
        path = self.root / "2026-12-30" / filename
        self.assertEqual(json.loads(path.read_bytes()), data)
        self.assertEqual(inbox.save(self.root, form(data), now), filename)
        path.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            inbox.save(self.root, form(data), now)
        self.assertEqual(path.read_bytes(), b"keep")

    def report(self, folder, expected):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(inbox.check(folder), expected)
        return out.getvalue()

    def test_check_reports_invalid_and_missing_files(self):
        self.assertIn("total=? faltan=?", self.report(self.root, 1))
        invalid = self.root / "private.json"
        invalid.write_text('{"cookie":"secret"}')
        output = self.report(self.root, 2)
        self.assertIn("Archivo 1:", output)
        self.assertNotIn("private", output)
        self.assertNotIn("secret", output)

    def test_counts_across_overlapping_fragments(self):
        stamp = datetime(2020, 7, 1, 10, tzinfo=inbox.UTC)
        folder = self.root / "2020-07-01"
        for section in inbox.SECTIONS:
            inbox.save(self.root, form(listing(stamp, section)), stamp)
        self.assertIn("distintos=1 agotados=1", self.report(folder, 0))
        data = listing(stamp)
        data["total"] = 3
        inbox.save(self.root, form(data), stamp)
        self.assertIn("total=1,3 faltan=0,2 TOTALES DIFERENTES", self.report(folder, 1))
        data["rows"][0][-1] = True
        inbox.save(self.root, form(data), stamp)
        self.assertIn("agotados=1 stock_discrepante=1", self.report(folder, 1))
        (folder / "other.json").write_text(json.dumps(listing(stamp - timedelta(days=1))))
        self.assertIn("días=2", self.report(folder, 2))

    def test_conflicting_stock_across_sections_is_excluded_once(self):
        stamp = datetime(2020, 7, 1, 10, tzinfo=inbox.UTC)
        folder = self.root / "2020-07-01"
        for section in inbox.SECTIONS:
            data = listing(stamp, section)
            data["rows"][0][-1] = section != "bebidas"
            inbox.save(self.root, form(data), stamp)
        self.assertIn("distintos=1 disponibles=0 agotados=1 stock_discrepante=1",
                      self.report(folder, 1))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(inbox.check(folder, exclude_conflicts=True), 0)
            data["total"] = 2
            inbox.save(self.root, form(data), stamp)
            self.assertEqual(inbox.check(folder, exclude_conflicts=True), 1)

    def test_ephemeral_http(self):
        with inbox.Inbox(self.root, 0) as server, redirect_stderr(io.StringIO()) as logs:
            port = server.server_port
            self.assertEqual(server.server_address, ("127.0.0.1", port))
            origin = f"http://127.0.0.1:{port}"
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()

            def request(path="/captura", headers=None, method="POST"):
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    body = form(listing(datetime.now(inbox.UTC))) if method == "POST" else None
                    conn.request(method, path, body, headers or {})
                    response = conn.getresponse()
                    return response.status, response.read().decode()
                finally:
                    conn.close()

            try:
                status, page = request("/", method="GET")
                self.assertEqual(status, 200)
                self.assertIn("Lectura local ECI online", page)
                self.assertIn("<textarea name=cards>", page)
                self.assertIn("Guardar copia local", page)
                hdr = {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin}
                for change, code in (({"Host": "localhost"}, 403), ({"Origin": "null"}, 403),
                                     ({"Content-Length": "9000000"}, 413),
                                     ({"Content-Type": "application/json"}, 400)):
                    self.assertEqual(request(headers=hdr | change)[0], code)
                self.assertEqual(request(headers={})[0], 403)
                self.assertEqual(request("/captura?q=private", hdr)[0], 403)
                self.assertFalse(list(self.root.iterdir()))
                status, page = request(headers=hdr)
                self.assertEqual(status, 200)
                self.assertIn("Guardado frescos-", page)
                self.assertEqual(len(list(self.root.glob("*/*.json"))), 1)
                self.assertEqual(logs.getvalue(), "")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
