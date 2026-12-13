"""Configuration, thresholds, model settings, and static FX rates."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from talent_scout.errors import ConfigError

MAX_POSTINGS: int = 300
BATCH_SIZE: int = 40
MAX_BROADEN: int = 2
MAX_RUN_NOTES: int = 100
SUFFICIENCY_THRESHOLD: int = 15
CONFIDENCE_HIGH_MIN: int = 25
CONFIDENCE_MEDIUM_MIN: int = 8
RECURSION_LIMIT: int = 50
HTTP_CONNECT_TIMEOUT_S: float = 5.0
HTTP_READ_TIMEOUT_S: float = 15.0

ANNUAL_HOURS: int = 2080
ANNUAL_DAYS: int = 260
ANNUAL_WEEKS: int = 52
ANNUAL_MONTHS: int = 12

# Static FX rates relative to 1 USD (disclosed as static in brief assumptions).
STATIC_FX_RATES_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "INR": 84.0,
    "GBP": 0.79,
    "EUR": 0.92,
    "CAD": 1.38,
    "AUD": 1.54,
    "SGD": 1.34,
}

DEFAULT_MODEL_BY_PROVIDER: dict[str, str] = {
    "anthropic": "claude-sonnet-4-5",
    "openai": "gpt-4o-mini",
    "google": "gemini-2.5-flash",
    "gemini": "gemini-2.5-flash",
}

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
PROMPTS_DIR: Path = PROJECT_ROOT / "prompts"
SAMPLES_DIR: Path = PROJECT_ROOT / "samples"


def _model_conflicts_with_provider(model: str, provider: str) -> bool:
    """Return True when a default/inherited model ID clearly belongs to another provider."""
    low = model.strip().lower()
    if not low:
        return True
    if provider == "anthropic":
        return low.startswith(("gpt-", "o1", "o3", "o4", "gemini-"))
    if provider == "openai":
        return low.startswith(("claude-", "gemini-"))
    return low.startswith(("claude-", "gpt-", "o1", "o3", "o4"))


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    llm_provider: Literal["anthropic", "openai", "google", "gemini"] = Field(
        default="anthropic", alias="LLM_PROVIDER"
    )
    llm_model: str = Field(default="claude-sonnet-4-5", alias="LLM_MODEL")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")

    adzuna_app_id: str = Field(default="", alias="ADZUNA_APP_ID")
    adzuna_app_key: str = Field(default="", alias="ADZUNA_APP_KEY")

    default_country: str = Field(default="in", alias="DEFAULT_COUNTRY")
    target_currency: str = Field(default="INR", alias="TARGET_CURRENCY")

    max_postings: int = Field(default=MAX_POSTINGS, alias="MAX_POSTINGS")
    batch_size: int = Field(default=BATCH_SIZE, alias="BATCH_SIZE")
    max_broaden: int = Field(default=MAX_BROADEN, alias="MAX_BROADEN")
    sufficiency_threshold: int = Field(default=SUFFICIENCY_THRESHOLD)
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    def _provider_has_key(self, provider: str) -> bool:
        """Return True if a specific provider key or matching prefix exists."""
        if provider == "anthropic":
            return bool(self.anthropic_api_key.strip())
        if provider == "openai":
            return bool(self.openai_api_key.strip())
        return bool(self.gemini_api_key.strip() or self.google_api_key.strip())

    def resolve_llm_provider(self) -> Literal["anthropic", "openai", "google", "gemini"]:
        """Return configured provider, auto-detecting from configured keys when needed."""
        key = self.llm_api_key.strip()
        if "llm_provider" in self.model_fields_set and (
            key or self._provider_has_key(self.llm_provider)
        ):
            return self.llm_provider
        if self._provider_has_key(self.llm_provider):
            return self.llm_provider

        if key.startswith("sk-ant-") or self.anthropic_api_key.strip():
            return "anthropic"
        if key.startswith("AIza"):
            return "google"
        if key.startswith(("sk-proj-", "sk-")):
            return "openai"
        if self.openai_api_key.strip():
            return "openai"
        if self.gemini_api_key.strip() or self.google_api_key.strip():
            return "google"
        return self.llm_provider

    def resolve_llm_model(self) -> str:
        """Return configured model ID, falling back to provider default if unset or mismatched."""
        provider = self.resolve_llm_provider()
        if _model_conflicts_with_provider(self.llm_model, provider):
            return DEFAULT_MODEL_BY_PROVIDER[provider]
        if "llm_model" not in self.model_fields_set:
            return DEFAULT_MODEL_BY_PROVIDER[provider]
        return self.llm_model.strip()

    def resolve_llm_api_key(self) -> str:
        """Return the configured LLM key, checking provider-specific fallbacks."""
        if self.llm_api_key.strip():
            return self.llm_api_key.strip()
        provider = self.resolve_llm_provider()
        if provider == "anthropic":
            return self.anthropic_api_key.strip()
        if provider == "openai":
            return self.openai_api_key.strip()
        return (self.gemini_api_key or self.google_api_key).strip()


def get_settings() -> Settings:
    """Load and return runtime Settings."""
    return Settings()


def validate_runtime_config(
    settings: Settings,
    *,
    require_llm: bool = True,
    require_jobs_api: bool = True,
) -> None:
    """Validate required API keys fail-closed at startup."""
    if require_llm and not settings.resolve_llm_api_key():
        provider = settings.resolve_llm_provider()
        raise ConfigError(
            f"Missing LLM API key for provider '{provider}'. "
            "Set LLM_API_KEY or ANTHROPIC_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY in .env.",
            node="config",
        )
    if require_jobs_api and (
        not settings.adzuna_app_id.strip() or not settings.adzuna_app_key.strip()
    ):
        raise ConfigError(
            "Missing Adzuna credentials. Set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env.",
            node="config",
        )
