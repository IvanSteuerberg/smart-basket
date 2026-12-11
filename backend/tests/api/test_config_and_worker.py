from datetime import datetime
from zoneinfo import ZoneInfo

from smart_basket.config import Settings
from smart_basket.worker import jobs
from smart_basket.worker.__main__ import build_scheduler


def test_settings_from_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:5432/d")
    monkeypatch.setenv("LLM_PROVIDER", "none")
    settings = Settings(_env_file=None)
    assert settings.database_url.endswith("@h:5432/d")
    assert settings.llm_provider == "none"
    assert Settings(_env_file=None).ollama_url  # has a default


def test_ollama_default_is_the_host_from_docker(monkeypatch):
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    assert Settings(_env_file=None).ollama_url == "http://host.docker.internal:11434"


def test_worker_schedules_the_placeholder_jobs():
    ids = {job.id for job in build_scheduler().get_jobs()}
    assert ids == {
        "daily_pipeline",
        "end_offers",
        "ensure_price_history_partitions",
        "import_stores",
    }


def test_a_worker_started_after_a_missed_night_runs_the_pipeline_at_once():
    jobs_now = {job.id: job for job in build_scheduler(catch_up=True).get_jobs()}
    jobs_later = {job.id: job for job in build_scheduler().get_jobs()}

    # A job added before the scheduler starts has a first run only when it is given one.
    assert getattr(jobs_now["daily_pipeline"], "next_run_time", None) is not None
    assert getattr(jobs_now["end_offers"], "next_run_time", None) is not None
    assert getattr(jobs_later["daily_pipeline"], "next_run_time", None) is None
    scheduler = build_scheduler()
    assert scheduler._job_defaults["misfire_grace_time"] >= 6 * 3600


def test_the_pipeline_is_missed_until_it_finishes_after_its_time(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    madrid = ZoneInfo("Europe/Madrid")
    morning = datetime(2026, 12, 11, 14, 0, tzinfo=madrid)
    night = datetime(2026, 12, 11, 4, 0, tzinfo=madrid)

    assert jobs.pipeline_missed(morning, settings)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / jobs.PIPELINE_DONE).write_text(
        datetime(2026, 12, 10, 8, 0, tzinfo=madrid).isoformat()
    )
    assert jobs.pipeline_missed(morning, settings)
    assert not jobs.pipeline_missed(night, settings)
    (tmp_path / "state" / jobs.PIPELINE_DONE).write_text(
        datetime(2026, 12, 11, 8, 0, tzinfo=madrid).isoformat()
    )
    assert not jobs.pipeline_missed(morning, settings)
