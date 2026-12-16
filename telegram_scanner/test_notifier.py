"""Bildirishnoma formatlari: sanash va vazn rejimlari."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("ADMIN_ID", "777")
os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "x")
os.environ.setdefault("BOT_TOKEN", "1:x")

from notifier import (  # noqa: E402
    build_notification_text,
    build_profile_link,
    build_protected_sender_link,
    build_protected_notification_markup,
    build_protected_notification_text,
    find_phone_numbers,
    find_text_phone,
    normalize_phone_number,
)


class TestNotificationText(unittest.TestCase):
    def _build(self, **overrides):
        values = {
            "group_title": "Test guruh",
            "sender_name": "Ali",
            "username": "@alice",
            "user_id": 123,
            "phone": "Matnda ko'rsatilmagan",
            "raw_text": "mashina kerak",
            "matched_words": ["mashina", "kerak"],
            "required_count": 2,
            "message_link": None,
        }
        values.update(overrides)
        return build_notification_text(**values)

    def test_notification_does_not_instruct_reply_to_bot(self):
        text = self._build()
        self.assertNotIn('Reply / Javob', text)
        self.assertIn('https://t.me/alice', text)

    def test_protected_notification_omits_details_by_default(self):
        text = build_protected_notification_text(
            group_title="Himoyalangan guruh",
            message_link="https://t.me/c/123456/789",
        )
        self.assertIn("HIMOYALANGAN GURUHDA MOS MATN TOPILDI", text)
        self.assertIn('href="https://t.me/c/123456/789"', text)
        self.assertNotIn("Xabar matni:", text)
        self.assertNotIn("Telefon:", text)
        self.assertNotIn("Topilgan kalitlar:", text)

    def test_protected_notification_shows_only_selected_visible_details(self):
        text = build_protected_notification_text(
            group_title="Himoyalangan guruh",
            message_link="https://t.me/c/123456/789",
            include_details=True,
            sender_name="Ali & Vali",
            username="@ali_user",
            phone_text="+998901234567",
            profile_phone="+998909553516",
            matched_words=["odam bor", "odam bor"],
        )
        self.assertIn("Ali &amp; Vali", text)
        self.assertIn('href="https://t.me/ali_user"', text)
        self.assertIn("\n<a href=\"https://t.me/ali_user\">@ali_user</a>", text)
        self.assertIn("👤 <b>Profil:</b> +998909553516", text)
        self.assertIn("💬 <b>Matn:</b> +998901234567", text)
        self.assertIn("🔑 <b>Kalit so‘zlar:</b> odam bor", text)
        detail_lines = text.splitlines()
        keyword_index = detail_lines.index("🔑 <b>Kalit so‘zlar:</b> odam bor")
        self.assertEqual(detail_lines[keyword_index + 1], "💬 <b>Matn:</b> +998901234567")
        self.assertLess(text.index("👤 <b>Profil:</b>"), text.index("🔑 <b>Kalit so‘zlar:</b>"))
        self.assertNotIn("Yuboruvchi", text)
        self.assertNotIn("Telegram ID", text)
        self.assertNotIn("Telefon:", text)
        self.assertNotIn("Topilgan kalitlar", text)
        self.assertNotIn("Ball:", text)
        self.assertNotIn("Xabar matni:", text)

    def test_protected_weight_details_escape_keywords_and_show_score(self):
        text = build_protected_notification_text(
            group_title="Guruh", message_link=None, include_details=True,
            phone_text="94 111 22 33", profile_phone="+998901234567",
            matched_words=['kerak', '<salbiy>'], match_mode='weight',
            score=3, score_threshold=2, positive_weights={'kerak': 4},
            negative_weights={'<salbiy>': -1})
        self.assertIn('Ball:</b> 3 / 2', text)
        self.assertIn('+4 kerak', text)
        self.assertIn('-1 &lt;salbiy&gt;', text)
        self.assertNotIn('<salbiy>', text)
        lines = text.splitlines()
        keyword_index = lines.index('🔑 <b>Kalit so‘zlar:</b> kerak, &lt;salbiy&gt;')
        self.assertEqual(lines[keyword_index + 1], '💬 <b>Matn:</b> +998941112233')
        self.assertEqual(lines[keyword_index + 2], '')
        self.assertLess(text.index('👤 <b>Profil:</b>'), text.index('🔑 <b>Kalit so‘zlar:</b>'))
        self.assertNotIn('Xabar matni:</b>', text)

    def test_protected_count_condition_and_unknown_protection(self):
        args = dict(group_title='Guruh', message_link=None, include_details=True,
                    matched_words=['kerak'], match_mode='count', required_count=2)
        text = build_protected_notification_text(**args)
        self.assertIn('Shart:</b> kamida 2 ta', text)
        hidden = build_protected_notification_text(**args, protected=False)
        self.assertNotIn('Shart:', hidden)
        self.assertNotIn('kerak', hidden)

    def test_protected_details_are_suppressed_if_protection_is_not_confirmed(self):
        text = build_protected_notification_text(
            group_title="Guruh",
            message_link=None,
            protected=False,
            include_details=True,
            sender_name="Ali",
            username="@ali_user",
            phone="+998901234567",
            matched_words=["odam bor"],
        )
        self.assertNotIn("Ali", text)
        self.assertNotIn("odam bor", text)
        self.assertNotIn("+998901234567", text)

    def test_protected_markup_has_public_profile_and_source_links(self):
        markup = build_protected_notification_markup(
            "https://t.me/c/123456/789", "@ali_user"
        )
        buttons = markup["inline_keyboard"]
        self.assertEqual(len(buttons), 2)
        self.assertEqual(buttons[0][0]["url"], "https://t.me/ali_user")
        self.assertEqual(buttons[0][0]["text"], "👤 Profilni ochish")
        self.assertEqual(buttons[1][0]["url"], "https://t.me/c/123456/789")
        self.assertTrue(all("callback_data" not in row[0] for row in buttons))
        self.assertIsNone(build_protected_notification_markup(None))

    def test_protected_profile_falls_back_to_user_id_when_no_username(self):
        text = build_protected_notification_text(
            group_title="Himoyalangan guruh",
            message_link=None,
            include_details=True,
            sender_name="Ali",
            user_id=123456789,
        )
        self.assertNotIn("Telegram ID", text)
        self.assertNotIn("<code>123456789</code>", text)
        self.assertIn('href="tg://user?id=123456789"', text)
        self.assertEqual(
            build_protected_sender_link(None, 123456789),
            "tg://user?id=123456789",
        )
        markup = build_protected_notification_markup(None, user_id=123456789)
        self.assertEqual(
            markup["inline_keyboard"][0][0]["url"], "tg://user?id=123456789"
        )
        self.assertIsNone(build_protected_sender_link(None, -1))

    def test_protected_fallback_heading_is_not_misleading(self):
        text = build_protected_notification_text(
            group_title="Guruh",
            message_link=None,
            protected=False,
        )
        self.assertIn("GURUHDA MOS MATN TOPILDI", text)
        self.assertNotIn("HIMOYALANGAN GURUHDA", text)
        self.assertIn("Guruhni ochib", text)

    def test_profile_link_prefers_public_username_https(self):
        text = self._build()
        self.assertIn('href="https://t.me/alice"', text)
        self.assertNotIn("tg://user?id=", text)
        self.assertEqual(build_profile_link("@ali_123"), "https://t.me/ali_123")

    def test_missing_username_uses_verified_user_id(self):
        text = self._build(username="Yo'q", profile_user_id=123)
        self.assertIn('href="tg://user?id=123"', text)
        self.assertIn('>Ali</a>', text)
        self.assertIsNone(build_profile_link("Yo'q"))

    def test_unverified_id_does_not_emit_user_link_or_id_label(self):
        text = self._build(username="Yo'q", user_id=123)
        self.assertNotIn("tg://user?id=", text)
        self.assertNotIn("Telegram ID", text)
        self.assertIn("👤 Ali", text)
        self.assertNotIn("tg://user?id=", self._build(username="Yo'q", profile_user_id=-1))

    def test_username_preferred_over_verified_id(self):
        text = self._build(profile_user_id=123)
        self.assertIn('href="https://t.me/alice"', text)
        self.assertNotIn('tg://user?id=', text)

    def test_normal_notification_separates_sections_and_shortens_keywords(self):
        text = self._build(
            raw_text='asl & matn',
            phone_text='94 111 22 33',
            profile_phone='+998901234567',
        )
        self.assertIn('🔑 <b>Kalit so‘zlar:</b> mashina, kerak', text)
        self.assertNotIn('Topilgan kalitlar', text)
        self.assertNotIn('Yuboruvchi', text)
        self.assertNotIn('Telegram ID', text)
        self.assertNotIn('Telefon:', text)
        self.assertIn(
            '👤 Ali\n<a href="https://t.me/alice">@alice</a>',
            text,
        )
        self.assertIn('👤 <b>Profil:</b> +998901234567', text)
        self.assertIn('asl &amp; matn', text)
        lines = text.splitlines()
        keyword_index = lines.index('🔑 <b>Kalit so‘zlar:</b> mashina, kerak')
        self.assertEqual(lines[keyword_index + 1], '💬 <b>Matn:</b> +998941112233')
        self.assertEqual(lines[keyword_index + 2], '')
        self.assertIn('🔔 <b>Shart:</b> kamida 2 ta — bajarildi', lines[keyword_index + 3])

    def test_uzbek_phone_formats_normalize_to_dial_ready_form(self):
        for value in (
            "94 111 22 33",
            "+998 94 111 22 33",
            "998 (94) 111-22-33",
            "8 94.111.22.33",
            "(+998) 94 111-22-33",
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_phone_number(value), "+998941112233")
        self.assertEqual(find_text_phone("Aloqa: 94 111 22 33"), "+998941112233")
        self.assertEqual(find_text_phone("Aloqa: 8941112233"), "+998941112233")
        self.assertEqual(normalize_phone_number("+8 123 456 789"), "+8123456789")

    def test_text_and_visible_profile_phones_are_extracted_independently(self):
        text_phone, profile_phone = find_phone_numbers(
            "Aloqa: 94 111 22 33",
            SimpleNamespace(phone="998 90 123 45 67"),
        )
        self.assertEqual(text_phone, "+998941112233")
        self.assertEqual(profile_phone, "+998901234567")

    def test_distinct_phone_sources_are_both_shown_and_equal_values_are_deduped(self):
        text = self._build(
            phone=None,
            phone_text="94 111 22 33",
            profile_phone="+998 90 123 45 67",
        )
        self.assertIn("💬 <b>Matn:</b> +998941112233", text)
        self.assertIn("👤 <b>Profil:</b> +998901234567", text)
        self.assertNotIn("Telefon:", text)

        same = self._build(
            phone=None,
            phone_text="94 111 22 33",
            profile_phone="+998941112233",
        )
        self.assertEqual(same.count("<b>Matn:</b>"), 1)
        self.assertNotIn("<b>Profil:</b>", same)

    def test_phone_rows_are_omitted_when_no_number_exists(self):
        text = self._build(phone=None, phone_text=None, profile_phone=None)
        self.assertNotIn("<b>Matn:</b>", text)
        self.assertNotIn("<b>Profil:</b>", text)
        self.assertNotIn("Telefon:", text)

    def test_count_mode_shows_count_requirement(self):
        text = self._build(match_mode="count", required_count=2)
        self.assertIn("kamida 2 ta — bajarildi", text)
        self.assertNotIn("⚖️ <b>Ball:</b>", text)

    def test_weight_mode_shows_score_not_zero_count(self):
        text = self._build(
            match_mode="weight",
            required_count=0,
            score=4.25,
            score_threshold=2.0,
            positive_weights={"mashina": 1.0, "kerak": 3.25},
        )
        self.assertIn("⚖️ <b>Ball:</b> 4.25 / 2 — o'tdi", text)
        self.assertIn("🔎 <b>Mosgan vaznlar:</b> +1 mashina, +3.25 kerak", text)
        self.assertNotIn("kamida 0 ta", text)

    def test_weight_mode_lists_negative_signals_and_escapes(self):
        text = self._build(
            match_mode="weight",
            score=0.0,
            score_threshold=2.0,
            positive_weights={"<kerak>": 2.0},
            negative_weights={"kerak emas": -3.0},
        )
        self.assertIn("+2 &lt;kerak&gt;", text)
        self.assertIn("-3 kerak emas", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
