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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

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
                PRIMARY KEY (source, source_id)
            );
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                active INTEGER NOT NULL DEFAULT 1,
                region TEXT NOT NULL DEFAULT 'turkmenistan'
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
        """)
        # Existing subscribers keep their local-only choice after this upgrade.
        if "source_label" not in {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN source_label TEXT NOT NULL DEFAULT ''")
        if "region" not in {row[1] for row in self.db.execute("PRAGMA table_info(chats)")}:
            self.db.execute("ALTER TABLE chats ADD COLUMN region TEXT NOT NULL DEFAULT 'turkmenistan'")
        self.db.commit()

    def save_jobs(self, jobs: list[Job]) -> int:
        now = datetime.now(timezone.utc).isoformat()
        count = 0
        with self.db:
            for job in jobs:
                cursor = self.db.execute("""
                    INSERT OR IGNORE INTO jobs
                    (source, source_id, title, description, url, posted_at,
                     price, location, company, found_at, source_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (job.source, job.source_id, job.title, job.description,
                      job.url, job.posted_at, job.price, job.location,
                      job.company, now, job.source_label))
                count += cursor.rowcount
        return count

    def latest(self, limit: int = 5, region: str = "turkmenistan") -> list[Job]:
        rows = self.db.execute(
            f"SELECT * FROM jobs WHERE {REGION_FILTERS[region]} "
            "ORDER BY posted_at DESC, found_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._job(row) for row in rows]

    def pending(self, chat_id: int, limit: int = 20) -> list[Job]:
        rows = self.db.execute(f"""
            SELECT j.* FROM jobs j
            LEFT JOIN sent s ON s.chat_id = ? AND s.source = j.source
                AND s.source_id = j.source_id
            WHERE s.source_id IS NULL AND {REGION_FILTERS[self.region(chat_id)].replace('source', 'j.source')}
            ORDER BY j.posted_at ASC, j.found_at ASC LIMIT ?
        """, (chat_id, limit)).fetchall()
        return [self._job(row) for row in rows]

    def mark_sent(self, chat_id: int, job: Job) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO sent VALUES (?, ?, ?)",
                            (chat_id, job.source, job.source_id))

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
        if url:
            payload["reply_markup"] = {"inline_keyboard": [[
                {"text": "İlanı aç ↗", "url": url}
            ]]}
        elif buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        self.call("sendMessage", payload)

    def answer_callback(self, callback_id: str) -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id})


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


def send_latest(store: Store, telegram: Telegram, chat_id: int, region: str,
                mark_existing: bool = False) -> None:
    jobs = store.latest(5, region)
    if not jobs:
        telegram.message(chat_id, "Bu seçim için henüz ilan bulunamadı. Tarama devam ediyor.")
    else:
        for job in reversed(jobs):
            telegram.message(chat_id, format_job(job), job.url)
            store.mark_sent(chat_id, job)
    if mark_existing:
        store.mark_all_seen(chat_id, region)


def select_region(store: Store, telegram: Telegram, chat_id: int, region: str) -> None:
    store.subscribe(chat_id)
    store.set_region(chat_id, region)
    telegram.message(chat_id, f"Seçim: {REGION_NAMES[region]}. Yeni ilanlar bu seçimden gelecek.")
    send_latest(store, telegram, chat_id, region, mark_existing=True)


def scan(sources: Sources, store: Store, initial: bool) -> None:
    for name, pages in (("ayterek", 12 if initial else 3),
                        ("business", 20 if initial else 2)):
        try:
            found = getattr(sources, name)(pages)
            matches = [job for job in found if matches_developer_job(job)]
            inserted = store.save_jobs(matches)
            store.set_setting(f"last_scan_{name}", datetime.now(timezone.utc).isoformat())
            LOG.info("%s: checked %d ads, matched %d, new %d", name, len(found), len(matches), inserted)
        except (requests.RequestException, ValueError) as exc:
            LOG.warning("%s scan failed: %s", name, exc)


def deliver_pending(store: Store, telegram: Telegram) -> None:
    for chat_id in store.active_chats():
        for job in store.pending(chat_id):
            try:
                telegram.message(chat_id, format_job(job), job.url)
                store.mark_sent(chat_id, job)
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                LOG.warning("Could not send %s/%s to %s: %s", job.source,
                            job.source_id, chat_id, exc)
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
                         "/region: bölge seç · /latest: son ilanlar · /pause: durdur · /resume: devam",
                         buttons=region_buttons())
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
    elif command == "/latest":
        send_latest(store, telegram, chat_id, store.region(chat_id))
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
                store.set_setting("telegram_offset", str(update["update_id"] + 1))
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            LOG.warning("Telegram polling failed: %s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
