"""Kunlik statistika, vaqt chegaralari, hisobot idempotensiyasi va ruxsatlar."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ADMIN_ID", "777")
os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "x")
os.environ.setdefault("BOT_TOKEN", "1:x")

import bot
import daily_stats
import database


class DailyStatsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(
            database, "DB_NAME", os.path.join(self.tmp.name, "stats.db")
        )
        self.db_patch.start()
        database.init_db()
        self.user_id = 61001
        database.upsert_user(self.user_id, "Test user", "test_user")

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_records_use_tashkent_midnight_and_do_not_backfill_old_totals(self):
        before_midnight = datetime(2026, 10, 19, 18, 59, tzinfo=timezone.utc).timestamp()
        at_midnight = datetime(2026, 10, 19, 19, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, before_midnight), 1
        )
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, at_midnight), 1
        )
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, at_midnight + 30), 2
        )
        november_midnight = datetime(2026, 10, 31, 19, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, november_midnight), 1
        )
        # The old all-time counter is intentionally not used to invent dates.
        database.increment_user_counter(self.user_id, "leads_found", 25)

        self.assertEqual(
            database.get_filtered_message_total("2026-10-19", "2026-10-20", self.user_id),
            1,
        )
        self.assertEqual(
            database.get_filtered_message_total("2026-10-20", "2026-10-21", self.user_id),
            2,
        )
        self.assertEqual(
            database.get_filtered_message_total("2026-10-01", "2026-11-01", self.user_id),
            3,
        )
        self.assertEqual(
            database.get_filtered_message_total("2026-11-01", "2026-12-01", self.user_id),
            1,
        )
        self.assertEqual(
            database.get_filtered_message_total("2026-10-18", "2026-10-19", self.user_id),
            0,
        )
        self.assertEqual(
            database.get_all_user_filtered_totals("2026-10-19", "2026-10-21"),
            [(self.user_id, 3)],
        )

        as_of = datetime(2026, 10, 20, 5, 0, tzinfo=timezone.utc)
        text = daily_stats.build_user_stats_text(self.user_id, now=as_of)
        self.assertIn("Bugun (20.10.2026): <b>2</b>", text)
        self.assertIn("Shu oy (01.10–20.10.2026): <b>3</b>", text)
        self.assertIn("Jami hisoblagich: <b>25</b>", text)
        self.assertIn("oldingi kunlik taqsimot mavjud emas", text)

    def test_daily_sequence_is_per_user_and_resets_at_tashkent_midnight(self):
        before_midnight = datetime(2026, 10, 19, 18, 59, tzinfo=timezone.utc).timestamp()
        after_midnight = datetime(2026, 10, 19, 19, 0, tzinfo=timezone.utc).timestamp()
        other_user_id = self.user_id + 1

        self.assertEqual(
            database.record_user_filtered_message(self.user_id, before_midnight), 1
        )
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, before_midnight + 30), 2
        )
        self.assertEqual(
            database.record_user_filtered_message(other_user_id, before_midnight + 30), 1
        )
        self.assertEqual(
            database.record_user_filtered_message(self.user_id, after_midnight), 1
        )
        self.assertEqual(
            database.record_user_filtered_message(other_user_id, after_midnight), 1
        )

    def test_new_tariff_records_reliable_start_and_elapsed_usage(self):
        before = int(datetime.now(timezone.utc).timestamp())
        expiry = database.set_new_term(self.user_id, 30)
        started = database.get_user_subscription_started_at(self.user_id)

        self.assertGreaterEqual(started, before)
        self.assertEqual(expiry - started, 30 * 86400)
        text = daily_stats.build_user_stats_text(self.user_id)
        self.assertIn("Boshlanishi:", text)
        self.assertIn("Tugashi:", text)
        self.assertIn("Foydalanilgan vaqt:", text)
        self.assertIn("Botda ro'yxatdan o'tgan:", text)
        self.assertIn("Oxirgi faollik (mos xabar):", text)
        self.assertNotIn("aniqlab bo'lmaydi", text)

    async def test_daily_reports_are_due_at_21_tashkent_and_sent_once(self):
        admin_id = bot.ADMIN_ID
        database.upsert_user(admin_id, "Admin", "admin")
        database.record_user_filtered_message(self.user_id, datetime(
            2026, 10, 19, 16, 0, tzinfo=timezone.utc
        ).timestamp())
        sender = AsyncMock(return_value=True)
        before_due = datetime(2026, 10, 19, 15, 59, tzinfo=timezone.utc)  # 20:59 Tashkent
        due = datetime(2026, 10, 19, 16, 0, tzinfo=timezone.utc)  # 21:00 Tashkent

        self.assertEqual(await daily_stats.send_due_daily_reports(sender, now=before_due), 0)
        sender.assert_not_awaited()

        self.assertEqual(await daily_stats.send_due_daily_reports(sender, now=due), 2)
        self.assertEqual(sender.await_count, 2)
        calls = {call.kwargs["chat_id"]: call.args[0] for call in sender.await_args_list}
        self.assertIn(self.user_id, calls)
        self.assertIn(admin_id, calls)
        self.assertIn("Kunlik hisobot", calls[self.user_id])
        self.assertIn("Bugun (19.10.2026): <b>1</b>", calls[self.user_id])
        self.assertIn("Kunlik umumiy hisobot", calls[admin_id])
        self.assertIn("Shu kalendar oy boshidan: <b>1</b>", calls[admin_id])

        self.assertEqual(await daily_stats.send_due_daily_reports(sender, now=due), 0)
        self.assertEqual(sender.await_count, 2)

    async def test_failed_daily_report_retries_after_cooldown_but_not_before(self):
        database.upsert_user(bot.ADMIN_ID, "Admin", "admin")
        sender = AsyncMock(return_value=False)
        due = datetime(2026, 10, 19, 16, 0, tzinfo=timezone.utc)

        self.assertEqual(await daily_stats.send_due_daily_reports(sender, now=due), 0)
        self.assertEqual(sender.await_count, 2)
        self.assertEqual(
            await daily_stats.send_due_daily_reports(
                sender, now=due + timedelta(seconds=899)
            ),
            0,
        )
        self.assertEqual(sender.await_count, 2)
        await daily_stats.send_due_daily_reports(
            sender, now=due + timedelta(seconds=900)
        )
        self.assertEqual(sender.await_count, 4)


class StatsPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_period_callback_uses_only_requesting_users_id(self):
        caller_id = 62001
        callback = SimpleNamespace(
            data="ustats:today",
            from_user=SimpleNamespace(id=caller_id),
            message=SimpleNamespace(),
            answer=AsyncMock(),
        )
        with patch.object(bot.daily_stats, "build_user_stats_text", return_value="own stats") as build, \
             patch.object(bot, "_answer_quietly", new=AsyncMock()), \
             patch.object(bot, "_edit_quietly", new=AsyncMock()) as edit:
            await bot.user_stats_period(callback)

        build.assert_called_once_with(caller_id, period="today")
        self.assertEqual(edit.await_args.args[1], "own stats")

    async def test_user_cannot_add_another_user_id_to_stats_callback(self):
        callback = SimpleNamespace(
            data="ustats:today:99999",
            from_user=SimpleNamespace(id=62001),
            answer=AsyncMock(),
        )
        with patch.object(bot.daily_stats, "build_user_stats_text") as build:
            await bot.user_stats_period(callback)
        build.assert_not_called()
        callback.answer.assert_awaited_once_with("Noto'g'ri davr.", show_alert=True)

    async def test_admin_only_user_level_stats_callback_rejects_non_admin(self):
        callback = SimpleNamespace(
            data="dstats:user:62002",
            from_user=SimpleNamespace(id=62001),
            answer=AsyncMock(),
        )
        with patch.object(bot, "get_user_full") as get_user:
            await bot.admin_stats_user_callback(callback)
        get_user.assert_not_called()
        callback.answer.assert_awaited_once_with("Ruxsat yo'q.", show_alert=True)


if __name__ == "__main__":
    unittest.main()
