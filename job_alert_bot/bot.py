"""Telegram polling bot for software job alerts in Turkmenistan."""

from __future__ import annotations

import argparse
import html
import logging
import os
import queue
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

from .matching import COUNTRIES, in_country, matches_filters, same_listing
from .sources import Job, Sources, matches_developer_job
from .worldwide import WorldwideSource


LOG = logging.getLogger("job_alert_bot")
ROOT = Path(__file__).resolve().parents[1]
REGION_NAMES = {"turkmenistan": "🇹🇲 Türkmenistan", "worldwide": "🌍 Worldwide",
                "both": "🔔 İkisi"}
REGION_FILTERS = {
    "turkmenistan": "source IN ('ayterek', 'business')",
    "worldwide": "source = 'worldwide'",
    "both": "source IN ('ayterek', 'business', 'worldwide')",
}
PERIODS = {7: "1 hafta", 30: "1 ay", 90: "3 ay", 365: "1 yıl"}
BOT_COMMANDS = [
    {"command": "start", "description": "İlan bildirimlerini başlat"},
    {"command": "region", "description": "Türkmenistan, Worldwide veya ikisi"},
    {"command": "filter", "description": "Teknoloji, şehir, uzaktan ve maaş filtresi"},
    {"command": "digest", "description": "Günlük özet saatini ayarla"},
    {"command": "search", "description": "Ülke ve zaman aralığı seçip ilan ara"},
    {"command": "latest", "description": "Son ilanları göster"},
    {"command": "saved", "description": "Kaydedilen ilanları göster"},
    {"command": "hidden", "description": "Gizlenen ilanları göster"},
    {"command": "pause", "description": "Bildirimleri durdur"},
    {"command": "resume", "description": "Bildirimleri sürdür"},
    {"command": "status", "description": "Tercihleri ve kaynak durumunu göster"},
]


def load_local_env() -> None:
    path = Path(__file__).with_name(".env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"\''))


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                url TEXT NOT NULL,
                posted_at TEXT NOT NULL,
                price TEXT NOT NULL,
                location TEXT NOT NULL,
                company TEXT NOT NULL,
                found_at TEXT NOT NULL,
                source_label TEXT NOT NULL DEFAULT '',
                remote INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source, source_id)
            );
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                active INTEGER NOT NULL DEFAULT 1,
                region TEXT NOT NULL DEFAULT 'turkmenistan'
                ,keywords TEXT NOT NULL DEFAULT ''
                ,city TEXT NOT NULL DEFAULT ''
                ,remote_only INTEGER NOT NULL DEFAULT 0
                ,min_salary_tmt INTEGER NOT NULL DEFAULT 0
                ,digest_hour INTEGER
                ,last_digest_date TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS sent (
                chat_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                PRIMARY KEY (chat_id, source, source_id)
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS saved (
                chat_id INTEGER NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
                PRIMARY KEY (chat_id, source, source_id)
            );
            CREATE TABLE IF NOT EXISTS hidden (
                chat_id INTEGER NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
                PRIMARY KEY (chat_id, source, source_id)
            );
        """)
        # Existing subscribers keep their local-only choice after this upgrade.
        if "source_label" not in {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN source_label TEXT NOT NULL DEFAULT ''")
        if "region" not in {row[1] for row in self.db.execute("PRAGMA table_info(chats)")}:
            self.db.execute("ALTER TABLE chats ADD COLUMN region TEXT NOT NULL DEFAULT 'turkmenistan'")
        job_columns = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
        if "remote" not in job_columns:
            self.db.execute("ALTER TABLE jobs ADD COLUMN remote INTEGER NOT NULL DEFAULT 0")
        chat_columns = {row[1] for row in self.db.execute("PRAGMA table_info(chats)")}
        for name, ddl in (
            ("keywords", "TEXT NOT NULL DEFAULT ''"),
            ("city", "TEXT NOT NULL DEFAULT ''"),
            ("remote_only", "INTEGER NOT NULL DEFAULT 0"),
            ("min_salary_tmt", "INTEGER NOT NULL DEFAULT 0"),
            ("digest_hour", "INTEGER"),
            ("last_digest_date", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in chat_columns:
                self.db.execute(f"ALTER TABLE chats ADD COLUMN {name} {ddl}")
        self.db.commit()

    def save_jobs(self, jobs: list[Job]) -> int:
        now = datetime.now(timezone.utc).isoformat()
        count = 0
        known = [self._job(row) for row in self.db.execute("SELECT * FROM jobs")]
        with self.db:
            for job in jobs:
                duplicate = next((old for old in known if same_listing(job, old)), None)
                if duplicate:
                    if job.remote:
                        self.db.execute("UPDATE jobs SET remote = 1 WHERE source = ? AND source_id = ?",
                                        (duplicate.source, duplicate.source_id))
                    continue
                cursor = self.db.execute("""
                    INSERT OR IGNORE INTO jobs
                    (source, source_id, title, description, url, posted_at,
                     price, location, company, found_at, source_label, remote)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (job.source, job.source_id, job.title, job.description,
                      job.url, job.posted_at, job.price, job.location,
                      job.company, now, job.source_label, int(job.remote)))
                count += cursor.rowcount
                if cursor.rowcount:
                    known.append(job)
        return count

    def _visible(self, chat_id: int, rows: list[sqlite3.Row], limit: int) -> list[Job]:
        filters = self.filters(chat_id)
        chosen: list[Job] = []
        for row in rows:
            job = self._job(row)
            if self.is_hidden(chat_id, job):
                continue
            if not matches_filters(job, *filters):
                continue
            if any(same_listing(job, old) for old in chosen):
                continue
            chosen.append(job)
            if len(chosen) >= limit:
                break
        return chosen

    def latest(self, limit: int = 5, region: str = "turkmenistan",
               chat_id: int | None = None, offset: int = 0,
               country: str = "all", since: str = "") -> list[Job]:
        rows = self.db.execute(
            f"SELECT * FROM jobs WHERE {REGION_FILTERS[region]} "
            "ORDER BY posted_at DESC, found_at DESC"
        ).fetchall()
        rows = [row for row in rows if (row["posted_at"] or row["found_at"])[:10] >= since
                and in_country(self._job(row), country)]
        if chat_id is None:
            return [self._job(row) for row in rows[offset:offset + limit]]
        return self._visible(chat_id, rows, offset + limit)[offset:]

    def first_found(self) -> str:
        return self.db.execute("SELECT MIN(found_at) FROM jobs").fetchone()[0] or ""

    def pending(self, chat_id: int, limit: int = 20) -> list[Job]:
        rows = self.db.execute(f"""
            SELECT j.* FROM jobs j
            LEFT JOIN sent s ON s.chat_id = ? AND s.source = j.source
                AND s.source_id = j.source_id
            WHERE s.source_id IS NULL AND {REGION_FILTERS[self.region(chat_id)].replace('source', 'j.source')}
            ORDER BY j.posted_at ASC, j.found_at ASC
        """, (chat_id,)).fetchall()
        return self._visible(chat_id, rows, limit)

    def mark_sent(self, chat_id: int, job: Job) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO sent VALUES (?, ?, ?)",
                            (chat_id, job.source, job.source_id))
            # Older databases may already contain copies from another site.
            for row in self.db.execute("SELECT * FROM jobs WHERE source != ?", (job.source,)):
                other = self._job(row)
                if same_listing(job, other):
                    self.db.execute("INSERT OR IGNORE INTO sent VALUES (?, ?, ?)",
                                    (chat_id, other.source, other.source_id))

    def mark_all_seen(self, chat_id: int, region: str = "turkmenistan") -> None:
        with self.db:
            self.db.execute(f"""
                INSERT OR IGNORE INTO sent (chat_id, source, source_id)
                SELECT ?, source, source_id FROM jobs WHERE {REGION_FILTERS[region]}
            """, (chat_id,))

    def subscribe(self, chat_id: int) -> bool:
        old = self.db.execute("SELECT active FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        with self.db:
            self.db.execute("INSERT INTO chats(chat_id, active) VALUES(?, 1) "
                            "ON CONFLICT(chat_id) DO UPDATE SET active = 1", (chat_id,))
        return old is None

    def pause(self, chat_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE chats SET active = 0 WHERE chat_id = ?", (chat_id,))

    def region(self, chat_id: int) -> str:
        row = self.db.execute("SELECT region FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return row[0] if row and row[0] in REGION_FILTERS else "turkmenistan"

    def set_region(self, chat_id: int, region: str) -> None:
        if region not in REGION_FILTERS:
            raise ValueError("Unknown region")
        with self.db:
            self.db.execute("UPDATE chats SET region = ? WHERE chat_id = ?", (region, chat_id))

    def filters(self, chat_id: int) -> tuple[str, str, bool, int]:
        row = self.db.execute(
            "SELECT keywords, city, remote_only, min_salary_tmt FROM chats WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        return (row[0], row[1], bool(row[2]), row[3]) if row else ("", "", False, 0)

    def set_filter(self, chat_id: int, name: str, value: str | int) -> None:
        if name not in {"keywords", "city", "remote_only", "min_salary_tmt"}:
            raise ValueError("Unknown filter")
        with self.db:
            self.db.execute(f"UPDATE chats SET {name} = ? WHERE chat_id = ?", (value, chat_id))

    def clear_filters(self, chat_id: int) -> None:
        with self.db:
            self.db.execute("""UPDATE chats SET keywords = '', city = '',
                remote_only = 0, min_salary_tmt = 0 WHERE chat_id = ?""", (chat_id,))

    def digest_hour(self, chat_id: int) -> int | None:
        row = self.db.execute("SELECT digest_hour FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return row[0] if row else None

    def set_digest_hour(self, chat_id: int, hour: int | None) -> None:
        with self.db:
            self.db.execute("UPDATE chats SET digest_hour = ?, last_digest_date = '' "
                            "WHERE chat_id = ?", (hour, chat_id))

    def last_digest_date(self, chat_id: int) -> str:
        row = self.db.execute("SELECT last_digest_date FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return row[0] if row else ""

    def mark_digest(self, chat_id: int, day: str) -> None:
        with self.db:
            self.db.execute("UPDATE chats SET last_digest_date = ? WHERE chat_id = ?", (day, chat_id))

    def get_job(self, source: str, source_id: str) -> Job | None:
        row = self.db.execute("SELECT * FROM jobs WHERE source = ? AND source_id = ?",
                              (source, source_id)).fetchone()
        return self._job(row) if row else None

    def set_saved(self, chat_id: int, job: Job, saved: bool) -> None:
        with self.db:
            if saved:
                self.db.execute("INSERT OR IGNORE INTO saved VALUES (?, ?, ?)",
                                (chat_id, job.source, job.source_id))
            else:
                self.db.execute("DELETE FROM saved WHERE chat_id = ? AND source = ? AND source_id = ?",
                                (chat_id, job.source, job.source_id))

    def is_saved(self, chat_id: int, job: Job) -> bool:
        return self.db.execute("SELECT 1 FROM saved WHERE chat_id = ? AND source = ? "
                               "AND source_id = ?", (chat_id, job.source, job.source_id)).fetchone() is not None

    def set_hidden(self, chat_id: int, job: Job, hidden: bool) -> None:
        copies = [job] + [self._job(row) for row in self.db.execute("SELECT * FROM jobs WHERE source != ?",
                                                              (job.source,))
                          if same_listing(job, self._job(row))]
        with self.db:
            for copy in copies:
                if hidden:
                    self.db.execute("INSERT OR IGNORE INTO hidden VALUES (?, ?, ?)",
                                    (chat_id, copy.source, copy.source_id))
                    self.mark_sent(chat_id, copy)
                else:
                    self.db.execute("DELETE FROM hidden WHERE chat_id = ? AND source = ? AND source_id = ?",
                                    (chat_id, copy.source, copy.source_id))

    def is_hidden(self, chat_id: int, job: Job) -> bool:
        return self.db.execute("SELECT 1 FROM hidden WHERE chat_id = ? AND source = ? "
                               "AND source_id = ?", (chat_id, job.source, job.source_id)).fetchone() is not None

    def bookmarked_jobs(self, chat_id: int, table: str, limit: int = 10) -> list[Job]:
        if table not in {"saved", "hidden"}:
            raise ValueError("Unknown bookmark table")
        rows = self.db.execute(f"""SELECT j.* FROM {table} b JOIN jobs j
            ON j.source = b.source AND j.source_id = b.source_id
            WHERE b.chat_id = ? ORDER BY j.posted_at DESC LIMIT ?""",
            (chat_id, limit)).fetchall()
        return [self._job(row) for row in rows]

    def active_chats(self) -> list[int]:
        return [row[0] for row in self.db.execute("SELECT chat_id FROM chats WHERE active = 1")]

    def set_setting(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO settings VALUES (?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def setting(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job(**{key: row[key] for key in Job.__dataclass_fields__})


class Telegram:
    def __init__(self, token: str, session: requests.Session) -> None:
        self.base = f"https://api.telegram.org/bot{token}"
        self.session = session

    def call(self, method: str, payload: dict[str, Any], timeout: int = 35) -> Any:
        for attempt in range(2):
            try:
                response = self.session.post(f"{self.base}/{method}", json=payload, timeout=timeout)
                data = response.json()
            except requests.RequestException as exc:
                raise RuntimeError(f"Telegram {method}: network error ({type(exc).__name__})") from None
            except ValueError:
                raise RuntimeError(f"Telegram {method}: invalid JSON response") from None
            if response.status_code == 429 and attempt == 0:
                time.sleep(min(int(data.get("parameters", {}).get("retry_after", 2)), 30))
                continue
            if not response.ok or not data.get("ok"):
                raise RuntimeError(f"Telegram {method}: {data.get('description', response.status_code)}")
            return data["result"]
        raise RuntimeError(f"Telegram {method}: rate limited")

    def updates(self, offset: int) -> list[dict]:
        return self.call("getUpdates", {"offset": offset, "timeout": 20,
                                        "allowed_updates": ["message", "callback_query"]}, timeout=30)

    def message(self, chat_id: int, text: str, url: str = "",
                buttons: list[list[dict]] | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text,
                                   "parse_mode": "HTML", "disable_web_page_preview": True}
        rows: list[list[dict]] = []
        if url:
            rows.append([{"text": "İlanı aç ↗", "url": url}])
        rows.extend(buttons or [])
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        self.call("sendMessage", payload)

    def answer_callback(self, callback_id: str) -> None:
        try:
            self.call("answerCallbackQuery", {"callback_query_id": callback_id})
        except RuntimeError as exc:
            # Old buttons (e.g. after an outage) cannot be answered; still do the action.
            LOG.info("Could not answer callback: %s", exc)

    def edit_job_buttons(self, chat_id: int, message_id: int, job: Job,
                         saved: bool, hidden: bool) -> None:
        self.call("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": [
                [{"text": "İlanı aç ↗", "url": job.url}],
                job_action_buttons(job, saved, hidden),
            ]},
        })


def format_job(job: Job) -> str:
    lines = [f"💼 <b>{html.escape(job.title)}</b>"]
    if job.price:
        lines.append(f"💰 {html.escape(job.price)}")
    if job.company or job.location:
        lines.append("📍 " + html.escape(" · ".join(x for x in (job.company, job.location) if x)))
    if job.description:
        summary = job.description[:320].rsplit(" ", 1)[0] if len(job.description) > 320 else job.description
        lines.extend(("", html.escape(summary + ("…" if len(job.description) > 320 else ""))))
    label = job.source_label or {"ayterek": "Aýterek", "business": "Business Turkmenistan"}.get(
        job.source, "Worldwide")
    lines.extend(("", f"🔎 {html.escape(label)}"))
    return "\n".join(lines)


def region_buttons() -> list[list[dict]]:
    return [[{"text": label, "callback_data": f"region:{region}"}]
            for region, label in REGION_NAMES.items()]


def country_buttons() -> list[list[dict]]:
    buttons = [{"text": label, "callback_data": f"country:{code}"}
               for code, (label, _) in COUNTRIES.items()]
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def ask_country(telegram: Telegram, chat_id: int) -> None:
    telegram.message(chat_id, "🔎 Hangi ülkede iş arıyorsun?", buttons=country_buttons())


def ask_period(telegram: Telegram, chat_id: int, country: str) -> None:
    buttons = [{"text": label, "callback_data": f"list:{country}:{days}:0"}
               for days, label in PERIODS.items()]
    telegram.message(chat_id, f"{COUNTRIES[country][0]}: hangi zaman aralığı?",
                     buttons=[buttons[:2], buttons[2:]])


def job_action_buttons(job: Job, saved: bool, hidden: bool) -> list[dict]:
    key = f"{job.source}:{job.source_id}"
    return [
        {"text": "★ Kaydedildi" if saved else "☆ Kaydet",
         "callback_data": f"{'unsave' if saved else 'save'}:{key}"},
        {"text": "↩ Geri al" if hidden else "✕ Gizle",
         "callback_data": f"{'restore' if hidden else 'hide'}:{key}"},
    ]


def send_job(store: Store, telegram: Telegram, chat_id: int, job: Job) -> None:
    telegram.message(chat_id, format_job(job), job.url,
                     buttons=[job_action_buttons(job, store.is_saved(chat_id, job),
                                                 store.is_hidden(chat_id, job))])


PAGE_SIZE = 10


def send_latest(store: Store, telegram: Telegram, chat_id: int, region: str,
                mark_existing: bool = False, offset: int = 0, country: str = "",
                days: int = 0) -> None:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat() if days else ""
    if country and offset == 0:
        text = f"🔎 {COUNTRIES[country][0]} · son {PERIODS[days]}"
        first = store.first_found()[:10]
        if since < first:
            text += f"\nBot ilanları {date.fromisoformat(first):%d.%m.%Y} tarihinden beri topluyor; daha eskisi eksik olabilir."
        telegram.message(chat_id, text)
    jobs = store.latest(PAGE_SIZE, region, chat_id, offset, country or "all", since)
    if not jobs:
        telegram.message(chat_id, "Bu seçim için henüz ilan bulunamadı. Tarama devam ediyor."
                         if offset == 0 else "Başka ilan kalmadı.")
    else:
        for job in reversed(jobs):
            send_job(store, telegram, chat_id, job)
            store.mark_sent(chat_id, job)
        if len(jobs) == PAGE_SIZE:
            telegram.message(chat_id, f"{offset + len(jobs)} ilan gösterildi.", buttons=[[
                {"text": f"▼ Daha fazla ({PAGE_SIZE})",
                 "callback_data": (f"list:{country}:{days}" if country else f"more:{region}")
                                  + f":{offset + PAGE_SIZE}"}]])
    if mark_existing:
        store.mark_all_seen(chat_id, region)


def select_region(store: Store, telegram: Telegram, chat_id: int, region: str) -> None:
    store.subscribe(chat_id)
    store.set_region(chat_id, region)
    telegram.message(chat_id, f"Seçim: {REGION_NAMES[region]}. Yeni ilanlar bu seçimden gelecek.")
    if region == "worldwide":
        # The backlog is browsed by country, so it must not arrive as new alerts.
        store.mark_all_seen(chat_id, region)
        ask_country(telegram, chat_id)
        return
    send_latest(store, telegram, chat_id, region, mark_existing=True)


def filter_summary(store: Store, chat_id: int) -> str:
    keywords, city, remote_only, salary = store.filters(chat_id)
    return (f"Teknoloji: {html.escape(keywords or 'hepsi')}\n"
            f"Şehir: {html.escape(city or 'hepsi')}\n"
            f"Uzaktan: {'yalnızca uzaktan' if remote_only else 'hepsi'}\n"
            f"En az maaş: {str(salary) + ' TMT' if salary else 'kapalı'}")


def update_filter(store: Store, chat_id: int, argument: str) -> str:
    parts = argument.strip().split(maxsplit=1)
    if not parts:
        return ("/filter tech React,Flutter · /filter city Aşgabat · "
                "/filter remote on|off · /filter salary 5000 · /filter clear\n\n"
                + filter_summary(store, chat_id))
    name = parts[0].casefold()
    value = parts[1].strip() if len(parts) > 1 else ""
    store.subscribe(chat_id)
    if name == "clear":
        store.clear_filters(chat_id)
    elif name in {"tech", "technology"}:
        terms = [term.strip() for term in value.split(",") if term.strip()]
        if value.casefold() in {"off", "clear"}:
            terms = []
        if len(terms) > 6 or any(len(term) > 30 for term in terms):
            return "En fazla 6 teknoloji yaz; her biri en fazla 30 karakter olsun."
        if not value:
            return "Örnek: /filter tech React,Flutter (kapatmak için: /filter tech off)"
        store.set_filter(chat_id, "keywords", ",".join(terms))
    elif name == "city":
        if not value or len(value) > 50:
            return "Örnek: /filter city Aşgabat (kapatmak için: /filter city off)"
        store.set_filter(chat_id, "city", "" if value.casefold() in {"off", "clear"} else value)
    elif name == "remote":
        if value.casefold() not in {"on", "off"}:
            return "Örnek: /filter remote on (kapatmak için: /filter remote off)"
        store.set_filter(chat_id, "remote_only", int(value.casefold() == "on"))
    elif name == "salary":
        if value.casefold() in {"off", "clear"}:
            salary = 0
        elif value.isdecimal() and 0 < int(value) <= 1000000:
            salary = int(value)
        else:
            return "Örnek: /filter salary 5000 (yalnızca TMT; kapatmak için: /filter salary off)"
        store.set_filter(chat_id, "min_salary_tmt", salary)
    else:
        return "Bilinmeyen filtre. /filter yazarak seçenekleri gör."
    store.mark_all_seen(chat_id, store.region(chat_id))
    return "Filtre kaydedildi. Yeni ilanlar buna göre gelecek.\n\n" + filter_summary(store, chat_id)


def digest_summary(store: Store, chat_id: int) -> str:
    hour = store.digest_hour(chat_id)
    return (f"Günlük özet: {hour:02d}:00 (Aşgabat saati). /digest off ile kapat."
            if hour is not None else
            "Anlık bildirimler açık. Günlük özet için: /digest 09:00 (Aşgabat saati)")


def scan(sources: Sources, store: Store, initial: bool) -> None:
    for name, pages in (("ayterek", 12 if initial else 3),
                        ("business", 20 if initial else 2)):
        retry_key = f"retry_after_{name}"
        try:
            if time.time() < float(store.setting(retry_key, "0")):
                continue
        except ValueError:
            pass
        try:
            found = getattr(sources, name)(pages)
            matches = [job for job in found if matches_developer_job(job)]
            inserted = store.save_jobs(matches)
            store.set_setting(f"last_scan_{name}", datetime.now(timezone.utc).isoformat())
            store.set_setting(retry_key, "0")
            LOG.info("%s: checked %d ads, matched %d, new %d", name, len(found), len(matches), inserted)
        except (requests.RequestException, ValueError) as exc:
            LOG.warning("%s scan failed: %s", name, exc)
            # The translation gateway can return 408 for hours; avoid retrying
            # every 30 minutes while other sources continue normally.
            delay = 6 * 3600 if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code == 408 else 3600
            store.set_setting(retry_key, str(time.time() + delay))


def deliver_pending(store: Store, telegram: Telegram) -> None:
    for chat_id in store.active_chats():
        hour = store.digest_hour(chat_id)
        if hour is not None:
            now = datetime.now(ZoneInfo("Asia/Ashgabat"))
            day = now.date().isoformat()
            if now.hour < hour or store.last_digest_date(chat_id) == day:
                continue
            jobs = store.pending(chat_id, 100)
            if not jobs:
                store.mark_digest(chat_id, day)
                continue
            lines = [f"🗞 <b>Günlük iş özeti · {now:%d.%m.%Y}</b>"]
            included: list[Job] = []
            for job in reversed(jobs):
                title = html.escape(job.title[:85])
                line = f"• <a href=\"{html.escape(job.url, quote=True)}\">{title}</a>"
                if len("\n".join(lines)) + len(line) > 3700 or len(included) >= 20:
                    break
                lines.append(line)
                included.append(job)
            if len(jobs) > len(included):
                lines.append(f"\n+{len(jobs) - len(included)} ilan sıradaki özette gösterilecek.")
            try:
                telegram.message(chat_id, "\n".join(lines))
                for job in included:
                    store.mark_sent(chat_id, job)
                store.mark_digest(chat_id, day)
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                LOG.warning("Could not send digest to %s: %s", chat_id, exc)
                if "Forbidden" in str(exc):
                    store.pause(chat_id)
            continue
        for job in store.pending(chat_id):
            try:
                send_job(store, telegram, chat_id, job)
                store.mark_sent(chat_id, job)
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                LOG.warning("Could not send %s/%s to %s: %s", job.source,
                            job.source_id, chat_id, exc)
                if "Forbidden" in str(exc):
                    # Blocked or deleted users would otherwise be retried every loop forever.
                    store.pause(chat_id)
                break


def handle_update(update: dict, store: Store, telegram: Telegram) -> None:
    callback = update.get("callback_query") or {}
    if callback:
        chat = (callback.get("message") or {}).get("chat") or {}
        chat_id = chat.get("id")
        data = str(callback.get("data") or "")
        if isinstance(chat_id, int) and chat.get("type") == "private" and data.startswith("region:"):
            region = data.removeprefix("region:")
            if region in REGION_NAMES:
                telegram.answer_callback(str(callback["id"]))
                select_region(store, telegram, chat_id, region)
        elif isinstance(chat_id, int) and chat.get("type") == "private" and data.startswith("more:"):
            _, region, offset = (data.split(":", 2) + ["", ""])[:3]
            if region in REGION_NAMES and offset.isdecimal():
                telegram.answer_callback(str(callback["id"]))
                send_latest(store, telegram, chat_id, region, offset=int(offset))
        elif isinstance(chat_id, int) and chat.get("type") == "private" and data == "search":
            telegram.answer_callback(str(callback["id"]))
            ask_country(telegram, chat_id)
        elif isinstance(chat_id, int) and chat.get("type") == "private" and data.startswith("country:"):
            country = data.split(":")[1]
            if country in COUNTRIES:
                telegram.answer_callback(str(callback["id"]))
                ask_period(telegram, chat_id, country)
        elif isinstance(chat_id, int) and chat.get("type") == "private" and data.startswith("list:"):
            _, country, days, offset = (data.split(":") + ["", "", ""])[:4]
            if country in COUNTRIES and days in map(str, PERIODS) and offset.isdecimal():
                telegram.answer_callback(str(callback["id"]))
                send_latest(store, telegram, chat_id, "both", offset=int(offset),
                            country=country, days=int(days))
        elif isinstance(chat_id, int) and chat.get("type") == "private":
            parts = data.split(":", 2)
            if len(parts) == 3 and parts[0] in {"save", "unsave", "hide", "restore"}:
                action, source, source_id = parts
                job = store.get_job(source, source_id)
                if job:
                    if action in {"save", "unsave"}:
                        store.set_saved(chat_id, job, action == "save")
                    else:
                        store.set_hidden(chat_id, job, action == "hide")
                    telegram.answer_callback(str(callback["id"]))
                    message_id = (callback.get("message") or {}).get("message_id")
                    if isinstance(message_id, int):
                        telegram.edit_job_buttons(chat_id, message_id, job,
                                                  store.is_saved(chat_id, job),
                                                  store.is_hidden(chat_id, job))
        return
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if not isinstance(chat_id, int) or chat.get("type") != "private":
        return
    words = str(message.get("text") or "").split(maxsplit=1)
    if not words:
        return
    command = words[0].split("@", 1)[0].lower()
    if command in {"/start", "/resume"}:
        is_new = store.subscribe(chat_id)
        telegram.message(chat_id, "Yazılım iş ilanları için bildirimler açık.\n"
                         "/region: bölge · /filter: tercih · /digest: günlük özet\n"
                         "/search: ülkeye göre ara · /latest: son ilanlar · /saved: kaydedilenler · /pause: durdur",
                         buttons=region_buttons() + [[
                             {"text": "🔎 İlan ara", "callback_data": "search"}]])
        if is_new:
            send_latest(store, telegram, chat_id, store.region(chat_id), mark_existing=True)
    elif command == "/region":
        aliases = {"tm": "turkmenistan", "turkmenistan": "turkmenistan",
                   "world": "worldwide", "worldwide": "worldwide",
                   "both": "both", "ikisi": "both"}
        region = aliases.get(words[1].strip().casefold()) if len(words) > 1 else None
        if region:
            select_region(store, telegram, chat_id, region)
        else:
            telegram.message(chat_id, f"Şu an: {REGION_NAMES[store.region(chat_id)]}. Bölge seç:",
                             buttons=region_buttons())
    elif command == "/pause":
        store.pause(chat_id)
        telegram.message(chat_id, "Bildirimler durduruldu. /resume ile yeniden açabilirsin.")
    elif command == "/search":
        ask_country(telegram, chat_id)
    elif command == "/latest":
        send_latest(store, telegram, chat_id, store.region(chat_id))
    elif command == "/filter":
        telegram.message(chat_id, update_filter(store, chat_id, words[1] if len(words) > 1 else ""))
    elif command == "/digest":
        argument = words[1].strip().casefold() if len(words) > 1 else ""
        if argument:
            if argument == "off":
                store.subscribe(chat_id)
                store.set_digest_hour(chat_id, None)
            elif len(argument) == 5 and argument[2:] == ":00" and argument[:2].isdecimal() and int(argument[:2]) <= 23:
                store.subscribe(chat_id)
                store.set_digest_hour(chat_id, int(argument[:2]))
            else:
                telegram.message(chat_id, "Örnek: /digest 09:00 veya /digest off")
                return
        telegram.message(chat_id, digest_summary(store, chat_id))
    elif command in {"/saved", "/hidden"}:
        jobs = store.bookmarked_jobs(chat_id, "saved" if command == "/saved" else "hidden")
        if not jobs:
            telegram.message(chat_id, "Bu listede henüz ilan yok.")
        else:
            for job in jobs:
                send_job(store, telegram, chat_id, job)
    elif command == "/status":
        def local_time(value: str) -> str:
            if not value:
                return "henüz başarılı değil"
            return datetime.fromisoformat(value).astimezone(
                ZoneInfo("Asia/Ashgabat")
            ).strftime("%d.%m.%Y %H:%M")

        ayt = local_time(store.setting("last_scan_ayterek"))
        biz = local_time(store.setting("last_scan_business"))
        world = local_time(store.setting("last_scan_worldwide"))
        telegram.message(chat_id, f"Seçim: {REGION_NAMES[store.region(chat_id)]}\n"
                         f"{digest_summary(store, chat_id)}\n{filter_summary(store, chat_id)}\n"
                         f"Son başarılı tarama (Aşgabat saati):\nAýterek: {ayt}"
                         f"\nBusiness Turkmenistan: {biz}\nWorldwide: {world}")


def main() -> None:
    load_local_env()
    parser = argparse.ArgumentParser(description="Telegram developer job alert bot")
    parser.add_argument("--check", action="store_true", help="scan sites and print matches without Telegram")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    mode = os.getenv("SOURCE_FETCH_MODE", "direct")
    session = requests.Session()
    sources = Sources(session, mode)
    db_path = Path(os.getenv("DATABASE_PATH", "job_alert_bot/jobs.sqlite3"))
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    store = Store(db_path)
    app_path = os.getenv("WORLDWIDE_APP_PATH", "").strip()
    worldwide = WorldwideSource(Path(app_path) if app_path else None,
                                Path(__file__).with_name("worldwide_cache.json"))
    cached_world = worldwide.cached_jobs()
    store.save_jobs(cached_world)
    LOG.info("worldwide: loaded %d recent ads from app caches", len(cached_world))
    if args.check:
        scan(sources, store, initial=True)
        for job in store.latest(100, "both"):
            print(f"{job.posted_at} | {job.source} | {job.title} | {job.url}")
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if not token or "replace-with-token" in token:
        parser.error("set TELEGRAM_BOT_TOKEN in job_alert_bot/.env")
    telegram = Telegram(token, session)
    try:
        telegram.call("setMyCommands", {"commands": BOT_COMMANDS})
    except RuntimeError as exc:
        LOG.warning("Could not update Telegram command menu: %s", exc)
    interval = max(5, int(os.getenv("CHECK_INTERVAL_MINUTES", "30"))) * 60
    next_scan = 0.0
    initial = True
    worldwide_interval = max(1, int(os.getenv("WORLDWIDE_REFRESH_HOURS", "6"))) * 3600
    worldwide_due = 0.0
    worldwide_results: queue.Queue = queue.Queue()
    worldwide_thread: threading.Thread | None = None

    def refresh_worldwide() -> None:
        try:
            worldwide_results.put(("ok", worldwide.refresh()))
        except Exception as exc:
            worldwide_results.put(("error", str(exc)))

    LOG.info("bot started; fetch mode=%s; check interval=%d min", mode, interval // 60)
    while True:
        if worldwide_thread is None and time.monotonic() >= worldwide_due:
            worldwide_thread = threading.Thread(target=refresh_worldwide, daemon=True,
                                                name="worldwide-job-search")
            worldwide_thread.start()
        try:
            outcome, result = worldwide_results.get_nowait()
        except queue.Empty:
            pass
        else:
            worldwide_thread = None
            if outcome == "ok":
                jobs, errors = result
                inserted = store.save_jobs(jobs)
                store.set_setting("last_scan_worldwide", datetime.now(timezone.utc).isoformat())
                LOG.info("worldwide: matched %d ads, new %d; source errors %d",
                         len(jobs), inserted, len(errors))
                for error in errors:
                    LOG.warning("worldwide source: %s", error)
                deliver_pending(store, telegram)
                worldwide_due = time.monotonic() + worldwide_interval
            else:
                LOG.warning("worldwide refresh failed: %s", result)
                worldwide_due = time.monotonic() + 1800
        if time.monotonic() >= next_scan:
            scan(sources, store, initial)
            deliver_pending(store, telegram)
            initial = False
            next_scan = time.monotonic() + interval
        try:
            offset = int(store.setting("telegram_offset", "0"))
            for update in telegram.updates(offset):
                try:
                    handle_update(update, store, telegram)
                except (requests.RequestException, RuntimeError, ValueError) as exc:
                    LOG.warning("Could not handle Telegram update: %s", exc)
                except Exception:
                    # Skip it: a crash here would replay the same update after every restart.
                    LOG.exception("Telegram update %s failed", update.get("update_id"))
                store.set_setting("telegram_offset", str(update["update_id"] + 1))
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            LOG.warning("Telegram polling failed: %s", exc)
            time.sleep(5)
        deliver_pending(store, telegram)


if __name__ == "__main__":
    main()
