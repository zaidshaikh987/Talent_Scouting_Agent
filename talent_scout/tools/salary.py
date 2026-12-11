"""Salary normalization helpers (expanded with full period/FX logic in P7)."""

from __future__ import annotations

from talent_scout.schemas import NormalizedSalary, RawPosting


def normalize_posting_salary(
    posting: RawPosting,
    *,
    target_currency: str = "INR",
    default_source_currency: str = "INR",
) -> NormalizedSalary:
    """Baseline P3 salary wrapper (expanded with full parsing & FX conversion in P7)."""
    del default_source_currency
    if posting.salary_min is None and posting.salary_max is None:
        return NormalizedSalary(
            currency=target_currency,
            is_predicted=posting.salary_is_predicted,
            is_disclosed=False,
        )
    s_min = posting.salary_min
    s_max = posting.salary_max
    if s_min is not None and s_max is not None and s_min > s_max:
        s_min, s_max = s_max, s_min
    mid = (
        round((s_min + s_max) / 2.0, 2)
        if s_min is not None and s_max is not None
        else (s_min if s_min is not None else s_max)
    )
    return NormalizedSalary(
        annual_min=s_min,
        annual_max=s_max,
        annual_mid=mid,
        currency=target_currency,
        source_currency=posting.currency or target_currency,
        period="annual",
        is_predicted=posting.salary_is_predicted,
        is_disclosed=not posting.salary_is_predicted,
    )
