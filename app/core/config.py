"""Application configuration.

Centralises all runtime settings so they can be driven by environment
variables or a .env file later, without touching any other module.

Extraction settings
-------------------
OPENAI_API_KEY       Your OpenAI secret key.  Required when using the
                     OpenAI provider.  Leave unset during tests — the
                     fake provider does not need it.
OPENAI_MODEL         OpenAI model to use for extraction.
                     Defaults to "gpt-4o".
EXTRACTION_PROVIDER  Which provider to activate: "openai" (default) or
                     "fake" (returns an empty result — useful for smoke
                     tests without a real API key).
"""


from pydantic import ConfigDict, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Threadline application settings."""

    app_name: str = "Threadline"
    app_version: str = "0.1.0"
    api_v1_prefix: str = "/api/v1"
    debug: bool = False

    # ------------------------------------------------------------------
    # LLM / Extraction settings
    # ------------------------------------------------------------------
    # openai_api_key is Optional so the application starts successfully
    # even when no key is configured.  The error surfaces at call time
    # with a clear ExtractionProviderNotConfiguredError.
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o"
    # Base URL for the OpenAI SDK clients.  The default is the OpenAI API;
    # any OpenAI-compatible endpoint (OpenRouter, Ollama, LM Studio, vLLM)
    # can be selected by setting this to that endpoint's URL.
    openai_base_url: str = "https://api.openai.com/v1"

    # Which extraction provider to use.  Recognised values: "openai", "fake".
    extraction_provider: str = "openai"

    # Which natural language provider to use. Recognised values: "openai", "fake".
    nl_provider: str = "fake"

    # Semantic index settings. The durable JSON backend is opt-in while the
    # rest of ThreadLine remains in-memory; tests keep the offline fallback.
    semantic_index_backend: str = "in_memory"
    semantic_index_path: str = ".threadline/semantic_index.json"
    embedding_provider: str = "fake"
    active_embedding_model: str = "fake"
    active_representation_version: str = "1.0"
    source_repository_backend: str = "in_memory"
    source_database_path: str = ".threadline/threadline.db"
    background_worker_enabled: bool = False
    background_poll_interval_seconds: float = 1.0
    background_max_attempts: int = 3
    background_lease_seconds: int = 60

    # ------------------------------------------------------------------
    # Stage 34 proactive intelligence scheduler settings
    # ------------------------------------------------------------------
    # Master switch for the recurring ORGANISATION_INTELLIGENCE_SCAN tick.
    # Off by default: scans only run when a deployer explicitly enables
    # them.  Enabling never changes query semantics — it only makes the
    # existing deterministic intelligence durable-ahead-of-query.
    proactive_intelligence_enabled: bool = False
    # Seconds between scheduler ticks that enqueue per-organisation scans.
    # Must be positive (zero/unbounded intervals are rejected); the
    # process-local scheduler respects this interval between ticks.
    # Production guidance: 1800–7200.
    proactive_intelligence_interval_seconds: float = 3600.0

    # ------------------------------------------------------------------
    # Stage 24 authentication / tenant isolation settings
    # ------------------------------------------------------------------
    # Lifetime of an opaque server-side session token, in seconds.
    auth_session_ttl_seconds: int = 86400
    # PBKDF2-HMAC-SHA256 iteration count for password hashing.
    auth_pbkdf2_iterations: int = 600000
    # First-run bootstrap: while the user table is EMPTY, requests are
    # served in the bootstrap organisation without credentials so the very
    # first owner/organisation can be created (POST /api/v1/auth/bootstrap).
    # The moment the first user exists, anonymous access ends permanently.
    # Set to False to fail closed (401 everywhere until bootstrap).
    auth_open_bootstrap: bool = True
    # Brute-force protection on login: at most this many failed attempts
    # per email within the window before further attempts get HTTP 429.
    auth_rate_limit_max_attempts: int = 5
    auth_rate_limit_window_seconds: int = 900
    # Bounded retention: expired/revoked sessions and old security events
    # are pruned opportunistically on login/audit writes (see AuthService).
    auth_session_retention_days: int = 30
    auth_security_event_retention_days: int = 365

    # ------------------------------------------------------------------
    # Stage 34 expensive-endpoint rate limiting (process-local)
    # ------------------------------------------------------------------
    # POST /api/v1/query and POST /api/v1/query/evidence share one
    # per-principal sliding window: at most this many requests per window.
    # The limiter is keyed by authenticated user id (anonymous bootstrap
    # callers fall back to client IP).  Single-node only: each process
    # enforces its own window (see DEPLOYMENT.md).  Conservative defaults:
    # interactive use never notices; tight loops and accidents get 429.
    query_rate_limit_requests: int = 60
    query_rate_limit_window_seconds: float = 60.0
    # Extraction invokes the (possibly paid) provider, so it gets its own
    # per-principal window separate from Q&A traffic.
    extraction_rate_limit_requests: int = 60
    extraction_rate_limit_window_seconds: float = 60.0
    # Only enable behind a trusted reverse proxy that overwrites
    # X-Forwarded-For; otherwise a client can spoof its IP to bypass limits.
    trust_proxy_headers: bool = False

    # ---- Evidence grounding (Stage 37) ----
    # Extracted excerpts are model-generated claims about a transcript.  They
    # are verified against the original transcript before they are trusted.
    #   strict - an excerpt that cannot be located is rejected outright.
    #   flag   - an excerpt that cannot be located is kept for review with
    #            grounded=false and is excluded from trusted evidence.
    evidence_grounding_mode: str = "strict"
    # Minimum similarity (0.0-1.0) for a fuzzy excerpt match.  Higher values
    # accept only near-identical text; 0.85 is deliberately conservative so
    # a paraphrase is not accepted as evidence.
    evidence_fuzzy_threshold: float = 0.85

    # ---- Intelligence inclusion policy (Stage 51) ----
    # Which reviewed facts count as effective facts for consumers.
    #   confirmed_and_proposed - proposed, confirmed and edited facts are
    #                            included; rejected facts never are.
    #   confirmed_only         - only human-confirmed and edited facts are
    #                            included.
    # The default preserves the pre-review behaviour for newly extracted
    # facts: they are usable before anyone has reviewed them.
    intelligence_include: str = "confirmed_and_proposed"

    # ---- Reviewed facts in intelligence (Stage 53B) ----
    # Whether human-reviewed facts may enter the semantic index and be
    # retrieved by natural-language answers.
    #   off      - reviewed facts are never indexed and never returned from
    #              retrieval, even if obsolete records exist in the index
    #              from an earlier enabled run.  The default: current
    #              behaviour is unchanged.
    #   indexed  - policy-permitted reviewed facts are indexed and may be
    #              retrieved, subject to a fail-closed eligibility check
    #              against the current effective-fact policy.
    # This flag never changes the effective-fact policy itself; it only
    # decides whether reviewed facts may be *searched*.
    reviewed_facts_in_intelligence: str = "off"

    @field_validator("openai_base_url")
    @classmethod
    def valid_openai_base_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("openai_base_url must not be empty")
        return value

    @field_validator(
        "source_repository_backend",
        "semantic_index_backend",
        "embedding_provider",
        "extraction_provider",
        "nl_provider",
    )
    @classmethod
    def known_backend_values(cls, value: str, info) -> str:
        allowed = {
            "source_repository_backend": {"in_memory", "database"},
            "semantic_index_backend": {"in_memory", "persistent"},
            "embedding_provider": {"fake", "openai"},
            "extraction_provider": {"fake", "openai"},
            "nl_provider": {"fake", "openai"},
        }[info.field_name]
        normalized = value.lower()
        if normalized not in allowed:
            raise ValueError(
                f"{info.field_name} must be one of {sorted(allowed)}, got '{value}'"
            )
        return normalized

    @field_validator("source_database_path", "semantic_index_path")
    @classmethod
    def non_empty_path(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("storage paths must not be empty")
        return value

    @field_validator(
        "background_poll_interval_seconds",
        "background_max_attempts",
        "background_lease_seconds",
        "proactive_intelligence_interval_seconds",
    )
    @classmethod
    def positive_worker_setting(cls, value):
        if value <= 0:
            raise ValueError("worker timing and retry settings must be positive")
        return value

    @field_validator(
        "auth_session_ttl_seconds",
        "auth_rate_limit_max_attempts",
        "auth_rate_limit_window_seconds",
        "auth_session_retention_days",
        "auth_security_event_retention_days",
        "query_rate_limit_requests",
        "extraction_rate_limit_requests",
    )
    @classmethod
    def positive_auth_setting(cls, value):
        if value <= 0:
            raise ValueError("auth settings must be positive")
        return value

    @field_validator("auth_pbkdf2_iterations")
    @classmethod
    def strong_pbkdf2_iterations(cls, value: int) -> int:
        if value < 10_000:
            raise ValueError("auth_pbkdf2_iterations must be at least 10000")
        return value

    @field_validator("api_v1_prefix")
    @classmethod
    def valid_api_prefix(cls, value: str) -> str:
        prefix = value.rstrip("/")
        if not prefix.startswith("/") or prefix == "/":
            raise ValueError("api_v1_prefix must be a non-root path starting with '/'")
        return prefix

    @field_validator("query_rate_limit_window_seconds", "extraction_rate_limit_window_seconds")
    @classmethod
    def positive_rate_limit_window(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("rate-limit window must be positive")
        return value

    @field_validator("evidence_grounding_mode")
    @classmethod
    def known_grounding_mode(cls, value: str) -> str:
        allowed = {"strict", "flag"}
        normalized = value.lower()
        if normalized not in allowed:
            raise ValueError(
                f"evidence_grounding_mode must be one of {sorted(allowed)}, got '{value}'"
            )
        return normalized

    @field_validator("evidence_fuzzy_threshold")
    @classmethod
    def valid_fuzzy_threshold(cls, value: float) -> float:
        # The fuzzy threshold decides when a near-identical excerpt counts as
        # located.  Values below 0.5 would accept unrelated text; 1.0 would
        # disable fuzzy matching entirely.
        if not (0.5 <= float(value) <= 1.0):
            raise ValueError(
                "evidence_fuzzy_threshold must be between 0.5 and 1.0, "
                f"got '{value}'"
            )
        return float(value)

    @field_validator("intelligence_include")
    @classmethod
    def known_intelligence_include(cls, value: str) -> str:
        allowed = {"confirmed_and_proposed", "confirmed_only"}
        normalized = value.lower()
        if normalized not in allowed:
            raise ValueError(
                f"intelligence_include must be one of {sorted(allowed)}, "
                f"got '{value}'"
            )
        return normalized

    @field_validator("reviewed_facts_in_intelligence")
    @classmethod
    def known_reviewed_facts_in_intelligence(cls, value: str) -> str:
        allowed = {"off", "indexed"}
        normalized = value.lower()
        if normalized not in allowed:
            raise ValueError(
                f"reviewed_facts_in_intelligence must be one of {sorted(allowed)}, "
                f"got '{value}'"
            )
        return normalized

    @property
    def effective_embedding_model(self) -> str:
        """Embedding model actually used by the active provider.

        ``ACTIVE_EMBEDDING_MODEL`` defaults to ``"fake"`` for offline runs.
        When an operator switches ``EMBEDDING_PROVIDER=openai`` without also
        setting a model, use the OpenAI provider's real default instead of
        sending the literal string ``"fake"`` to the API.  Both provider
        calls and semantic-index model keys go through this single property.
        """
        if self.active_embedding_model != "fake":
            return self.active_embedding_model
        if self.embedding_provider.lower() == "openai":
            return "text-embedding-3-small"
        return "fake"

    @property
    def reviewed_facts_indexed(self) -> bool:
        """Whether reviewed facts may enter the semantic index (Stage 53B).

        The **single** interpretation point of
        ``REVIEWED_FACTS_IN_INTELLIGENCE``.  Every consumer asks this
        property instead of re-reading or re-interpreting the setting, so
        the flag can never mean two different things in two places.
        """
        return self.reviewed_facts_in_intelligence == "indexed"

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )


# Module-level singleton – import this everywhere instead of instantiating Settings again.
settings = Settings()
