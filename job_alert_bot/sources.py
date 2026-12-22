"""Read public job listings from Aýterek and Business Turkmenistan."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


AYTEREK_ORIGIN = "https://ayterek.com"
BUSINESS_ORIGIN = "https://business.com.tm"
BUSINESS_LIST_PATH = "/tm/work/ish/is-orunlary"
TRANSLATE_PARAMS = {"_x_tr_sl": "auto", "_x_tr_tl": "en", "_x_tr_hl": "en"}

# Terms that describe writing software, rather than merely using a computer
# program at another job. Both title and description are checked.
DEVELOPER_RE = re.compile(
    r"(?iu)(?:\b(?:developer|development|programmer|programmist|programist|"
    r"frontend|front[ -]end|backend|back[ -]end|full[ -]?stack|"
    r"react(?:\.js)?|next\.js|vue(?:\.js)?|flutter|dart|"
    r"javascript|typescript|node\.js|laravel|unity developer|"
    r"software engineer|software developer|web developer|"
    r"(?:mobile(?:\s+(?:app|application))?|android|ios|web|app|application)"
    r"\s+(?:developer|engineer|programmer|architect))\b|"
    r"\b(?:web|mobile|app|сайт|сайтов|мобильн\w*)\s*(?:developer|"
    r"development|разработ\w*)\b|"
    r"\bразработк\w*\s+(?:мобильн\w*\s+)?(?:приложен\w*|сайт\w*|программ\w*)\b|"
    r"\b(?:программист\w*|разработчик\w*)\b|"
    r"\b(?:işläp\s+düz\w*|programma\s+düz\w*)\b)"
)
ROLE_RE = re.compile(
    r"(?iu)\b(?:developer|programmer|programmist|programist|frontend|front[ -]end|"
    r"backend|back[ -]end|full[ -]?stack|software engineer|"
    r"разработчик\w*|программист\w*|разработк\w*\s+(?:мобильн\w*\s+)?"
    r"(?:приложен\w*|сайт\w*|программ\w*)|web development|"
    r"mobile development|app development)\b"
)
REMOTE_RE = re.compile(r"(?iu)\b(?:remote|fully remote|uzakdan|удал[её]нн\w*|віддален\w*)\b")
NON_SOFTWARE_TITLE_RE = re.compile(
    r"(?iu)\b(?:business development|sales development|property development|"
    r"marketing development|recruitment development)\b"
)


@dataclass(frozen=True)
class Job:
    source: str
    source_id: str
    title: str
    description: str
    url: str
    posted_at: str
    price: str = ""
    location: str = ""
    company: str = ""
    source_label: str = ""
    remote: bool = False


def matches_developer_job(job: Job) -> bool:
    if NON_SOFTWARE_TITLE_RE.search(job.title):
        return False
    # A technology mentioned only in the description may describe a tool used
    # by a different role (for example, a cashier using a mobile app).
    return bool(DEVELOPER_RE.search(job.title) or ROLE_RE.search(job.description))


def clean(value: object) -> str:
    return " ".join(str(value or "").split())


def _canonical_url(href: str, origin: str) -> str:
    parsed = urlparse(href)
    if parsed.hostname and parsed.hostname not in {
        urlparse(origin).hostname,
        urlparse(origin).hostname.replace(".", "-") + ".translate.goog",
    }:
        return ""
    return urljoin(origin, parsed.path or href)


def parse_ayterek_products(products: Iterable[dict]) -> list[Job]:
    jobs: list[Job] = []
    for product in products:
        # 2367 is the separate category for people looking for work.
        if str(product.get("cat_id")) != "2366" or not product.get("id"):
            continue
        title = clean(product.get("name"))
        if not title:
            continue
        location = ", ".join(
            part for part in (clean(product.get("welayat")), clean(product.get("etrap"))) if part
        )
        raw_price = product.get("price")
        price = f"{raw_price:g} TMT" if isinstance(raw_price, (int, float)) and raw_price > 0 else ""
        posted_at = str(product.get("created_at") or "")[:19]
        jobs.append(
            Job(
                source="ayterek",
                source_id=str(product["id"]),
                title=title,
                description=clean(product.get("desc")),
                url=f"{AYTEREK_ORIGIN}/tk/product/{product['id']}",
                posted_at=posted_at,
                price=price,
                location=location,
                company=clean(product.get("username")),
                remote=bool(REMOTE_RE.search(f"{title} {product.get('desc') or ''}")),
            )
        )
    return jobs


def parse_business_html(html: str) -> list[Job]:
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[Job] = []
    for article in soup.select("#work-grid article.type-info-item"):
        title_link = article.select_one("h4.entry-title a[href]")
        if not title_link:
            continue
        url = _canonical_url(title_link["href"], BUSINESS_ORIGIN)
        match = re.fullmatch(r"https://business\.com\.tm/tm/work/(\d+)", url)
        if not match:
            continue
        title = clean(title_link.get_text(" ", strip=True))
        badge = article.select_one("span.badge")
        posted_at = ""
        if badge:
            try:
                posted_at = datetime.strptime(clean(badge.get_text()), "%d.%m.%Y").date().isoformat()
            except ValueError:
                pass
        details = article.select_one(".media-body") or article
        description = clean(" ".join(
            tag.get_text(" ", strip=True)
            for tag in details.select("p, li")
        ))
        location = ""
        company = ""
        for sub in details.select("sub.text-green"):
            icon = sub.select_one("i")
            classes = set(icon.get("class", [])) if icon else set()
            if "fa-map-marker" in classes:
                location = clean(sub.get_text(" ", strip=True))
            elif "fa-building" in classes:
                company = clean(sub.get_text(" ", strip=True))
        jobs.append(Job("business", match.group(1), title, description, url, posted_at,
                        location=location, company=company,
                        remote=bool(REMOTE_RE.search(f"{title} {description}"))))
    return jobs


class Sources:
    def __init__(self, session: requests.Session, mode: str = "direct") -> None:
        if mode not in {"direct", "translate"}:
            raise ValueError("SOURCE_FETCH_MODE must be direct or translate")
        self.session = session
        self.mode = mode
        self.session.headers.update({"User-Agent": "DeveloperJobAlerts/1.0 (+personal Telegram alerts)"})

    def _get(self, origin: str, path: str, params: dict) -> requests.Response:
        if self.mode == "translate":
            domain = urlparse(origin).hostname.replace(".", "-")
            url = f"https://{domain}.translate.goog{path}"
            params = {**params, **TRANSLATE_PARAMS}
        else:
            url = origin + path
        response = self.session.get(url, params=params, timeout=25)
        response.raise_for_status()
        return response

    def ayterek(self, pages: int = 12) -> list[Job]:
        jobs: list[Job] = []
        for page in range(pages):
            response = self._get(AYTEREK_ORIGIN, "/api/tk/get-products", {
                "page": page, "cat_id": 2366, "limit": 50,
                "sort_column": "created_at", "sort_direction": "DESC",
            })
            data = response.json()
            if not isinstance(data.get("products"), list):
                raise ValueError("Aýterek response has no products list")
            products = data["products"]
            if page == 0 and not products:
                raise ValueError("Aýterek returned no job ads on the first page")
            jobs.extend(parse_ayterek_products(products))
            if len(products) < 50:
                break
        return jobs

    def business(self, pages: int = 5) -> list[Job]:
        jobs: list[Job] = []
        for page in range(1, pages + 1):
            if page == 1:
                path, params = BUSINESS_LIST_PATH, {}
            else:
                path, params = "/tm/work/a/index", {"path": "ish/is-orunlary", "page": page}
            html = self._get(BUSINESS_ORIGIN, path, params).text
            found = parse_business_html(html)
            if not found:
                raise ValueError(f"Business Turkmenistan page {page} has no job cards")
            jobs.extend(found)
            if len(found) < 10:
                break
        return jobs
