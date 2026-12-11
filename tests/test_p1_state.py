"""Phase P1 tests (T-P1.1..T-P1.5): state, schemas, reducers, commutativity."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from talent_scout.config import MAX_POSTINGS
from talent_scout.schemas import (
    BatchSummary,
    ClarityVerdict,
    CompensationStats,
    DemandStats,
    DroppedPosting,
    HiringRequest,
    Insight,
    NormalizedPosting,
    NormalizedSalary,
    SalaryBand,
)
from talent_scout.state import (
    append_run_notes,
    merge_batch_summaries,
    merge_by_fingerprint,
    merge_dropped_records,
    merge_unique_strings,
    set_union,
    validate_state_update,
)


def _make_posting(
    pid: str,
    fp: str,
    title: str = "Data Analyst",
    created_day: int = 1,
    disclosed: bool = False,
) -> NormalizedPosting:
    return NormalizedPosting(
        id=pid,
        fingerprint=fp,
        title=title,
        company="Acme",
        location="Bangalore",
        description="SQL and Python role",
        created_at=datetime(2026, 12, created_day, tzinfo=UTC),
        salary=NormalizedSalary(currency="INR", is_disclosed=disclosed),
        skills=["SQL", "Python"],
    )


def _make_batch(idx: int, pids: list[str]) -> BatchSummary:
    return BatchSummary(
        batch_index=idx,
        posting_ids=pids,
        demand=DemandStats(n_relevant=len(pids), n_recent_7d=len(pids), top_employers=[]),
        compensation=CompensationStats(n_disclosed=0, n_missing=len(pids), currency="INR"),
    )


def test_tp1_1_reducers_commutative_and_associative() -> None:
    p1 = _make_posting("1", "fp_aaaa1111", created_day=1)
    p2 = _make_posting("2", "fp_bbbb2222", created_day=2)
    p3 = _make_posting("3", "fp_cccc3333", created_day=3)

    batch_a = [p1, p2]
    batch_b = [p3]
    batch_c = [_make_posting("4", "fp_dddd4444", created_day=4)]

    assert merge_by_fingerprint(batch_a, batch_b) == merge_by_fingerprint(batch_b, batch_a)
    assert merge_by_fingerprint(
        merge_by_fingerprint(batch_a, batch_b), batch_c
    ) == merge_by_fingerprint(batch_a, merge_by_fingerprint(batch_b, batch_c))

    s_a = {"fp_aaaa1111", "fp_bbbb2222"}
    s_b = {"fp_cccc3333"}
    s_c = {"fp_dddd4444"}
    assert set_union(s_a, s_b) == set_union(s_b, s_a)
    assert set_union(set_union(s_a, s_b), s_c) == set_union(s_a, set_union(s_b, s_c))

    b0 = _make_batch(0, ["1"])
    b1 = _make_batch(1, ["2"])
    assert merge_batch_summaries([b0], [b1]) == merge_batch_summaries([b1], [b0])

    d1 = DroppedPosting(fingerprint="fp_1", reason="spam")
    d2 = DroppedPosting(fingerprint="fp_2", reason="duplicate")
    assert merge_dropped_records([d1], [d2]) == merge_dropped_records([d2], [d1])
    assert merge_unique_strings(["a", "b"], ["b", "c"]) == merge_unique_strings(
        ["b", "c"], ["a", "b"]
    )


def test_tp1_2_merge_by_fingerprint_drops_duplicate_order_independent() -> None:
    p1 = _make_posting("1", "fp_dup12345", title="Data Analyst", created_day=5)
    p1_dup = _make_posting("2", "fp_dup12345", title="Data Analyst", created_day=5)
    p2 = _make_posting("3", "fp_uniq6789", title="BI Analyst", created_day=6)

    merged_ab = merge_by_fingerprint([p1], [p1_dup, p2])
    merged_ba = merge_by_fingerprint([p1_dup, p2], [p1])
    assert len(merged_ab) == 2
    assert merged_ab == merged_ba
    assert {p.fingerprint for p in merged_ab} == {"fp_dup12345", "fp_uniq6789"}
    assert merged_ab[0].fingerprint == "fp_uniq6789"


def test_tp1_3_set_union_idempotent() -> None:
    base = {"fp_1111", "fp_2222"}
    once = set_union(base, base)
    twice = set_union(once, base)
    assert once == base
    assert twice == base
    with pytest.raises(TypeError):
        set_union(base, {123})  # type: ignore[arg-type]


def test_tp1_4_schemas_reject_extra_fields_and_invalid_bounds() -> None:
    with pytest.raises(ValidationError):
        HiringRequest(role="Engineer", unknown_field="nope")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        Insight(
            text="10 roles found",
            confidence="Certain",  # type: ignore[arg-type]
            n_postings=10,
            posting_ids=["1"],
            dimension="demand",
        )

    with pytest.raises(ValidationError):
        Insight(
            text="Negative roles",
            confidence="Low",
            n_postings=-1,
            posting_ids=[],
            dimension="demand",
        )

    with pytest.raises(ValidationError):
        Insight(
            text="25 postings require Python",
            confidence="High",
            n_postings=25,
            posting_ids=[],
            dimension="skills",
        )

    with pytest.raises(ValidationError):
        ClarityVerdict(is_clear=False, questions=[])

    with pytest.raises(ValidationError):
        ClarityVerdict(is_clear=False, questions=["   "])

    with pytest.raises(ValidationError):
        SalaryBand(min=100.0, max=50.0, currency="INR")


def test_tp1_5_partial_state_update_validates_and_wrong_type_raises() -> None:
    valid_patch = validate_state_update(
        {
            "fetch_attempt": 1,
            "plan_approved": True,
        }
    )
    assert valid_patch["fetch_attempt"] == 1

    with pytest.raises((ValidationError, TypeError)):
        validate_state_update({"fetch_attempt": "not-an-int"})

    with pytest.raises((ValidationError, TypeError)):
        validate_state_update({"unknown_key": 123})


def test_run_notes_and_postings_caps() -> None:
    left = [f"note-{i}" for i in range(80)]
    right = [f"note-{i}" for i in range(80, 130)]
    merged = append_run_notes(left, right)
    assert len(merged) == 100
    assert merged[0] == "note-30"
    assert merged[-1] == "note-129"

    many = [_make_posting(f"id-{i:03d}", f"fp_{i:08d}", created_day=1) for i in range(350)]
    capped = merge_by_fingerprint(many[:200], many[200:])
    assert len(capped) == MAX_POSTINGS
