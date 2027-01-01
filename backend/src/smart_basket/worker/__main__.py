"""`smart-basket-worker`: APScheduler process of the `worker` service (decision 0008)."""

import logging
import os
import signal
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_SCHEDULER_STARTED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from smart_basket.config import get_settings
from smart_basket.llm.usage import install_db_usage_sink
from smart_basket.worker import jobs

log = logging.getLogger("smart_basket.worker")


#: A run the computer slept through still runs when it wakes, up to this late.
GRACE_SECONDS = 12 * 3600


class WakeAwareScheduler(BlockingScheduler):
    """Recheck wall time after at most a minute of awake time.

    A blocking wait on a suspended host can resume with hours still on the timer.
    Leave due jobs, grace periods and coalescing to APScheduler. A paused or empty
    scheduler has no deadline and its regular wakeup event remains sufficient.
    """

    def _process_jobs(self) -> float | None:
        delay = super()._process_jobs()
        return min(delay, 60.0) if delay is not None else None


def build_scheduler(*, catch_up: bool = False) -> BlockingScheduler:
    """The worker's jobs; `catch_up` runs the daily pipeline and the offers' end at once (a
    worker started after a missed night)."""
    tz = get_settings().timezone
    scheduler = WakeAwareScheduler(
        timezone=tz,
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": GRACE_SECONDS},
    )
    now = datetime.now(ZoneInfo(tz))
    first = {"next_run_time": now} if catch_up else {}
    # Ingestion, catalog entry, the flyers, the watcher and the BI refresh run one after the
    # other: the crawl takes close to three hours, so fixed times would overlap it.
    scheduler.add_job(
        jobs.daily_pipeline,
        CronTrigger(hour=jobs.PIPELINE_HOUR, minute=jobs.PIPELINE_MINUTE, timezone=tz),
        id="daily_pipeline",
        **first,
    )
    # Expiry reconciles with today's calendar, including after a long suspension.
    # Coalescing runs it once, even when the host missed several midnights.
    scheduler.add_job(
        jobs.end_offers,
        CronTrigger(hour=0, minute=5, timezone=tz),
        id="end_offers",
        misfire_grace_time=None,
        **first,
    )
    scheduler.add_job(
        jobs.ensure_price_history_partitions,
        CronTrigger(day=1, hour=3, minute=17, timezone=tz),
        id="ensure_price_history_partitions",
    )
    scheduler.add_job(
        jobs.import_stores,
        CronTrigger(day=1, hour=4, minute=17, timezone=tz),
        id="import_stores",
    )
    return scheduler


def run_scheduler(scheduler: BlockingScheduler, ready_file: Path | None) -> None:
    """Report readiness only after APScheduler starts, independently of daily job success."""
    if ready_file is None:
        scheduler.start()
        return
    ready_file.unlink(missing_ok=True)

    def started(_event: object) -> None:
        ready_file.write_text(str(os.getpid()), encoding="ascii")

    scheduler.add_listener(started, EVENT_SCHEDULER_STARTED)
    try:
        scheduler.start()
    finally:
        ready_file.unlink(missing_ok=True)


def main() -> None:
    install_db_usage_sink()
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    now = datetime.now(ZoneInfo(get_settings().timezone))
    catch_up = jobs.pipeline_missed(now)
    if catch_up:
        log.info("the daily pipeline missed its last run: it runs now")
    scheduler = build_scheduler(catch_up=catch_up)

    def stop(signum: int, _frame: object) -> None:
        log.info("signal %s received, shutting down", signum)
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGTERM, stop)
    try:
        jobs.ensure_price_history_partitions()
    except Exception:
        log.exception("could not check price_history partitions; will retry on schedule")
    for job in scheduler.get_jobs():
        log.info("scheduled %s: %s", job.id, job.trigger)
    marker = os.environ.get("WORKER_READY_FILE")
    run_scheduler(scheduler, Path(marker) if marker else None)


if __name__ == "__main__":
    main()
