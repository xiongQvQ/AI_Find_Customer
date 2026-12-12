"""Application settings managed via pydantic-settings."""

import os
import platform
import sys
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


_BACKEND_ROOT = Path(__file__).resolve().parent.parent


def _app_data_dir() -> Path | None:
    """Return the user's writable app-data directory when running packaged.

    Returns None in dev mode so callers fall back to relative paths.
    """
    if not getattr(sys, "frozen", False):
        return None
    system = platform.system()
    if system == "Windows":
        base = Path(os.environ.get("APPDATA", str(Path.home())))
    elif system == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    app_dir = base / "AIHunter"
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def _resolve_env_file() -> str:
    """Return the .env path to use.

    - Packaged (PyInstaller frozen binary): user app-data dir so the file
      survives app updates and is writable by the user.
    - Dev / bare Python: local .env next to the current working directory.
    """
    d = _app_data_dir()
    if d is not None:
        return str(d / ".env")
    return str(_BACKEND_ROOT / ".env")


def _resolve_dir(relative: str) -> str:
    """Resolve a writable directory path (created if missing in packaged mode)."""
    d = _app_data_dir()
    if d is not None:
        resolved = d / relative
        resolved.mkdir(parents=True, exist_ok=True)
        return str(resolved)
    resolved = _BACKEND_ROOT / relative
    resolved.mkdir(parents=True, exist_ok=True)
    return str(resolved)


def _resolve_file(relative: str) -> str:
    """Resolve a writable file path (parent dir created if missing in packaged mode)."""
    d = _app_data_dir()
    if d is not None:
        resolved = d / relative
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return str(resolved)
    resolved = _BACKEND_ROOT / relative
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return str(resolved)


class Settings(BaseSettings):
    """AI Hunter configuration — loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        protected_namespaces=("model_",),
    )

    # --- LLM (litellm model format: "provider/model") ---
    # Active model — uses litellm naming, e.g.:
    #   "gpt-4o"                        (OpenAI)
    #   "anthropic/claude-3-5-sonnet-20241022"  (Anthropic)
    #   "openrouter/google/gemini-pro"  (OpenRouter)
    #   "groq/llama-3.3-70b-versatile"  (Groq)
    #   "zai/glm-4.7"                   (GLM / 智谱 Z.AI)
    #   "moonshot/moonshot-v1-128k"      (Kimi / Moonshot)
    #   "minimax/MiniMax-Text-01"        (MiniMax)
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.3
    llm_max_tokens: int = 4096
    llm_requests_per_minute: int = 0

    # Reasoning model — used for ReAct agent decision-making (stronger reasoning)
    #   e.g. "gpt-4o", "anthropic/claude-3-5-sonnet-20241022", "openrouter/deepseek/deepseek-r1"
    reasoning_model: str = "gpt-4o"
    reasoning_temperature: float = 0.2
    reasoning_max_tokens: int = 4096
    reasoning_requests_per_minute: int = 0

    # --- LLM Provider API Keys ---
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    openrouter_api_key: str = ""
    groq_api_key: str = ""
    zai_api_key: str = ""         # GLM / 智谱 Z.AI
    moonshot_api_key: str = ""    # Kimi / Moonshot AI
    minimax_api_key: str = ""
    minimax_api_base: str = "https://api.minimax.io/v1"
    email_openai_api_key: str = ""
    email_anthropic_api_key: str = ""
    email_openrouter_api_key: str = ""
    email_groq_api_key: str = ""
    email_zai_api_key: str = ""
    email_moonshot_api_key: str = ""
    email_minimax_api_key: str = ""

    # --- Search ---
    serper_api_key: str = ""
    tavily_api_key: str = ""      # supports multiple keys: "key1,key2"
    youcom_api_key: str = ""       # supports multiple keys: "key1,key2"
    jina_api_key: str = ""
    brave_api_key: str = ""       # https://brave.com/search/api — free 2,000 q/mo
    exa_api_key: str = ""         # https://dashboard.exa.ai — 0 free credits/mo; multi-key: "key1,key2"
    firecrawl_api_key: str = ""   # https://firecrawl.dev — 1,000 credits/mo per account; multi-key: "key1,key2"
    youcom_api_key: str = ""      # https://you.com — You.com search API

    # --- Treg (https://treg.to) — one token, 4000+ routed provider tools ---
    treg_api_key: str = ""                    # team token; empty = disabled (legacy MX-only checks)
    treg_base_url: str = "https://treg.to"
    treg_email_verify_max_cost: float = 0.01  # USD ceiling per routed verify call
    # Amount RESERVED from the hunt's email pool per verify call.
    # `treg.people.email.verify` measured $0.000000 on every live call
    # (2026-11-29), so reserving the $0.01 worst case falsely exhausted the
    # pool and discarded four valid addresses. The ceiling above still
    # bounds a single call; this is the spend estimate.
    treg_email_verify_reserve_cost: float = 0.0
    treg_email_verify_strict: bool = False    # True: only "valid" is deliverable; False: keep catch-all/unknown, drop "invalid"
    treg_web_search_max_cost: float = 0.01    # USD ceiling per routed web-search call
    treg_web_search_fallback: bool = True     # route empty-keyword web queries through treg when local channels come up dry
    treg_people_search_max_cost: float = 0.02 # USD ceiling per routed people-search call
    treg_people_search_limit: int = 5         # rows per people-search call — THE price dial (most providers bill per row)

    # --- Free-source discovery (tools/free_discovery.py) ------------------
    # Free-only discovery. Sources are priced and routed cheapest-first:
    #   $0.000000  tomba.companies.emails.count, hunter.x.domain-finder,
    #               companyenrich.companies.autocomplete
    #   $0.000178  tomba.companies.search.reveal  (structured company search)
    #   $0.000150  DDG SERP, Google Maps SERP
    #   $0.000250  crawl4ai.web.scrape (page -> markdown)
    #   $0.008900  tomba.companies.emails.list (real addresses, last resort)
    # There is NO fallback to a paid provider and NO fallback to
    # BetterContact (BC). If the free sources are dry the hunt returns empty.
    free_discovery_enabled: bool = True
    free_discovery_max_cost_per_hunt: float = 0.05   # hard USD ceiling per hunt
    free_discovery_max_cost_per_call: float = 0.003  # USD ceiling per routed call
    free_discovery_http_timeout: float = 120.0        # Maps/crawl endpoints take 35-60s
    free_discovery_email_max_cost: float = 0.03       # ceiling for e-mail resolution only
    free_discovery_email_max_cost_per_call: float = 0.01
    free_discovery_email_site_probes: int = 25         # website scrapes per keyword ($0.00025 each)
    free_discovery_email_registry_max: int = 3         # max $0.0089 registry calls per hunt
    free_discovery_email_concurrency: int = 6         # parallel site scrapes
    free_discovery_email_probe_without_triage: bool = True
    free_discovery_limit: int = 25                    # max candidates per keyword
    free_discovery_use_companies: bool = True         # tomba structured search
    free_discovery_use_serp: bool = True              # vendor websites via DDG
    free_discovery_use_maps: bool = True              # local business / yellow pages
    free_discovery_use_directories: bool = True       # Kompass / ThomasNet / Europages
    free_discovery_use_exhibitors: bool = True        # trade-show rosters
    free_discovery_use_customs: bool = True           # Volza trade records

    # Product keyword matrix — the electrolysis foot-bath (the water changes
    # colour). "foot spa" alone is deliberately absent: it surfaces beauty
    # salons and pedicure clinics, not equipment buyers.
    #
    # These are DEFAULTS ONLY. The live keywords are the ones carried by
    # the hunt request (``product_keywords``) — change the product, change
    # the keyword, and the free-discovery layer re-derives every query
    # fragment from it. Nothing in tools/free_discovery.py hardcodes this
    # product.
    free_discovery_keywords: list[str] = [
        "ionic cleanse foot bath",
        "ion cleanse machine",
        "detox foot spa machine",
        "detox footspa",
        "foot detox machine",
        "ionic foot bath machine",
        "electrolysis foot bath",
    ]
    # When true, a hunt that carries no explicit keyword falls back to the
    # default matrix above. When false, such a hunt simply finds nothing
    # from the free layer (the paid channels still run).
    free_discovery_use_default_keywords: bool = True

    # --- Email ---
    email_provider_type: str = "smtp"
    email_from_name: str = "B2Binsights"
    email_from_address: str = ""
    email_reply_to: str = ""
    email_smtp_host: str = ""
    email_smtp_port: int = 587
    email_smtp_username: str = ""
    email_smtp_password: str = ""
    email_smtp_last_test_at: str = ""
    email_imap_host: str = ""
    email_imap_port: int = 993
    email_imap_username: str = ""
    email_imap_password: str = ""
    email_imap_last_test_at: str = ""
    email_use_tls: bool = True
    email_sequence_enabled: bool = False
    email_auto_send_enabled: bool = False
    email_step1_delay_days: int = 0
    email_step2_delay_days: int = 3
    email_step3_delay_days: int = 3
    email_business_hours_start: str = "09:00"
    email_business_hours_end: str = "18:00"
    email_weekdays_only: bool = True
    email_timezone: str = "Asia/Shanghai"
    email_daily_send_limit: int = 50
    email_hourly_send_limit: int = 10
    email_language_mode: str = "auto_by_region"
    email_default_language: str = "en"
    email_fallback_language: str = "en"
    email_tone: str = "professional"
    email_signature_block: str = ""
    email_llm_model: str = ""
    email_reasoning_model: str = ""
    email_llm_requests_per_minute: int = 0
    email_reasoning_requests_per_minute: int = 0
    email_min_fit_score_to_send: float = 0.6
    email_min_contactability_score_to_send: float = 0.45
    email_allow_inferred_target: bool = True
    email_allow_generic_company_email: bool = False
    email_require_approval_before_send: bool = True
    email_reply_detection_enabled: bool = False
    email_reply_check_interval_seconds: int = 180
    email_template_max_send_count: int = 100
    email_template_underperforming_min_assigned: int = 10
    email_template_underperforming_min_reply_rate: float = 1.0
    email_review_min_score: int = 75
    email_review_max_blocking_issues: int = 0
    email_validation_max_revisions: int = 2
    email_review_auto_fix_rounds: int = 2

    # --- Inbound reply auto-response ---
    email_reply_auto_response_enabled: bool = False
    email_reply_auto_response_min_confidence: float = 0.6
    email_reply_auto_response_daily_limit: int = 10
    # Only reply to inbound mail received AFTER this timestamp. Set it when
    # enabling auto-response so that historical reply events (self-tests,
    # already-handled enquiries) are never answered retroactively.
    # Empty means "no baseline" — every unanswered reply event qualifies,
    # which is only safe while the feature is off.
    email_reply_auto_response_since: str = ""

    # --- Meeting booking link (embedded in replies when the customer asks) ---
    email_booking_enabled: bool = False
    email_booking_url: str = ""
    email_booking_provider: str = "calcom"
    email_booking_label: str = "book a 30-minute call"
    email_booking_duration_minutes: int = 30
    # Poll Cal.com for bookings and mirror them into Twenty. Polling is used
    # instead of a webhook because this host has no public ingress, so
    # Cal.com could never reach a callback URL here.
    email_booking_sync_enabled: bool = False
    email_booking_sync_interval_seconds: int = 300

    # --- Langfuse (observability) ---
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "http://localhost:3000"
    langfuse_enabled: bool = False

    # --- Hunt defaults ---
    default_target_lead_count: int = 200
    default_max_rounds: int = 10
    default_keywords_per_round: int = 8
    min_new_leads_threshold: int = 5  # stop if fewer new leads per round

    # --- Concurrency ---
    search_concurrency: int = 10  # max concurrent Serper API calls
    scrape_concurrency: int = 5   # max concurrent Jina Reader calls
    email_gen_concurrency: int = 3  # max concurrent LLM calls for email generation
    react_max_iterations: int = 5   # max ReAct loop iterations per URL

    # --- API ---
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]
    api_access_token: str = ""
    settings_api_enabled: bool = True

    # --- Database (checkpointer) ---
    # In packaged mode, redirected to ~/Library/Application Support/AIHunter/
    checkpoint_db_path: str = _resolve_file("hunt_sessions.db")
    email_db_path: str = _resolve_file("email_automation.db")
    automation_queue_db_path: str = _resolve_file("automation_queue.db")
    template_seed_cache_path: str = _resolve_file("template_seed_cache.json")
    automation_feishu_webhook_url: str = ""
    automation_summary_enabled: bool = False
    automation_summary_interval_seconds: int = 7200
    automation_alerts_enabled: bool = False
    automation_alert_interval_seconds: int = 1800
    automation_alert_backlog_threshold: int = 20
    automation_alert_failed_messages_threshold: int = 10
    automation_event_notifications_enabled: bool = True
    automation_discovery_batch_size: int = 5
    automation_send_batch_size: int = 10
    automation_event_flush_interval_seconds: int = 600
    automation_embedded_consumer_enabled: bool = True
    automation_template_seed_prewarm_enabled: bool = True
    automation_consumer_poll_seconds: int = 5
    automation_consumer_retry_delay_seconds: int = 120
    automation_consumer_status_poll_seconds: int = 15
    automation_consumer_request_timeout_seconds: int = 60
    automation_consumer_auto_start_campaign: bool = True

    # --- FactSales outbound integration ---
    # Empty webhook URL disables the publisher. The token must match
    # FACTSALES_HUNT_INTERNAL_TOKEN in the FactSales deployment.
    factsales_hunt_webhook_url: str = ""
    factsales_hunt_internal_token: str = ""
    factsales_tenant_id: str = ""
    factsales_hunt_source_scope: str = "ai-hunter"

    # --- Hunt persistence ---
    hunts_dir: str = _resolve_dir("data/hunts")  # directory for JSON hunt files

    # --- File upload ---
    upload_dir: str = _resolve_dir("uploads")
    max_upload_size_mb: int = 50


@lru_cache
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
