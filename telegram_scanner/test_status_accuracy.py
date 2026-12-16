"""Status text and warning delivery regression tests (isolated temporary DB)."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_db = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
_db.close()
os.environ['SCANNER_DB_PATH'] = _db.name
os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

import bot
import database
import filters
import matcher
import scanner_manager as sm


class TestStatusText(unittest.TestCase):
    def test_filter_report_does_not_promise_delivery_or_group_check(self):
        verdict = filters.Verdict(ok=True, mode='weight', required=5)
        with patch.object(filters, 'evaluate', return_value=verdict) as evaluate, \
             patch.object(bot, 'get_user', return_value=(777, 'Admin', None, 0, 0, 0)), \
             patch.object(bot, '_session_block_note', return_value=None), \
             patch.object(bot, '_scan_diag_lines', return_value=[]):
            report = bot.scan_test_report(777, 'namuna')
        evaluate.assert_called_once_with(
            777, 'namuna', check_group=False, allow_inactive_subscription=True
        )
        self.assertIn('filtrdan O‘TDI', report)
        self.assertIn('Guruhga tegishlilik', report)
        self.assertNotIn('xabar KELADI', report)
        self.assertNotIn('Shart juda yuqori', report)

    def test_zero_events_does_not_assert_cause(self):
        with patch.object(sm, 'scan_diagnostics', return_value={
            'client': True, 'connected': True, 'events': 0, 'watched': []
        }):
            text = '\n'.join(bot._scan_diag_lines(777))
        self.assertIn('bo‘lmagan bo‘lishi mumkin', text)
        self.assertNotIn('bildirishnomalar o\'chirilgan', text)

    def test_account_and_scanner_status_show_weight_mode(self):
        uid = 777
        row = (uid, 'Ali', None, 0, 0, 0, 'Ali', None, 'session', None, 0, 'active', None, 0, 1)
        group = (1, uid, '-1001', -1001, 'Guruh', 1, 'ok', '')
        with patch.object(bot, 'get_user_full', return_value=row), \
             patch.object(bot, 'get_user_groups', return_value=[group]), \
             patch.object(bot, 'get_match_mode', return_value='weight'), \
             patch.object(bot, 'get_user_score_threshold', return_value=2.5), \
             patch.object(bot, 'get_keywords_weighted', return_value=[('kerak', 3.0, 0)]), \
             patch.object(bot, 'get_score_threshold', return_value=1.75), \
             patch.object(bot, 'get_all_user_groups', return_value=[]), \
             patch.object(bot, 'get_keywords', return_value=['kerak']), \
             patch.object(bot, 'get_setting', return_value='1'), \
             patch('scanner_manager.is_client_online', return_value=True), \
             patch('scanner_manager.online_user_ids', return_value=[]):
            self.assertIn('Ball chegarasi: <b>2.5</b>', bot.account_status_text(uid))
            self.assertIn('Standart ball chegarasi: <b>1.75</b>', bot.scanner_status_text())

    def test_expired_tariff_admin_card_reports_generic_alert_not_stopped(self):
        uid = 101
        row = (uid, 'Ali', 'ali', 0, 0, 0, 'Ali', '+998901234567',
               'encrypted', '', 0, 'active', '', 0, 1)
        group = (1, uid, '-1001', -1001, 'Guruh', 1, 'ok', '')
        with patch.object(bot, 'get_user_groups', return_value=[group]), \
             patch.object(bot, 'get_keywords', return_value=['kerak']), \
             patch.object(bot, 'get_match_mode', return_value='count'), \
             patch.object(bot, 'get_user_match_count', return_value=1), \
             patch.object(bot, 'get_setting', return_value='1'), \
             patch.object(bot, 'get_user_counter', return_value=0), \
             patch('scanner_manager.is_client_online', return_value=True):
            text = bot._admin_user_card_text(row)
        self.assertIn('🟡 Tayyor — tarif faol emas', text)
        self.assertIn('qisqa, tafsilotsiz xabar yuborishga uriniladi', text)
        self.assertNotIn('Tarif faol emasligi skanerni o‘zi to‘xtatmaydi', text)
        self.assertNotIn('Ishlamaydi — tarif faol emas', text)

    def test_expired_tariff_user_status_is_ready_with_redacted_notice(self):
        uid = 202
        full_row = (uid, 'Ali', None, 0, 0, 0, 'Ali', None,
                    'encrypted', '', 0, 'active', '', 0, 1)
        user_row = (uid, 'Ali', None, 0, 0, 0)
        group = (1, uid, '-1002', -1002, 'Guruh', 1, 'ok', '')
        with patch.object(bot, 'get_user_groups', return_value=[group]), \
             patch.object(bot, 'get_user_full', return_value=full_row), \
             patch.object(bot, 'get_user', return_value=user_row), \
             patch.object(bot, 'user_connected', return_value=True), \
             patch.object(bot, 'get_user_scanner_enabled', return_value=True), \
             patch.object(bot, 'get_keywords', return_value=['kerak']), \
             patch.object(bot, 'get_match_mode', return_value='count'), \
             patch.object(bot, 'get_user_match_count', return_value=1), \
             patch.object(bot, 'get_setting', return_value='1'), \
             patch('scanner_manager.is_client_online', return_value=True):
            text = bot._user_scan_status_text(uid)
        self.assertIn('🟡 Tayyor — tarif faol emas', text)
        self.assertIn('Tarif: ❌ faol emas', text)
        self.assertIn('mijoz tafsilotlari yashiriladi', text)
        self.assertNotIn('Ishlamaydi — tarif faol emas', text)

    def test_other_scan_gates_still_override_expired_tariff(self):
        line = bot._scanner_working_line(
            blocked=False, awaiting=False, session_enc='encrypted',
            session_status='active', system_on=True, scanner_enabled=False,
            client_online=True, active_group_count=1, condition_ok=True,
            tariff_active=False,
        )
        self.assertIn('Stop bosgan', line)
        self.assertNotIn('umumiy bildirishnoma', line)

    def test_readiness_status_covers_each_real_scan_gate(self):
        ready = {
            'blocked': False, 'awaiting': False, 'session_enc': 'encrypted',
            'session_status': 'active', 'system_on': True, 'scanner_enabled': True,
            'client_online': True, 'active_group_count': 1,
            'condition_ok': True, 'tariff_active': False,
        }
        cases = [
            ({'system_on': False}, 'admin tizimni umumiy o‘chirgan'),
            ({'blocked': True}, 'foydalanuvchi bloklangan'),
            ({'awaiting': True}, 'admin tasdig‘ini kutmoqda'),
            ({'session_enc': None}, 'Telegram akkaunt ulanmagan'),
            ({'session_status': 'invalid'}, 'sessiyani bekor qilgan'),
            ({'session_status': 'mismatch'}, 'boshqa akkauntga tegishli'),
            ({'scanner_enabled': False}, 'Stop bosgan'),
            ({'client_online': False}, 'sessiya clienti offline'),
            ({'active_group_count': 0}, 'kuzatuvga tayyor guruh yo‘q'),
            ({'condition_ok': False}, 'kalit/ball shartidan xabar o‘ta olmaydi'),
        ]
        for changes, expected in cases:
            with self.subTest(changes=changes):
                state = {**ready, **changes}
                self.assertIn(expected, bot._scanner_working_line(**state))

    def test_impossible_keyword_and_weight_thresholds_are_not_reported_ready(self):
        with patch.object(bot, 'get_keywords', return_value=['bitta']), \
             patch.object(bot, 'get_match_mode', return_value='count'), \
             patch.object(bot, 'get_user_match_count', return_value=2):
            count_ok, count_text = bot._scanner_filter_condition(101)
        self.assertFalse(count_ok)
        self.assertIn('shart bajarilmaydi', count_text)

        with patch.object(bot, 'get_keywords', return_value=['bitta']), \
             patch.object(bot, 'get_match_mode', return_value='weight'), \
             patch.object(bot, 'get_user_score_threshold', return_value=3.0), \
             patch.object(bot, 'get_keywords_weighted', return_value=[('bitta', 2.0, 0)]):
            weight_ok, weight_text = bot._scanner_filter_condition(101)
        self.assertFalse(weight_ok)
        self.assertIn('xabar o‘ta olmaydi', weight_text)

    def test_weighted_ceiling_is_a_safe_bound_for_matcher_scores(self):
        entries = [
            ('mashina', 2.0, 0),
            ('kerak', 1.5, 0),
            ('mashina kerak', 3.0, 0),
            ('haydovchi', -4.0, 0),
        ]
        positive_ceiling = sum(max(0.0, weight) for _, weight, _ in entries)
        for sample in (
            'mashina kerak',
            'mashina kerak haydovchi',
            'mashina kerak, mashina kerak',
            'oddiy matn',
        ):
            with self.subTest(sample=sample):
                self.assertLessEqual(
                    matcher.score_text(sample, entries).score, positive_ceiling
                )

        keywords = [word for word, _weight, _strict in entries]
        with patch.object(bot, 'get_keywords', return_value=keywords), \
             patch.object(bot, 'get_match_mode', return_value='weight'), \
             patch.object(bot, 'get_keywords_weighted', return_value=entries), \
             patch.object(bot, 'get_user_score_threshold', return_value=positive_ceiling):
            possible, _ = bot._scanner_filter_condition(101)
        self.assertTrue(possible)

        with patch.object(bot, 'get_keywords', return_value=keywords), \
             patch.object(bot, 'get_match_mode', return_value='weight'), \
             patch.object(bot, 'get_keywords_weighted', return_value=entries), \
             patch.object(bot, 'get_user_score_threshold', return_value=positive_ceiling + 0.01):
            impossible, reason = bot._scanner_filter_condition(101)
        self.assertFalse(impossible)
        self.assertIn('eng yuqori jami <b>6.5</b>', reason)

    def test_global_status_warns_when_default_filter_is_impossible(self):
        with patch.object(bot, 'get_all_user_groups', return_value=[]), \
             patch.object(bot, 'get_keywords', return_value=['bitta']), \
             patch.object(bot, 'get_match_mode', return_value='count'), \
             patch.object(bot, 'get_match_count', return_value=2), \
             patch.object(bot, 'get_setting', return_value='1'), \
             patch('scanner_manager.online_user_ids', return_value=[]):
            text = bot.scanner_status_text()
        self.assertIn('Shart bajarilmaydi: 2 ta kalit kerak', text)
        self.assertIn('Tarif tugasa ham skaner ishlaydi', text)
        self.assertIn('Yetkazish Telegram/Bot API ga bog‘liq; kafolatlanmaydi.', text)

    def test_group_diagnostics_distinguish_blocked_account_from_expired_tariff(self):
        blocked = filters.Verdict(ok=False, stage='tariff', account_blocked=True)
        expired = filters.Verdict(ok=False, stage='tariff')
        self.assertEqual(sm._group_filter_stop_reason(blocked), 'account_blocked')
        self.assertEqual(sm._group_filter_stop_reason(expired), 'subscription_ineligible')

    def test_scan_report_uses_inactive_tariff_scan_path_and_explains_redaction(self):
        uid = 303
        expired_user = (uid, 'Ali', None, 0, 0, 0)
        verdict = filters.Verdict(ok=True, mode='count', required=1, tariff_active=False)
        with patch.object(filters, 'evaluate', return_value=verdict) as evaluate, \
             patch.object(bot, 'get_user', return_value=expired_user), \
             patch.object(bot, '_session_block_note', return_value=None), \
             patch.object(bot, '_scan_diag_lines', return_value=[]):
            report = bot.scan_test_report(uid, 'namuna')
        evaluate.assert_called_once_with(
            uid, 'namuna', check_group=False, allow_inactive_subscription=True
        )
        self.assertIn('filtrdan O‘TDI', report)
        self.assertIn('mijoz tafsilotlari yashiriladi', report)
        self.assertIn('Yetkazilishi Telegram/Bot API ga bog‘liq', report)


class TestWarningDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_session_failure_retries_and_success_starts_cooldown(self):
        owner = 123456789
        sm._last_session_notice.pop(owner, None)
        sm._last_session_notice_attempt.pop(owner, None)
        send = AsyncMock(side_effect=[False, True])
        with patch.object(sm, 'send_to_bot_api', send), patch.object(sm.time, 'time', return_value=10000) as clock:
            await sm._notify_session_problem(owner, invalid=True)
            self.assertNotIn(owner, sm._last_session_notice)
            await sm._notify_session_problem(owner, invalid=True)
            self.assertEqual(send.await_count, 1)
            clock.return_value += sm._SESSION_NOTICE_RETRY
            await sm._notify_session_problem(owner, invalid=True)
            self.assertIn(owner, sm._last_session_notice)
            clock.return_value += sm._SESSION_NOTICE_RETRY
            await sm._notify_session_problem(owner, invalid=True)
            self.assertEqual(send.await_count, 2)
        sm._last_session_notice.pop(owner, None)
        sm._last_session_notice_attempt.pop(owner, None)

    async def test_invalid_warning_has_private_login_button_and_escalates(self):
        uid = 333333
        for store in (sm._last_session_notice, sm._last_session_notice_attempt,
                      sm._last_session_notice_kind, sm._last_session_attempt_kind):
            store.pop(uid, None)
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'send_to_bot_api', send), patch.object(sm.time, 'time', return_value=10000):
            await sm._notify_session_problem(uid, invalid=False)
            await sm._notify_session_problem(uid, invalid=True)
        self.assertEqual(send.await_count, 2)
        call = send.await_args
        self.assertEqual(call.kwargs['chat_id'], uid)
        self.assertEqual(call.args[1]['inline_keyboard'][0][0]['callback_data'], 'sess_in')
        self.assertIsNone(send.await_args_list[0].args[1])

    async def test_only_telethon_auth_errors_trigger_revocation(self):
        from telethon.errors import AuthKeyUnregisteredError
        invalid = SimpleNamespace(_updates_error=AuthKeyUnregisteredError(request=None))
        transient = SimpleNamespace(_updates_error=ConnectionError('network'))
        with patch.dict(sm._clients, {101: invalid, 202: transient}, clear=True), \
             patch.object(sm, 'TELETHON_VERSION', '1.34.0'), \
             patch.object(sm, '_mark_revoked_session', new_callable=AsyncMock) as mark:
            await sm._check_revoked_clients()
        mark.assert_awaited_once_with(101, invalid)

    async def test_revoked_session_changes_only_affected_owner(self):
        first = SimpleNamespace(disconnect=AsyncMock())
        second = SimpleNamespace(disconnect=AsyncMock())
        with patch.dict(sm._clients, {101: first, 202: second}, clear=True), \
             patch.object(sm, 'set_session_status') as status, \
             patch.object(sm, '_notify_session_problem', new_callable=AsyncMock) as notify:
            await sm._mark_revoked_session(101, first)
            self.assertNotIn(101, sm._clients)
            self.assertIs(sm._clients[202], second)
            status.assert_called_once_with(101, 'invalid')
            notify.assert_awaited_once_with(101, invalid=True)
            second.disconnect.assert_not_awaited()

    async def test_stale_client_cannot_mark_replacement_invalid(self):
        old = SimpleNamespace(disconnect=AsyncMock())
        new = SimpleNamespace(disconnect=AsyncMock())
        with patch.dict(sm._clients, {101: new}, clear=True), \
             patch.object(sm, 'set_session_status') as status, \
             patch.object(sm, '_notify_session_problem', new_callable=AsyncMock) as notify:
            await sm._mark_revoked_session(101, old)
            status.assert_not_called()
            notify.assert_not_awaited()
            self.assertIs(sm._clients[101], new)

    async def test_dialogs_auth_error_marks_only_owner_invalid(self):
        from telethon.errors import AuthKeyUnregisteredError
        client = SimpleNamespace(is_connected=lambda: True,
                                 get_dialogs=AsyncMock(side_effect=AuthKeyUnregisteredError(request=None)))
        with patch.dict(sm._clients, {101: client}, clear=True), \
             patch.object(sm, '_mark_revoked_session', new_callable=AsyncMock) as mark:
            self.assertIsNone(await sm.list_user_dialogs(101))
            mark.assert_awaited_once_with(101, client)

    async def test_dialogs_network_error_does_not_revoke(self):
        client = SimpleNamespace(is_connected=lambda: True,
                                 get_dialogs=AsyncMock(side_effect=ConnectionError('offline')))
        with patch.dict(sm._clients, {101: client}, clear=True), \
             patch.object(sm, '_mark_revoked_session', new_callable=AsyncMock) as mark:
            self.assertIsNone(await sm.list_user_dialogs(101))
            mark.assert_not_awaited()

    async def test_scanner_toggle_does_not_claim_groups_are_online(self):
        message = SimpleNamespace(from_user=SimpleNamespace(id=101), text=bot.BTN_SCAN_RESUME,
                                  answer=AsyncMock())
        state = SimpleNamespace(clear=AsyncMock())
        with patch.object(bot, 'set_user_scanner_enabled') as enabled, \
             patch.object(bot, 'is_admin', return_value=False), \
             patch.object(bot, 'user_menu_for', return_value=None):
            await bot.user_scanner_toggle(message, state)
        enabled.assert_called_once_with(101, True)
        text = message.answer.await_args.args[0]
        self.assertIn('Start yoqildi', text)
        self.assertNotIn('yana kuzatiladi', text)
        self.assertIn('Tarif tugasa', text)

    async def test_dialog_auth_failure_refreshes_login_menu(self):
        message = SimpleNamespace(answer=AsyncMock())
        state = SimpleNamespace(update_data=AsyncMock())
        with patch.object(bot, 'user_connected', side_effect=[True, False]), \
             patch.object(bot, 'menu_for', return_value='login-menu'), \
             patch.object(sm, 'list_user_dialogs', new_callable=AsyncMock, return_value=None):
            await bot._show_account_groups(message, 101, state)
        self.assertIn('Login', message.answer.await_args.args[0])
        self.assertEqual(message.answer.await_args.kwargs['reply_markup'], 'login-menu')

    async def test_expiry_marks_only_success_and_continues_after_error(self):
        rows = []
        for uid in (1, 2, 3):
            row = [None] * 15
            row[0], row[4], row[12] = uid, 9999999999, None
            rows.append(row)
        sender = AsyncMock(side_effect=[False, RuntimeError('offline'), True])
        with patch.object(database, 'get_expiring_users', return_value=rows), \
             patch.object(sm, 'mark_warned_today') as mark:
            await sm._send_expiry_warnings(sender)
        self.assertEqual(sender.await_count, 3)
        mark.assert_called_once_with(3)


if __name__ == '__main__':
    unittest.main()
