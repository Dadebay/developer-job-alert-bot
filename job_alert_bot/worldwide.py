"""Adapt the Görsel Atölyesi job search results for Telegram alerts."""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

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


class WorldwideSource:
    def __init__(self, app_path: Path | None, cache_path: Path) -> None:
        self.app_path = app_path.expanduser().resolve() if app_path else None
        self.cache_path = cache_path

    def _external_app(self) -> bool:
        return bool(self.app_path and (self.app_path / "job_search.py").is_file())

    def cached_jobs(self) -> list[Job]:
        jobs_by_url: dict[str, Job] = {}
        paths = [self.cache_path]
        if self._external_app():
            paths.insert(0, self.app_path / "job_search_cache.json")
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for job in parse_worldwide_jobs(data):
                jobs_by_url[job.url] = job
        return list(jobs_by_url.values())

    def refresh(self) -> tuple[list[Job], list[str]]:
        if self._external_app():
            # Use the existing app's search logic and category preferences.
            sys.path.insert(0, str(self.app_path))
            try:
                search = importlib.import_module("job_search")
                categories = search.saved_categories()
            finally:
                sys.path.remove(str(self.app_path))
        else:
            # The bundled copy keeps this bot usable on another computer.
            from . import worldwide_search as search
            categories = search.saved_categories()
        # A private cache avoids racing the desktop app's cache writes.
        search.CACHE = self.cache_path
        result = search.search(days=7, force=True, categories=categories)
        if result.get("refresh_status") == "cached_fallback":
            raise RuntimeError("Worldwide search failed; retained previous results")
        return parse_worldwide_jobs(result), list(result.get("errors") or [])
