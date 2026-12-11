"""UI keyboard tests for the opt-in public group join flow."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ADMIN_ID", "777")
os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "x")
os.environ.setdefault("BOT_TOKEN", "1:x")

import bot
from database import MAX_USER_GROUPS


def buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


class GroupJoinUiTests(unittest.IsolatedAsyncioTestCase):
    def test_new_add_menu_uses_name_search_and_link_join_not_manual_entry(self):
        markup = bot._group_add_methods_keyboard()
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertIn("gpublic_search", callbacks)
        self.assertIn("gjoin:link", callbacks)
        self.assertNotIn("gmanual", callbacks)

    def test_public_search_results_use_scoped_selection_tokens(self):
        results = [
            {"title": "Taxi Toshkent", "username": "taxi_toshkent"},
            {"title": "Taxi Samarqand", "username": "taxi_samarkand"},
        ]
        markup = bot._public_group_results_keyboard(results, page=0, token="search7")
        callbacks = [button.callback_data for button in buttons(markup)]
        self.assertIn("gpub:search7:0", callbacks)
        self.assertIn("gpub:search7:1", callbacks)

    def test_join_and_monitor_are_separate_explicit_choices(self):
        with patch.object(bot, "count_user_groups", return_value=0):
            markup = bot._join_confirmation_markup(777, "confirm7")
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertIn("gjconfirm:confirm7:only", callbacks)
        self.assertIn("gjconfirm:confirm7:monitor", callbacks)
        self.assertIn("gjcancel:confirm7", callbacks)

    def test_monitor_choice_is_hidden_when_owner_limit_is_full(self):
        with patch.object(bot, "count_user_groups", return_value=MAX_USER_GROUPS):
            markup = bot._join_confirmation_markup(777, "confirm8")
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertIn("gjconfirm:confirm8:only", callbacks)
        self.assertNotIn("gjconfirm:confirm8:monitor", callbacks)

    def test_pending_confirmation_expiry_rejects_old_and_future_timestamps(self):
        now = 1000.0
        ttl = bot.PENDING_JOIN_TTL_SECONDS
        self.assertTrue(bot._pending_join_is_fresh(now, now=now))
        self.assertTrue(bot._pending_join_is_fresh(now - ttl, now=now))
        self.assertFalse(bot._pending_join_is_fresh(now - ttl - 1, now=now))
        self.assertFalse(bot._pending_join_is_fresh(now + 1, now=now))
        self.assertFalse(bot._pending_join_is_fresh(True, now=now))

    async def test_expiry_task_clears_only_the_pending_request_with_matching_token(self):
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={bot.PENDING_JOIN_TOKEN_KEY: "old"}),
            update_data=AsyncMock(),
        )
        with patch.object(bot, "PENDING_JOIN_TTL_SECONDS", 0):
            await bot._expire_pending_join_after_timeout(state, "stale")
            state.update_data.assert_not_awaited()
            await bot._expire_pending_join_after_timeout(state, "old")
        state.update_data.assert_awaited_once_with(**{
            bot.PENDING_JOIN_TARGETS_KEY: None,
            bot.PENDING_JOIN_LABEL_KEY: None,
            bot.PENDING_JOIN_TOKEN_KEY: None,
            bot.PENDING_JOIN_CREATED_AT_KEY: None,
        })

    async def test_expired_confirmation_clears_stored_targets_without_starting(self):
        uid = 777
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={
                bot.PENDING_JOIN_TOKEN_KEY: "stale-token",
                bot.PENDING_JOIN_CREATED_AT_KEY: 0,
                bot.PENDING_JOIN_TARGETS_KEY: [
                    {"kind": "invite", "value": "secret_hash"}
                ],
            }),
            update_data=AsyncMock(),
        )
        callback = SimpleNamespace(
            data="gjconfirm:stale-token:only",
            from_user=SimpleNamespace(id=uid),
            message=SimpleNamespace(chat=SimpleNamespace(type="private", id=uid)),
            answer=AsyncMock(),
        )
        await bot.confirm_group_join_callback(callback, state)
        state.update_data.assert_awaited_once()
        callback.answer.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
