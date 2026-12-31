"""Environment configuration for the brain service.

Every variable read here is listed in plan_oracle_company_map.md §12.
Model identifiers are never default values in code; they arrive through
the environment only.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Inside brain_import_dir, the volume that survives a release (#2314).
ENTITY_VECTOR_DIR = ".entity-vectors"


# These jobs build or maintain the legacy extracted map.
FROZEN_GRAPHRAG_JOB_KINDS = (
    "classify_extract",
    "relations",
    "resolve",
    "project",
    "communities",
    "contradictions",
    "process_pass",
    "function_assign",
    "decisions",
    "structured_backfill",
    "relation_quality",
    "recommend",
)


class Settings(BaseSettings):
    """One settings object per process, filled from the environment."""

    # Compose passes unset variables as empty strings; treat them as unset.
    # Ignore legacy removed env vars (e.g. ScaleDown) during rolling deploys.
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore")

    database_url: str | None = None
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    brain_storage_backend: Literal["supabase", "spaces"] = "supabase"
    spaces_endpoint: str | None = None
    spaces_region: str = "nyc3"
    spaces_bucket: str | None = None
    spaces_access_key_id: str | None = None
    spaces_secret_access_key: str | None = None
    brain_run_mode: Literal["all", "api", "worker"] = "all"
    shared_ai_database_url: str | None = None
    ai_key_encryption_secret: str | None = None
    falkordb_url: str = "redis://localhost:6379"
    openrouter_api_key: str | None = None
    # Dollars per New York day for Meta's Muse models through OpenRouter, which
    # stand in while Meta refuses our account (Q135). Twice the waiting jobs' cost.
    brain_muse_openrouter_daily_stop_usd: float = 36.0
    # The last dollars of that stop, kept for new messages and answers: queued jobs
    # of old work that ask Muse wait once only this much is left (#520).
    brain_muse_openrouter_reserve_usd: float = Field(default=6.0, ge=0)
    # Dollars per New York day for all AI together, whichever account pays. From
    # here on old work waits for midnight; new messages and people's questions
    # never do. Empty: no limit (#520; the amount is the owner's, Q202).
    brain_old_work_daily_limit_usd: float | None = Field(default=None, ge=0)
    # What the OpenRouter key itself may still spend today, by the provider's own
    # number: below the first, work on what is already read waits; below the
    # second, reading new messages does too, so that a question can always be
    # answered (#1922).
    brain_openrouter_key_backlog_usd: float = Field(default=15.0, ge=0)
    brain_openrouter_key_answers_usd: float = Field(default=5.0, ge=0)
    # Straitly AI gateway key for non-OpenAI, non-Anthropic models
    # (GLM, DeepSeek, Qwen, Gemini, etc.). BRAIN_STRAITLY_API_KEY overrides
    # STRAITLY_API_KEY when set.
    straitly_api_key: str | None = None
    brain_straitly_api_key: str | None = None
    # Direct OpenAI API key (#607 step 2.4 native /v1/batches + openai-api/* routes).
    # BRAIN_OPENAI_API_KEY overrides OPENAI_API_KEY when set; missing key falls back
    # to the OpenRouter path with a warning.
    openai_api_key: str | None = None
    brain_openai_api_key: str | None = None
    # Direct Anthropic API key (#801): anthropic/* and claude-* models go here.
    # BRAIN_ANTHROPIC_API_KEY overrides ANTHROPIC_API_KEY.
    anthropic_api_key: str | None = None
    brain_anthropic_api_key: str | None = None
    # GLM subscription key (#801): z-ai/* models go here first, then OpenRouter.
    # BRAIN_GLM_API_KEY overrides GLM_API_KEY.
    glm_api_key: str | None = None
    brain_glm_api_key: str | None = None
    # Owner ruling 2026-12-08 (#768): GLM calls skip the subscription (6 at a
    # time, ~52 s each) and go to OpenRouter's cheapest provider. True
    # restores subscription-first routing.
    brain_glm_subscription_enabled: bool = True
    # SubQ (subq.ai) direct key: subq/* models go here. BRAIN_SUBQ_API_KEY
    # overrides SUBQ_API_KEY. Owner chose SubQ Savant for the flat stage
    # (2026-12-07 bake-off, evals/bakeoffs/subq-2026-12.md).
    subq_api_key: str | None = None
    brain_subq_api_key: str | None = None
    brain_relations_batch_enabled: bool = True
    # #768 Step 3.3: append existing map relations to relation-extraction
    # prompts as reference context. Default OFF; do not enable in production
    # until the offline #607 precision audit passes.
    brain_relations_prior_context_enabled: bool = False
    # Direct Meta (Muse) API key. Model ids starting with ``meta-model-api/``
    # route here instead of OpenRouter (issue #426).
    brain_meta_api_key: str | None = None
    brain_frontier_model: str | None = None
    # Human-facing conversation (question answers). Falls back to the frontier model.
    brain_chat_model: str | None = None
    # Eval grader; keep it fixed across runs so scores stay comparable.
    brain_eval_model: str | None = None
    # Flat extraction model. When set it extracts mentions/entities; OpenRouter
    # Decisions handles fast passage classification when BRAIN_DECISION_MODEL is set.
    brain_flat_model: str | None = None
    # Contradiction classifier (repair D3). Falls back to the frontier model.
    brain_contradictions_model: str | None = None
    # Message-source relations model (plan_pm_message_intake.md step 2.3, #607).
    # Used for sources with origin IS NOT NULL when set or seated on relations_messages.
    brain_message_relations_model: str | None = None
    # Second model for uploaded-document relations. When set, both models label
    # every pair of names (extract/pair_relations.py); unset keeps one call per passage.
    brain_second_relations_model: str | None = None
    # Pre-ingest thread business-relevance gate model (#607 phase 1).
    brain_intake_gate_model: str | None = None
    brain_intake_gate_batch_enabled: bool = True
    # #768 owner ruling 2026-12-08: the gate runs on OpenAI flex (batch price,
    # no batch queue wait). False falls back to the batch path above.
    brain_intake_gate_flex: bool = True
    # #993: email/Teams relations run on OpenAI flex (batch price, no batch
    # queue wait, results saved within the job run). False uses batch, whose
    # restart and shared-batch costs are listed in #1066.
    brain_relations_flex: bool = True
    # #768: background (non-live) Anthropic calls use the Message Batches API.
    brain_anthropic_batch_enabled: bool = True
    brain_vision_model: str | None = None
    brain_workflow_vision_model: str | None = None
    brain_clickup_image_reading_enabled: bool = False
    brain_embed_model: str | None = None
    brain_embed_dims: int = 1024
    # OpenRouter Decisions API model (e.g. liquid/d1.3-ultra) for high-volume
    # triage, classification, and date pre-screening.
    brain_decision_model: str | None = None
    # #768 Step 4.2: precedents reach /answer only after the single-function
    # precision sample (docs/verification/context-layer-decisions-precision.md)
    # shows >= 90% correct. Off: /decisions and /map/decisions still work.
    brain_decisions_in_answers_enabled: bool = False
    # #1920: search general passages by one entry per distinct text
    # (brain/passage_index.py). Takes effect once its one-time fill is done.
    brain_passage_signature_search_enabled: bool = False
    # #768 Step 8.1: proactive jobs (anomalies, role changes, doctor,
    # offboarding). Off by default; each job also has its own enabled row.
    brain_proactive_jobs_enabled: bool = False
    # #768 Step 8.2: usage-learning tie-breakers (curate + rank boost <= 0.15).
    brain_usage_learning_enabled: bool = False
    brain_decision_function_threshold: float = 0.1
    brain_message_function_model: str | None = None
    brain_shared_token: str | None = None
    # Publish /docs, /redoc and /openapi.json. Off: the address is public (#2086).
    brain_api_docs: bool = False
    brain_max_frontier_calls_per_job: int | None = None
    # Hard token ceiling for one answer's assembled context (repair C4).
    brain_answer_context_tokens: int = 12000
    brain_legacy_graphrag_frozen: bool = False
    brain_answer_map_mode: Literal["full", "off"] = "full"
    # Delete reports superseded more than one build ago at the end of each
    # successful community build (repair plan A1). Off keeps every old report.
    brain_community_prune_enabled: bool = True
    brain_interview_enabled: bool = False
    brain_interview_weekly_cap: int = 2
    brain_party_sync_enabled: bool = True
    # Every run lists all collected messages (355 MB), and nothing needs a new
    # sender's job sooner (#3222).
    brain_party_sync_interval_seconds: int = 21600
    brain_party_profile_batch_limit: int = 120
    # Rollback switch for the interview fast lane (#604 plan Step 4). Off sends
    # every job to the main lane and starts only the main worker.
    brain_interview_lane_enabled: bool = True
    # Database pool size (#604 plan Step 4): two worker lanes each fan out to
    # several threads, and the API shares the pool. The session pooler allows
    # 15 clients in all; 16 starved health checks (2026-12-08), so 13.
    # 2026-12-14: Supavisor default_pool_size raised to 40 (Medium tier,
    # max_connections 120) so jobs' direct connections and the web
    # Employees page no longer hit EMAXCONNSESSION beside this pool.
    brain_db_pool_size: int = 13
    # Run every setup file at start-up, not only new or changed ones (#2104).
    brain_migrate_replay_all: bool = False
    # Connections only questions and the health check use (#1920).
    brain_db_question_pool_size: int = Field(default=10, ge=1, le=16)
    # Connections only the other API requests use (#1920). The three pools come
    # to 29 of the 40, leaving 11 for jobs' direct connections and the web app.
    brain_db_page_pool_size: int = Field(default=6, ge=1, le=16)
    # Extra main-lane workers that read sources in parallel (#768). 0 = off.
    brain_main_readers: int = Field(default=3, ge=0, le=16)
    # Workers that only run per-source relations; a relations batch can wait
    # hours at OpenAI (owner ruling 2026-12-03), so it must not hold a reader.
    brain_relations_workers: int = Field(default=4, ge=0, le=16)
    # How many relations workers take a decisions job when no relations job is
    # ready (#520). 0 = only the main worker does decisions.
    brain_decisions_helpers: int = Field(default=4, ge=0, le=16)
    # Workers on the intake backfill lane: each loads one person's history, so
    # widening the roster no longer waits one person at a time (#768).
    brain_intake_backfill_workers: int = Field(default=1, ge=1, le=6)
    # Documents of one process pass that wait for the model at the same time (#520).
    brain_process_pass_parallel: int = Field(default=4, ge=1, le=8)
    # Parallelism inside a single resolve batch (#768): wave size, concurrent
    # frontier judge/describe HTTP calls, and concurrent 64-text embed batches.
    brain_resolve_judge_workers: int = Field(default=64, ge=1, le=64)
    brain_resolve_embed_workers: int = Field(default=8, ge=1, le=16)
    # Q215: a decision model joins two names only when it is this sure of it.
    brain_match_min_confidence: float = Field(default=0.9, ge=0.5, le=1.0)
    # #3071: matching calls a Pacific day through Google's free channel, whose text
    # people at Google may read. 0 = off. Google allows 10,000 a day.
    brain_google_free_daily_calls: int = Field(default=0, ge=0, le=10_000)
    brain_resolve_wave_size: int = Field(default=192, ge=1, le=256)
    brain_web_base_url: str | None = None
    brain_import_dir: str = "/data/import"
    # Where the cleaned log copy is kept (#2601). Unset keeps none.
    brain_log_dir: str | None = None
    # Project-manager message intake (plan_pm_message_intake.md). Intake
    # refuses to start without a spend cap (step 0.1 gate).
    brain_intake_enabled: bool = False
    brain_intake_max_usd: float | None = None
    brain_intake_log_reader_sha256: str | None = None
    # Continuous incremental collection (#768 Step 1.2). The interval is a
    # cadence, capped at 1800 s in code so configuration can never create a
    # hold over 30 minutes. The initial roster is a comma-separated list of
    # employee emails/ids resolved against public.employees at runtime, only
    # while cmap.intake_roster is empty (no staff emails live in SQL).
    brain_intake_collect_enabled: bool = False
    brain_intake_collect_interval_seconds: int = 1800
    brain_intake_initial_roster: str | None = None
    clickup_api_token: str | None = None
    # DesignFlow people/roles directory sync (DECISIONS.md
    # D-dflow-directory-source-of-truth). Off until both the flag and the
    # second-database URL are set.
    dflow_directory_sync_enabled: bool = False
    dflow_directory_database_url: str | None = None
    # #768: read-only order history from the shared company database
    # (popcre/shared-db#7378). Falls back to the directory URL (same role).
    order_history_sync_enabled: bool = False
    # #768 B4: customer receipt from Coldlion's customer-receivings endpoint
    # (expected ~late Dec 2026); mapping only until that endpoint exists.
    customer_receipt_enabled: bool = False
    # #768 Step 9.1: per-slice process reality; never global, default off.
    brain_process_mining_enabled: bool = False
    order_history_database_url: str | None = None
    # #768: DesignFlow design and licensing records for the item journey
    # (popcre/shared-db#7422). Uses the same read-only login; on by default,
    # still needs the database URL.
    designflow_journey_sync_enabled: bool = True
    # #768 C1-BR: POP Business Logic Library (public popcre/shared-db) as
    # policy knowledge; no token needed.
    business_rules_sync_enabled: bool = True
    # Google Colab batch offload (plan_colab_gpu_offload.md Step 0.2).
    # Dedicated bearer token for /colab/*; never reuse brain_shared_token.
    brain_colab_worker_token: str | None = None
    brain_colab_lease_enabled: bool = False
    brain_colab_lease_ttl_seconds: int = 900
    brain_colab_max_batch_size: int = 64
    # #768 Step 7.1: read-only Company Map MCP endpoint. Dedicated bearer
    # token; never reuse brain_shared_token. Unset means /mcp answers 503.
    oracle_mcp_token: str | None = None
    oracle_mcp_max_calls_per_day: int = 500
    oracle_mcp_max_usd_per_day: float = 5.00
    # #768 Step 5.5: estimated spend cap on one eval (quality gate) run.
    brain_eval_max_usd_per_run: float = 2.00

    @field_validator("brain_colab_lease_ttl_seconds")
    @classmethod
    def _validate_colab_lease_ttl_seconds(cls, v: int) -> int:
        if not 60 <= v <= 1800:
            raise ValueError(
                "brain_colab_lease_ttl_seconds must be between 60 and 1800"
            )
        return v

    @field_validator("brain_colab_max_batch_size")
    @classmethod
    def _validate_colab_max_batch_size(cls, v: int) -> int:
        if not 1 <= v <= 256:
            raise ValueError("brain_colab_max_batch_size must be between 1 and 256")
        return v

    @field_validator("brain_party_sync_interval_seconds")
    @classmethod
    def _validate_party_sync_interval_seconds(cls, v: int) -> int:
        if not 60 <= v <= 21600:
            raise ValueError("brain_party_sync_interval_seconds must be between 60 and 21600")
        return v

    @field_validator("brain_party_profile_batch_limit")
    @classmethod
    def _validate_party_profile_batch_limit(cls, v: int) -> int:
        if not 1 <= v <= 500:
            raise ValueError("brain_party_profile_batch_limit must be between 1 and 500")
        return v


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings object."""
    return Settings()


def intake_spend_cap(settings: Settings) -> float:
    """BRAIN_INTAKE_MAX_USD; raise if unset or not positive (no intake run without a cap)."""
    cap = settings.brain_intake_max_usd
    if cap is None or cap <= 0:
        raise RuntimeError(
            "BRAIN_INTAKE_MAX_USD must be set to a positive dollar cap before intake runs"
        )
    return cap


def _screen_key(settings: Settings, provider_id: str) -> tuple[bool, str | None]:
    """``(True, key)`` when POP Admin is the only key source (#1363), else ``(False, None)``."""
    if not (settings.shared_ai_database_url or "").strip():
        return False, None
    from brain.seats import screen_provider_key  # noqa: PLC0415 - seats imports config

    return True, screen_provider_key(settings, provider_id)


def openrouter_api_key(settings: Settings) -> str | None:
    """OpenRouter key: POP Admin when the shared DB is configured, else env."""
    screen, key = _screen_key(settings, "openrouter")
    return key if screen else settings.openrouter_api_key


def meta_api_key(settings: Settings) -> str | None:
    """Direct Meta (Muse) key: POP Admin when the shared DB is configured, else env."""
    screen, key = _screen_key(settings, "meta")
    return key if screen else settings.brain_meta_api_key


def meta_backup_api_key(settings: Settings) -> str | None:
    """The second Meta key from POP Admin, tried when Meta refuses the first (Q135)."""
    return _screen_key(settings, "meta-backup")[1]


def google_free_api_key(settings: Settings) -> str | None:
    """Key of the Google project without billing, from POP Admin only (#3071)."""
    return _screen_key(settings, "google-free")[1]


def nace_api_key(settings: Settings) -> str | None:
    """Key of the answer check's backup, from POP Admin only (Q168)."""
    if not getattr(settings, "shared_ai_database_url", None):
        return None
    return _screen_key(settings, "nace")[1]


def openai_api_key(settings: Settings) -> str | None:
    """Direct OpenAI API key: BRAIN_OPENAI_API_KEY, else OPENAI_API_KEY."""
    screen, key = _screen_key(settings, "openai")
    if screen:
        return key
    return settings.brain_openai_api_key or settings.openai_api_key


def straitly_api_key(settings: Settings) -> str | None:
    """Straitly API key: BRAIN_STRAITLY_API_KEY, else STRAITLY_API_KEY."""
    screen, key = _screen_key(settings, "straitly")
    if screen:
        return key
    return settings.brain_straitly_api_key or settings.straitly_api_key


def anthropic_api_key(settings: Settings) -> str | None:
    """Direct Anthropic API key: BRAIN_ANTHROPIC_API_KEY, else ANTHROPIC_API_KEY."""
    screen, key = _screen_key(settings, "anthropic")
    if screen:
        return key
    return settings.brain_anthropic_api_key or settings.anthropic_api_key


def glm_api_key(settings: Settings) -> str | None:
    """GLM subscription key: BRAIN_GLM_API_KEY, else GLM_API_KEY.

    None while ``BRAIN_GLM_SUBSCRIPTION_ENABLED`` is false, so GLM calls go
    straight to OpenRouter (#768).
    """
    if not settings.brain_glm_subscription_enabled:
        return None
    screen, key = _screen_key(settings, "zai")
    if screen:
        return key
    return settings.brain_glm_api_key or settings.glm_api_key


def subq_api_key(settings: Settings) -> str | None:
    """SubQ key: BRAIN_SUBQ_API_KEY, else SUBQ_API_KEY."""
    screen, key = _screen_key(settings, "subq")
    if screen:
        return key
    return settings.brain_subq_api_key or settings.subq_api_key
