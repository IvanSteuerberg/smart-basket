"""Export aggregated morning tokens for the simulator from a read-only database session."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta

from sqlalchemy import text

from smart_basket.db import session_scope

# Use local dates for both traces and usage. Match price steps only in complete, unambiguous
# runs with a one-to-one call count. Usage has no direct foreign key to an agent step.
MORNING = text("""
with usage as (
    select id, created_at, component, model, input_tokens,
           output_tokens + thinking_tokens as output_tokens, error
    from llm_usage
    where created_at >= cast(:first as date)
      and created_at < cast(:last as date) + 1
      and extract(hour from created_at) >= 5 and extract(hour from created_at) < :stop
      and component in ('catalog_entry', 'watcher', 'flyer_matcher', 'flyer_reader',
                        'flyer_scope', 'flyer_twins')
      and coalesce(error, '') not like 'no saved answer yet (%)'
),
ranked as (
    select u.id, r.id as run_id, r.steps_count,
           row_number() over (partition by r.id order by u.created_at, u.id) as seq,
           count(*) over (partition by r.id) as calls,
           count(*) over (partition by u.id) as matching_runs
    from usage u
    join agent_run r on r.agent_name = 'watcher' and r.status = 'completed'
      and r.model_name = u.model and u.created_at between r.created_at and r.finished_at
    where u.component = 'watcher'
),
steps as (
    select a.id, s.observation_json ->> 'kind' as kind
    from ranked a
    join agent_step s on s.run_id = a.run_id and s.step_number = a.seq
    where a.steps_count = a.calls and a.matching_runs = 1
      and s.retries = 0 and not s.used_default and s.error is null
)
select u.created_at::date as day, u.component,
       count(*) as calls, sum(input_tokens) as inp, sum(output_tokens) as out,
       count(*) filter (where u.error is not null or input_tokens + output_tokens = 0) as bad,
       count(s.kind) as matched,
       count(*) filter (where s.kind in ('price_spike', 'price_drop')) as changes,
       sum(input_tokens) filter (where s.kind in ('price_spike', 'price_drop')) as change_in,
       sum(output_tokens) filter (where s.kind in ('price_spike', 'price_drop')) as change_out
from usage u left join steps s on s.id = u.id
group by 1, 2 order by 1, 2
""")


def summarize(rows, first: date, last: date) -> dict:
    if last < first:
        raise ValueError("The ending date precedes the starting date")
    days = {(first + timedelta(days=n)).isoformat(): {} for n in range((last - first).days + 1)}
    for row in rows:
        day = row["day"].isoformat()
        task = row["component"]
        if row["bad"]:
            raise ValueError(f"{day} {task} has failed or unmetered calls")
        item = {"calls": row["calls"], "input": int(row["inp"]), "output": int(row["out"])}
        if task == "watcher" and row["calls"] == row["matched"]:
            item["price_changes"] = {
                "calls": row["changes"],
                "input": int(row["change_in"] or 0),
                "output": int(row["change_out"] or 0),
            }
        days[day][task] = item
    for day, tasks in days.items():
        if "watcher" not in tasks:
            raise ValueError(f"No metered watcher run for {day}. Check the window and pipeline.")
    return days


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=date.fromisoformat)
    parser.add_argument("last", type=date.fromisoformat)
    parser.add_argument("--stop-hour", type=int, default=7, choices=range(6, 25))
    args = parser.parse_args()
    if args.first > args.last:
        parser.error("Expected an inclusive date range")
    params = {"first": args.first, "last": args.last, "stop": args.stop_hour}
    with session_scope() as session:
        session.execute(text("set transaction read only"))
        session.execute(text("set local time zone 'Europe/Madrid'"))
        rows = session.execute(MORNING, params).mappings().all()
    try:
        report = summarize(rows, args.first, args.last)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
