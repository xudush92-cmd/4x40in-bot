"""Profil havolasi va Bot API xatodagi zaxira yuborish testlari."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

from telethon.tl.types import PeerUser, PeerChannel, User
import notifier
import scanner_manager as sm


class Response:
    def __init__(self, status): self.status = status
    async def text(self): return 'test error'
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass


class Session:
    def __init__(self, statuses=None):
        self.payloads = []
        self.statuses = list(statuses or (400, 200))
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    def post(self, url, json):
        self.payloads.append(json)
        index = min(len(self.payloads) - 1, len(self.statuses) - 1)
        return Response(self.statuses[index])


class FakeClient:
    def on(self, builder):
        def register(fn):
            self.handler = fn
            return fn
        return register


class ProfileDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_id_button_retry_keeps_clickable_name_and_other_controls(self):
        session = Session()
        text = '<a href="tg://user?id=123">Ali</a> <a href="https://t.me/c/42/1">source</a>'
        markup = {'inline_keyboard': [[{'text': 'profile', 'url': 'tg://user?id=123'}],
                                     [{'text': 'source', 'url': 'https://t.me/c/42/1'}],
                                     [{'text': 'feedback', 'callback_data': 'fb:1:1'}]]}
        with patch.object(notifier.aiohttp, 'ClientSession', return_value=session):
            self.assertTrue(await notifier.send_to_bot_api(text, markup, chat_id=100))
        retry = session.payloads[1]
        self.assertIn('tg://user?id=123', retry['text'])
        self.assertIn('https://t.me/c/42/1', retry['text'])
        self.assertEqual(retry['reply_markup']['inline_keyboard'], markup['inline_keyboard'][1:])
        self.assertEqual(retry['chat_id'], 100)

    async def test_rejected_id_html_can_fall_back_to_clickable_profile_button(self):
        session = Session((400, 400, 200))
        text = '<a href="tg://user?id=123">Ali</a> <a href="https://t.me/c/42/1">source</a>'
        markup = {'inline_keyboard': [[{'text': 'profile', 'url': 'tg://user?id=123'}],
                                     [{'text': 'source', 'url': 'https://t.me/c/42/1'}],
                                     [{'text': 'feedback', 'callback_data': 'fb:1:1'}]]}
        with patch.object(notifier.aiohttp, 'ClientSession', return_value=session):
            self.assertTrue(await notifier.send_to_bot_api(text, markup, chat_id=100))

        profile_text_retry, button_only_retry = session.payloads[1:]
        self.assertIn('tg://user?id=123', profile_text_retry['text'])
        self.assertNotIn('tg://user?id=123', str(profile_text_retry['reply_markup']))
        self.assertNotIn('tg://user?id=123', button_only_retry['text'])
        self.assertIn('tg://user?id=123', str(button_only_retry['reply_markup']))
        self.assertIn('https://t.me/c/42/1', button_only_retry['text'])
        self.assertEqual(button_only_retry['reply_markup'], markup)

    async def test_rejected_text_and_button_links_use_unlinked_fallback_only_if_needed(self):
        session = Session((400, 400, 400, 200))
        text = '<a href="tg://user?id=123">Ali</a> <a href="https://t.me/c/42/1">source</a>'
        markup = {'inline_keyboard': [[{'text': 'profile', 'url': 'tg://user?id=123'}],
                                     [{'text': 'source', 'url': 'https://t.me/c/42/1'}],
                                     [{'text': 'feedback', 'callback_data': 'fb:1:1'}]]}
        with patch.object(notifier.aiohttp, 'ClientSession', return_value=session):
            self.assertTrue(await notifier.send_to_bot_api(text, markup, chat_id=100))

        profile_text_retry, button_only_retry, plain_fallback = session.payloads[1:]
        self.assertIn('tg://user?id=123', profile_text_retry['text'])
        self.assertNotIn('tg://user?id=123', str(profile_text_retry['reply_markup']))
        self.assertNotIn('tg://user?id=123', button_only_retry['text'])
        self.assertIn('tg://user?id=123', str(button_only_retry['reply_markup']))
        self.assertNotIn('tg://user?id=123', plain_fallback['text'])
        self.assertNotIn('tg://user?id=123', str(plain_fallback['reply_markup']))
        self.assertIn('Profil havolasi mavjud emas', plain_fallback['text'])
        self.assertIn('https://t.me/c/42/1', plain_fallback['text'])
        self.assertEqual(plain_fallback['chat_id'], 100)

    async def test_plain_fallback_keeps_profile_unavailable_notice(self):
        session = Session((400, 400, 400, 400, 400, 200))
        text = '<a href="tg://user?id=123">Ali</a> <a href="https://t.me/c/42/1">source</a>'
        markup = {'inline_keyboard': [[{'text': 'profile', 'url': 'tg://user?id=123'}],
                                     [{'text': 'source', 'url': 'https://t.me/c/42/1'}]]}
        with patch.object(notifier.aiohttp, 'ClientSession', return_value=session):
            self.assertTrue(await notifier.send_to_bot_api(text, markup, chat_id=100))

        plain = session.payloads[-1]
        self.assertNotIn('tg://user?id=123', plain['text'])
        self.assertIn('Profil havolasi mavjud emas', plain['text'])
        self.assertIn('Ali', plain['text'])
        self.assertIn('source', plain['text'])
        self.assertNotIn('reply_markup', plain)

    async def test_handler_uses_verified_user_id_fallback_but_not_channel_id(self):
        verdict = SimpleNamespace(ok=True, matched=['kerak'], mode='count', required=1,
                                  score=3, threshold=3, positives={}, negatives={})
        async def run(peer, sender, protected=False, sender_id=None):
            event = SimpleNamespace(chat_id=-100123456, is_private=False, raw_text='taksi kerak',
                out=False, id=15, sender_id=sender_id,
                message=SimpleNamespace(from_id=peer, noforwards=protected, sticker=None),
                get_chat=AsyncMock(return_value=SimpleNamespace(title='test', username='testgroup', noforwards=protected)),
                get_sender=AsyncMock(return_value=sender))
            client = FakeClient()
            sm._make_handler(100, client)
            send = AsyncMock(return_value=True)
            with patch.object(sm, 'evaluate', return_value=verdict), patch.object(sm, 'is_sender_blocked', return_value=False), \
                 patch.object(sm, 'send_to_bot_api', send), patch.object(sm, 'save_lead_review', return_value=1), \
                 patch.object(sm, 'increment_user_counter'), patch.object(sm, 'set_user_last_found'), patch.object(sm, 'increment_counter'):
                await client.handler(event)
            return send.await_args
        user = await run(PeerUser(user_id=500), SimpleNamespace(id=500, first_name='Ali', last_name='', username=None, phone=None))
        self.assertIn('tg://user?id=500', user.args[0])
        self.assertTrue(any(b.get('url') == 'tg://user?id=500' for row in user.args[1]['inline_keyboard'] for b in row))
        self.assertEqual(user.kwargs['chat_id'], 100)
        channel = await run(
            PeerChannel(channel_id=500),
            SimpleNamespace(id=500, title='Channel', username='channel_profile', phone=None),
        )
        self.assertNotIn('tg://user?id=500', channel.args[0])
        self.assertNotIn('https://t.me/channel_profile', channel.args[0])
        self.assertFalse(any(
            b.get('url') in {'tg://user?id=500', 'https://t.me/channel_profile'}
            for row in channel.args[1]['inline_keyboard'] for b in row
        ))

        protected_channel = await run(
            PeerChannel(channel_id=700),
            SimpleNamespace(id=700, title='Channel', username='channel_profile', phone=None),
            protected=True,
        )
        self.assertNotIn('tg://user?id=700', protected_channel.args[0])
        self.assertNotIn('https://t.me/channel_profile', protected_channel.args[0])
        self.assertFalse(any(
            b.get('url') in {'tg://user?id=700', 'https://t.me/channel_profile'}
            for row in protected_channel.args[1]['inline_keyboard'] for b in row
        ))

        event_id_fallback = await run(None, None, sender_id=801)
        self.assertTrue(any(
            button.get('url') == 'tg://user?id=801'
            for row in event_id_fallback.args[1]['inline_keyboard'] for button in row
        ))
        mismatched_channel_id = await run(
            PeerChannel(channel_id=801), None, sender_id=801
        )
        self.assertNotIn('tg://user?id=801', mismatched_channel_id.args[0])

        # The peer metadata can be non-user while Telethon resolves the
        # actual sender as a User; use that verified ID, never the channel ID.
        resolved_user = await run(
            PeerChannel(channel_id=900), User(id=501, first_name='Bekzod')
        )
        self.assertIn('tg://user?id=501', resolved_user.args[0])
        self.assertTrue(any(
            b.get('url') == 'tg://user?id=501'
            for row in resolved_user.args[1]['inline_keyboard'] for b in row
        ))
        self.assertNotIn('tg://user?id=900', resolved_user.args[0])


if __name__ == '__main__':
    unittest.main()
