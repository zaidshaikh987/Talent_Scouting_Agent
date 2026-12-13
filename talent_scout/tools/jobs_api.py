"""Adzuna public jobs API client, LangChain tool binding, and country inference."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime
from types import TracebackType
from typing import Any

import httpx
from langchain_core.tools import tool
from pydantic import ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from talent_scout.config import (
    HTTP_CONNECT_TIMEOUT_S,
    HTTP_READ_TIMEOUT_S,
    get_settings,
    validate_runtime_config,
)
from talent_scout.logging import get_logger
from talent_scout.schemas import FetchResult, RawPosting

ADZUNA_BASE_URL = "https://api.adzuna.com/v1/api/jobs"

_ACTIVE_CLIENT: ContextVar[AdzunaClient | None] = ContextVar("adzuna_active_client", default=None)
_FETCH_RESULTS: ContextVar[list[FetchResult] | None] = ContextVar(
    "adzuna_fetch_results", default=None
)

_COUNTRY_ALIASES: dict[str, str] = {
    "in": "in",
    "india": "in",
    "bangalore": "in",
    "bengaluru": "in",
    "mumbai": "in",
    "delhi": "in",
    "new delhi": "in",
    "ncr": "in",
    "hyderabad": "in",
    "pune": "in",
    "chennai": "in",
    "kolkata": "in",
    "noida": "in",
    "gurgaon": "in",
    "gurugram": "in",
    "ahmedabad": "in",
    "nashik": "in",
    "nasik": "in",
    "jaipur": "in",
    "indore": "in",
    "chandigarh": "in",
    "kochi": "in",
    "coimbatore": "in",
    "nagpur": "in",
    "vadodara": "in",
    "surat": "in",
    "lucknow": "in",
    "thiruvananthapuram": "in",
    "trivandrum": "in",
    "bhubaneswar": "in",
    "visakhapatnam": "in",
    "mysuru": "in",
    "mysore": "in",
    "thane": "in",
    "navi mumbai": "in",
    "bhopal": "in",
    "patna": "in",
    "rajkot": "in",
    "guwahati": "in",
    "us": "us",
    "usa": "us",
    "united states": "us",
    "texas": "us",
    "tx": "us",
    "austin": "us",
    "dallas": "us",
    "houston": "us",
    "san antonio": "us",
    "new york": "us",
    "nyc": "us",
    "california": "us",
    "ca": "us",
    "san francisco": "us",
    "los angeles": "us",
    "seattle": "us",
    "chicago": "us",
    "boston": "us",
    "atlanta": "us",
    "denver": "us",
    "miami": "us",
    "florida": "us",
    "washington": "us",
    "gb": "gb",
    "uk": "gb",
    "united kingdom": "gb",
    "england": "gb",
    "scotland": "gb",
    "london": "gb",
    "manchester": "gb",
    "birmingham": "gb",
    "edinburgh": "gb",
    "bristol": "gb",
    "canada": "ca",
    "toronto": "ca",
    "vancouver": "ca",
    "montreal": "ca",
    "ottawa": "ca",
    "au": "au",
    "australia": "au",
    "sydney": "au",
    "melbourne": "au",
    "brisbane": "au",
    "de": "de",
    "germany": "de",
    "berlin": "de",
    "munich": "de",
    "frankfurt": "de",
    "sg": "sg",
    "singapore": "sg",
    "fr": "fr",
    "france": "fr",
    "paris": "fr",
    "nl": "nl",
    "netherlands": "nl",
    "amsterdam": "nl",
}

_CURRENCY_BY_COUNTRY: dict[str, str] = {
    "in": "INR",
    "us": "USD",
    "gb": "GBP",
    "ca": "CAD",
    "au": "AUD",
    "de": "EUR",
    "fr": "EUR",
    "nl": "EUR",
    "sg": "SGD",
}


class _RetryableHttpError(Exception):
    """Internal error raised on 429 and 5xx HTTP statuses to trigger Tenacity retry."""

    def __init__(self, status_code: int, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, min(delay, 30.0))


def _wait_respecting_retry_after(retry_state: RetryCallState) -> float:
    """Wait using Retry-After when present, otherwise exponential backoff with jitter."""
    if retry_state.outcome is not None and retry_state.outcome.failed:
        exc = retry_state.outcome.exception()
        if isinstance(exc, _RetryableHttpError) and exc.retry_after is not None:
            return exc.retry_after
    return wait_random_exponential(multiplier=0.25, max=2.0)(retry_state)


def infer_country(location: str) -> str | None:
    """Map a location string to a two-letter Adzuna country code, or None if unknown."""
    cleaned = re.sub(r"[^a-z0-9,\s]+", " ", location.lower()).strip()
    if not cleaned:
        return None
    if cleaned in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[cleaned]

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    for part in reversed(parts):
        if part in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[part]

    tokens = cleaned.split()
    for token in reversed(tokens):
        if token in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[token]
    return None


def infer_currency_for_country(country: str | None, fallback: str = "INR") -> str:
    """Return default 3-letter currency code for a country code."""
    if not country:
        return fallback
    return _CURRENCY_BY_COUNTRY.get(country.lower(), fallback)


def _parse_created_at(raw_ts: Any) -> datetime | None:
    if not raw_ts or not isinstance(raw_ts, str):
        return None
    try:
        return datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_raw_posting(item: dict[str, Any], country: str) -> RawPosting:
    company_obj = item.get("company")
    company = (
        str(company_obj.get("display_name") or "Unknown")
        if isinstance(company_obj, dict)
        else str(company_obj or "Unknown")
    )
    loc_obj = item.get("location")
    location = (
        str(loc_obj.get("display_name") or "") if isinstance(loc_obj, dict) else str(loc_obj or "")
    )
    cat_obj = item.get("category")
    category = (
        str(cat_obj.get("label") or "")
        if isinstance(cat_obj, dict)
        else (str(cat_obj) if cat_obj else None)
    )
    predicted_raw = item.get("salary_is_predicted", False)
    is_predicted = str(predicted_raw).strip().lower() in ("1", "true", "yes")
    return RawPosting(
        id=str(item.get("id") or ""),
        title=str(item.get("title") or "Untitled").strip() or "Untitled",
        company=company.strip() or "Unknown",
        location=location.strip(),
        description=str(item.get("description") or ""),
        salary_min=float(item["salary_min"]) if item.get("salary_min") is not None else None,
        salary_max=float(item["salary_max"]) if item.get("salary_max") is not None else None,
        salary_is_predicted=is_predicted,
        currency=infer_currency_for_country(country),
        created_at=_parse_created_at(item.get("created")),
        redirect_url=str(item["redirect_url"]) if item.get("redirect_url") else None,
        category=category,
    )


class AdzunaClient:
    """Async Adzuna API client with a single per-run httpx.AsyncClient and Tenacity retries."""

    def __init__(
        self,
        app_id: str | None = None,
        app_key: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        settings = get_settings()
        self.app_id = app_id if app_id is not None else settings.adzuna_app_id
        self.app_key = app_key if app_key is not None else settings.adzuna_app_key
        self._external_client = client
        self._owned_client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> AdzunaClient:
        if self._external_client is None and self._owned_client is None:
            timeout = httpx.Timeout(
                connect=HTTP_CONNECT_TIMEOUT_S,
                read=HTTP_READ_TIMEOUT_S,
                write=10.0,
                pool=5.0,
            )
            self._owned_client = httpx.AsyncClient(timeout=timeout)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    def _http_client(self) -> httpx.AsyncClient:
        client = self._external_client or self._owned_client
        if client is None:
            raise RuntimeError("AdzunaClient must be used inside 'async with AdzunaClient()'")
        return client

    async def fetch_page(
        self,
        *,
        what: str,
        where: str,
        country: str,
        days_old: int = 30,
        page: int = 1,
        results_per_page: int = 50,
    ) -> FetchResult:
        """Fetch one Adzuna search page, degrading gracefully on rate limits or timeouts."""
        if not self.app_id or not self.app_key:
            validate_runtime_config(get_settings(), require_llm=False, require_jobs_api=True)

        logger = get_logger("jobs_api")
        url = f"{ADZUNA_BASE_URL}/{country.lower()}/search/{page}"
        params: dict[str, str | int] = {
            "app_id": self.app_id,
            "app_key": self.app_key,
            "what": what,
            "where": where,
            "results_per_page": results_per_page,
            "max_days_old": days_old,
            "salary_include_unknown": 1,
            "content-type": "application/json",
        }

        attempts = 0
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=_wait_respecting_retry_after,
                retry=retry_if_exception_type(
                    (_RetryableHttpError, httpx.TimeoutException, httpx.TransportError)
                ),
                reraise=False,
            ):
                with attempt:
                    attempts += 1
                    resp = await self._http_client().get(url, params=params)
                    if resp.status_code == 429 or 500 <= resp.status_code < 600:
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                        raise _RetryableHttpError(resp.status_code, retry_after=retry_after)
                    if 400 <= resp.status_code < 500:
                        return FetchResult(
                            postings=[],
                            exhausted=True,
                            reason=f"Adzuna client error HTTP {resp.status_code}",
                            retries=max(0, attempts - 1),
                        )
                    try:
                        payload = resp.json()
                    except (ValueError, TypeError) as json_exc:
                        reason = f"Adzuna returned invalid JSON payload: {json_exc}"
                        logger.warning(reason)
                        return FetchResult(
                            postings=[],
                            exhausted=True,
                            reason=reason,
                            retries=max(0, attempts - 1),
                        )
                    if not isinstance(payload, dict):
                        reason = f"Adzuna returned non-object payload ({type(payload).__name__})"
                        logger.warning(reason)
                        return FetchResult(
                            postings=[],
                            exhausted=True,
                            reason=reason,
                            retries=max(0, attempts - 1),
                        )
                    raw_items = payload.get("results")
                    items = raw_items if isinstance(raw_items, list) else []
                    postings: list[RawPosting] = []
                    skipped_malformed = 0
                    for item in items:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        try:
                            postings.append(_parse_raw_posting(item, country))
                        except (ValidationError, ValueError, TypeError) as row_exc:
                            skipped_malformed += 1
                            logger.warning(
                                "Skipping malformed Adzuna posting id=%r: %s",
                                item.get("id"),
                                row_exc,
                            )
                    total_raw = payload.get("count")
                    try:
                        total = int(total_raw) if total_raw is not None else None
                    except (ValueError, TypeError):
                        total = None
                    logger.info(
                        "Adzuna response country=%s page=%d what=%r where=%r "
                        "returned=%d skipped=%d total=%s",
                        country,
                        page,
                        what,
                        where,
                        len(postings),
                        skipped_malformed,
                        total,
                    )
                    return FetchResult(
                        postings=postings,
                        exhausted=False,
                        retries=max(0, attempts - 1),
                        total_available=total,
                    )
        except RetryError as exc:
            last_exc = exc.last_attempt.exception()
            reason = f"Adzuna exhausted after {attempts} attempts: {last_exc}"
            logger.warning(reason)
            return FetchResult(
                postings=[],
                exhausted=True,
                reason=reason,
                retries=attempts,
            )

        return FetchResult(
            postings=[], exhausted=True, reason="Unknown fetch exhaustion", retries=attempts
        )


@asynccontextmanager
async def use_jobs_client(client: AdzunaClient) -> AsyncIterator[AdzunaClient]:
    """Bind a single per-run AdzunaClient into async context."""
    token = _ACTIVE_CLIENT.set(client)
    try:
        yield client
    finally:
        _ACTIVE_CLIENT.reset(token)


@contextmanager
def collect_fetch_results() -> Iterator[list[FetchResult]]:
    """Collect FetchResult diagnostics across fetch_jobs tool calls in one node run."""
    bucket: list[FetchResult] = []
    token = _FETCH_RESULTS.set(bucket)
    try:
        yield bucket
    finally:
        _FETCH_RESULTS.reset(token)


@tool
async def fetch_jobs(
    what: str,
    where: str,
    country: str,
    days_old: int = 30,
    page: int = 1,
) -> list[RawPosting]:
    """Fetch public job postings from Adzuna for the given search parameters."""
    active = _ACTIVE_CLIENT.get()
    if active is not None:
        result = await active.fetch_page(
            what=what, where=where, country=country, days_old=days_old, page=page
        )
    else:
        async with AdzunaClient() as transient:
            result = await transient.fetch_page(
                what=what, where=where, country=country, days_old=days_old, page=page
            )

    collector = _FETCH_RESULTS.get()
    if collector is not None:
        collector.append(result)
    return result.postings


def bind_jobs_tool(llm: Any) -> Any:
    """Bind fetch_jobs tool to the provided chat model."""
    return llm.bind_tools([fetch_jobs])
