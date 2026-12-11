"""Salary normalization: period annualization, text parsing, and static FX conversion."""

from __future__ import annotations

import re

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


def _detect_period(text: str) -> SalaryPeriod:
    low = text.lower()
    if re.search(r"(/|\bper\s+)(hr|hour)\b|\bhourly\b|\bp\.?h\.?\b", low):
        return "hourly"
    if re.search(r"(/|\bper\s+)(day|d)\b|\bdaily\b|\bp\.?d\.?\b", low):
        return "daily"
    if re.search(r"(/|\bper\s+)(wk|week)\b|\bweekly\b", low):
        return "weekly"
    if re.search(r"(/|\bper\s+)(mo|month)\b|\bmonthly\b|\bpcm\b|\bp\.?m\.?\b", low):
        return "monthly"
    if re.search(r"(/|\bper\s+)(yr|year|annum)\b|\bannual(?:ly)?\b|\bp\.?a\.?\b|\blpa\b", low):
        return "annual"
    return "unknown"


def _has_salary_signal(
    currency_tok: str | None, scale_tok: str | None, period: SalaryPeriod, raw_num: str
) -> bool:
    if currency_tok or (scale_tok and scale_tok.strip()) or period != "unknown":
        return True
    return "," in raw_num and float(raw_num.replace(",", "")) >= 1000.0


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
        return v1, v2, curr, (period if period != "unknown" else "annual")

    for match in _SINGLE_RE.finditer(text):
        c1, n1, s1 = match.group("c1"), match.group("n1"), match.group("s1")
        period = _detect_period(match.group("period") or "")
        if not _has_salary_signal(c1, s1, period, n1):
            continue
        val = _apply_scale(n1, s1)
        curr = _map_currency(c1, "INR" if "lpa" in (s1 or "").lower() else default_currency)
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


def normalize_posting_salary(
    posting: RawPosting,
    *,
    target_currency: str = "INR",
    default_source_currency: str = "INR",
) -> NormalizedSalary:
    """Normalize a RawPosting salary to annual frequency and single target currency."""
    target_curr = target_currency.upper()
    text_blob = "\n".join(filter(None, [posting.salary_raw, posting.description]))
    assumptions: list[str] = []

    if posting.salary_min is not None or posting.salary_max is not None:
        s_min = posting.salary_min
        s_max = posting.salary_max
        source_curr = (posting.currency or default_source_currency).upper()
        detected = _detect_period(text_blob)
        ref_val = s_min if s_min is not None else (s_max or 0.0)
        if detected == "hourly" and ref_val <= 500:
            period: SalaryPeriod = "hourly"
        elif detected in ("daily", "weekly", "monthly") and ref_val < 20000:
            period = detected
        else:
            period = "annual"
    else:
        fallback_src = (posting.currency or default_source_currency).upper()
        s_min, s_max, source_curr, period = parse_salary_text(
            text_blob, default_currency=fallback_src
        )

    if s_min is None and s_max is None:
        return NormalizedSalary(
            currency=target_curr,
            source_currency=posting.currency,
            period="unknown",
            is_predicted=posting.salary_is_predicted,
            is_disclosed=False,
        )

    if s_min is not None and s_max is not None and s_min > s_max:
        s_min, s_max = s_max, s_min

    mult = _PERIOD_MULTIPLIER[period]
    if period in _PERIOD_ASSUMPTIONS:
        assumptions.append(_PERIOD_ASSUMPTIONS[period])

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

    return NormalizedSalary(
        annual_min=annual_min,
        annual_max=annual_max,
        annual_mid=annual_mid,
        currency=target_curr,
        source_currency=source_curr,
        period=period,
        is_predicted=posting.salary_is_predicted,
        is_disclosed=(not posting.salary_is_predicted) and (annual_mid is not None),
        assumptions=assumptions,
    )
