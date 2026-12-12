"""Salary normalization: period annualization, text parsing, and static FX conversion."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from talent_scout.config import (
    ANNUAL_DAYS,
    ANNUAL_HOURS,
    ANNUAL_MONTHS,
    ANNUAL_WEEKS,
    STATIC_FX_RATES_TO_USD,
)
from talent_scout.schemas import NormalizedSalary, RawPosting, SalaryPeriod

_PERIOD_MULTIPLIER: dict[SalaryPeriod, int] = {
    "hourly": ANNUAL_HOURS,
    "daily": ANNUAL_DAYS,
    "weekly": ANNUAL_WEEKS,
    "monthly": ANNUAL_MONTHS,
    "annual": 1,
    "unknown": 1,
}

_PERIOD_ASSUMPTIONS: dict[SalaryPeriod, str] = {
    "hourly": f"Annualized hourly pay using {ANNUAL_HOURS} hours/year (40 hrs/wk x 52 wks).",
    "daily": f"Annualized daily rate using {ANNUAL_DAYS} working days/year.",
    "weekly": f"Annualized weekly pay using {ANNUAL_WEEKS} weeks/year.",
    "monthly": f"Annualized monthly salary using {ANNUAL_MONTHS} months/year.",
}

_CURRENCY_TOKEN = r"(?:S\$|C\$|A\$|£|€|₹|\$|GBP|EUR|INR|USD|SGD|CAD|AUD|Rs\.?)"
_NUM_TOKEN = r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?"
_SCALE_TOKEN = r"(?:\s*(?:k|K|m|M|lpa|LPA|lakhs?))?"
_PERIOD_SUFFIX = (
    r"(?:\s*(?:/\s*(?:hr|hour|day|wk|week|mo|month|yr|year)|"
    r"per\s+(?:hour|day|week|month|annum|year)|hourly|daily|weekly|monthly|annual|annually|p\.?a\.?|pcm|lpa))?"
)

_RANGE_RE = re.compile(
    rf"(?P<c1>{_CURRENCY_TOKEN})?\s*(?P<n1>{_NUM_TOKEN})(?P<s1>{_SCALE_TOKEN})"
    rf"\s*(?:-|\u2013|\u2014|\bto\b)\s*"
    rf"(?P<c2>{_CURRENCY_TOKEN})?\s*(?P<n2>{_NUM_TOKEN})(?P<s2>{_SCALE_TOKEN})"
    rf"(?P<period>{_PERIOD_SUFFIX})",
    flags=re.IGNORECASE,
)

_SINGLE_RE = re.compile(
    rf"(?P<c1>{_CURRENCY_TOKEN})?\s*(?P<n1>{_NUM_TOKEN})(?P<s1>{_SCALE_TOKEN})"
    rf"(?P<period>{_PERIOD_SUFFIX})",
    flags=re.IGNORECASE,
)

_NON_SALARY_AFTER_RE = re.compile(
    r"^\s*(?:in\s+)?(?:series\s+[a-z]|funding|raised|valuation|revenue|arr|mrr|capital|budget|aum|"
    r"seed|round|customers|users|downloads|employees|members|followers|sq\.?\s*ft)\b",
    flags=re.IGNORECASE,
)
_SALARY_CONTEXT_RE = re.compile(
    r"\b(?:salary|compensation|pay(?:ing)?|package|ctc|remuneration|ote|tc|wage|stipend|"
    r"base|earnings|range|annum|annual(?:ly)?|per\s+year|p\.?a\.?|/\s*(?:yr|year))\b",
    flags=re.IGNORECASE,
)
_MAX_TEXT_ANNUAL_USD = 2_000_000.0


def _map_currency(token: str | None, fallback: str) -> str:
    if not token:
        return fallback.upper()
    t = token.strip().upper().rstrip(".")
    mapping = {
        "$": "USD",
        "USD": "USD",
        "£": "GBP",
        "GBP": "GBP",
        "€": "EUR",
        "EUR": "EUR",
        "₹": "INR",
        "RS": "INR",
        "INR": "INR",
        "S$": "SGD",
        "SGD": "SGD",
        "C$": "CAD",
        "CAD": "CAD",
        "A$": "AUD",
        "AUD": "AUD",
    }
    return mapping.get(t, fallback.upper())


def _apply_scale(num_str: str, scale_str: str | None) -> float:
    val = float(num_str.replace(",", ""))
    scale = (scale_str or "").strip().lower()
    if scale == "k":
        return val * 1_000.0
    if scale == "m":
        return val * 1_000_000.0
    if scale in ("lpa", "lakh", "lakhs"):
        return val * 100_000.0
    return val


_SCHEDULE_NOISE_RE = re.compile(
    r"\b\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:days?|hrs?|hours?)\s*(?:/|a|per)\s*(?:week|wk|day|month)\b"
    r"|\bweekly\s+(?:off|offs|meeting|meetings|report|reports|review|reviews|call|calls|sync)\b",
    flags=re.IGNORECASE,
)


def _detect_period(text: str) -> SalaryPeriod:
    low = _SCHEDULE_NOISE_RE.sub(" ", text.lower())
    has_annual = bool(
        re.search(
            r"(/|\bper\s+)(yr|year|annum)\b|\bannual(?:ly)?\b|\bp\.?a\.?\b|\blpa\b|\bctc\b", low
        )
    )
    if re.search(r"(/|\bper\s+)(hr|hour)\b|\bhourly\b|\bp\.?h\.?\b", low):
        return "hourly"
    if re.search(r"(/|\bper\s+)(day|d)\b|\bdaily\b|\bp\.?d\.?\b", low):
        return "daily"
    if has_annual:
        return "annual"
    if re.search(r"(/|\bper\s+)(wk|week)\b|\bweekly\b", low):
        return "weekly"
    if re.search(r"(/|\bper\s+)(mo|month)\b|\bmonthly\b|\bpcm\b|\bp\.?m\.?\b", low):
        return "monthly"
    return "unknown"


def _has_salary_signal(
    currency_tok: str | None, scale_tok: str | None, period: SalaryPeriod, raw_num: str
) -> bool:
    if currency_tok or (scale_tok and scale_tok.strip()) or period != "unknown":
        return True
    return "," in raw_num and float(raw_num.replace(",", "")) >= 1000.0


def _is_plausible_text_salary(
    text: str,
    start: int,
    end: int,
    val_min: float,
    val_max: float,
    curr: str,
    scale_tok: str | None,
    period: SalaryPeriod,
) -> bool:
    """Reject non-salary funding/revenue figures (e.g. 'EUR 9M') parsed from job descriptions."""
    if _NON_SALARY_AFTER_RE.match(text[end:]):
        return False
    scale = (scale_tok or "").strip().lower()
    if scale == "m":
        window = text[max(0, start - 40) : min(len(text), end + 40)]
        if period == "unknown" and not _SALARY_CONTEXT_RE.search(window):
            return False
    max_usd = val_max / STATIC_FX_RATES_TO_USD.get(curr, 1.0)
    return val_min > 0.0 and max_usd <= _MAX_TEXT_ANNUAL_USD


def parse_salary_text(
    text: str,
    *,
    default_currency: str = "USD",
) -> tuple[float | None, float | None, str, SalaryPeriod]:
    """Parse salary bounds, currency, and pay period from free text."""
    if not text.strip():
        return None, None, default_currency.upper(), "unknown"

    for match in _RANGE_RE.finditer(text):
        c1, n1, s1 = match.group("c1"), match.group("n1"), match.group("s1")
        c2, n2, s2 = match.group("c2"), match.group("n2"), match.group("s2")
        period = _detect_period(match.group("period") or "")
        if not (_has_salary_signal(c1 or c2, s1 or s2, period, n1)):
            continue
        effective_s1 = s1 if (s1 and s1.strip()) else s2
        v1 = _apply_scale(n1, effective_s1)
        v2 = _apply_scale(n2, s2)
        if v1 > v2:
            v1, v2 = v2, v1
        curr = _map_currency(c1 or c2, "INR" if "lpa" in (s2 or "").lower() else default_currency)
        if not _is_plausible_text_salary(
            text, match.start(), match.end(), v1, v2, curr, s2 or s1, period
        ):
            continue
        return v1, v2, curr, (period if period != "unknown" else "annual")

    for match in _SINGLE_RE.finditer(text):
        c1, n1, s1 = match.group("c1"), match.group("n1"), match.group("s1")
        period = _detect_period(match.group("period") or "")
        if not _has_salary_signal(c1, s1, period, n1):
            continue
        val = _apply_scale(n1, s1)
        curr = _map_currency(c1, "INR" if "lpa" in (s1 or "").lower() else default_currency)
        if not _is_plausible_text_salary(
            text, match.start(), match.end(), val, val, curr, s1, period
        ):
            continue
        return val, val, curr, (period if period != "unknown" else "annual")

    return None, None, default_currency.upper(), "unknown"


def convert_currency(amount: float, source_currency: str, target_currency: str) -> float:
    """Convert amount between currencies using static FX rates relative to USD."""
    src = source_currency.upper()
    dst = target_currency.upper()
    if src == dst:
        return round(amount, 2)
    src_rate = STATIC_FX_RATES_TO_USD.get(src, 1.0)
    dst_rate = STATIC_FX_RATES_TO_USD.get(dst, 1.0)
    return round((amount / src_rate) * dst_rate, 2)


def _positive_or_none(value: Any) -> float | None:
    """Coerce missing or non-positive salary bounds to None."""
    if value is None:
        return None
    val = float(value)
    return val if val > 0.0 else None


def _resolve_salary_period(
    ref_val: float,
    source_curr: str,
    explicit_period: str | None,
    detected: SalaryPeriod,
) -> tuple[SalaryPeriod, str | None]:
    """Determine annualization period from explicit tag, text cue, or currency magnitude."""
    valid_periods: tuple[SalaryPeriod, ...] = (
        "hourly",
        "daily",
        "weekly",
        "monthly",
        "annual",
    )
    if explicit_period and explicit_period.lower() in valid_periods:
        chosen: SalaryPeriod = explicit_period.lower()  # type: ignore[assignment]
        return chosen, _PERIOD_ASSUMPTIONS.get(chosen)

    ref_usd = ref_val / STATIC_FX_RATES_TO_USD.get(source_curr, 1.0)
    if detected != "unknown":
        if detected == "hourly" and ref_usd <= 500.0:
            return "hourly", _PERIOD_ASSUMPTIONS["hourly"]
        if detected == "daily" and ref_usd <= 3_000.0:
            return "daily", _PERIOD_ASSUMPTIONS["daily"]
        if (
            detected == "weekly"
            and ref_usd <= 3_000.0
            and not (source_curr == "INR" and ref_val >= 100_000.0)
        ):
            return "weekly", _PERIOD_ASSUMPTIONS["weekly"]
        if (
            detected == "monthly"
            and ref_usd <= 25_000.0
            and not (source_curr == "INR" and ref_val >= 250_000.0)
        ):
            return "monthly", _PERIOD_ASSUMPTIONS["monthly"]
        return "annual", None

    if source_curr == "INR":
        if 5_000.0 <= ref_val < 150_000.0:
            return (
                "monthly",
                "Inferred monthly pay (unannotated INR < 150,000); "
                f"annualized using {ANNUAL_MONTHS} months/year.",
            )
        if 500.0 <= ref_val < 5_000.0:
            return (
                "daily",
                "Inferred daily rate (unannotated INR < 5,000); "
                f"annualized using {ANNUAL_DAYS} working days/year.",
            )
        if 0.0 < ref_val < 500.0:
            return (
                "hourly",
                "Inferred hourly rate (unannotated INR < 500); "
                f"annualized using {ANNUAL_HOURS} hours/year.",
            )
    else:
        if 1_000.0 <= ref_usd < 15_000.0:
            return (
                "monthly",
                "Inferred monthly pay (unannotated < $15,000 USD equivalent); "
                f"annualized using {ANNUAL_MONTHS} months/year.",
            )
        if 150.0 <= ref_usd < 1_000.0:
            return (
                "weekly",
                "Inferred weekly pay (unannotated < $1,000 USD equivalent); "
                f"annualized using {ANNUAL_WEEKS} weeks/year.",
            )
        if 0.0 < ref_usd < 150.0:
            return (
                "hourly",
                "Inferred hourly rate (unannotated < $150 USD equivalent); "
                f"annualized using {ANNUAL_HOURS} hours/year.",
            )
    return "annual", None


def normalize_posting_salary(
    posting: RawPosting | Mapping[str, Any],
    *,
    target_currency: str = "INR",
    default_source_currency: str = "INR",
) -> NormalizedSalary:
    """Normalize a RawPosting or salary mapping to annual frequency and single currency."""
    if isinstance(posting, Mapping):
        raw_min = posting.get("salary_min")
        raw_max = posting.get("salary_max")
        raw_curr = posting.get("currency")
        is_pred = bool(posting.get("salary_is_predicted", False))
        explicit_period_raw = posting.get("period")
        explicit_period = str(explicit_period_raw) if explicit_period_raw else None
        text_parts = [
            str(x) for x in (posting.get("salary_raw"), posting.get("description")) if x is not None
        ]
    else:
        raw_min = posting.salary_min
        raw_max = posting.salary_max
        raw_curr = posting.currency
        is_pred = posting.salary_is_predicted
        explicit_period = None
        text_parts = [x for x in (posting.salary_raw, posting.description) if x]

    target_curr = target_currency.upper()
    text_blob = "\n".join(text_parts)
    assumptions: list[str] = []

    s_min = _positive_or_none(raw_min)
    s_max = _positive_or_none(raw_max)
    period_note: str | None = None

    if s_min is not None or s_max is not None:
        source_curr = (str(raw_curr) if raw_curr else default_source_currency).upper()
        detected = _detect_period(text_blob)
        ref_val = s_min if s_min is not None else (s_max or 0.0)
        period, period_note = _resolve_salary_period(
            ref_val, source_curr, explicit_period, detected
        )
    else:
        fallback_src = (str(raw_curr) if raw_curr else default_source_currency).upper()
        parsed_min, parsed_max, source_curr, parsed_period = parse_salary_text(
            text_blob, default_currency=fallback_src
        )
        s_min = _positive_or_none(parsed_min)
        s_max = _positive_or_none(parsed_max)
        period = parsed_period
        if s_min is not None or s_max is not None:
            ref_val = s_min if s_min is not None else (s_max or 0.0)
            if period in _PERIOD_ASSUMPTIONS:
                period_note = _PERIOD_ASSUMPTIONS[period]
            elif explicit_period is None and _detect_period(text_blob) == "unknown":
                period, period_note = _resolve_salary_period(ref_val, source_curr, None, "unknown")

    if s_min is None and s_max is None:
        return NormalizedSalary(
            currency=target_curr,
            source_currency=str(raw_curr) if raw_curr else None,
            period="unknown",
            is_predicted=is_pred,
            is_disclosed=False,
        )

    if s_min is not None and s_max is not None and s_min > s_max:
        s_min, s_max = s_max, s_min

    mult = _PERIOD_MULTIPLIER[period]
    if period_note:
        assumptions.append(period_note)

    annual_min = s_min * mult if s_min is not None else None
    annual_max = s_max * mult if s_max is not None else None

    if source_curr != target_curr:
        if annual_min is not None:
            annual_min = convert_currency(annual_min, source_curr, target_curr)
        if annual_max is not None:
            annual_max = convert_currency(annual_max, source_curr, target_curr)
        assumptions.append(
            f"Converted {source_curr} to {target_curr} using static FX rates "
            f"(1 USD = {STATIC_FX_RATES_TO_USD.get(source_curr, 1.0)} {source_curr}, "
            f"{STATIC_FX_RATES_TO_USD.get(target_curr, 1.0)} {target_curr})."
        )
    else:
        if annual_min is not None:
            annual_min = round(annual_min, 2)
        if annual_max is not None:
            annual_max = round(annual_max, 2)

    if annual_min is not None and annual_max is not None:
        annual_mid: float | None = round((annual_min + annual_max) / 2.0, 2)
    else:
        annual_mid = annual_min if annual_min is not None else annual_max

    if explicit_period is None and annual_mid is not None:
        mid_usd = annual_mid / STATIC_FX_RATES_TO_USD.get(target_curr, 1.0)
        if mid_usd > 2_500_000.0:
            return NormalizedSalary(
                currency=target_curr,
                source_currency=source_curr,
                period="unknown",
                is_predicted=is_pred,
                is_disclosed=False,
                assumptions=[
                    "Excluded implausible outlier salary figure (> $2.5M USD equivalent) "
                    "from compensation statistics."
                ],
            )

    return NormalizedSalary(
        annual_min=annual_min,
        annual_max=annual_max,
        annual_mid=annual_mid,
        currency=target_curr,
        source_currency=source_curr,
        period=period,
        is_predicted=is_pred,
        is_disclosed=(not is_pred) and (annual_mid is not None),
        assumptions=assumptions,
    )
