"""Skills canonicalization and extraction helpers (expanded with full synonym table in P7)."""

from __future__ import annotations


def canonicalize(raw: str) -> str:
    """Normalize a skill string (baseline P3 stub, expanded in P7)."""
    return raw.strip().lower()


def extract_skills(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """Extract canonical skills and matched variants from text (expanded in P7)."""
    del text
    return [], {}
