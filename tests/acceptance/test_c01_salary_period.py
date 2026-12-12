"""C01: monthly INR must annualise; annual must not be touched."""

import pytest

from talent_scout.tools.salary import normalize_posting_salary


def test_c01_monthly_inr_annualises(inr_monthly):
    """21000/month -> 252000/year."""
    result = normalize_posting_salary(inr_monthly, target_currency="INR")
    assert result.annual_min == pytest.approx(252000.0)


def test_c01_monthly_records_assumption(inr_monthly):
    """The coercion must be disclosed, not silent."""
    result = normalize_posting_salary(inr_monthly, target_currency="INR")
    assert any("monthly" in a.lower() for a in result.assumptions)


def test_c01_annual_inr_unchanged(inr_annual):
    """An explicit annual value must pass through untouched."""
    result = normalize_posting_salary(inr_annual, target_currency="INR")
    assert result.annual_min == pytest.approx(1200000.0)


def test_c01_hourly_still_2080(inr_monthly):
    """Existing hourly path must not regress."""
    raw = {"salary_min": 500.0, "salary_max": 500.0, "currency": "INR",
           "salary_is_predicted": False, "period": "hourly"}
    result = normalize_posting_salary(raw, target_currency="INR")
    assert result.annual_min == pytest.approx(500.0 * 2080)


def test_c01_predicted_flagged(inr_annual):
    """Predicted must stay flagged and out of the disclosed pool."""
    raw = dict(inr_annual, salary_is_predicted=True)
    result = normalize_posting_salary(raw, target_currency="INR")
    assert result.is_predicted is True


def test_c01_zero_treated_missing():
    """Zero is missing, not a real value."""
    raw = {"salary_min": 0.0, "salary_max": 0.0, "currency": "INR",
           "salary_is_predicted": False, "period": "annual"}
    result = normalize_posting_salary(raw, target_currency="INR")
    assert result.annual_min is None
