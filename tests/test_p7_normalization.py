"""Phase P7 tests (T-P7.1..T-P7.7): salary normalization and skills canonicalization."""

from __future__ import annotations

import pytest

from talent_scout.config import ANNUAL_HOURS, STATIC_FX_RATES_TO_USD
from talent_scout.nodes.analyze import analyze_batch
from talent_scout.schemas import BatchLLMOutput, NormalizedPosting, RawPosting
from talent_scout.state import new_thread_config
from talent_scout.tools.salary import normalize_posting_salary, parse_salary_text
from talent_scout.tools.skills import canonicalize, extract_skills


def test_tp7_1_hourly_salary_annualizes_with_documented_hours_and_assumption() -> None:
    raw = RawPosting(
        id="h1",
        title="Backend Engineer",
        company="Acme",
        location="Austin, Texas",
        description="Contract role paying $60/hr.",
        currency="USD",
    )
    norm = normalize_posting_salary(raw, target_currency="USD", default_source_currency="USD")
    expected = round(60.0 * ANNUAL_HOURS, 2)
    assert norm.period == "hourly"
    assert norm.annual_min == expected
    assert norm.annual_max == expected
    assert norm.annual_mid == expected
    assert norm.is_disclosed is True
    assert any(str(ANNUAL_HOURS) in a for a in norm.assumptions)


def test_tp7_2_gbp_k_notation_and_range_parsing() -> None:
    s_min, s_max, curr, period = parse_salary_text("Salary £45k per annum", default_currency="GBP")
    assert (s_min, s_max, curr, period) == (45000.0, 45000.0, "GBP", "annual")

    raw_gbp = RawPosting(
        id="g1",
        title="Platform Engineer",
        description="Salary £45k per annum",
        currency="GBP",
    )
    norm_gbp = normalize_posting_salary(
        raw_gbp, target_currency="GBP", default_source_currency="GBP"
    )
    assert norm_gbp.annual_min == 45000.0
    assert norm_gbp.currency == "GBP"

    r_min, r_max, r_curr, r_period = parse_salary_text(
        "Compensation 45,000\u201360,000", default_currency="USD"
    )
    assert r_min == 45000.0
    assert r_max == 60000.0
    assert r_curr == "USD"
    assert r_period == "annual"


def test_tp7_3_missing_salary_excluded_from_median_counted_in_denominator() -> None:
    raw_missing = RawPosting(
        id="m1",
        title="Data Analyst",
        description="Competitive pay.",
    )
    norm = normalize_posting_salary(raw_missing, target_currency="INR")
    assert norm.is_disclosed is False
    assert norm.annual_min is None
    assert norm.annual_max is None
    assert norm.annual_mid is None

    p_disclosed = NormalizedPosting(
        id="d1",
        fingerprint="fp_d1_0001",
        title="Data Analyst",
        salary=normalize_posting_salary(
            RawPosting(id="d1", title="Data Analyst", salary_min=1000000, salary_max=1400000),
            target_currency="INR",
        ),
    )
    p_missing = NormalizedPosting(
        id="m1", fingerprint="fp_m1_0001", title="Data Analyst", salary=norm
    )

    class _NoopLLM:
        def with_structured_output(self, _s: type, *, method: str = "json_schema") -> object:
            del method

            class _R:
                def invoke(self, _m: object) -> BatchLLMOutput:
                    return BatchLLMOutput()

            return _R()

    cfg = new_thread_config("p7-missing-denom")
    cfg["configurable"]["llm"] = _NoopLLM()
    out = analyze_batch(
        {
            "run_id": "r-m",
            "batch_index": 0,
            "batch_postings": [p_disclosed, p_missing],
            "target_currency": "INR",
        },
        cfg,  # type: ignore[arg-type]
    )
    comp = out["batch_summaries"][0].compensation
    assert comp.n_disclosed == 1
    assert comp.n_missing == 1
    assert comp.annual_median == 1200000.0


def test_tp7_4_predicted_salary_flagged_and_never_merged_with_disclosed() -> None:
    raw_pred = RawPosting(
        id="pred-1",
        title="Software Engineer",
        salary_min=45000.0,
        salary_max=60000.0,
        salary_is_predicted=True,
        currency="USD",
    )
    norm_pred = normalize_posting_salary(raw_pred, target_currency="USD")
    assert norm_pred.is_predicted is True
    assert norm_pred.is_disclosed is False

    raw_real = RawPosting(
        id="real-1",
        title="Software Engineer",
        salary_min=100000.0,
        salary_max=120000.0,
        salary_is_predicted=False,
        currency="USD",
    )
    norm_real = normalize_posting_salary(raw_real, target_currency="USD")

    p_pred = NormalizedPosting(
        id="pred-1", fingerprint="fp_pred_001", title="Software Engineer", salary=norm_pred
    )
    p_real = NormalizedPosting(
        id="real-1", fingerprint="fp_real_001", title="Software Engineer", salary=norm_real
    )

    class _NoopLLM:
        def with_structured_output(self, _s: type, *, method: str = "json_schema") -> object:
            del method

            class _R:
                def invoke(self, _m: object) -> BatchLLMOutput:
                    return BatchLLMOutput()

            return _R()

    cfg = new_thread_config("p7-pred")
    cfg["configurable"]["llm"] = _NoopLLM()
    out = analyze_batch(
        {
            "run_id": "r-p",
            "batch_index": 0,
            "batch_postings": [p_pred, p_real],
            "target_currency": "USD",
        },
        cfg,  # type: ignore[arg-type]
    )
    comp = out["batch_summaries"][0].compensation
    assert comp.n_disclosed == 1
    assert comp.n_predicted_excluded == 1
    assert comp.annual_median == 110000.0


def test_tp7_5_and_6_synonyms_collapse_and_count_once_per_posting() -> None:
    assert canonicalize("Postgres") == "PostgreSQL"
    assert canonicalize("PostgreSQL") == "PostgreSQL"
    assert canonicalize("psql") == "PostgreSQL"
    assert canonicalize("js") == "JavaScript"
    assert canonicalize("k8s") == "Kubernetes"

    skills, variants = extract_skills(
        "We use Postgres, PostgreSQL, psql, and also Postgres in production with k8s."
    )
    assert skills.count("PostgreSQL") == 1
    assert set(variants["PostgreSQL"]) == {"Postgres", "PostgreSQL", "psql"}
    assert "Kubernetes" in skills


def test_tp7_7_unknown_skill_passes_through_trimmed_and_lowercased() -> None:
    assert canonicalize("  CustomInternalTool  ") == "custominternaltool"


def test_fx_conversion_and_periods() -> None:
    raw_gbp = RawPosting(
        id="fx-1",
        title="Platform Engineer",
        description="Salary £45k per annum.",
        currency="GBP",
    )
    norm_usd = normalize_posting_salary(
        raw_gbp, target_currency="USD", default_source_currency="GBP"
    )
    expected_usd = round(45000.0 / STATIC_FX_RATES_TO_USD["GBP"] * STATIC_FX_RATES_TO_USD["USD"], 2)
    assert norm_usd.annual_mid == expected_usd
    assert any("static fx" in a.lower() for a in norm_usd.assumptions)

    _, _, _, p_month = parse_salary_text("$5,000/month", default_currency="USD")
    _, _, _, p_week = parse_salary_text("$1,200/wk", default_currency="USD")
    _, _, _, p_day = parse_salary_text("$400/day", default_currency="USD")
    assert p_month == "monthly"
    assert p_week == "weekly"
    assert p_day == "daily"

    lpa_min, lpa_max, lpa_curr, lpa_period = parse_salary_text("12-18 LPA", default_currency="INR")
    assert (lpa_min, lpa_max, lpa_curr, lpa_period) == (1_200_000.0, 1_800_000.0, "INR", "annual")
    assert parse_salary_text("   ", default_currency="USD") == (None, None, "USD", "unknown")

    assert canonicalize("") == ""
    assert canonicalize("R") == "R"
    assert canonicalize("ai") == "AI"
    assert canonicalize("artificial intelligence") == "AI"
    assert canonicalize("full-stack") == "Full-Stack"
    assert canonicalize("fullstack") == "Full-Stack"
    assert canonicalize("ml") == "Machine Learning"
    assert canonicalize("devops") == "DevOps"
    assert canonicalize("mlops") == "MLOps"
    skills_ai, _ = extract_skills("Looking for AI and Full-Stack engineers with ML and DevOps.")
    assert {"AI", "Full-Stack", "Machine Learning", "DevOps"}.issubset(set(skills_ai))
    skills_more, _ = extract_skills("Built with Node.js, C++, and R, Python.")
    assert {"Node.js", "C++", "R", "Python"}.issubset(set(skills_more))
    assert extract_skills("   ") == ([], {})


def test_unannotated_and_text_period_inference_branches() -> None:
    """Cover INR daily/hourly/monthly and non-INR monthly/weekly/hourly branches."""
    inr_daily = normalize_posting_salary(
        {"salary_min": 2250.0, "salary_max": 2250.0, "currency": "INR"},
        target_currency="INR",
    )
    assert inr_daily.period == "daily"
    assert inr_daily.annual_min == pytest.approx(2250.0 * 260)

    inr_hourly = normalize_posting_salary(
        {"salary_min": 250.0, "salary_max": 250.0, "currency": "INR"},
        target_currency="INR",
    )
    assert inr_hourly.period == "hourly"
    assert inr_hourly.annual_min == pytest.approx(250.0 * 2080)

    usd_monthly = normalize_posting_salary(
        {"salary_min": 5000.0, "salary_max": 5000.0, "currency": "USD"},
        target_currency="USD",
    )
    assert usd_monthly.period == "monthly"
    assert usd_monthly.annual_min == pytest.approx(60000.0)

    usd_weekly = normalize_posting_salary(
        {"salary_min": 800.0, "salary_max": 800.0, "currency": "USD"},
        target_currency="USD",
    )
    assert usd_weekly.period == "weekly"
    assert usd_weekly.annual_min == pytest.approx(800.0 * 52)

    usd_hourly = normalize_posting_salary(
        {"salary_min": 60.0, "salary_max": 60.0, "currency": "USD"},
        target_currency="USD",
    )
    assert usd_hourly.period == "hourly"
    assert usd_hourly.annual_min == pytest.approx(60.0 * 2080)

    # Text-detected monthly INR > 20k still normalizes cleanly; extreme >25k USD falls back annual
    txt_mo = normalize_posting_salary(
        RawPosting(
            id="m-inr", title="DA", salary_min=28000, salary_max=35000, description="per month"
        ),
        target_currency="INR",
    )
    assert txt_mo.period == "monthly"
    assert txt_mo.annual_min == pytest.approx(28000.0 * 12)

    parsed_unann = normalize_posting_salary(
        RawPosting(id="u-inr", title="DA", description="Pay 21,000", currency="INR"),
        target_currency="INR",
    )
    assert parsed_unann.period == "monthly"
    assert parsed_unann.annual_min == pytest.approx(21000.0 * 12)

    # Check text-detected daily and weekly caps directly
    assert (
        normalize_posting_salary(
            RawPosting(
                id="d-usd", title="Eng", salary_min=400, description="per day", currency="USD"
            ),
            target_currency="USD",
        ).period
        == "daily"
    )
    assert (
        normalize_posting_salary(
            RawPosting(
                id="w-usd", title="Eng", salary_min=1500, description="per week", currency="USD"
            ),
            target_currency="USD",
        ).period
        == "weekly"
    )
    assert (
        normalize_posting_salary(
            RawPosting(
                id="a-big", title="Exec", salary_min=40000, description="per month", currency="USD"
            ),
            target_currency="USD",
        ).period
        == "annual"
    )


def test_funding_millions_noise_rejected_and_sap_embedded_canonicalized() -> None:
    """Reject 'EUR 9M Series A' / implausible outlier pay and normalize SAP/Embedded/role titles."""
    from talent_scout.tools.skills import format_skill_display, is_role_title_skill

    funding_noise = normalize_posting_salary(
        RawPosting(
            id="de-fund",
            title="ML Engineer",
            description="Join our startup backed by €9M Series A funding building audio AI in Berlin.",
            currency="EUR",
        ),
        target_currency="EUR",
    )
    assert funding_noise.is_disclosed is False
    assert funding_noise.annual_mid is None

    outlier_api = normalize_posting_salary(
        {"salary_min": 9_000_000.0, "salary_max": 9_000_000.0, "currency": "EUR"},
        target_currency="EUR",
    )
    assert outlier_api.is_disclosed is False
    assert any("outlier" in a.lower() for a in outlier_api.assumptions)

    assert canonicalize("sap") == "SAP"
    assert canonicalize("embedded") == "Embedded Systems"
    assert canonicalize("embedded software") == "Embedded Systems"
    assert is_role_title_skill("software engineer", "Software Engineer") is True
    assert is_role_title_skill("business strategy consultant", "Management Consultant") is True
    assert is_role_title_skill("PostgreSQL", "Software Engineer") is False
    assert format_skill_display("computer vision") == "Computer Vision"


def test_inr_annual_ctc_with_schedule_weekly_text_never_multiplies_by_52() -> None:
    raw = RawPosting(
        id="in-ctc",
        title="Branch Manager",
        description=(
            "Salary: ₹6 Lakh to ₹8 Lakh per year (CTC). Schedule 5 days per week, weekly review."
        ),
        salary_min=600000.0,
        salary_max=800000.0,
        salary_is_predicted=False,
        currency="INR",
    )
    norm = normalize_posting_salary(raw, target_currency="INR", default_source_currency="INR")
    assert norm.period == "annual"
    assert norm.annual_min == 600000.0
    assert norm.annual_max == 800000.0
    assert norm.annual_mid == 700000.0
