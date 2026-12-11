"""Live API integration test (skipped automatically when credentials are absent)."""

from __future__ import annotations

import pytest

from talent_scout.config import get_settings
from talent_scout.tools.jobs_api import AdzunaClient


@pytest.mark.live
async def test_live_adzuna_fetch_page() -> None:
    settings = get_settings()
    app_id = settings.adzuna_app_id.strip()
    app_key = settings.adzuna_app_key.strip()
    if not app_id or not app_key:
        pytest.skip("ADZUNA_APP_ID / ADZUNA_APP_KEY not set in environment")

    async with AdzunaClient(app_id=app_id, app_key=app_key) as client:
        res = await client.fetch_page(
            what="Data Analyst",
            where="Bangalore",
            country="in",
            days_old=30,
            page=1,
            results_per_page=10,
        )
    assert res.exhausted is False
    assert len(res.postings) > 0
