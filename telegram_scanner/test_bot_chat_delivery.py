"""Faqat egasining bot chatiga yetkazish; Saved Messages nusxasi yo'q."""
import asyncio
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

from telethon.tl.types import PeerUser, User
import database as db
import scanner_manager as sm


class Client:
    def __init__(self):
        self.send_message = AsyncMock()
        self.forward_messages = AsyncMock()
    def on(self, _builder):
        def register(fn):
            self.handler = fn
            return fn
        return register


def event(chat_id, mid, protected=False):
    return SimpleNamespace(
        chat_id=chat_id, is_private=False, raw_text='mashina kerak', out=False, id=mid,
        message=SimpleNamespace(from_id=PeerUser(user_id=500), noforwards=protected, sticker=None),
        get_chat=AsyncMock(return_value=SimpleNamespace(title='Test guruh', username='publicgroup', noforwards=protected)),
        get_sender=AsyncMock(return_value=User(
            id=500, first_name='Ali', last_name='', username='testuser', phone='998901234567'
        )),
    )


class BotChatDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, 'DB_NAME', os.path.join(self.tmp.name, 'test.db'))
        self.db_patch.start()
        db.init_db()
        for uid in (101, 202, 303):
            db.upsert_user(uid, 'Test')
        with db.closing(db._connect()) as conn, conn:
            conn.execute('UPDATE users SET sub_expires_at=?', (int(time.time()) + 86400,))
            for uid, chat in ((101, -100111), (202, -100222), (303, -100111)):
                conn.execute("INSERT INTO user_groups (owner_user_id, input_value, chat_id, is_active, status) VALUES (?, ?, ?, 1, 'ok')", (uid, str(chat), chat))
        db.set_setting('match_count', '1')
        db.set_match_mode('count')
        db.add_keyword_checked('kerak')

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_expired_subscription_still_scans_but_sends_only_redacted_notice(self):
        with db.closing(db._connect()) as conn, conn:
            conn.execute(
                'UPDATE users SET sub_expires_at=? WHERE user_id=?',
                (int(time.time()) - 60, 101),
            )
        client = Client()
        handler = sm._make_handler(101, client)
        ev = event(-100111, 12)
        send = AsyncMock(return_value=True)
        review = Mock()
        with patch.object(sm, 'send_to_bot_api', send), \
             patch.object(sm, 'save_lead_review', review), \
             patch.object(sm, 'increment_user_counter'), \
             patch.object(sm, '_record_daily_match', return_value=1), \
             patch.object(sm, 'set_user_last_found'), \
             patch.object(sm, 'increment_counter'):
            await handler(ev)
            await handler(ev)  # bir xil Telegram xabari faqat bir marta ogohlantiradi

        send.assert_awaited_once()
        text, markup = send.await_args.args
        self.assertEqual(
            text,
            '🔢 Bugun: 1\n'
            '✅ <b>MIJOZ TOPILDI</b>\n\n'
            'Tarifingiz bo‘lmagani uchun mijoz xabari va profili sizga ko‘rinmaydi.',
        )
        for private_detail in ('mashina kerak', 'Ali', '@testuser', '998901234567', 'Test guruh'):
            self.assertNotIn(private_detail, text)
        self.assertEqual(send.await_args.kwargs['chat_id'], 101)
        buttons = [button for row in markup['inline_keyboard'] for button in row]
        self.assertEqual(buttons, [{
            'text': '👤 Admin bilan bog‘lanish',
            'url': f'tg://user?id={sm.ADMIN_ID}',
        }])
        review.assert_not_called()
        ev.get_sender.assert_not_awaited()
        client.send_message.assert_not_awaited()
        client.forward_messages.assert_not_awaited()

    async def test_inactive_tariff_still_respects_start_group_and_keyword_filters(self):
        with db.closing(db._connect()) as conn, conn:
            conn.execute('UPDATE users SET sub_expires_at=0 WHERE user_id=101')
        default_verdict = sm.evaluate(101, 'mashina kerak', chat_id=-100111)
        self.assertFalse(default_verdict.ok)
        self.assertEqual(default_verdict.stage, 'tariff')
        scan_verdict = sm.evaluate(
            101, 'mashina kerak', chat_id=-100111,
            allow_inactive_subscription=True,
        )
        self.assertTrue(scan_verdict.ok)
        self.assertFalse(scan_verdict.tariff_active)
        client = Client()
        handler = sm._make_handler(101, client)
        no_keyword = event(-100111, 13)
        no_keyword.raw_text = 'oddiy e’lon'
        wrong_group = event(-100222, 14)
        start_disabled = event(-100111, 15)
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'send_to_bot_api', send):
            await handler(no_keyword)
            await handler(wrong_group)
            db.set_user_scanner_enabled(101, False)
            await handler(start_disabled)

        send.assert_not_awaited()
        no_keyword.get_sender.assert_not_awaited()
        wrong_group.get_sender.assert_not_awaited()
        start_disabled.get_sender.assert_not_awaited()

    async def test_sync_now_starts_a_saved_session_without_active_tariff(self):
        row = [None] * 11
        row[0], row[3], row[8], row[10] = 404, 0, 'saved-session', 0
        start = AsyncMock(return_value=True)
        with patch.object(sm, 'get_all_users_full', return_value=[row]), \
             patch.object(sm, 'start_user_client', start):
            await sm.sync_now()
        start.assert_awaited_once_with(404)

    async def test_sync_loop_keeps_saved_sessions_without_active_tariff(self):
        row = [None] * 11
        row[0], row[3], row[8], row[10] = 405, 0, 'saved-session', 0
        start = AsyncMock(return_value=True)
        with patch.object(sm, 'get_all_users_full', return_value=[row]), \
             patch.object(sm, 'start_user_client', start), \
             patch.object(sm.asyncio, 'sleep', side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await sm._sync_loop()
        start.assert_awaited_once_with(405)

    async def test_owners_only_receive_their_own_groups_and_no_saved_copies(self):
        clients = [Client() for _ in range(3)]
        handlers = [sm._make_handler(uid, client) for uid, client in zip((101, 202, 303), clients)]
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'send_to_bot_api', send), patch.object(sm, 'save_lead_review', return_value=None):
            for handler in handlers:
                await handler(event(-100111, 10))
            for handler in handlers:
                await handler(event(-100222, 11))
        self.assertEqual([call.kwargs['chat_id'] for call in send.await_args_list], [101, 303, 202])
        for client in clients:
            client.send_message.assert_not_awaited()
            client.forward_messages.assert_not_awaited()

    async def test_bot_alert_contains_message_and_sender_details(self):
        client = Client()
        handler = sm._make_handler(101, client)
        send = AsyncMock(return_value=True)
        ev = event(-100111, 43)
        ev.raw_text += ' 94 111 22 33'
        with patch.object(sm, 'send_to_bot_api', send), patch.object(sm, 'save_lead_review', return_value=88):
            await handler(ev)
        send.assert_awaited_once()
        alert, markup = send.await_args.args
        self.assertTrue(alert.startswith('🔢 Bugun: 1\n'))
        self.assertEqual(send.await_args.kwargs['chat_id'], 101)
        for expected in ('mashina kerak', 'Ali', '@testuser', '+998901234567', 'https://t.me/publicgroup/43'):
            self.assertIn(expected, alert)
        self.assertNotIn('Yuboruvchi', alert)
        self.assertNotIn('Telegram ID', alert)
        self.assertIn('💬 <b>Matn:</b> +998941112233', alert)
        self.assertIn('👤 <b>Profil:</b> +998901234567', alert)
        self.assertNotIn('Telefon:', alert)
        self.assertNotIn('Keraksiz bosilsa', alert)
        buttons = [button for row in markup['inline_keyboard'] for button in row]
        self.assertTrue(any(button.get('url') == 'https://t.me/publicgroup/43' for button in buttons))
        self.assertTrue(any(button.get('callback_data') == 'fb:88:1' for button in buttons))
        self.assertTrue(any(button.get('callback_data') == 'fb:88:0' for button in buttons))
        client.send_message.assert_not_awaited()
        client.forward_messages.assert_not_awaited()

    async def test_daily_lead_numbers_are_per_owner_and_increase_per_match(self):
        verdict = SimpleNamespace(
            ok=True, matched=['kerak'], mode='count', required=1,
            score=3, threshold=3, positives={}, negatives={},
        )
        handlers = [sm._make_handler(uid, Client()) for uid in (101, 303)]
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'evaluate', return_value=verdict), \
             patch.object(sm, 'is_sender_blocked', return_value=False), \
             patch.object(sm, 'send_to_bot_api', send), \
             patch.object(sm, 'save_lead_review', return_value=None), \
             patch.object(sm, 'increment_user_counter'), \
             patch.object(sm, 'set_user_last_found'), \
             patch.object(sm, 'increment_counter'), \
             patch.object(sm, '_share_push'):
            await handlers[0](event(-100111, 60))
            await handlers[0](event(-100111, 61))
            await handlers[1](event(-100111, 60))

        self.assertEqual(
            [call.kwargs['chat_id'] for call in send.await_args_list],
            [101, 101, 303],
        )
        self.assertEqual(
            [call.args[0].splitlines()[0] for call in send.await_args_list],
            ['🔢 Bugun: 1', '🔢 Bugun: 2', '🔢 Bugun: 1'],
        )

    async def test_protected_content_is_not_copied_or_forwarded(self):
        client = Client()
        handler = sm._make_handler(101, client)
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'send_to_bot_api', send):
            await handler(event(-100111, 42, protected=True))
        self.assertTrue(send.await_args.args[0].startswith('🔢 Bugun: 1\n'))
        self.assertEqual(send.await_args.kwargs['chat_id'], 101)
        self.assertNotIn('mashina kerak', send.await_args.args[0])
        self.assertIn('guruhdagi asl xabarni ochish', send.await_args.args[0].lower())
        client.send_message.assert_not_awaited()
        client.forward_messages.assert_not_awaited()

    async def test_shared_or_polled_event_still_checks_each_owners_group(self):
        send = AsyncMock(return_value=True)
        clients = [Client(), Client()]
        handlers = [sm._make_handler(uid, c) for uid, c in zip((202, 303), clients)]
        with patch.object(sm, 'send_to_bot_api', send), patch.object(sm, 'save_lead_review', return_value=None):
            for handler in handlers:
                await handler(sm._PolledEvent(event(-100111, 77), polled_by=101))
        self.assertEqual([call.kwargs['chat_id'] for call in send.await_args_list], [303])
        for client in clients:
            client.send_message.assert_not_awaited()
            client.forward_messages.assert_not_awaited()

    async def test_old_saved_messages_env_setting_cannot_enable_copies(self):
        client = Client()
        handler = sm._make_handler(101, client)
        with patch.dict(os.environ, {'SCANNER_SAVED_MESSAGES': '1'}), \
             patch.object(sm, 'send_to_bot_api', new_callable=AsyncMock, return_value=True), \
             patch.object(sm, 'save_lead_review', return_value=None):
            await handler(event(-100111, 99))
        client.send_message.assert_not_awaited()
        client.forward_messages.assert_not_awaited()


if __name__ == '__main__': unittest.main()
