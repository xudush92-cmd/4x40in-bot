"""Public/private Telegram group input parsing tests."""
import unittest

from group_link_parser import parse_group_link_batch


class GroupLinkParserTests(unittest.TestCase):
    def test_extracts_links_with_wrappers_and_deduplicates_public_username(self):
        parsed = parse_group_link_batch(
            [
                "✅ 1) https://t.me/TaxiGroup,",
                "(@taxigroup)\ntelegram.me/TaxiGroup/123.",
            ]
        )
        self.assertEqual(len(parsed.targets), 1)
        self.assertEqual(parsed.targets[0].kind, "username")
        self.assertEqual(parsed.targets[0].value, "taxigroup")
        self.assertEqual(parsed.duplicates, 2)
        self.assertEqual(parsed.invalid_lines, 0)

    def test_single_mention_is_not_counted_as_its_own_duplicate(self):
        parsed = parse_group_link_batch("@single_group")
        self.assertEqual(len(parsed.targets), 1)
        self.assertEqual(parsed.duplicates, 0)
        self.assertEqual(parsed.invalid_lines, 0)

    def test_private_invite_hash_is_deduplicated_but_not_exposed(self):
        parsed = parse_group_link_batch(
            "https://t.me/+Secret_Hash-1\n(t.me/+Secret_Hash-1),\n"
            "https://t.me/joinchat/OtherHash"
        )
        self.assertEqual(len(parsed.targets), 2)
        self.assertEqual(parsed.targets[0].kind, "invite")
        self.assertEqual(parsed.duplicates, 1)
        self.assertNotIn("Secret_Hash", parsed.targets[0].display)

    def test_supports_bare_usernames_and_tg_resolve_links(self):
        parsed = parse_group_link_batch(
            "1. username_group\ntg://resolve?domain=second_group"
        )
        self.assertEqual({target.value for target in parsed.targets}, {
            "username_group", "second_group",
        })
        self.assertEqual(parsed.invalid_lines, 0)

    def test_display_names_and_non_joinable_private_message_links_are_rejected(self):
        parsed = parse_group_link_batch(
            "Gurlan toshkent Taxi 24/7\nhttps://t.me/c/123456/789\n"
            "https://t.me/share/url?url=@not_a_group"
        )
        self.assertEqual(len(parsed.targets), 0)
        self.assertEqual(parsed.invalid_lines, 3)

    def test_caps_unique_links_and_reports_overflow(self):
        parsed = parse_group_link_batch(
            "\n".join(f"@groupname{i:03d}" for i in range(105)),
            max_links=100,
        )
        self.assertEqual(len(parsed.targets), 100)
        self.assertEqual(parsed.overflow, 5)

    def test_multiple_links_on_one_line_are_found(self):
        parsed = parse_group_link_batch(
            "✅ @first_group, https://t.me/second_group; @third_group!"
        )
        self.assertEqual({target.value for target in parsed.targets}, {
            "first_group", "second_group", "third_group",
        })
        self.assertEqual(parsed.invalid_lines, 0)


if __name__ == "__main__":
    unittest.main()
