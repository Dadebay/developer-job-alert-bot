import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from .bot import Store, Telegram, deliver_pending, format_job, handle_update
from .matching import matches_filters, same_listing, salary_tmt
from .sources import Job, matches_developer_job, parse_ayterek_products, parse_business_html
from .worldwide import WorldwideSource, parse_worldwide_jobs


class SourceTests(unittest.TestCase):
    def test_ayterek_parses_employer_and_excludes_job_seeker(self):
        products = [
            {"id": 188067, "cat_id": 2366, "name": "Unity Developer/Разработчик",
             "desc": "Unity Game Developer", "welayat": "Aşgabat", "etrap": "Merkez",
             "username": "Serdar27", "price": None,
             "created_at": "2026-10-25T12:30:00.809188"},
            {"id": 197774, "cat_id": 2367, "name": "Full-stack Javascript developer",
             "desc": "Iş gözleýärin"},
        ]
        jobs = parse_ayterek_products(products)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].url, "https://ayterek.com/tk/product/188067")
        self.assertTrue(matches_developer_job(jobs[0]))

    def test_business_card_uses_canonical_link_and_real_fields(self):
        page = """<div id="work-grid"><article class="type-info-item">
          <div class="media-body"><h4 class="entry-title"><a
            href="https://business-com-tm.translate.goog/tm/work/5700?_x_tr_sl=auto">
            React developer</a></h4><span class="badge">23.11.2026</span>
            <p>Web application development in React.js.</p>
            <sub class="text-green"><i class="fa fa-map-marker"></i>Aşgabat</sub>
            <sub class="text-green"><i class="fa fa-building"></i>Example Co</sub>
          </div></article></div>"""
        job = parse_business_html(page)[0]
        self.assertEqual(job.url, "https://business.com.tm/tm/work/5700")
        self.assertEqual(job.posted_at, "2026-11-23")
        self.assertEqual(job.location, "Aşgabat")
        self.assertTrue(matches_developer_job(job))

    def test_matches_software_work_not_software_user(self):
        def job(title, description=""):
            return Job("test", "1", title, description, "https://example.com/1", "2026-11-25")
        self.assertTrue(matches_developer_job(job("Программист php / laravel")))
        self.assertTrue(matches_developer_job(job("Programist mugallym gozleyarin", "Flutter/Dart")))
        self.assertFalse(matches_developer_job(job("Кассир", "Знание программы учета")))
        self.assertFalse(matches_developer_job(job("Графический дизайнер", "Знание программ Corel Draw")))
        self.assertFalse(matches_developer_job(job("Требуется курьер", "Работа с мобильным приложением")))
        self.assertFalse(matches_developer_job(job("Business Development Manager", "Grow sales")))
        self.assertFalse(matches_developer_job(job("Sales associate", "Uses React dashboard")))
        self.assertTrue(matches_developer_job(job("Software engineer", "Build web products")))

    def test_worldwide_results_use_app_fields_and_reject_other_domains(self):
        today = datetime.now(timezone.utc).date().isoformat()
        data = {"jobs": [
            {"title": "Flutter Developer", "url": "https://www.linkedin.com/jobs/view/123/",
             "date": today, "source": "LinkedIn", "company": "Example",
             "location": "Berlin", "description": "Build mobile apps"},
            {"title": "Flutter Developer", "url": "https://www.linkedin.com/jobs/view/123/",
             "date": today, "source": "LinkedIn Germany"},
            {"title": "React Developer", "url": "https://example.com/job/1",
             "date": today, "source": "Unknown"},
        ]}
        jobs = parse_worldwide_jobs(data)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, "worldwide")
        self.assertEqual(jobs[0].source_label, "LinkedIn")
        self.assertEqual(jobs[0].company, "Example")

    def test_worldwide_engine_works_without_desktop_app(self):
        with tempfile.TemporaryDirectory() as directory:
            source = WorldwideSource(None, Path(directory) / "worldwide_cache.json")
            self.assertEqual(source.cached_jobs(), [])
            from . import worldwide_search
            self.assertEqual(worldwide_search.saved_categories(),
                             worldwide_search.DEFAULT_CATEGORIES)


class StoreTests(unittest.TestCase):
    def test_migrates_existing_subscribers_and_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE chats(chat_id INTEGER PRIMARY KEY, active INTEGER NOT NULL DEFAULT 1,
                    region TEXT NOT NULL DEFAULT 'turkmenistan');
                CREATE TABLE jobs(source TEXT, source_id TEXT, title TEXT, description TEXT,
                    url TEXT, posted_at TEXT, price TEXT, location TEXT, company TEXT,
                    found_at TEXT, source_label TEXT, PRIMARY KEY(source, source_id));
                INSERT INTO chats(chat_id, active, region) VALUES(123, 1, 'worldwide');
            """)
            db.close()
            store = Store(path)
            self.assertEqual(store.region(123), "worldwide")
            self.assertEqual(store.filters(123), ("", "", False, 0))
            self.assertIsNone(store.digest_hour(123))
            store.db.close()

    def test_filters_and_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            local = Job("ayterek", "1", "React Developer", "Build apps",
                        "https://ayterek.com/tk/product/1", "2026-11-25",
                        price="4 000 TMT", location="Aşgabat", company="Acme")
            copy = Job("business", "2", "React developer", "Build apps",
                       "https://business.com.tm/tm/work/2", "2026-11-25",
                       price="4 000 TMT", location="Aşgabat", company="ACME")
            remote = Job("worldwide", "3", "Flutter Developer", "Build mobile apps",
                         "https://www.linkedin.com/jobs/view/3", "2026-11-25",
                         location="Remote", company="Different", remote=True)
            self.assertTrue(same_listing(local, copy))
            self.assertEqual(store.save_jobs([local, copy, remote]), 2)
            self.assertEqual(salary_tmt("4 000 TMT"), 4000)
            self.assertEqual(salary_tmt("4000.00 TMT"), 4000)
            self.assertFalse(matches_filters(remote, "", "", False, 5000))
            self.assertTrue(matches_filters(local, "React", "Ashgabat", False, 0))
            store.subscribe(123)
            store.set_region(123, "both")
            store.set_filter(123, "keywords", "Flutter")
            store.set_filter(123, "remote_only", 1)
            self.assertEqual(store.pending(123), [remote])
            store.set_filter(123, "min_salary_tmt", 5000)
            self.assertEqual(store.pending(123), [])
            store.clear_filters(123)
            self.assertEqual(len(store.pending(123)), 2)
            store.db.close()

    def test_digest_and_bookmark_buttons(self):
        class FakeTelegram:
            def __init__(self):
                self.messages = []
                self.answered = []
                self.edits = []

            def message(self, chat_id, text, url="", buttons=None):
                self.messages.append((chat_id, text, url, buttons))

            def answer_callback(self, callback_id):
                self.answered.append(callback_id)

            def edit_job_buttons(self, chat_id, message_id, job, saved, hidden):
                self.edits.append((chat_id, message_id, job, saved, hidden))

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            job = Job("business", "42", "React Developer", "Build apps",
                      "https://business.com.tm/tm/work/42", "2026-11-25")
            store.save_jobs([job])
            store.subscribe(123)
            telegram = FakeTelegram()
            callback = lambda action: {"callback_query": {
                "id": f"cb-{action}", "data": f"{action}:business:42",
                "message": {"message_id": 10, "chat": {"id": 123, "type": "private"}}}}
            handle_update(callback("save"), store, telegram)
            self.assertEqual(store.bookmarked_jobs(123, "saved"), [job])
            self.assertTrue(telegram.edits[-1][3])
            handle_update(callback("hide"), store, telegram)
            self.assertEqual(store.latest(5, "turkmenistan", 123), [])
            self.assertEqual(store.bookmarked_jobs(123, "hidden"), [job])
            handle_update(callback("restore"), store, telegram)
            self.assertEqual(store.bookmarked_jobs(123, "hidden"), [])
            store.set_digest_hour(123, datetime.now(ZoneInfo("Asia/Ashgabat")).hour)
            deliver_pending(store, telegram)
            self.assertEqual(len(telegram.messages), 0)  # Hidden job was already marked sent.
            newer = Job("business", "43", "Flutter Developer", "Build apps",
                        "https://business.com.tm/tm/work/43", "2026-11-25")
            store.save_jobs([newer])
            store.mark_digest(123, "")
            deliver_pending(store, telegram)
            self.assertEqual(len(telegram.messages), 1)
            self.assertIn("Günlük iş özeti", telegram.messages[0][1])
            self.assertIn("Flutter Developer", telegram.messages[0][1])
            deliver_pending(store, telegram)
            self.assertEqual(len(telegram.messages), 1)
            self.assertEqual(store.pending(123), [])
            store.db.close()

    def test_filter_and_digest_commands_change_only_one_chat(self):
        class FakeTelegram:
            def __init__(self):
                self.messages = []

            def message(self, chat_id, text, url="", buttons=None):
                self.messages.append((chat_id, text))

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            store.subscribe(123)
            store.subscribe(456)
            telegram = FakeTelegram()
            def command(text):
                handle_update({"message": {"chat": {"id": 123, "type": "private"},
                                           "text": text}}, store, telegram)

            command("/filter tech React,Flutter")
            command("/filter city Aşgabat")
            command("/filter remote on")
            command("/filter salary 5000")
            command("/digest 09:00")
            self.assertEqual(store.filters(123), ("React,Flutter", "Aşgabat", True, 5000))
            self.assertEqual(store.filters(456), ("", "", False, 0))
            self.assertEqual(store.digest_hour(123), 9)
            self.assertIsNone(store.digest_hour(456))
            command("/filter clear")
            command("/digest off")
            self.assertEqual(store.filters(123), ("", "", False, 0))
            self.assertIsNone(store.digest_hour(123))
            self.assertTrue(any("Filtre kaydedildi" in text for _, text in telegram.messages))
            store.db.close()
    def test_restart_does_not_resend_a_sent_job(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.sqlite3"
            job = Job("ayterek", "188067", "Developer <React>", "Write web apps",
                      "https://ayterek.com/tk/product/188067", "2026-11-25")
            store = Store(path)
            store.save_jobs([job])
            self.assertTrue(store.subscribe(123))
            self.assertEqual(len(store.pending(123)), 1)
            store.mark_sent(123, job)
            store.db.close()
            reopened = Store(path)
            self.assertEqual(reopened.pending(123), [])
            self.assertIn("&lt;React&gt;", format_job(job))
            reopened.db.close()

    def test_non_text_telegram_message_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            handle_update({"message": {"chat": {"id": 123, "type": "private"},
                                       "photo": [{"file_id": "abc"}]}}, store, None)
            self.assertEqual(store.active_chats(), [])
            store.db.close()

    def test_subscribers_have_independent_delivery_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            job = Job("business", "5562", "Программист", "Mobile Developer",
                      "https://business.com.tm/tm/work/5562", "2026-10-14")
            store.save_jobs([job])
            store.subscribe(123)
            store.subscribe(456)
            store.mark_sent(123, job)
            self.assertEqual(store.pending(123), [])
            self.assertEqual(store.pending(456), [job])
            store.pause(123)
            self.assertEqual(store.active_chats(), [456])
            store.db.close()

    def test_region_selection_sends_only_selected_sources(self):
        class FakeTelegram:
            def __init__(self):
                self.messages = []
                self.answered = []

            def message(self, chat_id, text, url="", buttons=None):
                self.messages.append((chat_id, text, url))

            def answer_callback(self, callback_id):
                self.answered.append(callback_id)

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "jobs.sqlite3")
            store.save_jobs([
                Job("business", "1", "Local developer", "", "https://business.com.tm/tm/work/1", "2026-11-25"),
                Job("worldwide", "2", "Flutter developer", "", "https://www.linkedin.com/jobs/view/2/",
                    "2026-11-25", source_label="LinkedIn"),
            ])
            store.subscribe(123)
            telegram = FakeTelegram()
            handle_update({"callback_query": {"id": "callback-1", "data": "region:worldwide",
                                              "message": {"chat": {"id": 123, "type": "private"}}}},
                          store, telegram)
            self.assertEqual(store.region(123), "worldwide")
            self.assertEqual(telegram.answered, ["callback-1"])
            self.assertTrue(any("Flutter developer" in message[1] for message in telegram.messages))
            self.assertFalse(any("Local developer" in message[1] for message in telegram.messages))
            self.assertEqual(store.pending(123), [])
            store.db.close()

    def test_telegram_network_errors_do_not_print_token(self):
        class FailingSession:
            def post(self, url, **kwargs):
                raise requests.ConnectionError(f"Could not reach {url}")

        telegram = Telegram("123456:private-token", FailingSession())
        with self.assertRaises(RuntimeError) as error:
            telegram.updates(0)
        self.assertNotIn("private-token", str(error.exception))


if __name__ == "__main__":
    unittest.main()
