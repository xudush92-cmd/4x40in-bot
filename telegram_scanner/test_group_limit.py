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


class UserGroupLimitTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
