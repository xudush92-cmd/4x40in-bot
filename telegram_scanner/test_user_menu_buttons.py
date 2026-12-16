"""Foydalanuvchi menyusidagi tugmalar va admin paneli mustaqilligi."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('ADMIN_ID', '777')
os.environ.setdefault('API_ID', '1')
os.environ.setdefault('API_HASH', 'x')
os.environ.setdefault('BOT_TOKEN', '1:x')

import bot


def texts(rows):
    return [button.text for row in rows for button in row]


class UserMenuButtonsTests(unittest.TestCase):
    def test_removed_buttons_absent_for_each_user_menu_state(self):
        for connected in (False, True):
            for enabled in (False, True):
                with self.subTest(connected=connected, enabled=enabled):
                    buttons = texts(bot.user_menu_keyboard(connected, enabled))
                    for removed in (bot.BTN_COUNT, bot.BTN_HELP, bot.BTN_TEST):
                        self.assertNotIn(removed, buttons)
                    if not connected:
                        self.assertIn(bot.BTN_LOGIN, buttons)
                        self.assertIn(bot.BTN_STATS, buttons)
                    else:
                        for retained in (bot.BTN_GROUP_ADD, bot.BTN_GROUPS, bot.BTN_STATS,
                                         bot.BTN_ACCOUNT, bot.BTN_BLOCKED,
                                         bot.BTN_SCAN_PAUSE if enabled else bot.BTN_SCAN_RESUME):
                            self.assertIn(retained, buttons)

    def test_admin_panels_retain_count_and_test(self):
        self.assertIn(bot.BTN_COUNT, texts(bot.admin_panel_keyboard()))
        with patch.object(bot, 'get_user_scanner_enabled', return_value=True):
            self.assertIn(bot.BTN_TEST, texts(bot.scan_panel_keyboard(777)))


if __name__ == '__main__':
    unittest.main()
