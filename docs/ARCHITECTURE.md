# Architecture — Talent Market Scout Agent

Frozen contract. Read at the start of every session. If code and this document
disagree, this document wins and the code is the bug.

## 1. Layer map

| Layer | Owns | Must not |
|---|---|---|
| graph.py | wiring, routers | hold logic |
| nodes/ | one transform each | do I/O directly, parse JSON |
| tools/ | network + normalization | hold graph state |
| schemas.py | shape and validation | know about the graph |
| prompts/ | instructions | describe JSON structure |

## 2. Node register

| Node | In | Out | Failure mode |
|---|---|---|---|
| intake | raw request | normalized request | InvalidRequest |
| assess_clarity | request | ClarityVerdict | → treat as unclear |
| clarify | verdict | clarifications | re-ask once |
| plan_search | request | SearchPlan | broad default plan |
| approve_plan | plan | approved/edited | → re-plan |
| fetch_postings | plan, attempt | postings | ApiExhausted partial |
| dedupe_normalize | raw | normalized, fingerprints | drops recorded |
| assess_sufficiency | postings, attempt | verdict | → broaden |
| broaden | plan, attempt | wider plan | capped at 2 |
| dispatch_batches | postings | Send list | empty batch |
| analyze_batch | slice | BatchSummary | MalformedOutput |
| merge_analysis | summaries | merged | deterministic |
| synthesize_brief | merged | MarketBrief | repair, then fallback |
| render_outputs | brief | files | fatal only |

## 3. Invariant register

| # | Invariant | Enforced in | Test |
|---|---|---|---|
| I1 | Reducers commutative | state.py | T-P1.1 |
| I2 | interrupt only in nodes | clarify.py, plan.py | T-P2.3 |
| I3 | Resume same thread | runner | T-P2.4 |
| I4 | Broadening ≤ 2 | plan.py router | T-P4.4 |
| I5 | Batch count = ceil(n/40) | analyze.py | T-P6.2 |
| I6 | Count skill once per posting | analyze_batch | T-P7.6 |
| I7 | Confidence ≤ rule floor | brief.py | T-P8.3 |
| I8 | Numeric insight ⇒ posting_ids | brief.py | T-P8.2 |
| I9 | No fabrication of salary | salary.py | T-P7.3 |
| I10 | One object, two renderings | render | T-P9.1 |

## 4. ADR log

The ADR log lives in docs/DECISIONS.md.
