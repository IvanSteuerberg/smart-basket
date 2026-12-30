"""`smart-basket-photos`: copy photos or check the visible catalog without fetching them."""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Iterable

from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.db.engine import get_engine
from smart_basket.photos import (
    COPIED_SQL,
    PhotoStore,
    copied,
    local_photo_key,
    photo_key,
    placeholder,
    warm,
)

#: The photos of the products on sale the app copies. The one the card of each article shows goes
#: before the rest, and the articles most products are of go first: they open every listing.
_PHOTOS = text(
    f"""
    select image_url from (
        select cp.image_url,
               row_number() over (
                   partition by cp.canonical_id
                   order by min(pc.price) / nullif(cp.base_quantity * coalesce(cp.pack_count, 1), 0)
                            nulls last, cp.id
               ) as place,
               cp.canonical_id is null as loose,
               count(*) over (partition by cp.canonical_id) as products
        from chain_product cp
        join price_current pc on pc.chain_product_id = cp.id
        where cp.is_active and cp.image_url ~ '{COPIED_SQL}'
        group by cp.id
    ) shown
    group by image_url
    order by min(case when loose then 1000 when place > 1 then 2 else 1 end),
             max(case when loose then 0 else products end) desc, image_url
    """
)


def shown_photos(session: Session) -> list[str]:
    return list(session.execute(_PHOTOS).scalars())


def _status(store: PhotoStore, url: str | None, decode: bool) -> str:
    if not url:
        return "no_url"
    if placeholder(url):
        return "placeholder"
    key = local_photo_key(url)
    if not key and not copied(url):
        return "external"
    path = store.file(key or photo_key(url))
    if not path.is_file():
        return "missing_copy"
    if decode:
        try:
            with Image.open(path) as image:
                if image.format != "WEBP":
                    return "damaged"
                image.load()
                # Only a completely white RGB copy is blank. Similar packaging and
                # duplicated photos across sizes are legitimate.
                if image.mode == "RGB" and image.getextrema() == ((255, 255),) * 3:
                    return "placeholder"
        except OSError, ValueError, SyntaxError, Image.DecompressionBombError:
            return "damaged"
    return "local"


def audit(store: PhotoStore, rows: Iterable[tuple[str, int, str | None]], *, decode: bool) -> dict:
    """Count products, decoding a shared photo at most once. Never open a remote URL."""
    cache: dict[str | None, str] = {}
    chains: dict[str, Counter[str]] = defaultdict(Counter)
    failures: dict[str, list[int]] = defaultdict(list)
    totals: Counter[str] = Counter()
    for chain, product_id, url in rows:
        if url not in cache:
            cache[url] = _status(store, url, decode)
        status = cache[url]
        chains[chain][status] += 1
        totals[status] += 1
        if status in {"missing_copy", "damaged", "placeholder"}:
            failures[status].append(product_id)
    return {
        "decoded": decode,
        "products": totals.total(),
        "totals": totals,
        "chains": chains,
        "failed_product_ids": failures,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--audit",
        nargs="?",
        const="files",
        choices=["files", "decode"],
        help="report photo coverage by chain without downloads, optionally decode local WebP files",
    )
    mode.add_argument("--limit", type=int, help="only the first N photos")
    parser.add_argument("--delay", type=float, default=0.3, help="seconds between two of a server")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    store = PhotoStore(get_settings().photos_dir)
    if args.audit:
        from smart_basket.api.products import _PRODUCT_FROM
        from smart_basket.api.zones import _CHAIN_ZONE

        statement = text(
            _CHAIN_ZONE
            + "select ch.code, cp.id, cp.image_url "
            + _PRODUCT_FROM
            + "where cp.is_active order by cp.id"
        )
        with Session(get_engine()) as session:
            rows = session.execute(statement).all()
        report = audit(store, rows, decode=args.audit == "decode")
        print(json.dumps(report, sort_keys=True))
        return
    with Session(get_engine()) as session:
        urls = shown_photos(session)
    done = warm(store, urls[: args.limit], delay=args.delay)
    for host, (made, failed) in sorted(done.items()):
        print(f"{host}: {made} copied, {failed} failed")


if __name__ == "__main__":
    main()
