import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "0123456789abcdef0123456789abcdef")
os.environ.setdefault("BOT_TOKEN", "123456:dummy")
os.environ.setdefault("ADMIN_ID", "999999")

import avto_bot
import database as db


class ChatPostingScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = db.DB_PATH
        await db.close_db()
        db.DB_PATH = os.path.join(self._tmp.name, "test.db")

    async def asyncTearDown(self):
        await db.close_db()
        db.DB_PATH = self._old_path
        self._tmp.cleanup()

    def test_due_groups_are_selected_by_their_own_last_attempt(self):
        schedules = [
            {"chat_id": "new", "last_attempt_at": None, "post_cursor": 0},
            {"chat_id": "older", "last_attempt_at": 100.0, "post_cursor": 1},
            {"chat_id": "recent", "last_attempt_at": 250.0, "post_cursor": 2},
        ]

        due, next_due = avto_bot._due_chat_schedules(
            schedules, now=300.0, interval_seconds=300.0
        )
        self.assertEqual([row["chat_id"] for row in due], ["new"])
        self.assertEqual(next_due, 400.0)

        due, next_due = avto_bot._due_chat_schedules(
            schedules, now=600.0, interval_seconds=300.0
        )
        self.assertEqual([row["chat_id"] for row in due], ["new", "older", "recent"])
        self.assertIsNone(next_due)

        forty_five = [
            {"chat_id": f"group-{index}", "last_attempt_at": 1_000.0 + index * 5}
            for index in range(45)
        ]
        due, next_due = avto_bot._due_chat_schedules(
            forty_five, now=1_300.0, interval_seconds=300.0
        )
        self.assertEqual([row["chat_id"] for row in due], ["group-0"])
        self.assertEqual(next_due, 1_305.0)

    async def test_schedule_and_post_rotation_persist_per_group(self):
        await db.init_db()
        await db.upsert_user(701, name="Existing user")
        await db.add_chat(701, "-100701", max_chats=3, title="Group One")
        await db.add_chat(701, "-100702", max_chats=3, title="Group Two")

        initial = await db.get_active_chat_schedules(701)
        self.assertEqual([row["chat_id"] for row in initial], ["-100701", "-100702"])
        self.assertTrue(all(row["last_attempt_at"] is None for row in initial))
        self.assertTrue(all(row["post_cursor"] == 0 for row in initial))

        await db.record_chat_success(
            701, "-100701", attempted_at=1_000.0, post_cursor=1
        )
        await db.record_chat_attempt(701, "-100702", attempted_at=1_005.0)

        scheduled = {
            row["chat_id"]: row for row in await db.get_active_chat_schedules(701)
        }
        self.assertEqual(scheduled["-100701"]["last_attempt_at"], 1_000.0)
        self.assertEqual(scheduled["-100701"]["post_cursor"], 1)
        self.assertEqual(scheduled["-100702"]["last_attempt_at"], 1_005.0)
        self.assertEqual(scheduled["-100702"]["post_cursor"], 0)

        count, moved = await db.record_chat_failure(
            701, "-100701", "temporary send failure", attempted_at=1_010.0
        )
        self.assertEqual(count, 1)
        self.assertFalse(moved)
        scheduled = {
            row["chat_id"]: row for row in await db.get_active_chat_schedules(701)
        }
        self.assertEqual(scheduled["-100701"]["last_attempt_at"], 1_010.0)
        self.assertEqual(scheduled["-100701"]["post_cursor"], 1)
        self.assertEqual(await db.get_active_chats(701), ["-100701", "-100702"])

    async def test_existing_chat_rows_survive_additive_schedule_migration(self):
        legacy_db = sqlite3.connect(db.DB_PATH)
        legacy_db.execute(
            """CREATE TABLE users (
                uid INTEGER PRIMARY KEY,
                name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                session TEXT,
                pending_session TEXT,
                is_admin INTEGER DEFAULT 0,
                interval_min INTEGER DEFAULT 5,
                tariff INTEGER DEFAULT 1,
                tariff_expires_at TEXT,
                referred_by INTEGER,
                referral_counted INTEGER DEFAULT 0,
                running INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        legacy_db.execute(
            "INSERT INTO users (uid, name, username, phone, session, is_admin, interval_min, tariff) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (702, "Existing customer", "existing_user", "+998900000702", "saved-session", 1, 5, 2),
        )
        legacy_db.execute(
            """CREATE TABLE chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid INTEGER NOT NULL,
                chat_id TEXT NOT NULL,
                title TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                fail_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                added_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(uid, chat_id)
            )"""
        )
        legacy_db.execute(
            "INSERT INTO chats (uid, chat_id, title, status, fail_count, last_error) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (702, "-100702", "Existing group", "active", 2, "old failure"),
        )
        legacy_db.commit()
        legacy_db.close()

        await db.init_db()

        existing_user = await db.get_user(702)
        self.assertEqual(existing_user["name"], "Existing customer")
        self.assertEqual(existing_user["phone"], "+998900000702")
        self.assertEqual(existing_user["session"], "saved-session")
        self.assertEqual(existing_user["tariff"], 2)

        records = await db.get_chat_records(702)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["chat_id"], "-100702")
        self.assertEqual(records[0]["title"], "Existing group")
        self.assertEqual(records[0]["status"], "active")
        self.assertEqual(records[0]["fail_count"], 2)
        self.assertEqual(records[0]["last_error"], "old failure")
        schedule = await db.get_active_chat_schedules(702)
        self.assertEqual(schedule[0]["last_attempt_at"], None)
        self.assertEqual(schedule[0]["post_cursor"], 0)


if __name__ == "__main__":
    unittest.main()
