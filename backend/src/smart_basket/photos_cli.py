"""`smart-basket-photos`: copy the photos the web shows before anybody asks for them."""

from __future__ import annotations

import argparse
import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.db.engine import get_engine
from smart_basket.photos import COPIED_SQL, PhotoStore, warm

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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, help="only the first N photos")
    parser.add_argument("--delay", type=float, default=0.3, help="seconds between two of a server")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with Session(get_engine()) as session:
        urls = shown_photos(session)
    done = warm(PhotoStore(get_settings().photos_dir), urls[: args.limit], delay=args.delay)
    for host, (made, failed) in sorted(done.items()):
        print(f"{host}: {made} copied, {failed} failed")


if __name__ == "__main__":
    main()
