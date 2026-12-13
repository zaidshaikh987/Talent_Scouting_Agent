"""Phase P3 tests (T-P3.1..T-P3.7): Adzuna client, @tool binding, retries, dedupe."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from langchain_core.messages import AIMessage

from talent_scout.nodes.gather import compute_fingerprint, dedupe_normalize, fetch_postings
from talent_scout.schemas import HiringRequest, RawPosting, SearchPlan
from talent_scout.state import new_thread_config
from talent_scout.tools.jobs_api import (
    AdzunaClient,
    bind_jobs_tool,
    fetch_jobs,
    infer_country,
    use_jobs_client,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


class FakeToolChatModel:
    """Minimal chat model supporting bind_tools and returning tool_calls."""

    def __init__(self, tool_calls: list[dict[str, Any]]) -> None:
        self._tool_calls = tool_calls
        self.bound_tools: list[Any] = []

    def bind_tools(self, tools: list[Any]) -> FakeToolChatModel:
        self.bound_tools = list(tools)
        return self

    def invoke(self, _messages: Any) -> AIMessage:
        return AIMessage(content="", tool_calls=self._tool_calls)  # type: ignore[arg-type]


async def test_tp3_1_fetch_jobs_returns_typed_raw_postings(respx_mock: respx.MockRouter) -> None:
    payload = _load_fixture("adzuna_data_analyst_in.json")
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        return_value=httpx.Response(200, json=payload)
    )
    async with (
        AdzunaClient(app_id="id", app_key="key") as client,
        use_jobs_client(client),
    ):
        postings = await fetch_jobs.ainvoke(
            {
                "what": "Data Analyst",
                "where": "Bangalore",
                "country": "in",
                "days_old": 30,
                "page": 1,
            }
        )
    assert len(postings) == 8
    assert all(isinstance(p, RawPosting) for p in postings)
    assert postings[0].company == "Razorpay"


def test_tp3_2_tool_is_bound_to_model() -> None:
    llm = FakeToolChatModel([])
    bound = bind_jobs_tool(llm)
    assert any(getattr(t, "name", "") == "fetch_jobs" for t in bound.bound_tools)


async def test_tp3_3_rate_limit_retries_honoring_retry_after_then_partial(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    route = respx_mock.get("https://api.adzuna.com/v1/api/jobs/in/search/1").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0.25"}),
            httpx.Response(429, headers={"Retry-After": "0.5"}),
            httpx.Response(429, headers={"Retry-After": "0.5"}),
        ]
    )
    async with AdzunaClient(app_id="id", app_key="key") as client:
        res = await client.fetch_page(
            what="Data Analyst", where="Bangalore", country="in", days_old=30, page=1
        )
    assert route.call_count == 3
    assert res.exhausted is True
    assert res.postings == []
    assert res.reason is not None and "429" in res.reason
    assert any(abs(s - 0.25) < 0.05 for s in slept)


async def test_tp3_4_timeout_returns_partial_result_with_reason(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    payload = _load_fixture("adzuna_thin.json")
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/1").mock(
        return_value=httpx.Response(200, json=payload)
    )
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/2").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )
    llm = FakeToolChatModel(
        [
            {
                "name": "fetch_jobs",
                "args": {
                    "what": "Firmware Engineer",
                    "where": "Marfa, Texas",
                    "country": "us",
                    "days_old": 30,
                    "page": 1,
                },
                "id": "tc-1",
            },
            {
                "name": "fetch_jobs",
                "args": {
                    "what": "Firmware Engineer",
                    "where": "Marfa, Texas",
                    "country": "us",
                    "days_old": 30,
                    "page": 2,
                },
                "id": "tc-2",
            },
        ]
    )
    cfg = new_thread_config("timeout-partial")
    cfg["configurable"]["llm"] = llm
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    out = await fetch_postings(
        {
            "run_id": "run-timeout",
            "plan": SearchPlan(
                title_variants=["Firmware Engineer"],
                location="Marfa, Texas",
                country="us",
            ),
            "fetch_attempt": 0,
        },
        cfg,  # type: ignore[arg-type]
    )
    assert len(out["raw_postings"]) == 2
    assert out["api_exhausted"] is True
    assert any("timeout" in n.lower() or "partial" in n.lower() for n in out["run_notes"])


def test_tp3_5_identical_postings_collapse_and_record_dropped() -> None:
    filthy = _load_fixture("adzuna_filthy.json")["results"]
    raw = [
        RawPosting(
            id=str(item["id"]),
            title=str(item["title"]),
            company=str(item["company"]["display_name"]),
            location=str(item["location"]["display_name"]),
            description=str(item["description"]),
            salary_min=item["salary_min"],
            salary_max=item["salary_max"],
            salary_is_predicted=item["salary_is_predicted"] == "1",
            redirect_url=item.get("redirect_url"),
        )
        for item in filthy
    ]
    out = dedupe_normalize(
        {
            "run_id": "dedupe-run",
            "raw_postings": raw,
            "seen_fingerprints": set(),
        }
    )
    fps = [p.fingerprint for p in out["postings"]]
    assert len(fps) == len(set(fps))
    assert len(out["postings"]) < len(raw)
    assert len(out["dropped_records"]) >= 1
    assert any("duplicate" in d.reason.lower() for d in out["dropped_records"])


def test_tp3_6_fingerprint_stable_under_whitespace_case_and_slash_noise() -> None:
    p_a = RawPosting(
        id="1",
        title="Senior Backend Engineer",
        company="Acme Tech",
        location="Austin, Texas",
        description="Build microservices at https://example.com/jobs/1/ with Postgres.",
        salary_min=100000,
        salary_max=120000,
    )
    p_b = RawPosting(
        id="2",
        title="  senior   backend  engineer  ",
        company="  ACME TECH ",
        location="austin,  texas ",
        description="  build microservices   at https://example.com/jobs/1 with postgres. ",
        salary_min=100000,
        salary_max=120000,
    )
    assert compute_fingerprint(p_a) == compute_fingerprint(p_b)


def test_tp3_7_country_inference() -> None:
    assert infer_country("Bangalore") == "in"
    assert infer_country("Texas") == "us"
    assert infer_country("London, UK") == "gb"
    assert infer_country("Atlantis") is None


async def test_client_5xx_retries_and_400_fails_fast(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    payload = _load_fixture("adzuna_thin.json")
    r500 = respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/1").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=payload)]
    )
    async with AdzunaClient(app_id="id", app_key="key") as client:
        res_ok = await client.fetch_page(what="Engineer", where="Austin", country="us", page=1)
        assert r500.call_count == 2
        assert res_ok.exhausted is False
        assert res_ok.retries == 1
        assert len(res_ok.postings) == 2

    r401 = respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/2").mock(
        return_value=httpx.Response(401)
    )
    async with AdzunaClient(app_id="id", app_key="key") as client:
        res_401 = await client.fetch_page(what="Engineer", where="Austin", country="us", page=2)
        assert r401.call_count == 1
        assert res_401.exhausted is True
        assert res_401.reason is not None and "401" in res_401.reason


async def test_fetch_postings_fallback_when_model_emits_no_tool_calls(
    respx_mock: respx.MockRouter,
) -> None:
    payload = _load_fixture("adzuna_thin.json")
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/1").mock(
        return_value=httpx.Response(200, json=payload)
    )
    cfg = new_thread_config("empty-tool-calls")
    cfg["configurable"]["llm"] = FakeToolChatModel([])
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")

    out = await fetch_postings(
        {
            "run_id": "run-empty-tc",
            "plan": SearchPlan(
                title_variants=["Firmware Engineer"],
                location="Marfa, Texas",
                country="us",
            ),
            "fetch_attempt": 0,
        },
        cfg,  # type: ignore[arg-type]
    )
    assert len(out["raw_postings"]) == 2


def test_country_inference_handles_tier2_indian_cities_and_drops_off_role_postings() -> None:
    assert infer_country("Nashik") == "in"
    assert infer_country("Jaipur, India") == "in"

    raw = [
        RawPosting(
            id="off-1",
            title="TGT Science Teacher (Grades 6 to 10)",
            company="State Board School",
            location="Nashik",
            description="School timings 7:20 am to 3:30 pm teaching science.",
        ),
        RawPosting(
            id="off-2",
            title="Technical Lead-DCS",
            company="Emerson",
            location="Nashik",
            description="DCS Hardware Design and SIS Engineering plant commissioning.",
        ),
        RawPosting(
            id="on-1",
            title="Junior Data Scientist",
            company="Analytics Co",
            location="Nashik",
            description="Build Python and Machine Learning models with SQL pipelines.",
        ),
    ]
    out = dedupe_normalize(
        {
            "run_id": "r-rel",
            "request": HiringRequest(role="Data Scientist", location="Nashik", country="in"),
            "plan": SearchPlan(
                title_variants=["Data Scientist", "Junior Data Scientist"],
                location="Nashik",
                country="in",
            ),
            "raw_postings": raw,
            "seen_fingerprints": set(),
        }
    )
    kept_ids = [p.id for p in out["postings"]]
    assert kept_ids == ["on-1"]
    assert len(out["dropped_records"]) == 2
    assert all("off-role" in d.reason for d in out["dropped_records"])


async def test_fetch_page_handles_malformed_json_and_bad_posting_rows(
    respx_mock: respx.MockRouter,
) -> None:
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/1").mock(
        return_value=httpx.Response(200, text="<html>not json</html>")
    )
    respx_mock.get("https://api.adzuna.com/v1/api/jobs/us/search/2").mock(
        return_value=httpx.Response(
            200,
            json={
                "count": 2,
                "results": [
                    {"id": "bad-row", "title": "Bad", "salary_min": "not-a-number"},
                    {
                        "id": "good-row",
                        "title": "Data Engineer",
                        "company": {"display_name": "Acme"},
                        "location": {"display_name": "Austin"},
                        "description": "SQL and Python",
                        "salary_min": 120000,
                        "salary_max": 140000,
                        "salary_is_predicted": "0",
                    },
                ],
            },
        )
    )
    async with AdzunaClient(app_id="id", app_key="key") as client:
        bad_res = await client.fetch_page(
            what="Data Engineer", where="Austin", country="us", page=1
        )
        assert bad_res.exhausted is True
        assert bad_res.postings == []
        assert bad_res.reason and "invalid JSON" in bad_res.reason

        mixed_res = await client.fetch_page(
            what="Data Engineer", where="Austin", country="us", page=2
        )
        assert mixed_res.exhausted is False
        assert [p.id for p in mixed_res.postings] == ["good-row"]


async def test_model_tool_calls_capped_and_intake_validates_currency(
    respx_mock: respx.MockRouter,
) -> None:
    from talent_scout.errors import InvalidRequest
    from talent_scout.nodes.gather import MAX_MODEL_TOOL_CALLS
    from talent_scout.nodes.intake import intake

    route = respx_mock.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/us/search/\d+").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    tool_calls = [
        {
            "name": "fetch_jobs",
            "args": {
                "what": "Data Engineer",
                "where": "Austin",
                "country": "United States",
                "days_old": 30,
                "page": i,
            },
            "id": f"tc-{i}",
        }
        for i in range(1, 13)
    ]
    cfg = new_thread_config("cap-calls")
    cfg["configurable"]["llm"] = FakeToolChatModel(tool_calls)
    cfg["configurable"]["jobs_client"] = AdzunaClient(app_id="id", app_key="key")
    await fetch_postings(
        {
            "run_id": "r-cap",
            "plan": SearchPlan(
                title_variants=["Data Engineer"],
                location="Austin, Texas",
                country="us",
            ),
            "fetch_attempt": 0,
        },
        cfg,  # type: ignore[arg-type]
    )
    assert route.call_count == MAX_MODEL_TOOL_CALLS

    with pytest.raises(InvalidRequest):
        intake(
            {"run_id": "r-bad-curr", "raw_input": {"role": "Engineer", "currency": "US DOLLARS"}}
        )
    ok_intake = intake(
        {
            "run_id": "r-ok-country",
            "raw_input": {"role": "Data Analyst", "location": "Austin", "country": "United States"},
        }
    )
    assert ok_intake["request"].country == "us"
