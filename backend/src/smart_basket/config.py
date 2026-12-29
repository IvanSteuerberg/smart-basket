"""Application settings, read from environment variables (and an optional `.env` file)."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field maps to an upper-case environment variable."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://smart_basket:smart_basket@localhost:5432/smart_basket",
        description="SQLAlchemy URL of the application database.",
    )
    log_level: str = "INFO"
    timezone: str = "Europe/Madrid"

    llm_provider: Literal["ollama", "gemini", "deepseek", "anthropic", "openai", "none"] = "ollama"
    ollama_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen3.5:0.8b"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    #: Optional Gemini thinking budget ("minimal", "low", "medium", "high") and output cap.
    #: `None` means the request keeps its current shape (both keys omitted).
    gemini_thinking_level: str | None = None
    gemini_max_output_tokens: int | None = None
    openai_api_key: str | None = Field(default=None, repr=False)
    openai_model: str = "gpt-6.1-terra"
    openai_budget_usd: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    openai_effort: Literal["none", "low", "medium", "high"] = "none"
    deepseek_api_key: str | None = None
    deepseek_model: str = "deepseek-flash"
    #: Claude through the Anthropic API: thinking disabled, effort `low` unless set.
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_effort: Literal["low", "medium", "high"] = "low"
    #: Offers read from the official flyers of the chains whose shops serve none (Carrefour,
    #: Alcampo): a vision model reads each page and matches its offers to the products.
    flyer_reader_enabled: bool = False
    flyer_chains: str = "carrefour,alcampo"
    #: A published general ECI edition. Expired issues are never shown.
    eci_flyer_url: str = ""
    flyer_province: str = "leon"
    flyer_model: str = "claude-haiku-5-5"
    flyer_read_effort: Literal["low", "medium", "high"] = "low"
    flyer_match_effort: Literal["low", "medium", "high"] = "high"
    #: Which stores a flyer is for is read from its small print once per flyer, by a
    #: stronger model: a town missed there loses every offer of the flyer.
    flyer_scope_model: str = "claude-opus-5-5"
    flyer_scope_effort: Literal["low", "medium", "high"] = "high"
    #: Chains whose card offers are always saved as balance, never taken off at the till:
    #: Alcampo's flyers define «Promoción Club Alcampo: acumula en tu tarjeta el descuento sobre
    #: el precio en tienda», but only some of them print it (Pasamanos does not).
    flyer_card_balance_chains: str = "alcampo"
    flyer_workers: int = 4
    #: The way new products enter the curated catalog (decision 0034): a crawl's products and
    #: the flyer items no chain sells online, placed by a model with code guards; what the
    #: guards stop goes to the stronger model.
    catalog_entry_enabled: bool = False
    #: Export the daily questions for supervised review. Takes precedence over live entry.
    catalog_entry_queue_only: bool = False
    catalog_entry_model: str = "claude-haiku-5-5"
    catalog_entry_escalation_model: str = "claude-opus-5-5"
    catalog_entry_effort: Literal["low", "medium", "high"] = "high"
    catalog_entry_workers: int = 8
    #: Limit paid daily classifications per run. Offline review still sees every pending item.
    catalog_entry_limit: int | None = Field(default=None, gt=0)
    #: A folder of saved answers (`answers.jsonl`) the entry agent answers from instead of the API,
    #: writing the questions it lacks to its `pending.jsonl`: batch work on the subscription.
    catalog_entry_answers: Path | None = None
    llm_timeout_seconds: float = 30.0
    #: The reader of the shelves (decision 0042): a model marks, for each line, which products
    #: on sale are what it asks for. Off, or when the model cannot be asked, the rules choose.
    line_reader: bool = False
    line_reader_effort: Literal["low", "medium", "high"] = "low"
    #: How long a plan waits for the lines still being judged; what is not ready is bought by the
    #: rules. Half take under nine seconds and the slowest seen in the app eighteen.
    line_reader_wait_seconds: float = 30.0

    #: Recommender agent (ADR 0022): `default` is the deterministic degradation mode.
    agent_policy: str = "default"
    agent_model: str | None = None
    agent_low_confidence_threshold: float | None = 0.6
    agent_max_steps: int = 6
    agent_time_budget_ms: int = 30_000
    agent_fewshot: bool = False

    #: Price watcher agent (ADR 0022, iteration 19). Thresholds are ratios or percentages,
    #: never money; `watcher_policy = "default"` is the deterministic degradation mode.
    watcher_policy: str = "default"
    watcher_model: str | None = None
    watcher_low_confidence_threshold: float = 0.65
    watcher_fewshot: bool = False
    watcher_max_observations: int = 200
    watcher_price_spike_pct: float = 40.0
    watcher_price_drop_pct: float = 40.0
    watcher_unit_outlier_high: float = 3.5
    watcher_unit_outlier_low: float = 0.25
    watcher_shrinkflation_min_drop_pct: float = 5.0
    watcher_promo_max_discount_pct: float = 75.0
    watcher_ingest_drop_pct: float = 15.0
    watcher_ingest_stale_hours: int = 48
    #: Corroboration: a jump counts as moved in a peer chain when the same canonical product
    #: changed in the same direction by at least this much within the window.
    watcher_peer_window_days: int = 7
    watcher_peer_move_pct: float = 10.0

    #: Embeddings for public catalog text (ADR 0022).
    embedding_provider: str = "gemini"
    embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = 768
    #: OpenCode Go key for EMBEDDING_PROVIDER=opencode_go (decision 0026, plan I20 §3.8).
    opencode_go_key: str | None = None

    valhalla_url: str = "http://routing:8002"
    routing_timeout_seconds: float = 10.0

    overpass_url: str = "https://overpass-api.de/api/interpreter"
    stores_bbox: str = "42.56,-5.62,42.63,-5.52"
    nominatim_url: str = "https://nominatim.openstreetmap.org/search"
    #: Stores looked at per recommendation (the nearest of each chain and price zone), and how
    #: far the shopper is willing to go.
    candidate_stores: int = 16
    walk_radius_m: int = 3000
    car_radius_m: int = 20000

    data_dir: Path = Path("data")
    #: Fill the catalog caches when the API starts, before the first shopper asks.
    warm_catalog: bool = False
    #: The small copies of the product photos, which the web server also reads.
    photos_dir: Path = Path("data/photos")
    match_decisions_file: Path | None = None
    #: Classify the new products after the daily ingestion. Turned off, prices and offers still
    #: refresh and the new products wait unmatched, which keeps a curated catalog from gaining
    #: rule-made duplicates until new products have an entry path into it (Iteration 21).
    match_after_ingest: bool = True
    mercadona_warehouses: str = "3683"
    dia_zones: str = "24001"
    gadis_zones: str = "24001"
    alimerka_zones: str = "24001"
    lupa_zones: str = "24001"
    froiz_zones: str = "24001"
    elcorteingles_zones: str = "24001"
    #: Dedicated Chromium storage, mounted only in the worker, outside shared ingestion data.
    eci_guest_profile_root: Path | None = None
    aldi_zones: str = "all"
    lidl_zones: str = "all"
    eleclerc_zones: str = "all"
    carrefour_zones: str = "0000GV"
    alcampo_zones: str = "24003"
    ingest_delay_seconds: float = 1.5
    #: Concurrent catalog hosts. Each host's zones share a single serial queue.
    ingest_parallel_sources: int = Field(default=3, ge=1, le=3)

    @field_validator("gemini_thinking_level", "gemini_max_output_tokens", mode="before")
    @classmethod
    def _blank_option_as_none(cls, v: Any) -> Any:
        """An empty environment variable (compose always sets it) means "not configured"."""
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("match_decisions_file", "catalog_entry_answers", mode="before")
    @classmethod
    def _empty_as_none(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return Path(v) if isinstance(v, str) else v

    def resolve_match_decisions_file(self) -> Path | None:
        """Resolve `match_decisions_file` and enforce that it stays within `data_dir`."""
        if self.match_decisions_file is None:
            return None
        data_root = self.data_dir.resolve()
        candidate = self.match_decisions_file
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved_cwd = candidate.resolve()
            resolved_data = (data_root / candidate).resolve()
            if resolved_cwd.is_relative_to(data_root):
                resolved = resolved_cwd
            elif resolved_data.is_relative_to(data_root):
                resolved = resolved_data
            else:
                resolved = resolved_cwd

        if not resolved.is_relative_to(data_root):
            raise ValueError(
                f"MATCH_DECISIONS_FILE ({self.match_decisions_file}) must be inside "
                f"DATA_DIR ({self.data_dir})"
            )
        return resolved

    @property
    def mercadona_warehouse_codes(self) -> list[str]:
        """The configured warehouse codes, without blanks left by the comma list."""
        return [code.strip() for code in self.mercadona_warehouses.split(",") if code.strip()]

    @property
    def dia_zone_codes(self) -> list[str]:
        """The configured Dia postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.dia_zones.split(",") if code.strip()]

    @property
    def gadis_zone_codes(self) -> list[str]:
        """The configured Gadis postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.gadis_zones.split(",") if code.strip()]

    @property
    def alimerka_zone_codes(self) -> list[str]:
        """The configured Alimerka postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.alimerka_zones.split(",") if code.strip()]

    @property
    def lupa_zone_codes(self) -> list[str]:
        """The configured Lupa postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.lupa_zones.split(",") if code.strip()]

    @property
    def froiz_zone_codes(self) -> list[str]:
        """The configured Froiz postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.froiz_zones.split(",") if code.strip()]

    @property
    def elcorteingles_zone_codes(self) -> list[str]:
        """The configured El Corte Inglés postal codes, without blanks left by the comma list."""
        return [code.strip() for code in self.elcorteingles_zones.split(",") if code.strip()]

    @property
    def aldi_zone_codes(self) -> list[str]:
        """The configured Aldi zone codes, without blanks left by the comma list."""
        return [code.strip() for code in self.aldi_zones.split(",") if code.strip()]

    @property
    def lidl_zone_codes(self) -> list[str]:
        """The configured Lidl zone codes, without blanks left by the comma list."""
        return [code.strip() for code in self.lidl_zones.split(",") if code.strip()]

    @property
    def eleclerc_zone_codes(self) -> list[str]:
        """The configured E.Leclerc zone codes, without blanks left by the comma list."""
        return [code.strip() for code in self.eleclerc_zones.split(",") if code.strip()]

    @property
    def carrefour_zone_codes(self) -> list[str]:
        """The configured Carrefour zone codes, without blanks left by the comma list."""
        return [code.strip() for code in self.carrefour_zones.split(",") if code.strip()]

    @property
    def alcampo_zone_codes(self) -> list[str]:
        """The configured Alcampo zone codes, without blanks left by the comma list."""
        return [code.strip() for code in self.alcampo_zones.split(",") if code.strip()]


@lru_cache
def get_settings() -> Settings:
    """Settings singleton; tests can call `get_settings.cache_clear()` after changing the env."""
    return Settings()
