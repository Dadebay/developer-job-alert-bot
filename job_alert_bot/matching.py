"""Conservative duplicate detection and subscriber filters."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher

from .sources import Job


def normalized(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"\w+", value, flags=re.UNICODE))


def location_key(value: str) -> str:
    return normalized(value.translate(str.maketrans({
        "ş": "sh", "Ş": "sh", "ğ": "g", "Ğ": "g", "ý": "y", "Ý": "y",
        "ä": "a", "Ä": "a", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u",
    })))


def same_listing(a: Job, b: Job) -> bool:
    if a.url == b.url:
        return True
    if not a.company or not b.company or normalized(a.company) != normalized(b.company):
        return False
    if a.location and b.location and normalized(a.location) != normalized(b.location):
        return False
    try:
        if abs((date.fromisoformat(a.posted_at[:10]) -
                date.fromisoformat(b.posted_at[:10])).days) > 7:
            return False
    except ValueError:
        return False
    return SequenceMatcher(None, normalized(a.title), normalized(b.title)).ratio() >= 0.88


def salary_tmt(price: str) -> int | None:
    if "tmt" not in price.casefold():
        return None
    match = re.search(r"\d[\d\s.,]*", price)
    if not match:
        return None
    amount = match.group().strip().replace(" ", "")
    # Aýterek supplies numeric TMT amounts; a trailing 1–2 digit group is cents.
    if re.search(r"[.,]\d{1,2}$", amount):
        amount = re.sub(r"[.,]\d{1,2}$", "", amount)
    digits = re.sub(r"\D", "", amount)
    return int(digits) if digits else None


def matches_filters(job: Job, keywords: str, city: str,
                    remote_only: bool, min_salary_tmt: int) -> bool:
    if keywords:
        haystack = f"{job.title} {job.description}".casefold()
        if not any(term.strip().casefold() in haystack for term in keywords.split(",") if term.strip()):
            return False
    if city and location_key(city) not in location_key(job.location):
        return False
    if remote_only and not job.remote:
        return False
    if min_salary_tmt:
        salary = salary_tmt(job.price)
        if salary is None or salary < min_salary_tmt:
            return False
    return True
