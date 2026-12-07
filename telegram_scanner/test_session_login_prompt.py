"""Tarifsiz foydalanuvchida sessiyani ehtiyotkor tekshirish va login menyusi."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

import bot
import database as db
import scanner_manager as sm
from session_crypto import encrypt_session


class SessionPromptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = patch.object(db, 'DB_NAME', os.path.join(self.tmp.name, 'test.db'))
        self.path.start()
        db.init_db()
        db.upsert_user(101, 'Ali')
        sm._session_check_next.clear()
        self.msg = SimpleNamespace(from_user=SimpleNamespace(id=101, first_name='Ali', username=None),
                                   answer=AsyncMock())
        self.state = SimpleNamespace(clear=AsyncMock())

    async def asyncTearDown(self):
        self.path.stop()
        self.tmp.cleanup()

    def save_session(self):
        with db.closing(db._connect()) as conn, conn:
            conn.execute("UPDATE users SET session_enc=?, session_status='active', sub_expires_at=0 WHERE user_id=101",
                         (encrypt_session('session'),))

    async def test_missing_session_start_shows_login_without_network(self):
        with patch.object(sm, 'check_session', new_callable=AsyncMock) as check:
            await bot.cmd_start(self.msg, self.state)
        check.assert_not_awaited()
        sent = self.msg.answer.await_args
        self.assertIn('Login tugmasi', sent.args[0])
        self.assertIn(bot.BTN_LOGIN, [button.text for row in sent.kwargs['reply_markup'].keyboard for button in row])

    async def test_inactive_tariff_revoked_session_shows_login(self):
        self.save_session()
        with patch.object(sm, 'check_session', new_callable=AsyncMock, return_value=('invalid', None)) as check:
            await bot.cmd_start(self.msg, self.state)
        check.assert_awaited_once()
        self.assertEqual(db.get_user_full(101)[11], 'invalid')
        sent = self.msg.answer.await_args
        self.assertIn('bekor qilingan', sent.args[0])
        self.assertIn(bot.BTN_LOGIN, [button.text for row in sent.kwargs['reply_markup'].keyboard for button in row])

    async def test_network_error_does_not_mark_invalid(self):
        self.save_session()
        with patch.object(sm, 'check_session', new_callable=AsyncMock, return_value=('temporary', None)):
            await bot.cmd_start(self.msg, self.state)
        self.assertEqual(db.get_user_full(101)[11], 'active')
        self.assertIn('hozir tekshirilmadi', self.msg.answer.await_args.args[0])

    async def test_changed_session_is_not_invalidated(self):
        self.save_session()
        async def check(_):
            with db.closing(db._connect()) as conn, conn:
                conn.execute('UPDATE users SET session_enc=? WHERE user_id=101', (encrypt_session('new'),))
            return ('invalid', None)
        with patch.object(sm, 'check_session', side_effect=check):
            result = await sm.check_owner_session_on_request(101)
        self.assertEqual(result, 'skipped')
        self.assertEqual(db.get_user_full(101)[11], 'active')
        self.assertNotIn(101, sm._starting)

    async def test_existing_scanner_client_not_duplicated(self):
        self.save_session()
        with patch.dict(sm._clients, {101: object()}, clear=True), \
             patch.object(sm, 'check_session', new_callable=AsyncMock) as check:
            self.assertEqual(await sm.check_owner_session_on_request(101), 'skipped')
        check.assert_not_awaited()

    async def test_pending_request_is_not_reported_as_missing(self):
        with db.closing(db._connect()) as conn, conn:
            conn.execute("UPDATE users SET pending_session_enc='pending', awaiting_approval=1 WHERE user_id=101")
        with patch.object(sm, 'check_session', new_callable=AsyncMock) as check:
            self.assertEqual(await sm.check_owner_session_on_request(101), 'skipped')
        check.assert_not_awaited()

    async def test_rate_limit_does_not_claim_session_invalid(self):
        self.save_session()
        with patch.object(sm, 'check_session', new_callable=AsyncMock, return_value=('ok', SimpleNamespace(id=101))) as check:
            self.assertEqual(await sm.check_owner_session_on_request(101), 'ok')
            self.assertEqual(await sm.check_owner_session_on_request(101), 'temporary')
        check.assert_awaited_once()
        self.assertEqual(db.get_user_full(101)[11], 'active')

    async def test_check_session_distinguishes_auth_from_rpc_error(self):
        import login_manager as lm
        from telethon.errors import AuthKeyUnregisteredError, FloodWaitError
        fake = SimpleNamespace(connect=AsyncMock(), get_me=AsyncMock(), disconnect=AsyncMock())
        with patch.object(lm, 'TelegramClient', return_value=fake), patch.object(lm, 'StringSession', return_value=object()):
            fake.get_me.return_value = None
            self.assertEqual((await lm.check_session('test'))[0], 'invalid')
            fake.get_me.side_effect = FloodWaitError(request=None, capture=5)
            self.assertEqual((await lm.check_session('test'))[0], 'temporary')
            fake.get_me.side_effect = AuthKeyUnregisteredError(request=None)
            self.assertEqual((await lm.check_session('test'))[0], 'invalid')

    async def test_account_status_menu_after_revocation(self):
        self.save_session()
        with patch.object(sm, 'check_session', new_callable=AsyncMock, return_value=('invalid', None)):
            await bot.account_status(self.msg, self.state)
        self.assertIn(bot.BTN_LOGIN, [b.text for row in self.msg.answer.await_args.kwargs['reply_markup'].keyboard for b in row])


if __name__ == '__main__': unittest.main()
