"""Conservative duplicate detection and subscriber filters."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher

from .sources import Job


# Sources write countries differently, and hh.ru gives only a Russian city name,
# so each pattern is searched in "source label | location".
# shortcut: only the largest cities are listed; add a city when its jobs go missing.
COUNTRIES = {
    "tm": ("🇹🇲 Türkmenistan", r"Turkmenistan|Туркмен|Ашхабад"),
    "ru": ("🇷🇺 Rusya", r"Russia|Россия|Habr Career"),
    "by": ("🇧🇾 Belarus", r"rabota\.by|Belarus|Беларусь|Минск|Гомель|Брест|Гродно|Витебск|Могил[её]в"),
    "kz": ("🇰🇿 Kazakistan", r"Kazakhstan|Казахстан|Алматы|Астана|Шымкент|Караганда"),
    "uz": ("🇺🇿 Özbekistan", r"Uzbekistan|Узбекистан|Ташкент|Самарканд|Фергана|Бухара|Наманган|Андижан"),
    "tr": ("🇹🇷 Türkiye", r"Turkey|Türkiye|Турция|Стамбул"),
    "de": ("🇩🇪 Almanya", r"Germany|Deutschland|Германия|Берлин"),
    "gb": ("🇬🇧 İngiltere", r"United Kingdom|\bUK\b|England|Великобритания"),
    "pl": ("🇵🇱 Polonya", r"Poland|Польша|Варшава"),
    "ua": ("🇺🇦 Ukrayna", r"Ukraine|Украина|DOU Jobs"),
    "us": ("🇺🇸 ABD", r"United States|\bUSA\b|США|^LinkedIn \| .*(?:, [A-Z]{2}$|New York|Seattle|Dallas)"),
    "br": ("🇧🇷 Brezilya", r"Brazil|Бразилия"),
    "other": ("🌍 Diğer ülkeler", r"(?!)"),
    "all": ("🌐 Hepsi", r""),
}
# hh.ru cities abroad that have no button of their own.
HH_ABROAD_RE = re.compile(r"Тбилиси|Батуми|Грузия|Ереван|Ленинаван|Армения|Бишкек|Кыргызстан|"
                          r"Баку|Азербайджан|Душанбе|Кипр|Лимас+ол|Сербия|Белград|Дубай|ОАЭ")


def in_country(job: Job, code: str) -> bool:
    text = f"{job.source_label} | {job.location}"
    if code == "all" or re.search(COUNTRIES[code][1], text):
        return True
    if code == "tm":
        return job.source in {"ayterek", "business"}
    if code == "other":
        return not any(in_country(job, key) for key in COUNTRIES if key not in {"other", "all"})
    if code == "ru" and job.source_label == "hh.ru":
        return not HH_ABROAD_RE.search(text) and not any(
            re.search(pattern, text) for key, (_, pattern) in COUNTRIES.items() if key != "all")
    return False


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
