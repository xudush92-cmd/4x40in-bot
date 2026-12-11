"""Opt-in guruh diagnostikasi maxfiyligi va bosqich o'lchovlari."""
import asyncio
import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

from scan_diagnostics import GroupTimingDiagnostics, parse_group_timing_pairs, group_timing_configuration
from group_timing_report import summarize, summarize_button_actions, percentile
import scanner_manager as sm
from telethon.tl.types import PeerUser


class TestGroupConfiguration(unittest.TestCase):
    def test_configuration_is_off_by_default_strict_and_bounded(self):
        self.assertEqual(parse_group_timing_pairs(''), ())
        self.assertEqual(parse_group_timing_pairs('101:-1001,102:-1002'), ((101, -1001), (102, -1002)))
        self.assertEqual(parse_group_timing_pairs('101:-1001,broken'), ())
        self.assertEqual(parse_group_timing_pairs('101:123'), ())
        self.assertEqual(parse_group_timing_pairs(','.join(f'101:{-i}' for i in range(1, 12))), ())
        self.assertEqual(parse_group_timing_pairs('101:-1001,101:-1001'), ((101, -1001),))

    def test_group_timing_requires_short_expiry_and_stops_automatically(self):
        from unittest.mock import patch
        future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)).isoformat()
        with patch.dict(os.environ, {'SCANNER_GROUP_TIMING_PAIRS': '101:-1001',
                                     'SCANNER_GROUP_TIMING_UNTIL_UTC': future}):
            pairs, remaining = group_timing_configuration()
            self.assertEqual(pairs, ((101, -1001),))
            self.assertTrue(0 < remaining <= 1800)
        with patch.dict(os.environ, {'SCANNER_GROUP_TIMING_PAIRS': '101:-1001',
                                     'SCANNER_GROUP_TIMING_UNTIL_UTC': ''}):
            self.assertEqual(group_timing_configuration(), ((), 0.0))
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(101, -1001)], duration_seconds=0)
            self.assertFalse(diag.enabled(101, -1001))

    def test_whitelist_writes_only_selected_and_no_message_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900001, -1001)])
            now = dt.datetime.now(dt.timezone.utc)
            diag.evaluation(900001, -1002, 33, now, now, 2, 3, False, 'secret content')
            self.assertFalse(list(Path(directory).iterdir()))
            diag.evaluation(900001, -1001, 34, now - dt.timedelta(seconds=2), now, 2, 3, True, 'ok')
            diag.notification(900001, -1001, 34, now - dt.timedelta(seconds=2), now, 5, 7, True)
            path = Path(directory) / 'owner_900001.jsonl'
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([row['stage'] for row in rows], ['group_evaluation', 'group_notification'])
            self.assertEqual(rows[0]['source_to_receive_ms'], 2000)
            self.assertEqual(rows[1]['send_ms'], 7)
            for row in rows:
                self.assertFalse({'text', 'phone', 'sender', 'session', 'token', 'keyword', 'detail'} & row.keys())
            if os.name == 'posix':
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            # Truncated or bad records do not prevent offline report generation.
            with path.open('a') as f: f.write('{bad json\n')
            groups, times = summarize(Path(directory), now - dt.timedelta(hours=1), now + dt.timedelta(minutes=1))
            record = groups[(900001, -1001)]
            self.assertEqual(record['matched'], 1)
            self.assertEqual(record['attempts'], 1)
            self.assertEqual(record['source'], [2000])
            self.assertEqual(record['total'], [2012])
            self.assertEqual(len(times), 2)
            self.assertEqual(percentile([1, 2, 3], .95), 3)

    def test_full_trace_is_allowlisted_private_and_reportable(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900010, -10010)])
            now = dt.datetime.now(dt.timezone.utc)
            message_date = now - dt.timedelta(seconds=3)
            diag.message_received(900010, -10010, 7, message_date, now, 'SECRET SOURCE')
            diag.dispatch(900010, -10010, 7, source='fallback_poll',
                          outcome='queued', reason='dispatch_queued')
            diag.evaluation(900010, -10010, 7, message_date, now, 2, 4, False,
                            'keywords', stop_reason='match_count_below_required')
            diag.stop(900010, -10010, 8, source='fallback_poll', reason='blocked_sender')
            diag.notification_attempt(900010, -10010, 9, message_date, now, 8,
                                      source='shared_push')
            diag.notification(900010, -10010, 9, message_date, now, 8, 12, False,
                              source='shared_push', outcome='error')
            monitor_args = dict(
                group_active=True, client_present=True, connected=True,
                update_loop='running', poll_enabled=True, poll_supported=True,
                poll_assigned=True, poll_assigned_to_owner=False,
                poll_worker_running=True, poll_ready=True,
                access_blocked=False,
            )
            diag.monitor_snapshot(900010, -10010, **monitor_args)
            diag.monitor_snapshot(900010, -10010, **monitor_args)
            diag.button_action(900010, action='lead_feedback', outcome='accepted')
            diag.button_action(900010, action='fb:987654:1', outcome='accepted')
            diag.button_action(900011, action='lead_feedback', outcome='accepted')

            path = Path(directory) / 'owner_900010.jsonl'
            raw = path.read_text()
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([row['stage'] for row in rows], [
                'group_message_received', 'group_dispatch', 'group_evaluation',
                'group_stop', 'group_notification_attempt', 'group_notification',
                'group_monitor', 'button_action',
            ])
            self.assertEqual(rows[0]['source'], 'other')
            self.assertEqual(rows[2]['stop_reason'], 'match_count_below_required')
            self.assertEqual(rows[5]['outcome'], 'error')
            self.assertEqual(rows[6]['poll_assigned_to_owner'], False)
            self.assertEqual(rows[7]['action'], 'lead_feedback')
            self.assertNotIn('SECRET SOURCE', raw)
            self.assertNotIn('987654', raw)
            for row in rows:
                self.assertFalse({'text', 'message', 'phone', 'sender', 'session',
                                  'token', 'keyword', 'callback_data', 'detail'} & row.keys())
            self.assertFalse((Path(directory) / 'owner_900011.jsonl').exists())

            groups, _times = summarize(
                Path(directory), now - dt.timedelta(minutes=1), now + dt.timedelta(minutes=1)
            )
            entry = groups[(900010, -10010)]
            self.assertEqual(entry['sources']['other'], 1)
            self.assertEqual(entry['dispatch'][('fallback_poll', 'queued', 'dispatch_queued')], 1)
            self.assertEqual(entry['stops']['match_count_below_required'], 1)
            self.assertEqual(entry['attempts'], 1)
            self.assertEqual(entry['failed'], 1)
            buttons, _button_times = summarize_button_actions(
                Path(directory), now - dt.timedelta(minutes=1), now + dt.timedelta(minutes=1)
            )
            self.assertEqual(buttons[900010][('lead_feedback', 'accepted')], 1)


class Client:
    def on(self, builder):
        def register(fn):
            self.handler = fn
            return fn
        return register


class TestGroupTimingHandler(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_snapshot_reports_push_and_poll_health_without_other_owner_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900006, -100201)])
            with patch.object(sm, 'group_timing', diag), \
                 patch.object(sm, '_clients', {900006: object()}), \
                 patch.object(sm, '_poll_assignee', {-100201: 900007}), \
                 patch.object(sm, '_poll_no_access', {}), \
                 patch.object(sm, '_client_connected', return_value=True), \
                 patch.object(sm, '_session_health', return_value=('connected', 'running')), \
                 patch.object(sm, '_POLL_ENABLED', False):
                sm._record_group_monitor_snapshots(
                    {-100201: {900006}}, online={900006, 900007},
                )
            raw = (Path(directory) / 'owner_900006.jsonl').read_text()
            row = json.loads(raw)
            self.assertEqual(row['stage'], 'group_monitor')
            self.assertTrue(row['group_active'])
            self.assertTrue(row['connected'])
            self.assertTrue(row['poll_assigned'])
            self.assertFalse(row['poll_assigned_to_owner'])
            self.assertFalse(row['poll_enabled'])
            self.assertFalse(row['poll_worker_running'])
            self.assertFalse(row['poll_ready'])
            self.assertNotIn('900007', raw)

    async def test_disabled_fallback_still_publishes_watchers_for_push_share(self):
        watchers = {-100203: {900012}}

        async def stop_after_first_cycle(_delay):
            self.assertEqual(sm._poll_watchers, watchers)
            raise asyncio.CancelledError

        with patch.object(sm, '_POLL_ENABLED', False), \
             patch.object(sm, 'get_active_chat_watchers', return_value=watchers), \
             patch.object(sm, '_clients', {}), \
             patch.object(sm, '_poll_watchers', {}), \
             patch.object(sm, '_poll_plan', {}), \
             patch.object(sm, '_poll_assignee', {}), \
             patch.object(sm, '_poll_workers', {}), \
             patch.object(sm, '_record_group_monitor_snapshots'), \
             patch.object(sm, '_maybe_log_measure'), \
             patch.object(sm.asyncio, 'sleep', side_effect=stop_after_first_cycle):
            with self.assertRaises(asyncio.CancelledError):
                await sm._poll_supervisor()

    async def test_trace_does_not_bypass_inactive_group_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900008, -100202)])
            handler = AsyncMock()
            with patch.object(sm, 'group_timing', diag), \
                 patch.object(sm, '_poll_watchers', {}), \
                 patch.object(sm, '_handlers', {900008: handler}), \
                 patch.object(sm, '_clients', {900008: object()}), \
                 patch.object(sm, '_seen_messages', sm._RecentKeys(100)), \
                 patch.object(sm, '_poll_dispatch_tasks', set()), \
                 patch.object(sm, '_SHARE_PUSH_ENABLED', True), \
                 patch.object(sm, '_is_supergroup', return_value=True):
                sm._share_push(-100202, SimpleNamespace(id=61), 61, source_owner=900009)
                sm._dispatch_polled(-100202, SimpleNamespace(id=62), polled_by=900009)
                await asyncio.sleep(0)
                handler.assert_not_awaited()

            rows = [json.loads(line) for line in
                    (Path(directory) / 'owner_900008.jsonl').read_text().splitlines()]
            self.assertEqual([row['reason'] for row in rows], [
                'watcher_inactive', 'watcher_inactive',
            ])
            self.assertTrue(all(row['outcome'] == 'skipped' for row in rows))

    async def test_shared_push_and_fallback_poll_are_traced_per_eligible_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900003, -100200)])
            handler = AsyncMock()
            message = SimpleNamespace(id=51)
            with patch.object(sm, 'group_timing', diag), \
                 patch.object(sm, '_poll_watchers', {-100200: {900003}}), \
                 patch.object(sm, '_handlers', {900003: handler}), \
                 patch.object(sm, '_clients', {900003: object()}), \
                 patch.object(sm, '_seen_messages', sm._RecentKeys(100)), \
                 patch.object(sm, '_shared_at', sm._RecentValues(100)), \
                 patch.object(sm, '_poll_dispatch_tasks', set()), \
                 patch.object(sm, '_measure_count'):
                sm._share_push(-100200, message, 51, source_owner=900004)
                await asyncio.sleep(0)
                shared_event = handler.await_args.args[0]
                self.assertEqual(shared_event.delivery_source, 'shared_push')
                self.assertEqual(shared_event.polled_by, 900004)

                handler.reset_mock()
                sm._dispatch_polled(-100200, SimpleNamespace(id=52), polled_by=900005)
                await asyncio.sleep(0)
                polled_event = handler.await_args.args[0]
                self.assertEqual(polled_event.delivery_source, 'fallback_poll')
                self.assertEqual(polled_event.polled_by, 900005)

            rows = [json.loads(line) for line in
                    (Path(directory) / 'owner_900003.jsonl').read_text().splitlines()]
            self.assertEqual([row['source'] for row in rows], ['shared_push', 'fallback_poll'])
            self.assertEqual([row['outcome'] for row in rows], ['queued', 'queued'])
            self.assertNotIn('900004', (Path(directory) / 'owner_900003.jsonl').read_text())
            self.assertNotIn('900005', (Path(directory) / 'owner_900003.jsonl').read_text())

    async def test_end_to_end_selected_only_and_send_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            diag = GroupTimingDiagnostics(directory, [(900002, -100100)])
            client = Client()
            sm._make_handler(900002, client)
            event = SimpleNamespace(is_private=False, chat_id=-100100, raw_text='PRIVATE MESSAGE', out=False, id=10,
                message=SimpleNamespace(date=dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1),
                                        from_id=PeerUser(user_id=550), noforwards=False, sticker=None),
                get_chat=AsyncMock(return_value=SimpleNamespace(title='group', username='publicgroup', noforwards=False)),
                get_sender=AsyncMock(return_value=SimpleNamespace(id=550, first_name='Private name', last_name='', username='user', phone='998901112233')))
            verdict = SimpleNamespace(ok=True, stage='ok', matched=['SECRET KEY'], mode='count', required=1,
                                      score=1, threshold=1, positives={}, negatives={})
            with patch.object(sm, 'group_timing', diag), patch.object(sm, 'evaluate', return_value=verdict), \
                 patch.object(sm, 'is_sender_blocked', return_value=False), \
                 patch.object(sm, 'send_to_bot_api', new_callable=AsyncMock, return_value=False), \
                 patch.object(sm, 'save_lead_review', return_value=None), \
                 patch.object(sm, 'increment_user_counter'), patch.object(sm, 'set_user_last_found'), \
                 patch.object(sm, 'increment_counter'):
                await client.handler(event)
                event.chat_id = -100101
                await client.handler(event)
            content = (Path(directory) / 'owner_900002.jsonl').read_text()
            rows = [json.loads(line) for line in content.splitlines()]
            self.assertEqual([row['stage'] for row in rows], [
                'group_message_received', 'group_evaluation',
                'group_notification_attempt', 'group_notification',
            ])
            self.assertEqual(rows[0]['source'], 'push')
            self.assertEqual(rows[1]['stage'], 'group_evaluation')
            self.assertEqual(rows[1]['stop_reason'], 'passed')
            self.assertEqual(rows[2]['stage'], 'group_notification_attempt')
            self.assertEqual(rows[3]['stage'], 'group_notification')
            self.assertFalse(rows[3]['success'])
            self.assertEqual(rows[3]['outcome'], 'failed')
            for secret in ('PRIVATE MESSAGE', 'Private name', '998901112233', 'SECRET KEY'):
                self.assertNotIn(secret, content)


if __name__ == '__main__':
    unittest.main()
