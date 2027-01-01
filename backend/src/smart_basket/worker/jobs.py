"""Worker jobs: ingestion, matching, the BI refresh and the partition upkeep."""

import json
import logging
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text

from smart_basket import stores
from smart_basket.agent.catalog_entry import ENTRY_TIMEOUT_SECONDS, prepare_daily_entry, run_entry
from smart_basket.agent.catalog_executors import run_catalog_agent
from smart_basket.agent.catalog_gate import GatedCatalogPolicy, load_auto_tau
from smart_basket.agent.catalog_merge import follow_merges
from smart_basket.agent.catalog_policies import LLMVerifiedCatalogPolicy
from smart_basket.agent.watcher_executors import run_watcher_agent
from smart_basket.bi import facts as bi_facts
from smart_basket.config import Settings, get_settings
from smart_basket.db import session_scope
from smart_basket.flyers.eci_store import refresh_eci
from smart_basket.flyers.service import chains_setting, sync_flyer_products
from smart_basket.flyers.service import run_refresh as run_flyer_refresh
from smart_basket.forecast.offer_ends import refresh as refresh_offer_ends
from smart_basket.ingestion.__main__ import ADAPTERS, eci_profile_options, visible_catalog
from smart_basket.ingestion.carrefour import RadarSuperAdapter
from smart_basket.ingestion.carrefour_offers import BASE_URL as CARREFOUR_OFFERS
from smart_basket.ingestion.store import (
    expire_offers,
    ingest_catalog,
    log_ingest_summary,
)
from smart_basket.llm.answer_book import AnswerBook
from smart_basket.llm.base import LLMError, provider_from_settings
from smart_basket.llm.claude import claude_client
from smart_basket.llm.embeddings import embedding_provider_from_settings
from smart_basket.llm.openai import openai_provider
from smart_basket.matching import run as run_matching
from smart_basket.matching import sync_decisions
from smart_basket.matching.attributes import classify_variant_tokens
from smart_basket.matching.canonical_facets import refresh_canonical_facets
from smart_basket.matching.canonical_ordinary import refresh_canonical_ordinary
from smart_basket.matching.embeddings import (
    embed_missing_canonicals,
    embed_missing_products,
    refresh_centroids,
)
from smart_basket.photos import PhotoStore, expire_campaign_photos, warm
from smart_basket.photos_cli import shown_photos
from smart_basket.stores.directory import run_directory_sync
from smart_basket.worker.catalog_sources import (
    ALDI_OFFERS,
    catalog_source,
    refused_source,
    rejected_zone,
)

log = logging.getLogger(__name__)

#: When the daily pipeline runs, and the file that says when it last finished: a worker started
#: after a missed run (the computer asleep, Docker restarted) runs it at once.
PIPELINE_HOUR = 5
PIPELINE_MINUTE = 7
PIPELINE_DONE = "daily_pipeline.done"


def _ingest_zone(
    settings: Settings, chain_code: str, zone_code: str, *, refused: set[str]
) -> bool | None:
    """Return whether the catalog was read, or None for a failure that must not be retried."""
    source = catalog_source(chain_code)
    if source in refused:
        log.warning(
            "chain %s, zone %s: skipping denied catalog host %s", chain_code, zone_code, source
        )
        return None
    if chain_code == "elcorteingles":
        try:
            local = visible_catalog(settings.data_dir, zone_code)
            if local is not None:
                summary = ingest_catalog(
                    local, zone_code, data_dir=settings.data_dir, now=local.captured_at
                )
                log_ingest_summary(summary)
                return True if summary.complete else None
        except Exception:
            log.exception("ECI capture import failed for %s; no live read or retry", zone_code)
            return None
    adapter = None
    try:
        factory = ADAPTERS[chain_code].adapter
        if chain_code == "carrefour" and CARREFOUR_OFFERS in refused:
            factory = RadarSuperAdapter
        if chain_code == "elcorteingles":
            adapter = factory(
                delay=settings.ingest_delay_seconds, **eci_profile_options(settings, zone_code)
            )
        elif chain_code == "aldi" and ALDI_OFFERS in refused:
            adapter = factory(delay=settings.ingest_delay_seconds, include_offers=False)
        else:
            adapter = factory(delay=settings.ingest_delay_seconds)
        summary = ingest_catalog(adapter, zone_code, data_dir=settings.data_dir)
        log_ingest_summary(summary)
        stop_reason = None
        for record in summary.errors:
            reason = record.get("error", "")
            # The summary serializes both OfferError and CrawlError as URL/message pairs.
            denied = refused_source(chain_code, record.get("url"), reason)
            if denied:
                refused.add(denied)
            if denied == source or rejected_zone(chain_code, reason):
                stop_reason = reason
        if summary.status == "failed" and stop_reason:
            log.warning(
                "chain %s, zone %s: %s; prices unchanged, no retry today",
                chain_code,
                zone_code,
                stop_reason,
            )
            return None
        # ECI rejects the whole snapshot on a coverage shortfall. No prices were
        # published and another read of the same catalogue cannot confirm them.
        if chain_code == "elcorteingles" and summary.status == "partial":
            return None
        return summary.status != "failed"
    except Exception:
        log.exception(
            "catalog ingestion failed for zone %s of chain %s; other chains keep running",
            zone_code,
            chain_code,
        )
        return False
    finally:
        if adapter is not None:
            try:
                adapter.close()
            except Exception:
                # What was read is already stored.
                log.exception("closing chain %s failed; other chains keep running", chain_code)


def _read_sources(
    settings: Settings, zones: list[tuple[str, str]]
) -> tuple[list[tuple[tuple[str, str], bool | None]], set[str]]:
    """Keep one reader per source and wait for every first pass before any retry."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for target in zones:
        groups.setdefault(catalog_source(target[0]), []).append(target)

    def read(group: list[tuple[str, str]]):
        # A browser is opened, used and closed on the same thread. No mutable
        # refusal state is shared between concurrent sources.
        refused: set[str] = set()
        results = [(target, _ingest_zone(settings, *target, refused=refused)) for target in group]
        return results, refused

    workers = min(settings.ingest_parallel_sources, len(groups))
    if workers < 2:
        return read(zones)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="catalog") as pool:
        batches = list(pool.map(read, groups.values()))
    results = [item for batch, _ in batches for item in batch]
    return results, set().union(*(denied for _, denied in batches))


def ingest_catalogs() -> None:
    """Collect every registered chain's catalog for its configured zones (decision 0006).

    A failing zone is logged and skipped so the other zones and chains keep running (NFR-09), and
    asked once more when all of them are done: a site that did not answer for a minute would
    otherwise lose its prices of the day. A denial stops the remaining zones on that host.
    """
    settings = get_settings()
    zones = [(code, zone) for code, entry in ADAPTERS.items() for zone in entry.zones(settings)]
    results, refused = _read_sources(settings, zones)
    failed = [target for target, read in results if read is False]
    ingested = any(read for _target, read in results)
    for target in failed:
        if catalog_source(target[0]) in refused:
            continue
        log.info("asking chain %s, zone %s, once more", *target)
        ingested = bool(_ingest_zone(settings, *target, refused=refused)) or ingested
    if ingested:
        _follow_merges_step()
    if ingested and not settings.match_after_ingest:
        log.info("product classification skipped (MATCH_AFTER_INGEST=false)")
        return
    # The new products need a canonical product before the recommender can price them, and
    # one pass after every chain and zone classifies them all.
    if ingested:
        try:
            match_products()
        except Exception:
            log.exception("product classification failed")
        # Rule-based matching comes first; the catalog agent only refines what it left behind
        # and must never make the ingestion job depend on an AI provider (ADR 0022, NFR-09).
        _run_catalog_agent_step(settings)


def _follow_merges_step() -> None:
    """Put the products back on sale on a retired canonical under the card it went to."""
    try:
        with session_scope() as session:
            moved = follow_merges(session)
        if moved:
            log.info("%d products back on sale followed the merge of their canonical", moved)
    except Exception:
        log.exception("following canonical merges failed; the ingestion keeps its result")


def _classify_new_attributes(settings: Settings) -> None:
    """Classify the new variant tokens so the next matching uses the real identity keys.

    Classification only refines the rules, so a missing provider or a failing call is logged
    and skipped instead of taking the ingestion job down (NFR-09).
    """
    try:
        provider = provider_from_settings(settings)
        if provider is None:
            return
        with session_scope() as session:
            classify_variant_tokens(session, provider, dry_run=False, limit=500)
    except Exception as error:
        log.warning("variant attribute classification skipped: %s", error)


def _run_catalog_agent_step(settings: Settings) -> None:
    """Embed the new catalog text and let the catalog agent refine the rule-based matching.

    A missing API key, an unreachable provider or a malformed batch is logged and skipped: the
    ingestion job keeps its result from the rule-based matching instead of failing (NFR-09).
    """
    _classify_new_attributes(settings)
    try:
        provider = embedding_provider_from_settings(settings)
        # A broken LLM configuration degrades to the rule-based path instead of skipping the step.
        try:
            llm_provider = provider_from_settings(settings)
        except LLMError as error:
            log.warning("catalog agent policy skipped: %s", error)
            llm_provider = None
        with session_scope() as session:
            embedded_canonicals = embed_missing_canonicals(session, provider)
            embedded_products = embed_missing_products(session, provider)
            try:
                # A savepoint: a failed SQL statement must not poison the agent's transaction.
                with session.begin_nested():
                    refresh_centroids(session, model=provider.model)
            except Exception:
                log.exception("canonical centroid refresh failed; the catalog agent keeps running")
            if llm_provider is None:
                summary = run_catalog_agent(session)
            else:
                summary = run_catalog_agent(
                    session,
                    policy=GatedCatalogPolicy(
                        LLMVerifiedCatalogPolicy(llm_provider),
                        tau=load_auto_tau(session),
                    ),
                )
    except (LLMError, ValueError) as error:
        log.warning("catalog agent step skipped: %s", error)
        return
    log.info(
        "catalog agent: %s canonicals and %s products embedded; %s",
        embedded_canonicals,
        embedded_products,
        summary,
    )


def import_stores() -> None:
    """Refresh the store locations of the ten chains from OpenStreetMap (decision 0002).

    A failing download is logged and skipped so the other scheduled jobs keep running (NFR-09).
    """
    settings = get_settings()
    try:
        bbox = stores.BoundingBox.parse(settings.stores_bbox)
        with stores.OverpassClient(url=settings.overpass_url) as client:
            observations = stores.fetch_stores(client, bbox)
            summary = stores.import_stores(observations, bbox)
            stores.log_store_summary(summary)
            log.info("import_stores: %s towns named", stores.fill_municipalities(client))
            # The chains' own lists add the stores the map lacks (Dia shops Alcampo bought).
            log.info("import_stores: %s", run_directory_sync(settings, client).message())
    except Exception:
        log.exception("store import failed; other jobs keep running")


def import_missing_stores() -> None:
    """Import the stores when there are none: a new installation, or a first download that failed.

    The monthly job would leave a new installation up to a month without a store, and without
    stores no list gets a basket. A failure is logged and swallowed (NFR-09).
    """
    try:
        with session_scope() as session:
            known = session.execute(
                text("select exists (select 1 from store where is_active)")
            ).scalar_one()
    except Exception:
        log.exception("could not look for stores; other jobs keep running")
        return
    if not known:
        log.info("no stores yet: importing them now")
        import_stores()


def end_offers() -> None:
    """End the dated offers whose last day has passed (decision 0007, point 5).

    Runs just after midnight so a price never keeps an offer past its day, crawl or not. The
    products a flyer added (decision 0033) go on sale on their page's first day and off after
    its last. A failure is logged and swallowed so the other jobs keep running (NFR-09).
    """
    try:
        settings = get_settings()
        summary = expire_offers(settings.database_url, timezone=settings.timezone)
        log.info("end_offers: %s", summary.message())
        today = datetime.now(ZoneInfo(settings.timezone)).date()
        with session_scope(settings.database_url) as session:
            started, ended = sync_flyer_products(session, today)
            expire_campaign_photos(session, today)
        log.info("end_offers: flyer products on sale %d, off sale %d", started, ended)
    except Exception:
        log.exception("end_offers failed; other jobs keep running")


def daily_pipeline() -> None:
    """Ingest and match the catalogs, then judge the prices and refresh the BI, in that order.

    A full crawl of the 12 chains takes close to three hours, so fixed times for the later steps
    would run them over a half-finished ingestion. Each step is isolated: the watcher and the BI
    refresh still run when the ingestion fails, because the watcher reports that failure.
    """
    import_missing_stores()
    try:
        ingest_catalogs()
    except Exception:
        log.exception("catalog ingestion step failed; the watcher and the BI refresh still run")
    enter_products()
    try:
        refresh_catalog_views()
    except Exception:
        log.exception("catalog views refresh failed; other jobs keep running")
    refresh_flyers()
    forecast_offer_ends()
    watch_prices()
    refresh_bi()
    copy_photos()
    _pipeline_mark(get_settings()).write_text(datetime.now(UTC).isoformat(), encoding="utf-8")


def copy_photos() -> None:
    """Copy the photos of the products the crawl brought, so no card waits for a chain's site."""
    try:
        with session_scope() as session:
            urls = shown_photos(session)
        done = warm(PhotoStore(get_settings().photos_dir), urls)
        for host, (made, failed) in sorted(done.items()):
            if failed:
                log.warning("copy_photos: %s: %d copied, %d failed", host, made, failed)
        log.info(
            "copy_photos: %d copied, %d failed",
            sum(made for made, _ in done.values()),
            sum(failed for _, failed in done.values()),
        )
    except Exception:
        log.exception("copy_photos failed; the web keeps loading the originals")


def _pipeline_mark(settings: Settings) -> Path:
    folder = settings.data_dir / "state"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / PIPELINE_DONE


def pipeline_missed(now: datetime, settings: Settings | None = None) -> bool:
    """Whether the daily pipeline has not finished since its last scheduled time (`now` with
    its time zone)."""
    slot = now.replace(hour=PIPELINE_HOUR, minute=PIPELINE_MINUTE, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    try:
        mark = _pipeline_mark(settings or get_settings()).read_text(encoding="utf-8").strip()
        return datetime.fromisoformat(mark) < slot
    except OSError, ValueError:
        return True


def _queue_daily_entry(settings: Settings) -> None:
    root = settings.data_dir / "catalog-review"
    day = datetime.now(ZoneInfo(settings.timezone)).date().isoformat()
    target = root / day
    if target.exists():
        log.info("Keeping existing catalog review for %s", day)
        return
    root.mkdir(parents=True, exist_ok=True)
    # Publish both files together. Never read or overwrite an operator's in-progress answers.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / day
        with session_scope() as session:
            session.execute(text("set transaction isolation level repeatable read, read only"))
            products, questions = prepare_daily_entry(
                session,
                AnswerBook(folder),
                model=settings.catalog_entry_model,
                escalation_model=settings.catalog_entry_escalation_model,
                effort=settings.catalog_entry_effort,
                workers=settings.catalog_entry_workers,
            )
        if products:
            folder.rename(target)
        log.info("Catalog review %s: %d products, %d questions", day, products, questions)


def enter_products() -> None:
    """Place the products a crawl brought without a canonical in the catalog (decision 0034).

    Queue-only mode exports questions for review. Otherwise, when CATALOG_ENTRY_ENABLED
    is set, the decisions are written to a report in the data
    folder for sampling, and a failure is logged and the pipeline goes on (NFR-09).
    """
    settings = get_settings()
    if settings.catalog_entry_queue_only:
        try:
            _queue_daily_entry(settings)
        except Exception:
            log.exception("Catalog question export failed; other jobs keep running")
        return
    if not settings.catalog_entry_enabled:
        return
    try:
        if settings.llm_provider == "openai":
            client = openai_provider(settings, timeout=ENTRY_TIMEOUT_SECONDS)
        elif settings.anthropic_api_key:
            client = claude_client(settings.anthropic_api_key, ENTRY_TIMEOUT_SECONDS)
        else:
            log.warning("enter_products: ANTHROPIC_API_KEY is not set")
            return
        summary = run_entry(
            session_scope,
            client,
            model=settings.catalog_entry_model,
            escalation_model=settings.catalog_entry_escalation_model,
            effort=settings.catalog_entry_effort,
            workers=settings.catalog_entry_workers,
            limit=settings.catalog_entry_limit,
        )
        log.info("enter_products: %s", summary.message())
        for error in summary.errors[:20]:
            log.warning("enter_products: %s", error)
        if summary.lines:
            reports = settings.data_dir / "reports"
            reports.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            (reports / f"catalog-entry-{stamp}.json").write_text(
                json.dumps(
                    {"run_id": str(summary.run_id), "lines": summary.lines},
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
    except Exception:
        log.exception("catalog entry failed; other jobs keep running")


def refresh_flyers() -> None:
    """Read the ECI edition independently of the Carrefour and Alcampo vision reader.

    Runs after the crawl, since the matcher compares flyer prices with today's shelf prices.
    Each reader is optional. A failure is logged and the pipeline goes on.
    """
    settings = get_settings()
    if settings.eci_flyer_url:
        try:
            log.info("refresh_flyers: %s", refresh_eci(settings.eci_flyer_url, apply=True))
        except Exception:
            log.exception("ECI flyer failed; other readers keep running")
    if not settings.flyer_reader_enabled:
        return
    try:
        summary = run_flyer_refresh(settings, chains_setting(settings.flyer_chains))
        log.info("refresh_flyers: %s", summary.message())
        for error in summary.errors:
            log.warning("refresh_flyers: %s", error)
    except Exception:
        log.exception("flyer reader failed; other jobs keep running")


def match_products() -> None:
    """Assign chain products to canonical products and queue the doubtful ones (0004, 0007)."""
    settings = get_settings()
    with session_scope() as session:
        result = None
        if settings.match_decisions_file:
            result = sync_decisions(session, settings)
        if result is None:
            result = run_matching(session)
    log.info("match_products: %s", result.summary)


def refresh_bi() -> None:
    """Sync the BI dimensions and recompute the last 3 days of facts (decision 0007, point 9).

    A failure is logged and swallowed so the other jobs keep running (NFR-09).
    """
    try:
        with session_scope() as session:
            report = bi_facts.refresh_bi(session, days=3)
        log.info("refresh_bi: %s", report.facts)
        # A failed historical repair must not roll back today's successful refresh.
        with session_scope() as session:
            repaired = bi_facts.repair_missing_recommendations(session, report.facts.start_date)
        if repaired:
            log.info("Rebuilt recommendation and usage facts for %s", repaired)
    except Exception:
        log.exception("refresh_bi failed")


def refresh_catalog_views() -> None:
    """Write the catalog columns the recommender and the navigation read (decision 0031).

    The ordinary verdict and the characteristic values of each canonical come from its active
    products, so both are written after the entry step. Each goes in its own transaction and
    its own guard: a failure in the values keeps the ordinary verdicts, and the other way round.
    """
    try:
        with session_scope() as session:
            ordinary = refresh_canonical_ordinary(session)
        log.info("refresh_catalog_views: %s", ordinary.message())
    except Exception:
        log.exception("refresh_catalog_views: ordinary verdicts failed; the values still run")
    try:
        with session_scope() as session:
            facets = refresh_canonical_facets(session)
        log.info("refresh_catalog_views: %s", facets.message())
    except Exception:
        log.exception("refresh_catalog_views: characteristic values failed")


def forecast_offer_ends() -> None:
    """Compare the offers that are over with their price now and write today's down (0039)."""
    try:
        with session_scope() as session:
            summary = refresh_offer_ends(session, datetime.now(ZoneInfo("Europe/Madrid")).date())
        log.info("forecast_offer_ends: %s", summary.message())
    except Exception:
        log.exception("forecast_offer_ends failed; other jobs keep running")


def watch_prices() -> None:
    """Judge the latest price observations and persist the watcher's anomalies (ADR 0022).

    The model fallback lives inside the policy factory and the harness; the job only isolates a
    crash so the other jobs keep running (NFR-09).
    """
    try:
        settings = get_settings()
        with session_scope() as session:
            summary = run_watcher_agent(session, settings=settings)
        log.info("watch_prices: %s", summary)
    except Exception:
        log.exception("watch_prices failed; other jobs keep running")


def ensure_price_history_partitions(today: date | None = None) -> None:
    """Create the yearly price_history partitions for this year and the next one."""
    year = (today or date.today()).year
    with session_scope() as session:
        for y in (year, year + 1):
            name = session.execute(
                text("select create_price_history_partition(:y)"), {"y": y}
            ).scalar_one()
            log.info("price_history partition %s ready", name)
