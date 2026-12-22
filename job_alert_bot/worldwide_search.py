"""Small, local job discovery service. Sources are attributed in every result."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from xml.etree import ElementTree
import json
import os
import re
import time

EVALUATION_MODEL = "not configured in Telegram bot"

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "job_search_cache.json"
ANSWERS = ROOT / "job_application_answers.json"
PREFERENCES = ROOT / "job_search_preferences.json"
MAX_AGE = 7 * 24 * 60 * 60
DEFAULT_CATEGORIES = ("Flutter", "React Native", "mobile", "Android", "iOS",
                      "frontend", "backend", "full stack")
LINKEDIN_FLUTTER_COUNTRIES = ("Germany", "United Kingdom", "Brazil", "Poland")
SOURCE_VERSION = 4
PROFILE = "Software developer searching for public job listings."
SOURCE_CATALOG = (
    {"name": "Arbeitnow Germany", "site": "arbeitnow.com", "url": "https://www.arbeitnow.com/", "automatic": True},
    {"name": "Arbeitnow UK", "site": "arbeitnow.co.uk", "url": "https://www.arbeitnow.co.uk/", "automatic": True},
    {"name": "Remotive", "site": "remotive.com", "url": "https://remotive.com/remote-jobs/", "automatic": True},
    {"name": "Himalayas", "site": "himalayas.app", "url": "https://himalayas.app/jobs", "automatic": True},
    {"name": "Remote OK", "site": "remoteok.com", "url": "https://remoteok.com/", "automatic": True},
    {"name": "Habr Career", "site": "career.habr.com", "url": "https://career.habr.com/vacancies", "automatic": True},
    {"name": "DOU Jobs", "site": "jobs.dou.ua", "url": "https://jobs.dou.ua/vacancies/", "automatic": True},
    {"name": "Djinni", "site": "djinni.co", "url": "https://djinni.co/jobs/", "automatic": False},
    {"name": "Upwork", "site": "upwork.com", "url": "https://www.upwork.com/nx/search/jobs/", "automatic": False},
    {"name": "Greenhouse", "site": "greenhouse.io", "url": "https://job-boards.greenhouse.io/", "automatic": False},
    {"name": "Just Join IT", "site": "justjoin.it", "url": "https://justjoin.it/job-offers/all-locations/mobile", "automatic": False},
    {"name": "Indeed", "site": "indeed.com", "url": "https://www.indeed.com/jobs?q=flutter+developer&fromage=7", "automatic": False},
    {"name": "BeBee", "site": "bebee.com", "url": "https://uk.bebee.com/jobs", "automatic": False},
    {"name": "WeAreDevelopers", "site": "wearedevelopers.com", "url": "https://www.wearedevelopers.com/en/jobs", "automatic": False},
    {"name": "Smart Jobs", "site": "thesmartjobs.com", "url": "https://thesmartjobs.com/en/jobs", "automatic": False},
    {"name": "DCG Job Board", "site": "jobs.dcg.co", "url": "https://jobs.dcg.co/jobs", "automatic": False},
    {"name": "Apply4U", "site": "apply4u.co.uk", "url": "https://www.apply4u.co.uk/jobs/flutter-jobs", "automatic": False},
    {"name": "Dice", "site": "dice.com", "url": "https://www.dice.com/jobs?q=flutter+developer", "automatic": False},
    {"name": "HeadHunter", "site": "hh.ru", "url": "https://hh.ru/search/vacancy?text=flutter", "automatic": False},
    {"name": "StepStone", "site": "stepstone.de", "url": "https://www.stepstone.de/jobs/flutter-developer", "automatic": False},
    {"name": "LinkedIn", "site": "linkedin.com", "url": "https://www.linkedin.com/jobs/search/?keywords=flutter%20developer&f_TPR=r604800", "automatic": True},
) + tuple(
    {"name": "LinkedIn " + country, "site": "linkedin.com",
     "url": "https://www.linkedin.com/jobs/search/?keywords=Flutter%20Developer&location="
            + quote(country) + "&f_TPR=r604800", "automatic": True}
    for country in LINKEDIN_FLUTTER_COUNTRIES
)


def _read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    if path == ANSWERS:
        os.chmod(temporary, 0o600)
    temporary.replace(path)


def normalize_categories(value):
    if isinstance(value, str):
        parts = re.split(r"[,;\n]+", value)
    elif isinstance(value, (list, tuple)):
        parts = value
    else:
        raise ValueError("Kategorileri virgülle ayırın")
    categories, seen = [], set()
    for part in parts:
        if not isinstance(part, str):
            raise ValueError("Kategori metin olmalı")
        category = re.sub(r"\s+", " ", part).strip()
        if len(category) > 50:
            raise ValueError("Kategori 50 karakteri aşamaz")
        if category and category.casefold() not in seen:
            categories.append(category)
            seen.add(category.casefold())
    if not categories or len(categories) > 12:
        raise ValueError("Virgülle ayrılmış 1–12 kategori girin")
    return tuple(categories)


def saved_categories():
    stored = _read(PREFERENCES, {})
    value = stored.get("categories", DEFAULT_CATEGORIES) if isinstance(stored, dict) else DEFAULT_CATEGORIES
    try:
        return normalize_categories(value)
    except ValueError:
        return DEFAULT_CATEGORIES


def cached_job(job_id):
    return next((job for job in _read(CACHE, {}).get("jobs", []) if job.get("id") == job_id), None)


def _fetch(url):
    request = Request(url, headers={"User-Agent": "GorselAtolyesi/1.0 (personal job search)"})
    with urlopen(request, timeout=18) as response:
        return json.load(response)


def _fetch_text(url):
    request = Request(url, headers={"User-Agent": "GorselAtolyesi/1.0 (personal job search)"})
    with urlopen(request, timeout=18) as response:
        return response.read().decode("utf-8", "replace")


def _fetch_linkedin_text(url):
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urlopen(request, timeout=18) as response:
        return response.read().decode("utf-8", "replace")


def _plain(value):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", str(value or "")))).strip()


def _score(job):
    title = job["title"].lower()
    desc = job["description"].lower()[:2500]
    points = 0
    for word, score in (("flutter", 90), ("react native", 85), ("mobile", 60),
                        ("ios", 35), ("android", 35), ("react", 25), ("next.js", 25)):
        if word in title:
            points = max(points, score)
        elif word in desc:
            points = max(points, score // 2)
    if "senior" in title or "lead" in title:
        points -= 8
    return max(0, min(100, points))


TITLE_ALIASES = {
    "flutter": r"\bflutter\b",
    "react native": r"\breact[\s-]+native\b",
    "mobile": (r"(?=.*\b(?:developer|engineer|programmer|architect)\b)"
               r"\b(?:mobile|android|ios|iphone|ipad|swiftui|swift|dart|"
               r"kotlin|expo|xamarin|maui)\b|"
               r"\b(?:app|application)\s+(?:developer|engineer|programmer)\b"),
    "android": r"\bandroid\b",
    "ios": r"\b(?:ios|iphone|ipad|swiftui)\b",
    "frontend": (r"\bfront[\s-]?end\b|"
                 r"\b(?:web|ui|react(?:\.js)?|next\.?js|vue(?:\.js)?|angular|"
                 r"svelte|nuxt(?:\.js)?|javascript|typescript)"
                 r"\s+(?:developer|engineer|programmer)\b"),
    "backend": (r"\bback[\s-]?end\b|\bserver[\s-]?side\b|"
                r"\b(?:api|node(?:\.js)?|nestjs|express(?:\.js)?|django|fastapi|"
                r"flask|spring(?: boot)?|laravel|rails|ruby|php|java|python|"
                r"golang|go|rust|c#|\.net|asp\.net)"
                r"\s+(?:developer|engineer|programmer)\b"),
    "full stack": r"\bfull[\s-]?stack\b",
}


def _relevant_title(title, categories):
    lower = title.casefold()
    return any((bool(re.search(TITLE_ALIASES[category.casefold()], lower))
                if category.casefold() in TITLE_ALIASES else category.casefold() in lower)
               for category in categories)


def _recent(iso, days):
    try:
        value = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - value.astimezone(timezone.utc)).total_seconds() <= days * 86400
    except ValueError:
        return False


def _search_metadata(fetched_at, days, categories):
    end = datetime.fromtimestamp(fetched_at, timezone.utc).astimezone()
    start = end - timedelta(days=days)
    flutter_search = any("flutter" in category.casefold() for category in categories)
    sources = []
    for source in SOURCE_CATALOG:
        name = source["name"]
        if name.startswith("LinkedIn ") and not flutter_search:
            continue
        if name.startswith("LinkedIn"):
            term = "Flutter Developer" if name != "LinkedIn" else categories[0]
            url = ("https://www.linkedin.com/jobs/search/?keywords=" + quote(term)
                   + ("&location=" + quote(name.removeprefix("LinkedIn ")) if name != "LinkedIn" else "")
                   + "&f_TPR=r" + str(days * 86400))
            sources.append(dict(source, url=url))
        else:
            sources.append(source)
    return {
        "date_from": start.date().isoformat(),
        "date_to": end.date().isoformat(),
        "categories": list(categories),
        "sources": sources,
    }


def _with_search_metadata(result):
    result.update(_search_metadata(result.get("fetched_at", time.time()), result.get("days", 7),
                                   result.get("categories", DEFAULT_CATEGORIES)))
    return result


def _arbeits(source, url, days, categories):
    data = _fetch(url)
    for item in data.get("data", []):
        created = datetime.fromtimestamp(int(item.get("created_at", 0)), timezone.utc).isoformat()
        title = _plain(item.get("title"))
        description = _plain(item.get("description"))
        if not _recent(created, days) or not _relevant_title(title, categories):
            continue
        yield {"id": source + ":" + str(item.get("slug", item.get("url", ""))),
               "title": title, "company": _plain(item.get("company_name")),
               "location": _plain(item.get("location")), "remote": bool(item.get("remote")),
               "date": created[:10], "url": str(item.get("url", "")),
               "source": source, "description": description[:1800]}


def _remotive(days, categories):
    data = _fetch("https://remotive.com/api/remote-jobs?category=software-dev")
    for item in data.get("jobs", []):
        title = _plain(item.get("title"))
        description = _plain(item.get("description"))
        published = str(item.get("publication_date", ""))
        if not _recent(published, days) or not _relevant_title(title, categories):
            continue
        yield {"id": "Remotive:" + str(item.get("id")), "title": title,
               "company": _plain(item.get("company_name")),
               "location": _plain(item.get("candidate_required_location")), "remote": True,
               "date": published[:10], "url": str(item.get("url", "")),
               "source": "Remotive", "description": description[:1800]}


def _himalayas(days, categories):
    for term in categories:
        data = _fetch("https://himalayas.app/jobs/api/search?q=" + quote(term) + "&sort=recent")
        for item in data.get("jobs", []):
            published = datetime.fromtimestamp(int(item.get("pubDate", 0)), timezone.utc).isoformat()
            title = _plain(item.get("title"))
            if not _recent(published, days) or not _relevant_title(title, categories):
                continue
            locations = item.get("locationRestrictions") or []
            location = "Worldwide" if not locations else ", ".join(locations[:4]) + ("…" if len(locations) > 4 else "")
            location_note = ("Worldwide" if not locations else
                             ("Turkmenistan permitted" if "Turkmenistan" in locations else
                              "Location restricted; Turkmenistan not listed"))
            yield {"id": "Himalayas:" + str(item.get("guid")), "title": title,
                   "company": _plain(item.get("companyName")), "location": location,
                   "remote": True, "date": published[:10],
                   "url": str(item.get("applicationLink", "")), "source": "Himalayas",
                   "description": _plain(item.get("description"))[:1800],
                   "location_note": location_note}


def _remoteok(days, categories):
    for item in _fetch("https://remoteok.com/api?tag=dev"):
        if "position" not in item:
            continue
        published = str(item.get("date", ""))
        title = _plain(item.get("position"))
        if not _recent(published, days) or not _relevant_title(title, categories):
            continue
        yield {"id": "Remote OK:" + str(item.get("id")), "title": title,
               "company": _plain(item.get("company")),
               "location": _plain(item.get("location")) or "Remote", "remote": True,
               "date": published[:10], "url": str(item.get("url", "")),
               "source": "Remote OK", "description": _plain(item.get("description"))[:1800]}


class _HabrVacancyParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.div_depth = 0
        self.card_depth = 0
        self.card = None
        self.capture = None
        self.items = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if tag == "div":
            self.div_depth += 1
            if "vacancy-card" in classes and self.card is None:
                self.card_depth = self.div_depth
                self.card = {"title": [], "company": [], "text": [], "url": "", "date": ""}
        if self.card is None:
            return
        if tag == "a" and "vacancy-card__title-link" in classes:
            self.capture = "title"
            self.card["url"] = urljoin("https://career.habr.com", attributes.get("href", ""))
        elif tag == "a" and "link-comp" in classes and not self.card["company"]:
            self.capture = "company"
        elif tag == "time":
            self.card["date"] = attributes.get("datetime", "")

    def handle_data(self, data):
        if self.card is None:
            return
        self.card["text"].append(data)
        if self.capture:
            self.card[self.capture].append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self.capture = None
        if tag != "div":
            return
        if self.card is not None and self.div_depth == self.card_depth:
            self.items.append(self.card)
            self.card = None
            self.card_depth = 0
            self.capture = None
        self.div_depth = max(0, self.div_depth - 1)


def _habr(days, categories):
    for term in categories:
        parser = _HabrVacancyParser()
        parser.feed(_fetch_text("https://career.habr.com/vacancies?q=" + quote(term) + "&type=all"))
        for item in parser.items:
            title = _plain("".join(item["title"]))
            published = item["date"]
            description = _plain("".join(item["text"]))
            if not item["url"] or not _recent(published, days) or not _relevant_title(title, categories):
                continue
            lower = description.lower()
            yield {"id": "Habr Career:" + item["url"].rsplit("/", 1)[-1], "title": title,
                   "company": _plain("".join(item["company"])) or "Habr employer",
                   "location": "Remote / CIS" if "удал" in lower else "CIS",
                   "remote": "удал" in lower, "date": published[:10], "url": item["url"],
                   "source": "Habr Career", "description": description[:1800]}


def _dou(days, categories):
    for term in categories:
        root = ElementTree.fromstring(
            _fetch_text("https://jobs.dou.ua/vacancies/feeds/?search=" + quote(term))
        )
        for item in root.findall(".//item"):
            title = _plain(item.findtext("title"))
            url = str(item.findtext("link") or "")
            description = _plain(item.findtext("description"))
            try:
                published = parsedate_to_datetime(str(item.findtext("pubDate") or "")).isoformat()
            except (TypeError, ValueError):
                continue
            if not url or not _recent(published, days) or not _relevant_title(title, categories):
                continue
            company_match = re.search(r"/companies/([^/]+)/", urlparse(url).path)
            company = (company_match.group(1).replace("-", " ").title()
                       if company_match else "DOU employer")
            lower = (title + " " + description).lower()
            remote = any(word in lower for word in ("віддал", "remote", "удален"))
            yield {"id": "DOU Jobs:" + urlparse(url).path.rstrip("/").rsplit("/", 1)[-1],
                   "title": title, "company": company,
                   "location": "Remote" if remote else "Ukraine / Europe", "remote": remote,
                   "date": published[:10], "url": url, "source": "DOU Jobs",
                   "description": description[:1800]}


class _LinkedInJobParser(HTMLParser):
    """Read public search cards without using an account or private profile."""

    def __init__(self):
        super().__init__()
        self.div_depth = 0
        self.card_depth = 0
        self.card = None
        self.capture = None
        self.items = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if tag == "div":
            self.div_depth += 1
            urn = attributes.get("data-entity-urn", "")
            if self.card is None and "base-search-card" in classes and urn.startswith("urn:li:jobPosting:"):
                self.card_depth = self.div_depth
                self.card = {"id": urn.rsplit(":", 1)[-1], "title": [], "company": [],
                             "location": [], "date": ""}
        if self.card is None:
            return
        if tag == "h3" and "base-search-card__title" in classes:
            self.capture = ("h3", "title")
        elif tag == "h4" and "base-search-card__subtitle" in classes:
            self.capture = ("h4", "company")
        elif tag == "span" and "job-search-card__location" in classes:
            self.capture = ("span", "location")
        elif tag == "time" and "datetime" in attributes:
            self.card["date"] = attributes["datetime"][:10]

    def handle_data(self, data):
        if self.card is not None and self.capture is not None:
            self.card[self.capture[1]].append(data)

    def handle_endtag(self, tag):
        if self.capture is not None and tag == self.capture[0]:
            self.capture = None
        if tag != "div":
            return
        if self.card is not None and self.div_depth == self.card_depth:
            self.items.append(self.card)
            self.card = None
            self.card_depth = 0
            self.capture = None
        self.div_depth = max(0, self.div_depth - 1)


def _linkedin(days, categories=None, location=None):
    categories = categories or DEFAULT_CATEGORIES
    seen = set()
    terms = ("Flutter Developer",) if location else categories
    for term in terms:
        url = ("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
               "?keywords=" + quote(term)
               + ("&location=" + quote(location) if location else "")
               + "&f_TPR=r" + str(days * 86400) + "&start=0")
        parser = _LinkedInJobParser()
        time.sleep(5)  # Back-to-back searches make LinkedIn answer 429.
        parser.feed(_fetch_linkedin_text(url))
        for item in parser.items:
            title = _plain("".join(item["title"]))
            published = item["date"]
            job_id = item["id"]
            if (not job_id.isdigit() or job_id in seen or not _relevant_title(title, categories)
                    or (location and "flutter" not in title.casefold())
                    or not _recent(published, days)):
                continue
            seen.add(job_id)
            job_location = _plain("".join(item["location"]))
            yield {"id": "LinkedIn:" + job_id, "title": title,
                   "company": _plain("".join(item["company"])) or "LinkedIn employer",
                   "location": job_location, "remote": "remote" in job_location.casefold(),
                   "date": published, "url": "https://www.linkedin.com/jobs/view/" + job_id + "/",
                   "source": "LinkedIn " + location if location else "LinkedIn", "description": ""}


def search(days=7, force=False, categories=None):
    days = min(30, max(1, int(days)))
    categories = saved_categories() if categories is None else normalize_categories(categories)
    if categories != saved_categories():
        _write(PREFERENCES, {"categories": list(categories)})
    cached = _read(CACHE, {})
    if (not force and cached.get("source_version") == SOURCE_VERSION and cached.get("days") == days
            and cached.get("categories") == list(categories)
            and time.time() - cached.get("fetched_at", 0) < MAX_AGE):
        cached["model"] = EVALUATION_MODEL
        cached["refresh_status"] = "cache"
        return _with_search_metadata(cached)
    found, errors = [], []
    retry_after = dict(cached.get("source_retry_after") or {})
    unavailable = set()

    def collect(name, loader, *args, **kwargs):
        # A blocked source must not cause another request on every refresh.
        if time.time() < retry_after.get(name, 0) or (name.startswith("LinkedIn ") and
                                                       time.time() < retry_after.get("LinkedIn", 0)):
            unavailable.add(name)
            return
        try:
            found.extend(loader(*args, **kwargs))
            retry_after.pop(name, None)
        except HTTPError as exc:
            errors.append(f"{name}: {exc}")
            unavailable.add(name)
            if exc.code in (403, 429):
                retry_after[name] = time.time() + (24 if exc.code == 429 else 12) * 3600
                if name.startswith("LinkedIn") and exc.code == 429:
                    retry_after["LinkedIn"] = retry_after[name]
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            unavailable.add(name)
    for source, url in (("Arbeitnow Germany", "https://www.arbeitnow.com/api/job-board-api"),
                        ("Arbeitnow UK", "https://www.arbeitnow.co.uk/api/job-board-api")):
        collect(source, _arbeits, source, url, days, categories)
    collect("Remotive", _remotive, days, categories)
    for source, loader in (("Himalayas", _himalayas), ("Remote OK", _remoteok),
                           ("Habr Career", _habr), ("DOU Jobs", _dou), ("LinkedIn", _linkedin)):
        collect(source, loader, days, categories)
    if any("flutter" in category.casefold() for category in categories):
        for country in LINKEDIN_FLUTTER_COUNTRIES:
            collect("LinkedIn " + country, _linkedin, days, categories, location=country)
    # One LinkedIn round a day, even if it succeeds; cached jobs stay visible.
    if time.time() >= retry_after.get("LinkedIn", 0):
        retry_after["LinkedIn"] = time.time() + 24 * 3600
    # Keep still-current listings when a source is temporarily unavailable.
    if cached.get("categories") == list(categories):
        found.extend(job for job in cached.get("jobs", [])
                     if isinstance(job, dict) and job.get("source") in unavailable
                     and _recent(str(job.get("date", "")), days)
                     and _relevant_title(str(job.get("title", "")), categories))
    unique = {job["url"]: job for job in found
              if job["url"].startswith("https://") and _relevant_title(job["title"], categories)}
    jobs = list(unique.values())
    for job in jobs:
        job["score"] = _score(job)
        if _relevant_title(job["title"], categories):
            job["score"] = max(65, job["score"])
        if job.get("location_note") == "Location restricted; Turkmenistan not listed":
            job["score"] = max(0, job["score"] - 20)
    jobs.sort(key=lambda item: (item["score"], item["date"]), reverse=True)
    result = _with_search_metadata({
        "days": days, "fetched_at": time.time(), "jobs": jobs, "errors": errors,
        "model": EVALUATION_MODEL, "profile": PROFILE,
        "refresh_status": "fresh", "source_version": SOURCE_VERSION, "categories": list(categories),
        "source_retry_after": retry_after,
    })
    if jobs or not cached:
        _write(CACHE, result)
        return result
    if cached.get("categories") == list(categories):
        cached["model"] = EVALUATION_MODEL
        cached["errors"] = errors
        cached["refresh_status"] = "cached_fallback"
        return _with_search_metadata(cached)
    return result


def answers():
    return _read(ANSWERS, {"items": []})


def save_answer(question, answer):
    question, answer = question.strip()[:500], answer.strip()[:3000]
    if not question or not answer:
        raise ValueError("Soru ve yanıt boş olamaz")
    data = answers()
    items = [item for item in data["items"] if item["question"].casefold() != question.casefold()]
    items.insert(0, {"question": question, "answer": answer, "saved_at": time.time()})
    data["items"] = items[:250]
    _write(ANSWERS, data)
    return data


if __name__ == "__main__":
    result = search(force=True)
    print(f"{len(result['jobs'])} recent jobs; {len(result['errors'])} source errors")
