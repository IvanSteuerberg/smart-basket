"""Receive public ECI online cards on loopback or check a saved day's coverage.

The worker still validates prices and product semantics before publication.
This tool has no browser, network client, database or credentials.
"""
import argparse
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[1] / "data" / "eci-inbox"
LIMIT = 8_000_000
SECTIONS = {
    "frescos": "Frescos",
    "alimentacion-general": "Alimentación General",
    "desayunos-dulces-y-pan": "Desayunos dulces y pan",
    "lacteos": "Lácteos",
    "congelados": "Congelados",
    "nutricion-y-bienestar": "Nutrición y bienestar",
    "bebidas": "Bebidas",
    "bebes": "Bebés",
    "cuidado-personal-y-belleza": "Cuidado personal y belleza",
    "drogueria-y-limpieza": "Droguería y limpieza",
    "mascotas": "Mascotas",
}
BASE = r"https://www\.elcorteingles\.es/supermercado/"
LISTING = re.compile(BASE + r"([a-z-]+)/(?:[1-9][0-9]*/)?")
PRODUCT = re.compile(BASE + r"(B[0-9]+)-[a-zA-Z0-9_-]+/")
PHOTO = re.compile(
    r"https://cdn\.grupoelcorteingles\.es/SGFM/(?:[\w-]+/)*[\w-]+\.(?:jpg|jpeg|png|webp)",
    re.ASCII | re.I,
)
AMOUNT = r"[0-9]{1,6}(?:,[0-9]{1,2})?\s*€"
PRICE = re.compile(AMOUNT + r"(?:\s*/\s*(?:Kg|Unidad|Litro))?", re.I)
MEASURE = re.compile(AMOUNT + r"\s*/\s*(?:[a-záéíóú]+(?: [a-záéíóú]+)*|100 (?:gr|ml)\.)", re.I)
PRIVATE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|https?://|@[\w-]+\.[\w.-]+|[<>](?!\s*\d+(?:[,.]\d+)?\s*kg\b)|"
    r"(?:cookie|authorization|bearer|session(?:_?id)?|token|password|jwt|csrf|auth)\s*[:=]|\bbearer\s+",
    re.I,
)
FIELDS = {"zone", "section", "total", "count", "rows", "url", "at"}
UTC = timezone.utc
try:
    MADRID = ZoneInfo("Europe/Madrid")
except ZoneInfoNotFoundError:
    MADRID = None


def madrid_day(at: datetime) -> date:
    if at.tzinfo is None:
        raise ValueError("Missing UTC offset")
    if MADRID:
        return at.astimezone(MADRID).date()
    # Windows Python often has no IANA database. Contemporary EU transitions
    # occur at 01:00 UTC on the last Sundays in March and October.
    utc = at.astimezone(UTC)
    if utc.year < 1996:
        raise ValueError("Historical dates require Europe/Madrid")

    def change(month):
        end = datetime(utc.year, month, 31, 1, tzinfo=UTC)
        return end - timedelta(days=(end.weekday() + 1) % 7)

    return (utc + timedelta(hours=2 if change(3) <= utc < change(10) else 1)).date()


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def text(value, limit=512):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("Invalid card field")
    return value


def card(row):
    if not isinstance(row, list) or len(row) != 8 or type(row[7]) is not bool:
        raise ValueError("Expected eight fields including boolean availability")
    url, name, packaging, prices, measure, titles, photo, available = row
    match = PRODUCT.fullmatch(text(url, 1024))
    if not match or (text(photo, 1024) and not PHOTO.fullmatch(photo)):
        raise ValueError("Invalid catalog URL")
    if not text(name).strip() or not isinstance(titles, list) or len(titles) > 24:
        raise ValueError("Invalid name or titles")
    if any(PRIVATE.search(text(value)) for value in (name, packaging, *titles)):
        raise ValueError("Unexpected content in card")
    lines = text(prices, 128).strip().splitlines()
    if not 1 <= len(lines) <= 2 or not all(PRICE.fullmatch(line.strip()) for line in lines):
        raise ValueError("Invalid price format")
    if text(measure, 128) and not MEASURE.fullmatch(" ".join(measure.split())):
        raise ValueError("Invalid measure format")
    return match[1], available


def validate(data, now, *, live=False):
    if not isinstance(data, dict) or data.keys() != FIELDS or data["zone"] not in ("24001", "28224"):
        raise ValueError("Expected public 24001 or 28224 listing")
    match = LISTING.fullmatch(text(data["url"]))
    if not match or match[1] not in SECTIONS:
        raise ValueError("Invalid listing URL")
    slug = match[1]
    if " ".join(text(data["section"]).split()).replace(",", "").casefold() != SECTIONS[slug].casefold():
        raise ValueError("Invalid heading")
    if any(type(data[k]) is not int or not 0 < data[k] < 10000 for k in ("count", "total")):
        raise ValueError("Invalid counts")
    if not isinstance(data["rows"], list) or len(data["rows"]) != data["count"]:
        raise ValueError("Wrong row count")
    stamp = text(data["at"], 48)
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", stamp):
        raise ValueError("Invalid timestamp")
    at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    day = madrid_day(at)
    if at > now or (live and (now - at >= timedelta(hours=6) or day != madrid_day(now))):
        raise ValueError("Outside capture day or time window")
    return day, slug, [card(row) for row in data["rows"]]


@dataclass
class Coverage:
    totals: set[int] = field(default_factory=set)
    available: set[str] = field(default_factory=set)
    unavailable: set[str] = field(default_factory=set)
    fragments: int = 0

    def add(self, total, cards):
        self.fragments += 1
        self.totals.add(total)
        for sku, available in cards:
            (self.available if available else self.unavailable).add(sku)

    def report(self, slug):
        distinct = len(self.available | self.unavailable)
        conflicts = len(self.available & self.unavailable)
        totals = sorted(self.totals)
        missing = [max(total - distinct, 0) for total in totals]
        complete = totals == [distinct] and not conflicts
        return (
            f"{slug}: fragmentos={self.fragments} distintos={distinct} "
            f"agotados={len(self.unavailable)} stock_discrepante={conflicts} "
            f"total={','.join(map(str, totals)) or '?'} faltan={','.join(map(str, missing)) or '?'}"
            + (" TOTALES DIFERENTES" if len(totals) > 1 else "")
            + (" EXCESO" if totals and distinct > min(totals) else "")
        ), complete


def check(directory, *, exclude_conflicts=False):
    if not directory.is_dir():
        print("Directorio inexistente")
        return 2
    reports = {}
    labels = {}
    errors = 0
    now = datetime.now(UTC)
    for number, path in enumerate(sorted(directory.glob("*.json")), 1):
        try:
            if path.is_symlink() or path.stat().st_size > LIMIT:
                raise ValueError("Invalid file")
            data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
            day, slug, cards = validate(data, now)
            if labels.setdefault(day, data["zone"]) != data["zone"]:
                raise ValueError("Mixed destinations")
            if re.fullmatch(r"\d{4}-\d\d-\d\d", directory.name) and directory.name != day.isoformat():
                errors += 1
                print(f"Archivo {number}: la fecha de captura no coincide con la carpeta")
            if day not in reports:
                reports[day] = {key: Coverage() for key in SECTIONS}
            reports[day][slug].add(data["total"], cards)
        except (ValueError, RecursionError, OverflowError, OSError):
            errors += 1
            print(f"Archivo {number}: formato, fecha o lectura incorrectos")
    complete = bool(reports)
    if not reports:
        reports[None] = {key: Coverage() for key in SECTIONS}
    for day, sections in sorted(reports.items()):
        print(f"ECI {labels.get(day, '?')} · Madrid {day or '?'}")
        combined = Coverage()
        for slug, coverage in sections.items():
            line, ok = coverage.report(slug)
            print(line)
            combined.available.update(coverage.available)
            combined.unavailable.update(coverage.unavailable)
            if exclude_conflicts:
                ok = coverage.totals == {len(coverage.available | coverage.unavailable)}
            complete &= ok
        conflicts = len(combined.available & combined.unavailable)
        print(
            f"Catálogo: distintos={len(combined.available | combined.unavailable)} "
            f"disponibles={len(combined.available - combined.unavailable)} "
            f"agotados={len(combined.unavailable)} stock_discrepante={conflicts}"
        )
        if conflicts and not exclude_conflicts:
            complete = False
    if errors or len(reports) > 1:
        print(f"Errores de archivo o fecha={errors}, días={len(reports)}. Revisar antes de importar.")
        return 2
    return 0 if complete else 1


def save(root, body, now):
    if not 0 < len(body) <= LIMIT:
        raise ValueError("Invalid length")
    parts = parse_qs(body.decode(), strict_parsing=True, errors="strict", max_num_fields=1)
    if set(parts) != {"cards"}:
        raise ValueError("Invalid form")
    data = json.loads(parts["cards"][0], object_pairs_hook=unique_object)
    day, slug, _ = validate(data, now, live=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    name = f"{slug}-{data['count']}-{hashlib.sha256(raw).hexdigest()[:16]}.json"
    directory = root / day.isoformat()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve().parent != root.resolve():
        raise ValueError("Invalid day directory")
    path = directory / name
    try:
        with path.open("xb") as stream:
            stream.write(raw)
    except FileExistsError:
        if path.is_symlink() or path.stat().st_size != len(raw) or path.read_bytes() != raw:
            raise ValueError("Conflicting capture") from None
    return name


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.send("No guardado", code)

    def send(self, message, code=200):
        body = (
            "<!doctype html><meta charset=utf-8><title>Smart Basket - ECI</title><p>"
            + message
            + "</p><form method=post action=/captura><label>Productos del listado "
            "<textarea name=cards></textarea></label><button>Guardar copia local</button></form>"
        ).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def local(self, post=False):
        host = f"127.0.0.1:{self.server.server_port}"
        origins = self.headers.get_all("Origin", [])
        return self.headers.get_all("Host") == [host] and (
            origins == ["http://" + host] or (not post and not origins)
        )

    def do_GET(self):
        if self.path != "/" or not self.local():
            return self.send_error(404)
        self.send("Lectura local ECI online")

    def do_POST(self):
        if self.path != "/captura" or not self.local(post=True):
            return self.send_error(403)
        if (
            self.headers.get_all("Content-Type") != ["application/x-www-form-urlencoded"]
            or self.headers.get("Transfer-Encoding") is not None
            or len(self.headers.get_all("Content-Length", [])) != 1
        ):
            return self.send_error(400)
        size = self.headers["Content-Length"]
        if not re.fullmatch("[0-9]{1,8}", size) or not 0 < int(size) <= LIMIT:
            return self.send_error(413)
        try:
            body = self.rfile.read(int(size))
            if len(body) != int(size):
                return self.send_error(400)
            name = save(self.server.root, body, datetime.now(UTC))
        except (ValueError, RecursionError, OverflowError):
            return self.send_error(400)
        except OSError:
            return self.send_error(500)
        self.send("Guardado " + name)


class Inbox(HTTPServer):
    def __init__(self, root=ROOT, port=48270):
        self.root = root
        super().__init__(("127.0.0.1", port), Receiver)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(10)
        return sock, address

    def handle_error(self, request, client_address):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=48270)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", type=Path, metavar="DAY_DIRECTORY")
    parser.add_argument(
        "--exclude-conflicts", action="store_true",
        help="Match the worker by counting conflicting stock as unavailable during --check",
    )
    args = parser.parse_args()
    if args.check is not None:
        return check(args.check, exclude_conflicts=args.exclude_conflicts)
    if args.exclude_conflicts:
        parser.error("--exclude-conflicts requires --check")
    with Inbox(args.root, args.port) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
