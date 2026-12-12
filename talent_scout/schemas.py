"""Pydantic v2 contracts for Talent Market Scout Agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ConfidenceLevel = Literal["High", "Medium", "Low"]
OutlookLevel = Literal["Favourable", "Competitive", "Hard to fill"]
InsightDimension = Literal["demand", "compensation", "skills"]
SalaryPeriod = Literal["annual", "monthly", "weekly", "daily", "hourly", "unknown"]
WorkMode = Literal["remote", "onsite", "hybrid", "any"]


class StrictModel(BaseModel):
    """Base schema rejecting extra fields."""

    model_config = ConfigDict(extra="forbid")


class HiringRequest(StrictModel):
    """Normalized hiring request input."""

    role: str = Field(min_length=1)
    location: str = ""
    seniority: str | None = None
    work_mode: WorkMode | None = None
    currency: str | None = None
    country: str | None = None
    notes: str | None = None


class QA(StrictModel):
    """Clarification question and user answer record."""

    question: str = Field(min_length=1)
    answer: str = ""
    attempt: int = Field(default=1, ge=1)


class ClarityVerdict(StrictModel):
    """Clarity assessment output."""

    is_clear: bool
    questions: list[str] = Field(default_factory=list, max_length=3)
    ambiguity: str = ""

    @field_validator("questions")
    @classmethod
    def _validate_non_empty_questions(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip() for v in values]
        if any(not v for v in cleaned):
            raise ValueError("Clarifying questions must be non-empty strings.")
        return cleaned

    @model_validator(mode="after")
    def _validate_questions_when_unclear(self) -> ClarityVerdict:
        if not self.is_clear and not self.questions:
            raise ValueError("Unclear verdict must include 1 to 3 clarifying questions.")
        return self


class SearchPlan(StrictModel):
    """Search plan for fetching job postings."""

    title_variants: list[str] = Field(min_length=1)
    location: str = Field(min_length=1)
    country: str = Field(min_length=2, max_length=2)
    days_old: int = Field(default=30, ge=1, le=365)
    target_count: int = Field(default=80, ge=1, le=300)
    target_currency: str = Field(default="INR", min_length=3, max_length=3)
    broaden_history: list[str] = Field(default_factory=list)


class PlanDecision(StrictModel):
    """Human decision at the plan approval gate."""

    approved: bool
    edited_plan: SearchPlan | None = None
    comment: str = ""


class RawPosting(StrictModel):
    """Raw job posting returned by the jobs API tool."""

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str = "Unknown"
    location: str = ""
    description: str = ""
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    salary_is_predicted: bool = False
    salary_raw: str | None = None
    currency: str | None = None
    created_at: datetime | None = None
    redirect_url: str | None = None
    category: str | None = None


class FetchResult(StrictModel):
    """Typed fetch outcome capturing partial postings and exhaustion reason."""

    postings: list[RawPosting] = Field(default_factory=list)
    exhausted: bool = False
    reason: str | None = None
    retries: int = Field(default=0, ge=0)
    total_available: int | None = Field(default=None, ge=0)


class NormalizedSalary(StrictModel):
    """Normalized annual salary in a single target currency."""

    annual_min: float | None = Field(default=None, ge=0)
    annual_max: float | None = Field(default=None, ge=0)
    annual_mid: float | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    source_currency: str | None = None
    period: SalaryPeriod = "unknown"
    is_predicted: bool = False
    is_disclosed: bool = False
    assumptions: list[str] = Field(default_factory=list)


class NormalizedPosting(StrictModel):
    """Normalized and deduplicated posting."""

    id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=8)
    title: str = Field(min_length=1)
    company: str = "Unknown"
    location: str = ""
    description: str = ""
    created_at: datetime | None = None
    salary: NormalizedSalary
    skills: list[str] = Field(default_factory=list)
    skill_variants: dict[str, list[str]] = Field(default_factory=dict)
    redirect_url: str | None = None


class SufficiencyVerdict(StrictModel):
    """Posting sufficiency decision."""

    is_sufficient: bool
    n_postings: int = Field(ge=0)
    threshold: int = Field(ge=0)
    reason: str = Field(min_length=1)


class EmployerCount(StrictModel):
    """Employer posting count."""

    name: str = Field(min_length=1)
    n: int = Field(ge=0)
    posting_ids: list[str] = Field(default_factory=list)


class DemandStats(StrictModel):
    """Demand dimension metrics."""

    n_relevant: int = Field(ge=0)
    n_recent_7d: int = Field(ge=0)
    top_employers: list[EmployerCount] = Field(default_factory=list)
    recent_posting_ids: list[str] = Field(default_factory=list)
    relevant_posting_ids: list[str] = Field(default_factory=list)


class CompensationStats(StrictModel):
    """Compensation dimension metrics."""

    annual_min: float | None = Field(default=None, ge=0)
    annual_p25: float | None = Field(default=None, ge=0)
    annual_median: float | None = Field(default=None, ge=0)
    annual_p75: float | None = Field(default=None, ge=0)
    annual_max: float | None = Field(default=None, ge=0)
    n_disclosed: int = Field(ge=0)
    n_missing: int = Field(ge=0)
    n_predicted_excluded: int = Field(default=0, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    disclosed_values: list[float] = Field(default_factory=list)
    disclosed_posting_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for alias, target in (
            ("p25", "annual_p25"),
            ("p75", "annual_p75"),
            ("disclosed_ids", "disclosed_posting_ids"),
        ):
            if alias in out:
                val = out.pop(alias)
                if target not in out:
                    out[target] = val
        return out

    def __getitem__(self, key: str) -> Any:
        aliases = {
            "p25": "annual_p25",
            "p75": "annual_p75",
            "disclosed_ids": "disclosed_posting_ids",
        }
        attr = aliases.get(key, key)
        if not hasattr(self, attr):
            raise KeyError(key)
        return getattr(self, attr)

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-style safe attribute lookup for compensation stats."""
        try:
            return self[key]
        except KeyError:
            return default


class SkillCount(StrictModel):
    """Canonical skill posting frequency."""

    canonical: str = Field(min_length=1)
    n_postings: int = Field(ge=0)
    variants: list[str] = Field(default_factory=list)
    posting_ids: list[str] = Field(default_factory=list)


class DroppedPosting(StrictModel):
    """Record of a dropped posting and reason."""

    fingerprint: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class BatchSummary(StrictModel):
    """Structured output from analyzing one batch of postings."""

    batch_index: int = Field(default=0, ge=0)
    posting_ids: list[str] = Field(default_factory=list)
    demand: DemandStats
    compensation: CompensationStats
    skills: list[SkillCount] = Field(default_factory=list)
    dropped: list[DroppedPosting] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class PostingSkills(StrictModel):
    """Per-posting extracted skills emitted by batch classification."""

    posting_id: str = Field(min_length=1)
    skills: list[str] = Field(default_factory=list)


class BatchLLMOutput(StrictModel):
    """Structured batch inspection output from LLM before deterministic aggregation."""

    dropped: list[DroppedPosting] = Field(default_factory=list)
    posting_skills: list[PostingSkills] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class MergedAnalysis(StrictModel):
    """Deterministic corpus-level merge of all BatchSummary items."""

    total_postings: int = Field(ge=0)
    posting_ids: list[str] = Field(default_factory=list)
    demand: DemandStats
    compensation: CompensationStats
    skills: list[SkillCount] = Field(default_factory=list)
    dropped: list[DroppedPosting] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class Insight(StrictModel):
    """Evidence-backed market insight."""

    text: str = Field(min_length=1)
    confidence: ConfidenceLevel
    confidence_reason: str | None = None
    n_postings: int = Field(ge=0)
    posting_ids: list[str] = Field(default_factory=list)
    dimension: InsightDimension

    @model_validator(mode="after")
    def _require_evidence_for_numeric_insights(self) -> Insight:
        if self.n_postings > 0 and not self.posting_ids:
            raise ValueError("Insights with n_postings > 0 must reference non-empty posting_ids.")
        return self


class SalaryBand(StrictModel):
    """Recommended salary band."""

    min: float | None = Field(default=None, ge=0)
    max: float | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", min_length=3, max_length=3)

    @model_validator(mode="after")
    def _validate_band_order(self) -> SalaryBand:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("SalaryBand min cannot exceed max.")
        return self


class Recommendations(StrictModel):
    """Hiring recommendations block."""

    title: str = Field(min_length=1)
    salary_band: SalaryBand
    lead_skills: list[str] = Field(default_factory=list)


class RunNotes(StrictModel):
    """Traceability notes included in MarketBrief."""

    questions_asked: list[str] = Field(default_factory=list)
    answers: list[str] = Field(default_factory=list)
    postings_analysed: int = Field(default=0, ge=0)
    assumptions: list[str] = Field(default_factory=list)
    retries: int = Field(default=0, ge=0)
    broaden_attempts: int = Field(default=0, ge=0)
    dropped: int = Field(default=0, ge=0)


class BriefDraft(StrictModel):
    """Structured brief content synthesized by LLM before deterministic run_notes attachment."""

    summary: str = Field(min_length=1)
    insights: list[Insight] = Field(default_factory=list)
    recommendations: Recommendations
    outlook: OutlookLevel
    outlook_reason: str = Field(min_length=1)


class MarketBrief(StrictModel):
    """Final structured market brief."""

    summary: str = Field(min_length=1)
    insights: list[Insight] = Field(default_factory=list)
    recommendations: Recommendations
    outlook: OutlookLevel
    outlook_reason: str = Field(min_length=1)
    run_notes: RunNotes
