"""CLI of the offer-end forecasts (decision 0039).

smart-basket-forecast refresh            compare the offers that are over and write today's down
smart-basket-forecast backfill           add the offers that ended before the table existed
smart-basket-forecast report             what happened, by chain and last day
smart-basket-forecast export --out FILE  the open forecasts, to publish them before the fact
"""

from __future__ import annotations

import argparse
import csv
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text

from smart_basket.db import session_scope
from smart_basket.forecast.offer_ends import backfill, refresh

_REPORT_SQL = "select * from bi.v_offer_end_outcome order by chain, ends_on"
_EXPORT_SQL = """
select c.code as chain, cp.chain_sku as sku, cp.name, f.price, f.made_on, f.ends_on,
       f.expected_share
from offer_end_forecast f
join chain_product cp on cp.id = f.chain_product_id
join chain c on c.id = cp.chain_id
where f.outcome is null and f.expected_share is not null
order by c.code, f.ends_on, cp.chain_sku
"""


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="smart-basket-forecast", description=__doc__)
    parser.add_argument("command", choices=("refresh", "backfill", "report", "export"))
    parser.add_argument("--out", type=Path, help="file written by export")
    args = parser.parse_args(argv)
    if args.command == "export" and args.out is None:
        parser.error("export needs --out")
    today = datetime.now(ZoneInfo("Europe/Madrid")).date()
    with session_scope() as session:
        if args.command == "refresh":
            print(refresh(session, today).message())
        elif args.command == "backfill":
            print(f"{backfill(session, today)} past offers added")
        elif args.command == "report":
            for row in session.execute(text(_REPORT_SQL)).mappings():
                print(" ".join(f"{key}={value}" for key, value in row.items()))
        else:
            rows = session.execute(text(_EXPORT_SQL))
            with args.out.open("w", encoding="utf-8", newline="") as file:
                writer = csv.writer(file, lineterminator="\n")
                writer.writerow(rows.keys())
                count = 0
                for row in rows:
                    writer.writerow(row)
                    count += 1
            print(f"{count} open forecasts written to {args.out}")


if __name__ == "__main__":
    main()
