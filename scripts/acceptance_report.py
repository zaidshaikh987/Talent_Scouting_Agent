"""Weighted offline acceptance scoreboard. No network."""

import re
import subprocess
import sys
from pathlib import Path

WEIGHTS = {
    "c01_salary_period": ("Salary period inference", 8),
    "c02_percentiles": ("Percentile integrity", 6),
    "c03_evidence": ("Evidence traceability", 10),
    "c04_skills_split": ("Skills split", 6),
    "c05_render": ("Render honesty", 6),
    "c06_assumptions": ("Assumption hygiene", 4),
    "c07_samples": ("Sample integrity", 6),
}


def run() -> str:
    """Execute offline acceptance tests and capture verbose per-test outcomes."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/acceptance",
            "-v",
            "--no-header",
            "--no-cov",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "--tb=no",
        ],
        capture_output=True,
        text=True,
    )
    return proc.stdout + proc.stderr


def main() -> int:
    """Print the weighted acceptance scoreboard and return exit status."""
    out = run()
    print("=" * 68)
    print("OFFLINE ACCEPTANCE REPORT".center(68))
    print("=" * 68)

    earned = total = 0
    for key, (label, weight) in WEIGHTS.items():
        passed = len(re.findall(rf"{key}\S* PASSED", out))
        failed = len(re.findall(rf"{key}\S* FAILED", out))
        total += weight
        if failed == 0 and passed > 0:
            earned += weight
            mark = "PASS"
        elif passed == 0 and failed == 0:
            mark = "MISSING"
        else:
            mark = f"FAIL ({failed}/{passed + failed})"
        print(f"{label:<32} {weight:>3}w  {mark}")

    pct = (earned / total * 100) if total else 0.0
    print("-" * 68)
    print(f"SCORE {earned}/{total}  ->  {pct:.1f}%")
    if pct >= 95:
        print("VERDICT: ready to regenerate samples")
    elif pct >= 75:
        print("VERDICT: close — fix the failing rows, do not regenerate yet")
    else:
        print("VERDICT: not close — the renderer or salary path is still wrong")

    Path("logs").mkdir(exist_ok=True)
    Path("logs/acceptance_report.txt").write_text(out)
    return 0 if pct >= 95 else 1


if __name__ == "__main__":
    raise SystemExit(main())
