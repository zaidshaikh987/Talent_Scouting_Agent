"""Prompt loading, chat model factory, and structured output with single-retry repair."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any, TypeVar

import httpx
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from pydantic import BaseModel, SecretStr, ValidationError
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from talent_scout.config import PROMPTS_DIR, Settings, get_settings, validate_runtime_config
from talent_scout.errors import ConfigError, MalformedOutput, ScoutError
from talent_scout.logging import get_logger

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_TRANSIENT_PROVIDER_ERRORS: tuple[type[BaseException], ...] = (
    httpx.HTTPError,
    TimeoutError,
    ConnectionError,
)
try:
    from google.genai.errors import APIError as _GoogleAPIError

    _TRANSIENT_PROVIDER_ERRORS = (*_TRANSIENT_PROVIDER_ERRORS, _GoogleAPIError)
except ImportError:  # pragma: no cover
    pass
try:
    from anthropic import APIError as _AnthropicAPIError

    _TRANSIENT_PROVIDER_ERRORS = (*_TRANSIENT_PROVIDER_ERRORS, _AnthropicAPIError)
except ImportError:  # pragma: no cover
    pass
try:
    from openai import APIError as _OpenAIAPIError

    _TRANSIENT_PROVIDER_ERRORS = (*_TRANSIENT_PROVIDER_ERRORS, _OpenAIAPIError)
except ImportError:  # pragma: no cover
    pass


@lru_cache(maxsize=16)
def load_prompt(filename: str) -> str:
    """Load a versioned prompt markdown file from prompts/."""
    path = PROMPTS_DIR / filename
    return path.read_text(encoding="utf-8")


def get_chat_model(settings: Settings | None = None) -> BaseChatModel:
    """Instantiate the configured chat model, failing closed if API key is missing."""
    cfg = settings or get_settings()
    validate_runtime_config(cfg, require_llm=True, require_jobs_api=False)
    api_key = cfg.resolve_llm_api_key()
    provider = cfg.resolve_llm_provider()
    model = cfg.resolve_llm_model()

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(  # type: ignore[call-arg]
            model=model,
            api_key=SecretStr(api_key),
            temperature=0,
            max_tokens=4096,
            max_retries=0,
            timeout=45.0,
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        oai_kwargs: dict[str, Any] = {
            "model": model,
            "api_key": api_key,
            "max_retries": 0,
            "timeout": 45.0,
        }
        if not re.match(r"^(?:o[1-9]|gpt-5)", model.lower()):
            oai_kwargs["temperature"] = 0
        return ChatOpenAI(**oai_kwargs)
    if provider in ("google", "gemini"):
        from langchain_google_genai import ChatGoogleGenerativeAI

        kwargs: dict[str, Any] = {
            "model": model,
            "google_api_key": api_key,
            "max_output_tokens": 4096,
            "max_retries": 0,
            "timeout": 45.0,
        }
        if "flash-lite" not in model.lower():
            kwargs["temperature"] = 0
        return ChatGoogleGenerativeAI(**kwargs)
    raise ConfigError(f"Unsupported LLM provider: {provider}", node="llm")


def _is_transient_llm_error(exc: BaseException) -> bool:
    """Return True for transient provider 429/5xx/timeout errors (never validation errors)."""
    if isinstance(exc, (ValidationError, ValueError, TypeError, OutputParserException, ScoutError)):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    msg = f"{type(exc).__name__} {exc}".lower()
    transient_tokens = (
        "503",
        "502",
        "504",
        "429",
        "rate_limit",
        "rate limit",
        "ratelimit",
        "unavailable",
        "resource_exhausted",
        "overloaded",
        "timed out",
        "timeout",
        "connection",
    )
    return any(tok in msg for tok in transient_tokens)


def _llm_retry_wait(retry_state: RetryCallState) -> float:
    """Respect provider retryDelay hints (capped cleanly) or use exponential jitter."""
    if retry_state.outcome and retry_state.outcome.failed:
        exc = retry_state.outcome.exception()
        if exc is not None:
            match = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", str(exc), flags=re.IGNORECASE)
            if match:
                return min(float(match.group(1)) + 1.0, 45.0)
    return wait_exponential_jitter(initial=3.0, max=20.0)(retry_state)


def _validate_schema_output(schema: type[SchemaT], raw_output: Any) -> SchemaT:
    """Validate structured model output strictly against the Pydantic contract."""
    if isinstance(raw_output, BaseModel):
        return schema.model_validate(raw_output.model_dump())
    return schema.model_validate(raw_output)


def invoke_structured(
    llm: Any,
    schema: type[SchemaT],
    messages: Sequence[BaseMessage],
    *,
    fallback_fn: Callable[[], SchemaT] | None = None,
    post_validate: Callable[[SchemaT], SchemaT] | None = None,
    run_id: str = "-",
    node: str = "llm",
) -> tuple[SchemaT, int]:
    """Invoke structured output with json_schema, 1 repair attempt, and optional fallback."""
    logger = get_logger(node, run_id=run_id)
    runnable = llm.with_structured_output(schema, method="json_schema")
    retries = 0

    @retry(
        stop=stop_after_attempt(4),
        wait=_llm_retry_wait,
        retry=retry_if_exception(_is_transient_llm_error),
        reraise=True,
    )
    def _invoke(msgs: list[BaseMessage]) -> Any:
        return runnable.invoke(msgs)

    try:
        first_raw = _invoke(list(messages))
        parsed = _validate_schema_output(schema, first_raw)
        return (post_validate(parsed) if post_validate is not None else parsed), retries
    except (ValidationError, ValueError, TypeError, OutputParserException) as first_err:
        retries = 1
        logger.warning(
            "Structured output validation failed; running 1 repair attempt: %s", first_err
        )
        repair_msg = HumanMessage(
            content=(
                "Your previous structured response failed schema validation with error:\n"
                f"{first_err}\n"
                "Repair your response so it satisfies every constraint of the schema."
            )
        )
        try:
            repaired_raw = _invoke([*messages, repair_msg])
            parsed_repaired = _validate_schema_output(schema, repaired_raw)
            return (
                post_validate(parsed_repaired) if post_validate is not None else parsed_repaired
            ), retries
        except (ValidationError, ValueError, TypeError, OutputParserException) as second_err:
            logger.error("Repair attempt failed for %s: %s", schema.__name__, second_err)
            if fallback_fn is not None:
                return fallback_fn(), retries
            raise MalformedOutput(
                f"Structured output failed validation after repair for {schema.__name__}: "
                f"{second_err}",
                run_id=run_id,
                node=node,
            ) from second_err
    except _TRANSIENT_PROVIDER_ERRORS as transient_err:
        if _is_transient_llm_error(transient_err) and fallback_fn is not None:
            logger.warning(
                "Transient provider error exhausted retries for %s; using fallback: %s",
                schema.__name__,
                transient_err,
            )
            return fallback_fn(), 1
        raise
