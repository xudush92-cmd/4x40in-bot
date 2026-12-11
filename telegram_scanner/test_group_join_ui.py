"""Mock-based UI tests for the automatic link-based group join flow."""
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ADMIN_ID", "777")
os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "x")
os.environ.setdefault("BOT_TOKEN", "1:x")

import bot
import group_join_manager


def buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


class GroupJoinUiTests(unittest.IsolatedAsyncioTestCase):
    def test_add_menu_uses_username_or_invite_link_only(self):
        markup = bot._group_add_link_keyboard()
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertIn("gjoin:link", callbacks)
        self.assertNotIn("gpublic_search", callbacks)
        self.assertNotIn("gmanual", callbacks)

    def test_account_dialog_picker_keeps_own_group_search_and_link_input(self):
        markup = bot._dialogs_keyboard([(-1001234567890, "Taxi")], set())
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertIn("gsearch", callbacks)
        self.assertIn("gjoin:link", callbacks)
        self.assertNotIn("gpublic_search", callbacks)

    def test_auto_notice_explains_join_archive_monitoring_consent(self):
        notice = bot.GROUP_JOIN_AUTO_NOTICE.casefold()
        self.assertIn("rozilik", notice)
        self.assertIn("arxiv", notice)
        self.assertIn("kuzatuv", notice)
        self.assertIn("avtomatik qayta urinish yo'q", notice)

    async def test_link_submission_starts_join_archive_and_monitoring_automatically(self):
        uid = 777
        message = type("Message", (), {})()
        message.text = "@first_group\n@second_group"
        message.from_user = type("User", (), {"id": uid})()
        message.delete = AsyncMock()
        message.answer = AsyncMock()
        state = type("State", (), {
            "get_data": AsyncMock(return_value={
                bot.GROUP_JOIN_AUTO_CONSENT_KEY: bot.GROUP_JOIN_AUTO_CONSENT_VERSION,
            }),
            "clear": AsyncMock(),
        })()

        with (
            patch.object(
                group_join_manager, "start_group_join_job",
                new=AsyncMock(return_value=(True, "")),
            ) as start_job,
            patch.object(
                group_join_manager, "group_join_job_controls",
                return_value={"inline_keyboard": []},
            ),
        ):
            await bot.parse_join_links_message(message, state)

        start_job.assert_awaited_once()
        args, kwargs = start_job.await_args
        self.assertEqual(args[0], uid)
        self.assertEqual([target["value"] for target in args[1]], [
            "first_group", "second_group",
        ])
        self.assertTrue(kwargs["archive_after_join"])
        self.assertTrue(kwargs["add_to_monitoring"])
        message.delete.assert_awaited_once()
        state.clear.assert_awaited_once()
        message.answer.assert_awaited_once()
        markup = message.answer.await_args.kwargs["reply_markup"]
        callbacks = {button.callback_data for button in buttons(markup)}
        self.assertFalse(any(
            callback and callback.startswith("gjconfirm:") for callback in callbacks
        ))

    async def test_stale_confirmation_callback_clears_old_pending_state(self):
        uid = 777
        callback = type("Callback", (), {})()
        callback.data = "gjconfirm:old-token:monitor"
        callback.from_user = type("User", (), {"id": uid})()
        callback.message = type("Message", (), {})()
        callback.message.chat = type("Chat", (), {"type": "private", "id": uid})()
        callback.message.edit_reply_markup = AsyncMock()
        callback.answer = AsyncMock()
        state = type("State", (), {"clear": AsyncMock()})()

        await bot.obsolete_group_join_confirmation_callback(callback, state)

        state.clear.assert_awaited_once()
        callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
        callback.answer.assert_awaited_once()

    async def test_old_link_state_reprompts_for_consent_before_automatic_actions(self):
        uid = 777
        message = type("Message", (), {})()
        message.text = "https://t.me/+secret_invite_hash"
        message.from_user = type("User", (), {"id": uid})()
        message.delete = AsyncMock()
        message.answer = AsyncMock()
        state = type("State", (), {
            "get_data": AsyncMock(return_value={}),
            "update_data": AsyncMock(),
            "clear": AsyncMock(),
            "set_state": AsyncMock(),
        })()

        with patch.object(group_join_manager, "start_group_join_job", new=AsyncMock()) as start_job:
            await bot.parse_join_links_message(message, state)

        start_job.assert_not_awaited()
        message.delete.assert_awaited_once()
        state.update_data.assert_awaited_once_with(**{
            bot.GROUP_JOIN_AUTO_CONSENT_KEY: bot.GROUP_JOIN_AUTO_CONSENT_VERSION,
        })
        answer_text = message.answer.await_args.args[0]
        self.assertIn("rozilik", answer_text.casefold())
        self.assertNotIn("secret_invite_hash", answer_text)
        state.clear.assert_awaited_once()
        state.set_state.assert_awaited_once_with(bot.AddGroup.waiting_join_links)

    async def test_invalid_line_prevents_automatic_telegram_actions(self):
        uid = 777
        message = type("Message", (), {})()
        message.text = "@valid_group\nnot a link"
        message.from_user = type("User", (), {"id": uid})()
        message.delete = AsyncMock()
        message.answer = AsyncMock()
        state = type("State", (), {
            "get_data": AsyncMock(return_value={
                bot.GROUP_JOIN_AUTO_CONSENT_KEY: bot.GROUP_JOIN_AUTO_CONSENT_VERSION,
            }),
            "clear": AsyncMock(),
        })()

        with patch.object(group_join_manager, "start_group_join_job", new=AsyncMock()) as start_job:
            await bot.parse_join_links_message(message, state)

        start_job.assert_not_awaited()
        message.answer.assert_awaited_once()
        self.assertIn("Xavfsizlik uchun", message.answer.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
