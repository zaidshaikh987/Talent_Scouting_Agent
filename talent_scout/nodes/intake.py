"""Intake node: normalize and validate incoming hiring requests."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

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
        country = country.lower()

    settings = get_settings()
    currency = _clean_optional_str(raw.get("currency"))
    resolved_currency = (
        currency.upper()
        if currency is not None
        else infer_currency_for_country(country, settings.target_currency)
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
        "run_notes": [f"intake: normalized role='{request.role}', location='{request.location}'"],
    }
