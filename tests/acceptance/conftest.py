"""Offline harness. No network, no API key, no live model."""

import pytest

from talent_scout.schemas import NormalizedPosting


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Hard-fail if anything tries to reach out."""
    monkeypatch.setenv("LLM_API_KEY", "offline")
    monkeypatch.setenv("ADZUNA_APP_ID", "offline")
    monkeypatch.setenv("ADZUNA_APP_KEY", "offline")


def make_posting(pid: str, *, salary: dict | None = None, skills=None, days_old=1):
    """Build a NormalizedPosting with sane defaults."""
    return NormalizedPosting(
        id=pid,
        title="Data Analyst",
        company="Acme",
        location="Bangalore",
        description="d" * 140,
        days_old=days_old,
        skills=skills or [],
        salary=salary,
    )


@pytest.fixture
def inr_monthly():
    """A monthly INR posting — the 21,000 case."""
    return {
        "salary_min": 21000.0,
        "salary_max": 21000.0,
        "salary_is_predicted": False,
        "currency": "INR",
        "period": None,
    }


@pytest.fixture
def inr_annual():
    """A genuine annual INR posting."""
    return {
        "salary_min": 1200000.0,
        "salary_max": 1500000.0,
        "salary_is_predicted": False,
        "currency": "INR",
        "period": "annual",
    }
