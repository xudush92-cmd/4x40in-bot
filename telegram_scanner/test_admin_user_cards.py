"""Admin kartochkasi va foydalanuvchi guruhlarini uzunlik chegarasida ko'rsatish."""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

import bot


def user_row(uid=123456, **overrides):
    values = [uid, 'Ali', 'ali', 0, int(time.time()) + 86400, int(time.time()),
              'Ali Valiyev', '+998901234567', 'encrypted', '', 0, 'ok', '', 0, 1]
    for index, value in overrides.items():
        values[int(index)] = value
    return tuple(values)


def group_row(index, owner=123456, *, status='ok', active=1,
              title=None, error='', chat_id=None, input_value=None):
    return (index, owner, input_value or f'-100{index}',
            chat_id if chat_id is not None else -1000000000000 - index,
            title if title is not None else f'Guruh {index}', active, status, error)


class AdminUserCardTests(unittest.IsolatedAsyncioTestCase):
    def _card(self, row, groups):
        patches = [
            patch.object(bot, 'get_user_groups', return_value=groups),
            patch.object(bot, 'get_keywords', return_value=['kalit']),
            patch.object(bot, 'get_user_match_count', return_value=1),
            patch.object(bot, 'get_match_mode', return_value='weight'),
            patch.object(bot, 'get_user_score_threshold', return_value=3.0),
            patch.object(bot, 'get_setting', return_value='1'),
            patch.object(bot, 'get_user_counter', return_value=7),
            patch.object(bot, 'get_keywords_weighted', return_value=[('kalit', 3.0, 0)]),
            patch('scanner_manager.is_client_online', return_value=True),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8]:
            return bot._admin_user_card_text(row)

    def test_card_stays_under_telegram_limit_with_200_groups_and_untrusted_fields(self):
        groups = [group_row(i, title=('&<>😀' * 100), status='error',
                            error=('secret-invite-' * 100),
                            input_value='https://t.me/+private-invite')
                  for i in range(1, 201)]
        row = user_row(
            **{'6': '&<>' * 10000, '7': '&<>' * 10000,
               '2': '&<>' * 1000, '11': '&<>' * 1000}
        )
        text = self._card(row, groups)
        self.assertLess(len(text.encode('utf-16-le')) // 2, 4096)
        self.assertIn('Guruhlari: 200 ta', text)
        self.assertIn('pastdagi «👥 Guruhlar» tugmasidan', text)
        self.assertNotIn('Guruh 1', text)
        self.assertNotIn('private-invite', text)
        self.assertNotIn('secret-invite', text)

    def test_group_page_paginates_all_names_and_hides_private_input_values(self):
        groups = [group_row(i, title=f'Yopiq guruh {i}',
                            input_value='https://t.me/+private-invite')
                  for i in range(1, 201)]
        row = user_row()
        with patch.object(bot, 'get_user_full', return_value=row), \
             patch.object(bot, 'get_user_groups', return_value=groups):
            first, first_kb = bot._admin_user_groups_page(123456, 0)
            second, _ = bot._admin_user_groups_page(123456, 1)
            final, _ = bot._admin_user_groups_page(123456, 999)
        self.assertIn('Yopiq guruh 1', first)
        self.assertIn('Yopiq guruh 6', first)
        self.assertNotIn('Yopiq guruh 7', first)
        self.assertIn('Yopiq guruh 7', second)
        self.assertIn('Yopiq guruh 200', final)
        self.assertIn('Sahifa: 34/34', final)
        self.assertNotIn('private-invite', first)
        self.assertLess(len(first.encode('utf-16-le')) // 2, 4096)
        callbacks = [button.callback_data for line in first_kb.inline_keyboard for button in line]
        self.assertIn('ugroups:123456:1', callbacks)
        self.assertIn('ucard:123456', callbacks)
        self.assertIn('uback', callbacks)

    def test_group_page_escapes_names_errors_and_shows_statuses(self):
        groups = [
            group_row(1, title='<Maxfiy & guruh>', status='ok', active=1),
            group_row(2, title='Kutilayotgan', status='pending'),
            group_row(3, title='A’zolik yo‘q', status='left'),
            group_row(4, title='Takror', status='duplicate'),
            group_row(5, title='Xato', status='error', error='<bad & error>'),
            group_row(6, title='', input_value='@public_group'),
        ]
        with patch.object(bot, 'get_user_full', return_value=user_row()), \
             patch.object(bot, 'get_user_groups', return_value=groups):
            text, _ = bot._admin_user_groups_page(123456, 0)
        self.assertIn('&lt;Maxfiy &amp; guruh&gt;', text)
        self.assertIn('Ulangan va kuzatuvda', text)
        self.assertIn('Tekshiruvda', text)
        self.assertIn("A'zolik yo'q", text)
        self.assertIn('Takror yozuv', text)
        self.assertIn('&lt;bad &amp; error&gt;', text)
        self.assertIn('@public_group', text)

    def test_group_page_stays_under_limit_with_maximum_fields(self):
        groups = [group_row(i, title='&' * 48, status='error',
                            error='<' * 48) for i in range(1, 7)]
        with patch.object(bot, 'get_user_full', return_value=user_row()), \
             patch.object(bot, 'get_user_groups', return_value=groups):
            text, _ = bot._admin_user_groups_page(123456, 0)
        self.assertLess(len(text.encode('utf-16-le')) // 2, 4096)

    def test_user_card_keyboard_has_group_list_entry(self):
        callbacks = [button.callback_data for line in bot._user_keyboard(123456, 0).inline_keyboard
                     for button in line]
        self.assertIn('ugroups:123456:0', callbacks)

    async def test_open_card_acknowledges_callback_before_editing(self):
        operations = []
        async def answer(*args, **kwargs):
            operations.append('answer')
        async def edit(*args, **kwargs):
            operations.append('edit')
        callback = SimpleNamespace(
            data='ucard:123456', answer=AsyncMock(side_effect=answer),
            message=SimpleNamespace(edit_text=AsyncMock(side_effect=edit),
                                    answer=AsyncMock()),
        )
        with patch.object(bot, 'get_user_full', return_value=user_row()), \
             patch.object(bot, '_admin_user_card_text', return_value='short card'), \
             patch.object(bot, '_user_keyboard', return_value='markup'):
            await bot.open_user_card(callback)
        self.assertEqual(operations, ['answer', 'edit'])

    async def test_admin_group_page_acknowledges_before_edit(self):
        operations = []
        async def answer(*args, **kwargs):
            operations.append('answer')
        async def edit(*args, **kwargs):
            operations.append('edit')
        callback = SimpleNamespace(
            data='ugroups:123456:0', answer=AsyncMock(side_effect=answer),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        with patch.object(bot, 'get_user_full', return_value=user_row()), \
             patch.object(bot, 'get_user_groups', return_value=[]), \
             patch.object(bot, '_edit_quietly', side_effect=edit):
            await bot.admin_user_groups_page_callback(callback)
        self.assertEqual(operations, ['answer', 'edit'])


if __name__ == '__main__':
    unittest.main()
