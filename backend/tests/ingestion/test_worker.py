"""The worker's catalog job and the ingestion settings, without network or database."""

import logging
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Barrier, Lock, get_ident
from types import SimpleNamespace

import pytest

from smart_basket.agent.catalog_gate import GatedCatalogPolicy
from smart_basket.agent.catalog_policies import LLMVerifiedCatalogPolicy
from smart_basket.config import Settings
from smart_basket.ingestion.__main__ import ChainEntry
from smart_basket.llm.base import LLMError
from smart_basket.worker import jobs


def test_daily_questions_preserve_review_and_never_use_the_live_client(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        catalog_entry_enabled=True,
        catalog_entry_queue_only=True,
        anthropic_api_key="unused",
    )
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs, "claude_client", lambda *_: pytest.fail("live client"))
    statements = []
    session = SimpleNamespace(execute=lambda sql: statements.append(str(sql)))
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(session))

    def export(db, book, **kwargs):
        assert db is session
        book.write_missing()
        return 1, 0

    monkeypatch.setattr(jobs, "prepare_daily_entry", export)
    jobs.enter_products()
    (pending,) = (tmp_path / "catalog-review").glob("*/pending.jsonl")
    pending.write_text("under review")
    jobs.enter_products()
    assert pending.read_text() == "under review"
    assert len(statements) == 1
    assert "read only" in statements[0]


def test_daily_question_failure_publishes_nothing_and_skips_paid_fallback(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        catalog_entry_enabled=True,
        catalog_entry_queue_only=True,
        anthropic_api_key="unused",
    )
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs, "claude_client", lambda *_: pytest.fail("live client"))
    session = SimpleNamespace(execute=lambda sql: None)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(session))

    def fail(db, book, **kwargs):
        book.write_missing()
        raise OSError("disk full")

    monkeypatch.setattr(jobs, "prepare_daily_entry", fail)
    jobs.enter_products()
    assert not list((tmp_path / "catalog-review").iterdir())


class _Adapter:
    """A chain adapter that never touches the network."""

    def __init__(self, *, delay: float) -> None:
        self.delay = delay

    def close(self) -> None:
        pass


def _patch_ingestion(
    monkeypatch,
    *,
    warehouses: str = "W1, W2",
    dia_zones: str = "24001",
    chains: tuple[str, ...] = ("mercadona",),
    failing: tuple[str, ...] = (),
    refusing: tuple[str, ...] = (),
    match_after_ingest: bool = True,
    parallel_sources: int = 1,
) -> list[str]:
    """Point the job at fake chains and zones and return the zones it tried, in order."""
    settings = Settings(
        _env_file=None,
        mercadona_warehouses=warehouses,
        dia_zones=dia_zones,
        ingest_delay_seconds=0,
        ingest_parallel_sources=parallel_sources,
        match_after_ingest=match_after_ingest,
    )
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    entries = {
        "mercadona": ChainEntry(_Adapter, zones=lambda s: s.mercadona_warehouse_codes),
    }
    if "dia" in chains:
        entries["dia"] = ChainEntry(_Adapter, zones=lambda s: s.dia_zone_codes)
    monkeypatch.setattr(jobs, "ADAPTERS", entries)
    monkeypatch.setattr(jobs, "_follow_merges_step", lambda: None)
    calls: list[str] = []

    def fake_ingest(adapter, zone, *, data_dir):
        calls.append(zone)
        if zone in failing:
            raise RuntimeError("boom")
        return SimpleNamespace(
            run_id=1,
            chain_code="fake",
            zone_code=zone,
            status="failed" if zone in refusing else "succeeded",
            products_seen=0 if zone in refusing else 2,
            prices_changed=0,
            errors=({"url": "/", "error": "HTTP 403"},) if zone in refusing else (),
        )

    monkeypatch.setattr(jobs, "ingest_catalog", fake_ingest)
    return calls


def test_ingestion_settings_defaults(monkeypatch):
    monkeypatch.delenv("INGEST_PARALLEL_SOURCES", raising=False)
    for variable in ("DATA_DIR", "MERCADONA_WAREHOUSES", "DIA_ZONES", "INGEST_DELAY_SECONDS"):
        monkeypatch.delenv(variable, raising=False)
    settings = Settings(_env_file=None)
    assert settings.data_dir == Path("data")
    assert settings.mercadona_warehouses == "3683"
    assert settings.dia_zones == "24001"
    assert settings.ingest_delay_seconds == 1.5
    assert settings.ingest_parallel_sources == 3


@pytest.mark.parametrize("workers", [0, 4])
def test_source_parallelism_is_bounded(workers):
    with pytest.raises(ValueError, match="ingest_parallel_sources"):
        Settings(_env_file=None, ingest_parallel_sources=workers)


def test_independent_sources_overlap_but_the_same_host_stays_serial(monkeypatch):
    settings = Settings(_env_file=None, ingest_parallel_sources=2)
    rendezvous = Barrier(2, timeout=10)
    owners = {}

    def visit(settings, chain, zone, *, refused):
        if chain in {"carrefour", "dia"} and zone == "first":
            rendezvous.wait()
        owners[chain, zone] = get_ident()
        if chain == "alcampo":
            refused.add("radarsuper")
            return None
        return chain != "carrefour"

    monkeypatch.setattr(jobs, "_ingest_zone", visit)
    zones = [("carrefour", "first"), ("dia", "first"), ("alcampo", "all"), ("dia", "other")]
    results, refused = jobs._read_sources(settings, zones)
    assert owners["carrefour", "first"] != owners["dia", "first"]
    assert owners["carrefour", "first"] == owners["alcampo", "all"]
    assert owners["dia", "first"] == owners["dia", "other"]
    assert dict(results) == dict(zip(zones, [False, True, None, True], strict=True))
    assert refused == {"radarsuper"}


def test_retries_and_matching_wait_for_the_whole_parallel_pass(monkeypatch):
    _patch_ingestion(monkeypatch, chains=("mercadona", "dia"), parallel_sources=2)
    events = []
    lock = Lock()

    def visit(settings, chain, zone, *, refused):
        with lock:
            events.append(zone)
            return zone != "W1" or events.count(zone) > 1

    monkeypatch.setattr(jobs, "_ingest_zone", visit)
    monkeypatch.setattr(jobs, "match_products", lambda: events.append("match"))
    monkeypatch.setattr(jobs, "_run_catalog_agent_step", lambda _: events.append("agent"))
    jobs.ingest_catalogs()
    assert sorted(events[:3]) == ["24001", "W1", "W2"]
    assert events[3:] == ["W1", "match", "agent"]


def test_warehouse_codes_are_split_and_stripped():
    settings = Settings(_env_file=None, mercadona_warehouses=" W1, ,W2 ")
    assert settings.mercadona_warehouse_codes == ["W1", "W2"]


def test_dia_zone_codes_are_split_and_stripped():
    settings = Settings(_env_file=None, dia_zones=" 24001, ,24002 ")
    assert settings.dia_zone_codes == ["24001", "24002"]


def test_ingest_catalogs_swallows_a_failing_zone(monkeypatch):
    calls = _patch_ingestion(monkeypatch, failing=("W1",))
    monkeypatch.setattr(jobs, "match_products", lambda: None)

    jobs.ingest_catalogs()

    # The failing one is asked once more when the rest are done, and only once.
    assert calls == ["W1", "W2", "W1"]


@pytest.mark.parametrize("workers", [1, 3])
def test_a_denied_host_skips_its_other_zones_but_independent_readers_continue(monkeypatch, workers):
    calls = _patch_ingestion(
        monkeypatch, chains=("mercadona", "dia"), refusing=("W1",), parallel_sources=workers
    )
    monkeypatch.setattr(jobs, "match_products", lambda: None)

    jobs.ingest_catalogs()

    assert sorted(calls) == ["24001", "W1"]


def _failed_catalogs(monkeypatch, errors_by_chain):
    """Run the worker with one offline zone per chain and identify catalog-only retries."""
    _patch_ingestion(monkeypatch)

    class CatalogOnly(_Adapter):
        pass

    def entry(code):
        return ChainEntry(_Adapter, zones=lambda _: [code])

    monkeypatch.setattr(jobs, "RadarSuperAdapter", CatalogOnly)
    monkeypatch.setattr(jobs, "ADAPTERS", {code: entry(code) for code in errors_by_chain})
    calls = []

    def fake_ingest(adapter, zone, *, data_dir):
        calls.append((zone, isinstance(adapter, CatalogOnly)))
        return SimpleNamespace(
            run_id=1,
            chain_code=zone,
            zone_code=zone,
            status="failed",
            products_seen=0,
            prices_changed=0,
            errors=tuple({"url": url, "error": reason} for url, reason in errors_by_chain[zone]),
        )

    monkeypatch.setattr(jobs, "ingest_catalog", fake_ingest)
    jobs.ingest_catalogs()
    return calls


@pytest.mark.parametrize("reason", ["HTTP 401", "HTTP 403", "HTTP 429"])
def test_catalog_denial_cancels_the_second_pass_even_after_other_errors(monkeypatch, reason):
    calls = _failed_catalogs(
        monkeypatch,
        {
            "carrefour": [
                ("https://www.carrefour.es/offers", "HTTP 403; offers stop"),
                ("https://radarsuper.com/carrefour/c/first", "Read timeout"),
                ("https://radarsuper.com/carrefour/c/next", reason),
            ],
            "dia": [("/", "HTTP 500")],
        },
    )

    assert calls == [("carrefour", False), ("dia", False), ("dia", False)]


@pytest.mark.parametrize(
    "reason",
    ["HTTP 403; offers stop", "offers skipped: HTTP 429", "HTTP 401", "challenge; offers stop"],
)
def test_refused_offers_do_not_prevent_a_catalog_only_retry(monkeypatch, reason):
    calls = _failed_catalogs(
        monkeypatch,
        {
            "carrefour": [
                ("https://www.carrefour.es/offers", reason),
                ("https://radarsuper.com/carrefour", "Read timeout"),
            ],
        },
    )

    assert calls == [("carrefour", False), ("carrefour", True)]


def test_refused_aldi_offer_does_not_repeat_or_disable_its_separate_catalog(monkeypatch):
    _patch_ingestion(monkeypatch)
    modes = []

    def factory(*, delay, include_offers=True):
        modes.append(include_offers)
        return _Adapter(delay=delay)

    def ingest(adapter, zone, *, data_dir):
        return SimpleNamespace(
            run_id=1,
            chain_code="aldi",
            zone_code=zone,
            status="failed",
            products_seen=0,
            prices_changed=0,
            errors=(
                {"url": jobs.ALDI_OFFERS, "error": "HTTP 403"},
                {"url": "/", "error": "Read timeout"},
            ),
        )

    monkeypatch.setattr(jobs, "ADAPTERS", {"aldi": ChainEntry(factory, zones=lambda _: ["all"])})
    monkeypatch.setattr(jobs, "ingest_catalog", ingest)
    jobs.ingest_catalogs()
    assert modes == [True, False]


@pytest.mark.parametrize(
    ("reason", "attempts"),
    [("Delivery service HTTP 400", 1), ("Delivery service HTTP 503", 2), ("HTTP 403", 1)],
)
def test_eci_delivery_service_retries_only_transient_failures(monkeypatch, reason, attempts):
    path = "https://www.elcorteingles.es/api/food-firefly/set-delivery-cp/"
    calls = _failed_catalogs(monkeypatch, {"elcorteingles": [(path, reason)]})
    assert calls == [("elcorteingles", False)] * attempts


@pytest.mark.parametrize("code", [401, 403, 429])
def test_dia_postal_code_denial_is_not_retried(monkeypatch, code):
    reason = f"could not bind postal code 24001: HTTP {code}"
    calls = _failed_catalogs(monkeypatch, {"dia": [("24001", reason)]})
    assert calls == [("dia", False)]


def test_a_later_denial_cancels_an_earlier_retry_on_the_same_catalog_host(monkeypatch):
    calls = _failed_catalogs(
        monkeypatch,
        {
            "carrefour": [("https://radarsuper.com/carrefour", "Read timeout")],
            "alcampo": [("https://radarsuper.com/alcampo", "HTTP 429")],
        },
    )

    assert calls == [("carrefour", False), ("alcampo", False)]


@pytest.mark.parametrize("reason", ["HTTP 401", "HTTP 403", "HTTP 429"])
def test_denial_stops_other_chains_on_the_same_host_during_the_first_pass(monkeypatch, reason):
    calls = _failed_catalogs(
        monkeypatch,
        {
            "carrefour": [("https://radarsuper.com/carrefour", reason)],
            "alcampo": [],
            "dia": [("/", "HTTP 500")],
        },
    )
    assert calls == [("carrefour", False), ("dia", False), ("dia", False)]


@pytest.mark.parametrize(
    "reason",
    [
        "Initial navigation HTTP 401",
        "Initial navigation HTTP 403",
        "Initial navigation HTTP 429",
        "HTTP 403",
        "Delivery postcode 28224 differs from zone 24001",
        "Unverified delivery postcode for zone 24001",
    ],
)
def test_eci_denial_or_unverified_zone_is_logged_without_retry(monkeypatch, caplog, reason):
    _patch_ingestion(monkeypatch)
    entries = {"elcorteingles": ChainEntry(_Adapter, zones=lambda _: ["24001"])}
    monkeypatch.setattr(jobs, "ADAPTERS", entries)
    calls = []

    def fake_ingest(adapter, zone, *, data_dir):
        calls.append(zone)
        errors = [{"url": "/", "error": reason}]
        if reason == "HTTP 403":
            errors.insert(0, {"url": "/first", "error": "HTTP 500"})
        return SimpleNamespace(
            run_id=1,
            chain_code="elcorteingles",
            zone_code=zone,
            status="failed",
            products_seen=0,
            prices_changed=0,
            errors=tuple(errors),
        )

    monkeypatch.setattr(jobs, "ingest_catalog", fake_ingest)
    jobs.ingest_catalogs()
    assert calls == ["24001"]
    assert f"elcorteingles, zone 24001: {reason}; prices unchanged, no retry today" in caplog.text


def test_every_registered_chain_ingests_its_configured_zones(monkeypatch):
    calls = _patch_ingestion(monkeypatch, chains=("mercadona", "dia"))
    monkeypatch.setattr(jobs, "match_products", lambda: None)

    jobs.ingest_catalogs()

    assert calls == ["W1", "W2", "24001"]


def test_a_failing_chain_does_not_stop_the_next(monkeypatch):
    calls = _patch_ingestion(monkeypatch, chains=("mercadona", "dia"), failing=("W1", "W2"))
    monkeypatch.setattr(jobs, "match_products", lambda: None)

    jobs.ingest_catalogs()

    assert calls == ["W1", "W2", "24001", "W1", "W2"]


def test_a_chain_that_cannot_open_or_close_its_site_does_not_stop_the_next(monkeypatch):
    calls = _patch_ingestion(monkeypatch, chains=("mercadona", "dia"))
    matched = []
    monkeypatch.setattr(jobs, "match_products", lambda: matched.append(True))

    class Stuck(_Adapter):
        """A browser that has already gone away: closing it fails, but the crawl is stored."""

        def close(self) -> None:
            raise RuntimeError("Target closed")

    def broken(*, delay: float) -> _Adapter:
        raise RuntimeError("no browser")

    jobs.ADAPTERS["mercadona"] = ChainEntry(Stuck, zones=lambda s: ["W1"])
    jobs.ADAPTERS["gadis"] = ChainEntry(broken, zones=lambda s: ["G1"])
    jobs.ADAPTERS["lupa"] = ChainEntry(_Adapter, zones=lambda s: ["L1"])

    jobs.ingest_catalogs()

    assert calls == ["W1", "24001", "L1"]
    assert matched == [True]


def test_the_classifier_runs_once_after_every_chain_and_zone(monkeypatch):
    _patch_ingestion(monkeypatch, warehouses="W1, W2, W3", chains=("mercadona", "dia"))
    classified = []
    monkeypatch.setattr(jobs, "match_products", lambda: classified.append(True))

    jobs.ingest_catalogs()

    assert classified == [True]


def test_the_classifier_does_not_run_without_a_successful_ingestion(monkeypatch):
    _patch_ingestion(monkeypatch, failing=("W1", "W2"))
    classified = []
    monkeypatch.setattr(jobs, "match_products", lambda: classified.append(True))

    jobs.ingest_catalogs()

    assert classified == []


def test_a_classifier_error_is_logged_as_a_classification_error(monkeypatch, caplog):
    _patch_ingestion(monkeypatch)

    def fail() -> None:
        raise RuntimeError("classification boom")

    monkeypatch.setattr(jobs, "match_products", fail)
    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs.ingest_catalogs()

    messages = [record.getMessage() for record in caplog.records]
    assert "product classification failed" in messages
    assert not any(message.startswith("catalog ingestion failed") for message in messages)


def test_the_catalog_agent_runs_after_the_classifier(monkeypatch):
    _patch_ingestion(monkeypatch)
    calls = []
    monkeypatch.setattr(jobs, "_follow_merges_step", lambda: calls.append("follow"))
    monkeypatch.setattr(jobs, "match_products", lambda: calls.append("match"))
    monkeypatch.setattr(jobs, "_run_catalog_agent_step", lambda settings: calls.append("agent"))

    jobs.ingest_catalogs()

    assert calls == ["follow", "match", "agent"]


def test_without_matching_after_ingestion_new_products_wait_unmatched(monkeypatch):
    calls = _patch_ingestion(monkeypatch, match_after_ingest=False)
    steps = []
    monkeypatch.setattr(jobs, "_follow_merges_step", lambda: steps.append("follow"))
    monkeypatch.setattr(jobs, "match_products", lambda: steps.append("match"))
    monkeypatch.setattr(jobs, "_run_catalog_agent_step", lambda settings: steps.append("agent"))

    jobs.ingest_catalogs()

    assert calls == ["W1", "W2"]
    assert steps == ["follow"]


def test_the_daily_pipeline_runs_its_steps_in_order(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(jobs, "get_settings", lambda: Settings(_env_file=None, data_dir=tmp_path))
    monkeypatch.setattr(jobs, "ingest_catalogs", lambda: calls.append("ingest"))
    monkeypatch.setattr(jobs, "import_missing_stores", lambda: calls.append("stores"))
    monkeypatch.setattr(jobs, "refresh_catalog_views", lambda: calls.append("views"))
    monkeypatch.setattr(jobs, "forecast_offer_ends", lambda: calls.append("offers"))
    monkeypatch.setattr(jobs, "watch_prices", lambda: calls.append("watch"))
    monkeypatch.setattr(jobs, "refresh_bi", lambda: calls.append("bi"))
    monkeypatch.setattr(jobs, "copy_photos", lambda: calls.append("photos"))

    jobs.daily_pipeline()

    assert calls == ["stores", "ingest", "views", "offers", "watch", "bi", "photos"]


def test_photo_failures_are_visible_by_host_without_product_urls(monkeypatch, caplog, tmp_path):
    results = {"www.alimerkaonline.es": (2, 4), "froiz.com": (5, 0)}
    monkeypatch.setattr(jobs, "session_scope", nullcontext)
    monkeypatch.setattr(jobs, "shown_photos", lambda _: ["https://froiz.com/some-product.jpg"])
    monkeypatch.setattr(jobs, "get_settings", lambda: SimpleNamespace(photos_dir=tmp_path))
    monkeypatch.setattr(jobs, "warm", lambda store, urls: results)

    with caplog.at_level(logging.INFO, logger=jobs.log.name):
        jobs.copy_photos()

    assert caplog.messages == [
        "copy_photos: www.alimerkaonline.es: 2 copied, 4 failed",
        "copy_photos: 7 copied, 4 failed",
    ]
    assert caplog.records[0].levelno == logging.WARNING


def test_a_failed_ingestion_is_still_watched_and_refreshed(monkeypatch, caplog, tmp_path):
    calls = []
    monkeypatch.setattr(jobs, "get_settings", lambda: Settings(_env_file=None, data_dir=tmp_path))

    def fail() -> None:
        raise RuntimeError("ingestion boom")

    monkeypatch.setattr(jobs, "ingest_catalogs", fail)
    monkeypatch.setattr(jobs, "import_missing_stores", lambda: calls.append("stores"))
    monkeypatch.setattr(jobs, "refresh_catalog_views", lambda: calls.append("views"))
    monkeypatch.setattr(jobs, "forecast_offer_ends", lambda: calls.append("offers"))
    monkeypatch.setattr(jobs, "watch_prices", lambda: calls.append("watch"))
    monkeypatch.setattr(jobs, "refresh_bi", lambda: calls.append("bi"))
    monkeypatch.setattr(jobs, "copy_photos", lambda: calls.append("photos"))
    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs.daily_pipeline()

    assert calls == ["stores", "views", "offers", "watch", "bi", "photos"]
    assert any(r.getMessage().startswith("catalog ingestion step failed") for r in caplog.records)


def test_the_catalog_agent_does_not_run_without_a_successful_ingestion(monkeypatch):
    _patch_ingestion(monkeypatch, failing=("W1", "W2"))
    calls = []
    monkeypatch.setattr(jobs, "match_products", lambda: None)
    monkeypatch.setattr(jobs, "_run_catalog_agent_step", lambda settings: calls.append("agent"))

    jobs.ingest_catalogs()

    assert calls == []


def test_the_catalog_agent_step_embeds_and_runs(monkeypatch):
    settings = Settings(_env_file=None)
    provider = object()
    events = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: None)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: provider)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(
        jobs,
        "embed_missing_canonicals",
        lambda session, p: events.append(("canonicals", p)) or 1,
    )
    monkeypatch.setattr(
        jobs,
        "embed_missing_products",
        lambda session, p: events.append(("products", p)) or 2,
    )
    monkeypatch.setattr(
        jobs,
        "run_catalog_agent",
        lambda session: events.append(("agent", session)) or {"assigned": 0},
    )

    jobs._run_catalog_agent_step(settings)

    assert events[0] == ("canonicals", provider)
    assert events[1] == ("products", provider)
    assert events[2][0] == "agent"


class _SavepointSession:
    """Stands in for a session: counts the savepoints the centroid refresh opens."""

    def __init__(self) -> None:
        self.savepoints = 0

    def begin_nested(self):
        self.savepoints += 1
        return nullcontext()


def test_the_catalog_agent_step_refreshes_centroids_before_the_agent(monkeypatch):
    settings = Settings(_env_file=None)
    provider = SimpleNamespace(model="fake-embedding")
    events = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: None)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: provider)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(_SavepointSession()))
    monkeypatch.setattr(
        jobs, "embed_missing_canonicals", lambda session, p: events.append("canonicals") or 1
    )
    monkeypatch.setattr(
        jobs, "embed_missing_products", lambda session, p: events.append("products") or 2
    )
    monkeypatch.setattr(
        jobs,
        "refresh_centroids",
        lambda session, *, model: events.append(("centroids", model)) or 3,
    )
    monkeypatch.setattr(
        jobs, "run_catalog_agent", lambda session: events.append("agent") or {"assigned": 0}
    )

    jobs._run_catalog_agent_step(settings)

    assert [event if isinstance(event, str) else event[0] for event in events] == [
        "canonicals",
        "products",
        "centroids",
        "agent",
    ]
    assert events[2] == ("centroids", "fake-embedding")


def test_a_failed_centroid_refresh_does_not_stop_the_catalog_agent(monkeypatch, caplog):
    settings = Settings(_env_file=None)
    provider = SimpleNamespace(model="fake-embedding")
    events = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: None)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: provider)
    session = _SavepointSession()
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(jobs, "embed_missing_canonicals", lambda session, p: 0)
    monkeypatch.setattr(jobs, "embed_missing_products", lambda session, p: 0)

    def fail(session, *, model):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs, "refresh_centroids", fail)
    monkeypatch.setattr(
        jobs, "run_catalog_agent", lambda session: events.append("agent") or {"assigned": 0}
    )

    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs._run_catalog_agent_step(settings)

    assert events == ["agent"]
    assert session.savepoints == 1
    messages = [record.getMessage() for record in caplog.records]
    assert any("centroid refresh failed" in message for message in messages)


def test_the_catalog_agent_step_survives_a_provider_error(monkeypatch, caplog):
    settings = Settings(_env_file=None)

    def fail(settings):
        raise LLMError("EMBEDDING_PROVIDER=gemini needs GEMINI_API_KEY")

    monkeypatch.setattr(jobs, "embedding_provider_from_settings", fail)
    with caplog.at_level(logging.WARNING, logger=jobs.log.name):
        jobs._run_catalog_agent_step(settings)

    messages = [record.getMessage() for record in caplog.records]
    assert any(message.startswith("catalog agent step skipped") for message in messages)


def test_the_catalog_agent_classifies_attributes_before_the_agent(monkeypatch):
    settings = Settings(_env_file=None)
    provider = SimpleNamespace(name="fake", model="fake")
    events = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: provider)
    monkeypatch.setattr(
        jobs,
        "classify_variant_tokens",
        lambda session, p, **kwargs: events.append(("classify", p)),
    )
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: provider)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(jobs, "load_auto_tau", lambda session: 0.85)
    monkeypatch.setattr(
        jobs,
        "embed_missing_canonicals",
        lambda session, p: events.append(("canonicals", p)) or 1,
    )
    monkeypatch.setattr(
        jobs,
        "embed_missing_products",
        lambda session, p: events.append(("products", p)) or 2,
    )
    monkeypatch.setattr(
        jobs,
        "run_catalog_agent",
        lambda session, policy=None: events.append(("agent", session)) or {"assigned": 0},
    )

    jobs._run_catalog_agent_step(settings)

    assert events[0] == ("classify", provider)
    assert events[-1][0] == "agent"


def test_the_catalog_agent_uses_a_gated_policy_with_a_provider(monkeypatch):
    settings = Settings(_env_file=None)
    provider = SimpleNamespace(name="fake", model="fake")
    policies = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: provider)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: provider)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(jobs, "_classify_new_attributes", lambda s: None)
    monkeypatch.setattr(jobs, "embed_missing_canonicals", lambda session, p: 0)
    monkeypatch.setattr(jobs, "embed_missing_products", lambda session, p: 0)
    monkeypatch.setattr(jobs, "refresh_centroids", lambda session, *, model: 0)
    monkeypatch.setattr(jobs, "load_auto_tau", lambda session: 0.91)
    monkeypatch.setattr(
        jobs,
        "run_catalog_agent",
        lambda session, policy=None: policies.append(policy) or {"assigned": 0},
    )

    jobs._run_catalog_agent_step(settings)

    assert len(policies) == 1
    assert isinstance(policies[0], GatedCatalogPolicy)
    assert policies[0].tau == 0.91
    assert isinstance(policies[0].inner, LLMVerifiedCatalogPolicy)


def test_the_catalog_agent_does_not_pass_a_policy_without_a_provider(monkeypatch):
    settings = Settings(_env_file=None)
    saw_policy = []
    monkeypatch.setattr(jobs, "provider_from_settings", lambda s: None)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: object())
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(jobs, "_classify_new_attributes", lambda s: None)
    monkeypatch.setattr(jobs, "embed_missing_canonicals", lambda session, p: 0)
    monkeypatch.setattr(jobs, "embed_missing_products", lambda session, p: 0)
    monkeypatch.setattr(jobs, "refresh_centroids", lambda session, *, model: 0)
    monkeypatch.setattr(
        jobs,
        "run_catalog_agent",
        lambda session, policy=None: saw_policy.append(policy) or {"assigned": 0},
    )

    jobs._run_catalog_agent_step(settings)

    assert saw_policy == [None]


def test_attribute_classification_failure_does_not_stop_the_agent(monkeypatch, caplog):
    settings = Settings(_env_file=None)
    events = []

    def fail(settings):
        raise LLMError("no provider")

    monkeypatch.setattr(jobs, "provider_from_settings", fail)
    monkeypatch.setattr(jobs, "embedding_provider_from_settings", lambda s: object())
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))
    monkeypatch.setattr(jobs, "embed_missing_canonicals", lambda session, p: 1)
    monkeypatch.setattr(jobs, "embed_missing_products", lambda session, p: 2)
    monkeypatch.setattr(
        jobs, "run_catalog_agent", lambda session: events.append("agent") or {"assigned": 0}
    )

    with caplog.at_level(logging.WARNING, logger=jobs.log.name):
        jobs._run_catalog_agent_step(settings)

    assert events == ["agent"]
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        message.startswith("variant attribute classification skipped") for message in messages
    )


def test_a_failing_facets_refresh_keeps_the_ordinary_verdicts(monkeypatch, caplog):
    committed = []

    @contextmanager
    def scope():
        session = object()
        yield session
        committed.append(session)

    ordinary_sessions = []

    def refresh_ordinary(session):
        ordinary_sessions.append(session)
        return SimpleNamespace(message=lambda: "canonical ordinary: 3")

    def fail_facets(session):
        raise RuntimeError("facets boom")

    monkeypatch.setattr(jobs, "session_scope", scope)
    monkeypatch.setattr(jobs, "refresh_canonical_ordinary", refresh_ordinary)
    monkeypatch.setattr(jobs, "refresh_canonical_facets", fail_facets)

    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs.refresh_catalog_views()

    # The first transaction committed before the second one failed.
    assert committed == ordinary_sessions
    messages = [record.getMessage() for record in caplog.records]
    assert any("characteristic values failed" in message for message in messages)


def test_the_watcher_job_runs_the_agent_with_the_settings(monkeypatch):
    settings = Settings(_env_file=None)
    session = object()
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(session))
    calls = []

    def fake_run(scope, *, settings=None):
        calls.append((scope, settings))
        return {"observations": 2, "written": 1, "refreshed": 0, "resolved": 0}

    monkeypatch.setattr(jobs, "run_watcher_agent", fake_run)

    jobs.watch_prices()

    assert calls == [(session, settings)]


def test_the_watcher_job_swallows_errors(monkeypatch, caplog):
    monkeypatch.setattr(jobs, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(jobs, "session_scope", lambda: nullcontext(object()))

    def fail(scope, *, settings=None):
        raise RuntimeError("provider down")

    monkeypatch.setattr(jobs, "run_watcher_agent", fail)
    with caplog.at_level(logging.ERROR, logger=jobs.log.name):
        jobs.watch_prices()

    messages = [record.getMessage() for record in caplog.records]
    assert any(message.startswith("watch_prices failed") for message in messages)
