"""`smart-basket-flyers`: read the chains' official flyers into offers, or report what was read.

smart-basket-flyers refresh [--chain alcampo] [--flyer SLUG] [--rescope] [--rematch]
smart-basket-flyers report [--chain alcampo] [--flyer SLUG] [--status matched]
smart-basket-flyers eci URL [--apply]
"""

from __future__ import annotations

import argparse
import logging
import sys

import httpx
from sqlalchemy import text

from smart_basket.config import Settings, get_settings
from smart_basket.db import session_scope
from smart_basket.flyers.eci_store import refresh_eci
from smart_basket.flyers.service import chains_setting, run_refresh
from smart_basket.llm.base import LLMError, LLMQuotaError

log = logging.getLogger("smart_basket.flyers")


def refresh(
    settings: Settings, chains: list[str], only: str | None, *, rescope: bool, rematch: bool
) -> int:
    try:
        summary = run_refresh(settings, chains, only, rescope=rescope, rematch=rematch)
    except LLMQuotaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except LLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(summary.message())
    for error in summary.errors:
        print(f"  {error}")
    return 0


def report(chains: list[str], only: str | None, status: str | None) -> int:
    with session_scope() as session:
        flyers = session.execute(
            text(
                "select f.id, c.code, f.slug, f.title, f.valid, f.applies, f.store_formats, "
                "f.centers_rule, f.centers, f.store_ids, f.scope_note "
                "from flyer f join chain c on c.id = f.chain_id "
                "where c.code = any(:chains) and (cast(:only as text) is null or f.slug = :only) "
                "order by c.code, lower(f.valid) desc, f.slug"
            ),
            {"chains": chains, "only": only},
        ).all()
        for flyer in flyers:
            print(
                f"\n# {flyer.code}/{flyer.slug} «{flyer.title}» {flyer.valid} "
                f"applies={flyer.applies} {flyer.store_formats or ''} stores={flyer.store_ids} "
                f"towns {flyer.centers_rule}: {', '.join(flyer.centers or ())}\n"
                f"  {flyer.scope_note or ''}"
            )
            if not flyer.store_ids:
                continue
            rows = session.execute(
                text(
                    "select o.page, o.position, o.offer, o.status, o.choices, o.note "
                    "from flyer_offer o where o.flyer_id = :id "
                    "and (cast(:status as text) is null or o.status = :status) "
                    "order by o.page, o.position"
                ),
                {"id": flyer.id, "status": status},
            ).all()
            names = {
                int(row.id): (row.name, row.price)
                for row in session.execute(
                    text(
                        "select p.id, p.name, min(pc.price) as price from chain_product p "
                        "join price_current pc on pc.chain_product_id = p.id "
                        "where p.id = any(:ids) group by p.id"
                    ),
                    {
                        "ids": [
                            int(choice["product_id"])
                            for row in rows
                            for choice in row.choices
                            if "product_id" in choice
                        ]
                    },
                )
            }
            made = {
                row.chain_sku: (
                    int(row.id),
                    row.name,
                    row.price,
                    row.store_ids,
                    row.canonical_id,
                )
                for row in session.execute(
                    text(
                        "select fp.page, fp.position, p.chain_sku, p.canonical_id, p.id, p.name, "
                        "min(pc.price) as price, fp.store_ids from flyer_product fp "
                        "join chain_product p on p.id = fp.chain_product_id "
                        "join price_current pc on pc.chain_product_id = p.id "
                        "where fp.flyer_id = :id and p.is_active "
                        "group by fp.page, fp.position, p.canonical_id, p.id, fp.store_ids"
                    ),
                    {"id": flyer.id},
                )
            }
            twins = {
                int(row.id): (row.chain, row.name)
                for row in session.execute(
                    text(
                        "select p.id, c.code as chain, p.name from chain_product p "
                        "join chain c on c.id = p.chain_id where p.id = any(:ids)"
                    ),
                    {
                        "ids": [
                            int(choice["twin_id"])
                            for row in rows
                            for choice in row.choices
                            if "twin_id" in choice
                        ]
                    },
                )
            }
            promos: dict[int, list[str]] = {}
            for promo in session.execute(
                text(
                    "select pt.chain_product_id, p.kind, p.promo_price, p.percent, p.buy_n, "
                    "p.pay_m, p.requires_loyalty, p.raw_text, p.valid from promotion p "
                    "join promotion_target pt on pt.promotion_id = p.id where p.flyer_id = :id"
                ),
                {"id": flyer.id},
            ):
                parts = [promo.kind]
                if promo.promo_price is not None:
                    parts.append(str(promo.promo_price))
                if promo.percent is not None:
                    parts.append(f"{promo.percent}%")
                if promo.pay_m:
                    parts.append(f"{promo.buy_n}x{promo.pay_m}")
                elif promo.buy_n:
                    parts.append(f"unit {promo.buy_n}")
                if promo.requires_loyalty:
                    parts.append("card")
                parts.append(f"«{promo.raw_text}» {promo.valid}")
                promos.setdefault(int(promo.chain_product_id), []).append(" ".join(parts))
            for row in rows:
                offer = row.offer
                options = "; ".join(
                    f"{o.get('variant')}={o.get('price')}/{o.get('regular_price')}"
                    for o in offer.get("options") or ()
                )
                print(
                    f"p{row.page}.{row.position} [{row.status}] {offer.get('product')} | "
                    f"{offer.get('size')} | {options} | {offer.get('price_per')} | "
                    f"{offer.get('mechanic')} {offer.get('label') or ''}"
                )
                for choice in row.choices:
                    if "canonical_id" in choice:
                        prefix = f"flyer:{flyer.id}:p{row.page}:{row.position}"
                        key = f"{prefix}:{choice['canonical_id']}"
                        pid, name, price, stores, assigned = made.get(
                            key, (0, "not made", None, None, None)
                        )
                        chain, twin_name = twins.get(int(choice["twin_id"]), ("?", "?"))
                        print(
                            f"    => new {pid} «{name}» {price} € stores {stores} "
                            f"(canonical {assigned}, like {chain} «{twin_name}»): "
                            f"{promos.get(pid) or []}"
                        )
                        continue
                    pid = int(choice["product_id"])
                    name, price = names.get(pid, ("?", None))
                    found = promos.get(pid) or ["no promotion (not below the shelf price)"]
                    print(f"    -> {pid} {name} {price} € (option {choice['option']}): {found}")
                if row.note and (row.status != "matched" or "twins:" in row.note):
                    print(f"    · {row.note[:240]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smart-basket-flyers")
    commands = parser.add_subparsers(dest="command", required=True)
    eci = commands.add_parser("eci", help="check the public ECI supermarket edition")
    eci.add_argument("url", help="URL of the general edition on Contebio or iPaper")
    eci.add_argument("--apply", action="store_true", help="save advertised prices for display")
    for name in ("refresh", "report"):
        command = commands.add_parser(name)
        command.add_argument("--chain", action="append", help="chain code (repeatable)")
        command.add_argument("--flyer", help="only this flyer slug")
        if name == "refresh":
            command.add_argument("--rescope", action="store_true", help="decide scope again")
            command.add_argument("--rematch", action="store_true", help="match every offer again")
        else:
            command.add_argument("--status", choices=("matched", "unmatched", "skipped"))
    args = parser.parse_args(argv)
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if args.command == "eci":
        try:
            print(refresh_eci(args.url, apply=args.apply))
        except (ValueError, httpx.HTTPError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    chains = args.chain or chains_setting(settings.flyer_chains)
    if args.command == "refresh":
        return refresh(settings, chains, args.flyer, rescope=args.rescope, rematch=args.rematch)
    return report(chains, args.flyer, args.status)


if __name__ == "__main__":
    raise SystemExit(main())
