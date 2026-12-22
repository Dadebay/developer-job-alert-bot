"""Adapt the Görsel Atölyesi job search results for Telegram alerts."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

from .sources import Job, clean, matches_developer_job


ALLOWED_HOSTS = {
    "arbeitnow.com", "www.arbeitnow.com", "arbeitnow.co.uk", "www.arbeitnow.co.uk",
    "remotive.com", "himalayas.app", "remoteok.com", "career.habr.com",
    "jobs.dou.ua", "linkedin.com", "www.linkedin.com",
}


def parse_worldwide_jobs(data: dict, days: int = 7) -> list[Job]:
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    jobs: list[Job] = []
    seen_urls: set[str] = set()
    for item in data["jobs"]:
        if not isinstance(item, dict):
            continue
        title = clean(item.get("title"))
        url = str(item.get("url") or "").strip()
        parsed = urlparse(url)
        if not title or parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            continue
        if parsed.username or parsed.password or url in seen_urls:
            continue
        try:
            posted = datetime.fromisoformat(str(item.get("date") or "").replace("Z", "+00:00"))
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            if posted.astimezone(timezone.utc) < cutoff:
                continue
        except ValueError:
            continue
        description = clean(item.get("description"))
        note = item.get("location_note")
        if note == "Location restricted; Turkmenistan not listed":
            description = "Konum kısıtlı; Türkmenistan listede yok. " + description
        job = Job(
            source="worldwide",
            source_id=hashlib.sha256(url.encode("utf-8")).hexdigest()[:24],
            title=title,
            description=description,
            url=url,
            posted_at=posted.astimezone(timezone.utc).isoformat(),
            location=clean(item.get("location")),
            company=clean(item.get("company")),
            source_label=clean(item.get("source")) or parsed.hostname,
            remote=bool(item.get("remote")),
        )
        if matches_developer_job(job):
            seen_urls.add(url)
            jobs.append(job)
    return jobs


HH_RSS = "https://hh.ru/search/vacancy/rss"
# rabota.by is HeadHunter's Belarus site: area 16 reads the same listings.
# Remote comes first because the feed itself does not say which jobs are remote.
HH_SEARCHES = (
    ("hh.ru", {"schedule": "remote"}),
    ("hh.ru", {}),
    ("rabota.by / hh.ru", {"area": 16}),
)


def parse_hh_rss(xml: str, label: str, remote: bool = False) -> list[Job]:
    jobs: list[Job] = []
    for item in ElementTree.fromstring(xml).iter("item"):
        match = re.fullmatch(r"https://(?:[\w-]+\.)?(?:hh\.ru|rabota\.by)/vacancy/(\d+)",
                             clean(item.findtext("link")))
        title = clean(item.findtext("title"))
        try:
            posted = datetime.fromisoformat(clean(item.findtext("pubDate")))
        except ValueError:
            continue
        if not match or not title or posted.tzinfo is None:
            continue
        soup = BeautifulSoup(item.findtext("description") or "", "html.parser")
        fields = dict(clean(p.get_text()).partition(": ")[::2] for p in soup.select("p"))
        price = fields.get("Предполагаемый уровень месячного дохода", "")
        jobs.append(Job(
            source="worldwide",
            source_id=f"hh-{match.group(1)}",
            title=title,
            description="",
            url=f"https://hh.ru/vacancy/{match.group(1)}",
            posted_at=posted.astimezone(timezone.utc).isoformat(),
            price="" if price == "не указан" else price,
            location=fields.get("Регион", ""),
            company=fields.get("Вакансия компании", ""),
            source_label=label,
            remote=remote,
        ))
    return jobs


def fetch_hh(categories: tuple[str, ...], relevant, days: int = 7) -> tuple[list[Job], list[str]]:
    # shortcut: the feed returns only the 20 newest ads per query; use the
    # authorized api.hh.ru if that starts missing jobs between refreshes.
    jobs: dict[str, Job] = {}
    for label, extra in HH_SEARCHES:
        for category in categories:
            try:
                response = requests.get(HH_RSS, params={
                    "text": category, "search_field": "name", "search_period": days,
                    "order_by": "publication_time", **extra,
                }, headers={"User-Agent": "DeveloperJobAlerts/1.0 (+personal Telegram alerts)"},
                    timeout=25)
                response.raise_for_status()
                found = parse_hh_rss(response.text, label, remote="schedule" in extra)
            except (requests.RequestException, ElementTree.ParseError) as exc:
                # Do not keep knocking when the site refuses requests.
                return list(jobs.values()), [f"hh.ru: {exc}"]
            for job in found:
                # Empty searches return unrelated suggestions, so check titles.
                if relevant(job.title, categories) and matches_developer_job(job):
                    jobs.setdefault(job.url, job)
            time.sleep(1)
    return list(jobs.values()), []


class WorldwideSource:
    def __init__(self, app_path: Path | None, cache_path: Path) -> None:
        self.app_path = app_path.expanduser().resolve() if app_path else None
        self.cache_path = cache_path

    def _external_app(self) -> bool:
        return bool(self.app_path and (self.app_path / "job_search.py").is_file())

    def cached_jobs(self) -> list[Job]:
        # Only the bot's own cache: the desktop app's cache holds one person's
        # searches, and anything stored here is sent to every subscriber.
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return parse_worldwide_jobs(data)

    def refresh(self) -> tuple[list[Job], list[str]]:
        if self._external_app():
            # Use the existing app's search logic, but not its personal state.
            sys.path.insert(0, str(self.app_path))
            try:
                search = importlib.import_module("job_search")
            finally:
                sys.path.remove(str(self.app_path))
        else:
            # The bundled copy keeps this bot usable on another computer.
            from . import worldwide_search as search
        # Private cache and categories: whatever someone last searched for in
        # the desktop app must not become everyone's alerts, and the bot must
        # not overwrite that person's saved categories.
        search.CACHE = self.cache_path
        search.PREFERENCES = self.cache_path.with_name("job_search_preferences.json")
        categories = search.saved_categories()
        result = search.search(days=7, force=True, categories=categories)
        if result.get("refresh_status") == "cached_fallback":
            raise RuntimeError("Worldwide search failed; retained previous results")
        hh_jobs, hh_errors = fetch_hh(categories, search._relevant_title)
        return (parse_worldwide_jobs(result) + hh_jobs,
                list(result.get("errors") or []) + hh_errors)
