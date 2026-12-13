"""Intake node: normalize and validate incoming hiring requests with optional Store prefs."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from langgraph.config import get_config, get_store
from langgraph.store.base import BaseStore
from pydantic import ValidationError

from talent_scout.config import get_settings
from talent_scout.errors import InvalidRequest
from talent_scout.logging import get_logger, set_log_context
from talent_scout.schemas import HiringRequest
from talent_scout.state import ScoutState
from talent_scout.tools.jobs_api import infer_country, infer_currency_for_country


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _resolve_user_id(raw: dict[str, Any]) -> str:
    if raw.get("user_id"):
        return str(raw["user_id"]).strip()
    try:
        cfg = get_config().get("configurable") or {}
        if cfg.get("user_id"):
            return str(cfg["user_id"]).strip()
    except RuntimeError:
        return "default"
    return "default"


def _get_active_store() -> BaseStore | None:
    try:
        return get_store()
    except RuntimeError:
        return None


def _resolve_currency_with_store(
    explicit_currency: str | None,
    country: str | None,
    user_id: str,
    notes: list[str],
) -> str:
    settings = get_settings()
    store = _get_active_store()
    stored_currency: str | None = None
    if explicit_currency is None and store is not None:
        item = store.get(("user_prefs", user_id), "currency")
        if item is not None and isinstance(item.value, dict) and item.value.get("currency"):
            stored_currency = str(item.value["currency"]).upper()
            notes.append(
                f"intake: recalled preferred currency '{stored_currency}' from LangGraph Store"
            )
    resolved = (
        explicit_currency.upper()
        if explicit_currency is not None
        else (stored_currency or infer_currency_for_country(country, settings.target_currency))
    )
    if explicit_currency is not None and store is not None:
        store.put(("user_prefs", user_id), "currency", {"currency": resolved})
    return resolved


def intake(state: ScoutState) -> dict[str, Any]:
    """Normalize raw hiring request input into a validated HiringRequest."""
    run_id = str(state.get("run_id") or uuid4())
    set_log_context(run_id=run_id, node="intake")
    logger = get_logger("intake", run_id=run_id)

    raw = state.get("raw_input")
    if raw is None and state.get("request") is not None:
        raw = state["request"].model_dump()
    if not isinstance(raw, dict):
        raise InvalidRequest(
            "Missing raw_input hiring request payload.", run_id=run_id, node="intake"
        )

    role = str(raw.get("role") or "").strip()
    location = str(raw.get("location") or "").strip()
    country = _clean_optional_str(raw.get("country"))
    if country is None and location:
        country = infer_country(location)
    elif country is not None:
        mapped_country = infer_country(country)
        country = mapped_country or country.lower()

    raw_currency = _clean_optional_str(raw.get("currency"))
    if raw_currency is not None and (len(raw_currency) != 3 or not raw_currency.isalpha()):
        raise InvalidRequest(
            f"Invalid 3-letter currency code '{raw_currency}'.",
            run_id=run_id,
            node="intake",
        )

    notes = [f"intake: normalized role='{role}', location='{location}'"]
    resolved_currency = _resolve_currency_with_store(
        raw_currency, country, _resolve_user_id(raw), notes
    )
    work_mode = _clean_optional_str(raw.get("work_mode"))
    normalized_payload: dict[str, Any] = {
        "role": role,
        "location": location,
        "seniority": _clean_optional_str(raw.get("seniority")),
        "work_mode": work_mode.lower() if work_mode else None,
        "currency": resolved_currency,
        "country": country,
        "notes": _clean_optional_str(raw.get("notes")),
    }
    try:
        request = HiringRequest.model_validate(normalized_payload)
    except ValidationError as exc:
        raise InvalidRequest(
            f"Invalid hiring request: {exc}", run_id=run_id, node="intake"
        ) from exc

    logger.info("Accepted hiring request role='%s' location='%s'", request.role, request.location)
    return {
        "run_id": run_id,
        "request": request,
        "fetch_attempt": 0,
        "clarify_attempts": 0,
        "api_exhausted": False,
        "run_notes": notes,
    }
