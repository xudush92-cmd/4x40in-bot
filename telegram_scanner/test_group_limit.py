"""Per-user group cap and slot reuse tests."""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("ADMIN_ID", "777")
os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "x")
os.environ.setdefault("BOT_TOKEN", "1:x")

import database as db


class UserGroupLimitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(
            db, "DB_NAME", os.path.join(self.tmp.name, "groups.db")
        )
        self.db_patch.start()
        db.init_db()
        self.owner = 61001

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_200_group_cap_is_per_user_and_deletion_frees_a_slot(self):
        for index in range(200):
            added, error = db.add_user_group(self.owner, f"@limit-test-{index}")
            self.assertTrue(added, error)

        self.assertEqual(db.count_user_groups(self.owner), 200)
        added, error = db.add_user_group(self.owner, "@limit-test-over-cap")
        self.assertFalse(added)
        self.assertIn("200", error)

        # The cap is per owner, not global across the bot.
        added, error = db.add_user_group(self.owner + 1, "@other-owner-group")
        self.assertTrue(added, error)
        self.assertEqual(db.count_user_groups(self.owner + 1), 1)

        # Removing a monitored row immediately makes one slot available again.
        group_id = db.get_user_groups(self.owner)[0][0]
        self.assertEqual(db.delete_user_group_all(group_id, self.owner), 1)
        self.assertEqual(db.count_user_groups(self.owner), 199)
        added, error = db.add_user_group(self.owner, "@limit-test-after-delete")
        self.assertTrue(added, error)
        self.assertEqual(db.count_user_groups(self.owner), 200)

    async def test_confirmed_membership_loss_removes_group_and_frees_slot(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import scanner_manager

        chat_id = -10061001002
        for owner, input_value in (
            (self.owner, "@group-left-test"),
            (self.owner, str(chat_id)),  # same chat through a second alias
            (self.owner + 1, "@other-owner-left-test"),
        ):
            added, error = db.add_user_group(owner, input_value)
            self.assertTrue(added, error)
            group_id = db.get_user_groups(owner)[-1][0]
            self.assertTrue(db.resolve_user_group(group_id, chat_id, "Test group"))

        self.assertEqual(db.count_user_groups(self.owner), 2)
        self.assertEqual(db.count_user_groups(self.owner + 1), 1)
        client = SimpleNamespace(get_dialogs=AsyncMock(return_value=[]))
        with patch.object(
            scanner_manager, "send_to_bot_api", new_callable=AsyncMock
        ) as send:
            self.assertTrue(
                await scanner_manager._audit_owner_group_membership(self.owner, client)
            )

        self.assertEqual(db.count_user_groups(self.owner), 0)
        self.assertEqual(db.count_user_groups(self.owner + 1), 1)
        self.assertEqual(db.get_user_groups(self.owner + 1)[0][6], "ok")
        send.assert_awaited_once()
        self.assertIn("limitdagi joy", send.await_args.args[0].lower())


if __name__ == "__main__":
    unittest.main()
