"""Adzuna public jobs API client, @tool binding, and country inference."""

from __future__ import annotations

import re

_COUNTRY_ALIASES: dict[str, str] = {
    # India
    "in": "in",
    "india": "in",
    "bangalore": "in",
    "bengaluru": "in",
    "mumbai": "in",
    "delhi": "in",
    "new delhi": "in",
    "ncr": "in",
    "hyderabad": "in",
    "pune": "in",
    "chennai": "in",
    "kolkata": "in",
    "noida": "in",
    "gurgaon": "in",
    "gurugram": "in",
    "ahmedabad": "in",
    # United States
    "us": "us",
    "usa": "us",
    "united states": "us",
    "texas": "us",
    "tx": "us",
    "austin": "us",
    "dallas": "us",
    "houston": "us",
    "san antonio": "us",
    "new york": "us",
    "nyc": "us",
    "california": "us",
    "ca": "us",
    "san francisco": "us",
    "los angeles": "us",
    "seattle": "us",
    "chicago": "us",
    "boston": "us",
    "atlanta": "us",
    "denver": "us",
    "miami": "us",
    "florida": "us",
    "washington": "us",
    # United Kingdom
    "gb": "gb",
    "uk": "gb",
    "united kingdom": "gb",
    "england": "gb",
    "scotland": "gb",
    "london": "gb",
    "manchester": "gb",
    "birmingham": "gb",
    "edinburgh": "gb",
    "bristol": "gb",
    # Canada
    "canada": "ca",
    "toronto": "ca",
    "vancouver": "ca",
    "montreal": "ca",
    "ottawa": "ca",
    # Australia
    "au": "au",
    "australia": "au",
    "sydney": "au",
    "melbourne": "au",
    "brisbane": "au",
    # Germany
    "de": "de",
    "germany": "de",
    "berlin": "de",
    "munich": "de",
    "frankfurt": "de",
    # Singapore
    "sg": "sg",
    "singapore": "sg",
    # France
    "fr": "fr",
    "france": "fr",
    "paris": "fr",
    # Netherlands
    "nl": "nl",
    "netherlands": "nl",
    "amsterdam": "nl",
}

_CURRENCY_BY_COUNTRY: dict[str, str] = {
    "in": "INR",
    "us": "USD",
    "gb": "GBP",
    "ca": "CAD",
    "au": "AUD",
    "de": "EUR",
    "fr": "EUR",
    "nl": "EUR",
    "sg": "SGD",
}


def infer_country(location: str) -> str | None:
    """Map a location string to a two-letter Adzuna country code, or None if unknown."""
    cleaned = re.sub(r"[^a-z0-9,\s]+", " ", location.lower()).strip()
    if not cleaned:
        return None
    if cleaned in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[cleaned]

    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    for part in reversed(parts):
        if part in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[part]

    tokens = cleaned.split()
    for token in reversed(tokens):
        if token in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[token]
    return None


def infer_currency_for_country(country: str | None, fallback: str = "INR") -> str:
    """Return default 3-letter currency code for a country code."""
    if not country:
        return fallback
    return _CURRENCY_BY_COUNTRY.get(country.lower(), fallback)
