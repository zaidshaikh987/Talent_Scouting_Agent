"""Architecture, anti-cheat, secret hygiene, doc completeness, and sample integrity tests."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

from talent_scout.config import PROJECT_ROOT, Settings
from talent_scout.schemas import MarketBrief
from talent_scout.state import ScoutState


def _node_files() -> list[Path]:
    return sorted((PROJECT_ROOT / "talent_scout" / "nodes").glob("*.py"))


def test_arch_01_no_scraping_or_salary_products_in_requirements() -> None:
    req_text = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for forbidden in ("glassdoor", "indeed-scraper", "payscale", "levels-fyi"):
        assert forbidden not in req_text


def test_arch_02_no_json_loads_in_nodes() -> None:
    for path in _node_files():
        text = path.read_text(encoding="utf-8")
        assert "json.loads(" not in text, f"Found json.loads( in {path}"


def test_arch_03_no_brace_regex_json_parsing_in_nodes() -> None:
    brace_regex = re.compile(r"re\.search\([^)]*(?:\\\{|\"\{|'\{)", re.MULTILINE)
    for path in _node_files():
        text = path.read_text(encoding="utf-8")
        assert not brace_regex.search(text), f"Found opening-brace regex in {path}"


def test_arch_04_no_unbound_model_invoke_in_nodes() -> None:
    for path in _node_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        bound_names: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and (
                    (
                        isinstance(node.value.func, ast.Name)
                        and node.value.func.id == "bind_jobs_tool"
                    )
                    or (
                        isinstance(node.value.func, ast.Attribute)
                        and node.value.func.attr == "with_structured_output"
                    )
                )
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        bound_names.add(target.id)

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "invoke"
            ):
                recv = node.func.value
                assert (
                    isinstance(recv, ast.Name) and recv.id in bound_names
                ), f"Unbound .invoke( found in {path}:{node.lineno}"


def test_arch_05_bind_tools_called_and_fetch_jobs_bound() -> None:
    jobs_api_text = (PROJECT_ROOT / "talent_scout" / "tools" / "jobs_api.py").read_text(
        encoding="utf-8"
    )
    assert ".bind_tools(" in jobs_api_text
    from talent_scout.tools.jobs_api import bind_jobs_tool, fetch_jobs

    class _RecorderLLM:
        def __init__(self) -> None:
            self.bound: list[object] = []

        def bind_tools(self, tools: list[object]) -> _RecorderLLM:
            self.bound = list(tools)
            return self

    rec = bind_jobs_tool(_RecorderLLM())
    assert any(getattr(t, "name", "") == fetch_jobs.name == "fetch_jobs" for t in rec.bound)


def test_arch_06_env_absent_from_git_history() -> None:
    res = subprocess.run(
        ["git", "log", "--all", "--", ".env"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.stdout.strip() == ""


def test_arch_07_no_pdf_tracked_in_git() -> None:
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    tracked_pdfs = [line for line in res.stdout.splitlines() if line.lower().endswith(".pdf")]
    assert tracked_pdfs == []


def test_arch_08_every_config_key_present_in_env_example() -> None:
    env_ex = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    for field in Settings.model_fields.values():
        key = field.alias
        if key:
            assert re.search(
                rf"(?m)^#?\s*{re.escape(key)}=", env_ex
            ), f"Missing {key} line in .env.example"


def test_arch_09_sample_directories_contain_all_three_files() -> None:
    for sample in ("clear", "ambiguous"):
        sample_dir = PROJECT_ROOT / "samples" / sample
        for fname in ("brief.json", "brief.md", "questions.md"):
            assert (sample_dir / fname).is_file(), f"Missing {sample}/{fname}"


def test_arch_10_sample_brief_json_validates_and_has_evidence() -> None:
    for sample in ("clear", "ambiguous"):
        raw = (PROJECT_ROOT / "samples" / sample / "brief.json").read_text(encoding="utf-8")
        brief = MarketBrief.model_validate_json(raw)
        assert any(ins.posting_ids for ins in brief.insights)


def test_arch_11_sample_insights_len_ids_equals_n_postings() -> None:
    for sample in ("clear", "ambiguous"):
        raw = (PROJECT_ROOT / "samples" / sample / "brief.json").read_text(encoding="utf-8")
        brief = MarketBrief.model_validate_json(raw)
        for ins in brief.insights:
            assert (
                len(ins.posting_ids) == ins.n_postings
            ), f"{sample} {ins.dimension} has len(ids)={len(ins.posting_ids)} != n={ins.n_postings}"


def test_arch_12_sample_markdown_has_disclosure_pct_and_25th_percentile() -> None:
    for sample in ("clear", "ambiguous"):
        md = (PROJECT_ROOT / "samples" / sample / "brief.md").read_text(encoding="utf-8")
        assert "25th percentile" in md
        assert re.search(r"Disclosed:\s*\d+\s+of\s+\d+\s+\(\d+\.\d%\)", md)


def test_arch_13_state_doc_lists_every_scout_state_field() -> None:
    state_md = (PROJECT_ROOT / "docs" / "STATE.md").read_text(encoding="utf-8")
    for field_name in ScoutState.__annotations__:
        assert f"`{field_name}`" in state_md, f"Missing {field_name} in docs/STATE.md"


def test_arch_14_components_doc_lists_every_module() -> None:
    comp_md = (PROJECT_ROOT / "docs" / "COMPONENTS.md").read_text(encoding="utf-8")
    for path in sorted((PROJECT_ROOT / "talent_scout").rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        assert rel in comp_md, f"Missing {rel} in docs/COMPONENTS.md"


def test_arch_15_every_module_has_docstring_via_ruff() -> None:
    ruff_bin = Path(sys.executable).with_name("ruff.exe")
    cmd = [
        str(ruff_bin) if ruff_bin.exists() else "ruff",
        "check",
        "--select",
        "D100,D104",
        "talent_scout",
    ]
    res = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stdout + res.stderr


def test_arch_16_prompt_doc_is_markdown_not_pdf() -> None:
    prompt_doc = PROJECT_ROOT / "docs" / "prompt.md"
    assert prompt_doc.is_file()
    raw = prompt_doc.read_bytes()
    assert not raw.startswith(b"%PDF")


def test_arch_17_no_tracked_file_contains_literal_secret_keys() -> None:
    settings = Settings()
    secrets = [
        s.strip()
        for s in (
            settings.resolve_llm_api_key(),
            settings.adzuna_app_key,
        )
        if s and len(s.strip()) >= 8
    ]
    res = subprocess.run(
        ["git", "ls-files"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    for rel in res.stdout.splitlines():
        path = PROJECT_ROOT / rel
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        for secret in secrets:
            assert secret not in content, f"Secret leaked in tracked file {rel}"


def test_arch_18_sample_three_insight_id_sets_not_all_identical() -> None:
    for sample in ("clear", "ambiguous"):
        raw = (PROJECT_ROOT / "samples" / sample / "brief.json").read_text(encoding="utf-8")
        brief = MarketBrief.model_validate_json(raw)
        by_dim: dict[str, frozenset[str]] = {}
        for ins in brief.insights:
            by_dim.setdefault(ins.dimension, frozenset(ins.posting_ids))
        assert {"demand", "compensation", "skills"}.issubset(by_dim.keys())
        assert (
            len({by_dim["demand"], by_dim["compensation"], by_dim["skills"]}) >= 2
        ), f"{sample} demand/compensation/skills insights share identical posting_id sets"


def test_arch_19_clear_questions_doc_contains_none() -> None:
    text = (PROJECT_ROOT / "samples" / "clear" / "questions.md").read_text(encoding="utf-8")
    assert "None" in text


def test_arch_20_ambiguous_questions_doc_contains_question_mark() -> None:
    text = (PROJECT_ROOT / "samples" / "ambiguous" / "questions.md").read_text(encoding="utf-8")
    assert "?" in text
