"""Egasiga ko'rinadigan profil, tezkor fallback va akkauntlar ajratilishi."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

from telethon.errors import FloodWaitError
from telethon.tl.types import PeerUser, User
import scanner_manager as sm


class Client:
    def __init__(self, result=None):
        self.get_input_entity = AsyncMock(return_value='owner-peer')
        self.get_entity = AsyncMock(return_value=result)
    def on(self, _builder):
        def register(fn):
            self.handler = fn
            return fn
        return register


def event(sender, *, protected=True):
    return SimpleNamespace(chat_id=-10012345, is_private=False, raw_text='mashina kerak',
        out=False, id=42, message=SimpleNamespace(from_id=PeerUser(500), noforwards=protected, sticker=None),
        get_chat=AsyncMock(return_value=SimpleNamespace(title='Guruh', username='testgroup', noforwards=protected)),
        get_sender=AsyncMock(return_value=sender))


class SenderEnrichmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm._profile_lookup_next.clear()

    async def run_handler(self, client, ev):
        handler = sm._make_handler(101, client)
        verdict = SimpleNamespace(ok=True, matched=['kerak'], mode='count', required=1,
                                  score=3, threshold=3, positives={}, negatives={})
        send = AsyncMock(return_value=True)
        with patch.object(sm, 'evaluate', return_value=verdict), patch.object(sm, 'is_sender_blocked', return_value=False), \
             patch.object(sm, 'send_to_bot_api', send), patch.object(sm, 'save_lead_review', return_value=None), \
             patch.object(sm, 'increment_user_counter'), patch.object(sm, 'set_user_last_found'), patch.object(sm, 'increment_counter'):
            await handler(ev)
        return send.await_args

    async def test_protected_uses_owner_refresh_for_username_and_phone(self):
        owner_view = User(id=500, first_name='Ali', username='publicname', phone='998901234567')
        client = Client(owner_view)
        old = User(id=500, first_name='Ali', min=True)
        sent = await self.run_handler(client, event(old))
        self.assertEqual(sent.kwargs['chat_id'], 101)
        self.assertIn('https://t.me/publicname', sent.args[0])
        self.assertIn('998901234567', sent.args[0])
        self.assertNotIn('mashina kerak', sent.args[0])
        self.assertTrue(any(b.get('url') == 'https://t.me/publicname' for row in sent.args[1]['inline_keyboard'] for b in row))
        client.get_input_entity.assert_awaited_once()
        client.get_entity.assert_awaited_once_with('owner-peer')

    async def test_foreign_contact_phone_is_not_shared(self):
        client = Client(None)
        other_view = User(id=500, first_name='Private', username='publicname', phone='998901234567', contact=True)
        sent = await self.run_handler(client, sm._PolledEvent(event(other_view), polled_by=202))
        self.assertNotIn('998901234567', sent.args[0])
        self.assertNotIn('Private', sent.args[0])
        self.assertIn('https://t.me/publicname', sent.args[0])

    async def test_owner_profile_phone_used_even_with_known_username(self):
        sender = User(id=500, first_name='Ali', username='publicname', phone='998901234567')
        client = Client(None)
        sent = await self.run_handler(client, event(sender))
        self.assertIn('998901234567', sent.args[0])
        client.get_entity.assert_not_awaited()

    async def test_invalid_username_triggers_owner_refresh_for_public_profile(self):
        client = Client(User(id=500, first_name='Ali', username='publicname'))
        sent = await self.run_handler(
            client, event(User(id=500, first_name='Ali', username="Yo'q"))
        )
        self.assertIn('https://t.me/publicname', sent.args[0])
        self.assertTrue(any(
            button.get('url') == 'https://t.me/publicname'
            for row in sent.args[1]['inline_keyboard'] for button in row
        ))
        client.get_entity.assert_awaited_once_with('owner-peer')

    async def test_lookup_timeout_and_wrong_entity_keep_original_alert(self):
        client = Client(None)
        async def slow(_): await asyncio.sleep(1)
        client.get_entity.side_effect = slow
        with patch.object(sm, '_PROFILE_LOOKUP_TIMEOUT', 0.01):
            sent = await self.run_handler(client, event(User(id=500, first_name='Ali')))
        self.assertIn('Ali', sent.args[0])
        self.assertNotIn('mashina kerak', sent.args[0])
        sm._profile_lookup_next.clear()
        self.assertIsNone(await sm._owner_sender_refresh(101, Client(User(id=501, username='wrongname')), 500, None))

    async def test_flood_wait_suppresses_further_lookups(self):
        client = Client(None)
        client.get_entity.side_effect = FloodWaitError(request=None, capture=20)
        self.assertIsNone(await sm._owner_sender_refresh(101, client, 500, None))
        self.assertIsNone(await sm._owner_sender_refresh(101, client, 500, None))
        client.get_entity.assert_awaited_once()


if __name__ == '__main__': unittest.main()
