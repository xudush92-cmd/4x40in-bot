"""Mock-based tests for Telegram group join jobs; no live calls."""
import asyncio
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from telethon.errors import FloodWaitError, InviteRequestSentError, PeerFloodError
from telethon.tl.types import Channel, ChatInvite, ChatPhotoEmpty, PhotoEmpty

import database as database_module
import group_join_manager as manager


class FakeClient:
    def __init__(self, invite_response=None):
        self.connected = True
        self.dialogs = []
        self.invite_response = invite_response
        self.calls = []
        self.get_entity = AsyncMock()

    def is_connected(self):
        return self.connected

    async def get_dialogs(self, limit=None):
        return self.dialogs

    async def __call__(self, request):
        self.calls.append(request)
        if self.invite_response is not None:
            return self.invite_response
        return SimpleNamespace()


class GroupJoinWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner_id = 99123
        self.channel = Channel(
            id=707, title="Target Group", photo=ChatPhotoEmpty(), date=None,
            megagroup=True, access_hash=55, username="target_group",
        )
        self.client = FakeClient()
        self.client.get_entity = AsyncMock(return_value=self.channel)
        self.notifier = AsyncMock()
        cooldown_patch = patch.object(manager, "_cooldown_remaining", new=AsyncMock(return_value=0))
        record_patch = patch.object(manager, "_record_cooldown", new=AsyncMock(side_effect=lambda _owner, seconds: max(1, int(seconds or 0))))
        cooldown_patch.start()
        record_patch.start()
        self.addCleanup(cooldown_patch.stop)
        self.addCleanup(record_patch.stop)
        self.job = manager.GroupJoinJob(
            owner_id=self.owner_id,
            targets=[{"kind": "username", "value": "target_group", "key": "username:target_group"}],
            add_to_monitoring=False,
            total_count=1,
        )

    async def run_job(
        self, *, members=None, join_one=None, add_to_monitoring=None,
        archive_groups=None, monitoring_slots=0, user_group_count=0,
        wait_gap=None,
    ):
        patchers = [
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_load_member_groups", new=AsyncMock(return_value=members or {})),
            patch.object(manager, "send_to_bot_api", self.notifier),
            patch.object(
                manager,
                "_wait_join_gap",
                new=wait_gap if wait_gap is not None else AsyncMock(return_value=True),
            ),
        ]
        if join_one is not None:
            patchers.append(patch.object(manager, "_join_one_target", new=join_one))
        if add_to_monitoring is not None:
            patchers.extend([
                patch.object(manager, "_add_group_to_monitoring", new=add_to_monitoring),
                patch.object(manager, "count_user_groups", return_value=user_group_count),
                patch.object(
                    manager, "_monitoring_slots_needed", return_value=monitoring_slots
                ),
            ])
        if archive_groups is not None:
            patchers.append(patch.object(manager, "_archive_groups", new=archive_groups))
        with ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            await manager._run_group_join_job(self.owner_id, self.job, self.client)

    async def test_join_adds_monitoring_when_job_requests_it(self):
        self.job.add_to_monitoring = True
        target = dict(self.job.targets[0])
        tracker = MagicMock(return_value="added")
        async def join(_client, _target, members, **_kwargs):
            members[manager.utils.get_peer_id(self.channel)] = self.channel
            return "joined", self.channel
        await self.run_job(join_one=join, add_to_monitoring=tracker)
        self.assertEqual(self.job.status, "completed")
        self.assertEqual(self.job.joined, 1)
        self.assertEqual(self.job.tracked_added, 1)
        tracker.assert_called_once_with(self.owner_id, target, self.channel)
        self.notifier.assert_awaited_once()

    async def test_join_only_does_not_write_monitoring(self):
        async def join(_client, _target, members, **_kwargs):
            members[manager.utils.get_peer_id(self.channel)] = self.channel
            return "joined", self.channel
        tracker = AsyncMock()
        await self.run_job(join_one=join, add_to_monitoring=tracker)
        self.assertEqual(self.job.joined, 1)
        tracker.assert_not_awaited()

    async def test_existing_public_username_membership_skips_rpc_and_join_delay(self):
        chat_id = manager.utils.get_peer_id(self.channel)
        wait_gap = AsyncMock(return_value=True)

        await self.run_job(
            members={chat_id: self.channel},
            wait_gap=wait_gap,
        )

        self.assertEqual(self.job.already_member, 1)
        self.assertEqual(self.job.joined, 0)
        self.client.get_entity.assert_not_awaited()
        wait_gap.assert_not_awaited()

    async def test_join_delay_is_checked_only_for_actual_new_join_requests(self):
        channel_two = Channel(
            id=708, title="Second Group", photo=ChatPhotoEmpty(), date=None,
            megagroup=True, access_hash=56, username="second_group",
        )
        self.job.targets.append({
            "kind": "username", "value": "second_group", "key": "username:second_group",
        })
        self.job.total_count = 2
        self.client.get_entity = AsyncMock(side_effect=[self.channel, channel_two])
        wait_gap = AsyncMock(return_value=True)

        await self.run_job(wait_gap=wait_gap)

        join_requests = [
            request for request in self.client.calls
            if request.__class__.__name__ == "JoinChannelRequest"
        ]
        self.assertEqual(len(join_requests), 2)
        self.assertEqual(wait_gap.await_count, 2)
        self.assertEqual(self.job.joined, 2)

    async def test_archive_happens_after_all_joins_and_monitoring_starts_after_archive(self):
        channel_two = Channel(
            id=708, title="Second Group", photo=ChatPhotoEmpty(), date=None,
            megagroup=True, access_hash=56, username="second_group",
        )
        self.job.add_to_monitoring = True
        self.job.archive_after_join = True
        self.job.targets.append({
            "kind": "username", "value": "second_group", "key": "username:second_group",
        })
        self.job.total_count = 2
        events = []

        async def join(_client, target, members, **_kwargs):
            entity = self.channel if target["value"] == "target_group" else channel_two
            members[manager.utils.get_peer_id(entity)] = entity
            events.append("join:" + target["value"])
            return "joined", entity

        async def archive(_client, entities):
            events.append("archive")
            self.assertEqual(entities, [self.channel, channel_two])

        def track(_owner, target, _entity):
            events.append("monitor:" + target["value"])
            return "added"

        await self.run_job(
            join_one=join,
            archive_groups=archive,
            add_to_monitoring=track,
        )

        self.assertEqual(events, [
            "join:target_group", "join:second_group", "archive",
            "monitor:target_group", "monitor:second_group",
        ])
        self.assertEqual(self.job.archived, 2)
        self.assertEqual(self.job.tracked_added, 2)
        self.assertEqual(self.job.status, "completed")

    async def test_partial_join_does_not_archive_or_start_monitoring(self):
        self.job.add_to_monitoring = True
        self.job.archive_after_join = True
        self.job.targets.append({
            "kind": "username", "value": "bad_target", "key": "username:bad_target",
        })
        self.job.total_count = 2

        async def join(_client, target, members, **_kwargs):
            if target["value"] == "bad_target":
                return "unsupported", None
            members[manager.utils.get_peer_id(self.channel)] = self.channel
            return "joined", self.channel

        archive = AsyncMock()
        tracker = MagicMock(return_value="added")
        await self.run_job(
            join_one=join,
            archive_groups=archive,
            add_to_monitoring=tracker,
        )

        self.assertEqual(self.job.status, "completed")
        archive.assert_not_awaited()
        tracker.assert_not_called()
        self.assertIn("kuzatuv boshlanmadi", self.job.monitoring_skip_reason.casefold())

    async def test_archive_flood_wait_stops_before_monitoring_without_retry(self):
        self.job.add_to_monitoring = True
        self.job.archive_after_join = True

        async def join(_client, _target, members, **_kwargs):
            members[manager.utils.get_peer_id(self.channel)] = self.channel
            return "joined", self.channel

        archive = AsyncMock(side_effect=FloodWaitError(request=None, capture=19))
        tracker = MagicMock(return_value="added")
        await self.run_job(
            join_one=join,
            archive_groups=archive,
            add_to_monitoring=tracker,
        )

        self.assertEqual(self.job.status, "rate_limited")
        self.assertEqual(self.job.archive_failed, 1)
        self.assertEqual(self.job.tracked_added, 0)
        archive.assert_awaited_once()
        tracker.assert_not_called()

    async def test_full_monitoring_limit_prevents_partial_monitoring_writes(self):
        self.job.add_to_monitoring = True
        self.job.archive_after_join = True

        async def join(_client, _target, members, **_kwargs):
            members[manager.utils.get_peer_id(self.channel)] = self.channel
            return "joined", self.channel

        async def archive(_client, _entities):
            return None

        tracker = MagicMock(return_value="added")
        await self.run_job(
            join_one=join,
            archive_groups=archive,
            add_to_monitoring=tracker,
            monitoring_slots=1,
            user_group_count=manager.MAX_USER_GROUPS,
        )

        self.assertEqual(self.job.status, "completed")
        self.assertEqual(self.job.archived, 1)
        self.assertEqual(self.job.tracked_added, 0)
        self.assertEqual(self.job.tracking_failed, 1)
        self.assertIn("joy yetarli emas", self.job.monitoring_skip_reason)
        tracker.assert_not_called()

    async def test_archive_request_uses_telegram_archive_folder(self):
        await manager._archive_groups(self.client, [self.channel])
        self.assertEqual(len(self.client.calls), 1)
        request = self.client.calls[0]
        self.assertEqual(request.__class__.__name__, "EditPeerFoldersRequest")
        self.assertEqual(len(request.folder_peers), 1)
        self.assertEqual(request.folder_peers[0].folder_id, 1)

    async def test_actual_join_rpc_is_sent_once_for_two_names_resolving_to_same_chat_id(self):
        self.job.targets.append({
            "kind": "username", "value": "second_name", "key": "username:second_name",
        })
        self.job.total_count = 2
        async def no_sleep(_job):
            return True
        with (
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_load_member_groups", new=AsyncMock(return_value={})),
            patch.object(manager, "_wait_join_gap", side_effect=no_sleep),
            patch.object(manager, "send_to_bot_api", self.notifier),
        ):
            await manager._run_group_join_job(self.owner_id, self.job, self.client)
        joins = [request for request in self.client.calls if request.__class__.__name__ == "JoinChannelRequest"]
        self.assertEqual(len(joins), 1)
        self.assertEqual(self.job.joined, 1)
        self.assertEqual(self.job.duplicate_chat, 1)

    async def test_flood_wait_stops_remaining_targets_without_retry(self):
        self.job.targets.append({
            "kind": "username", "value": "later_group", "key": "username:later_group",
        })
        self.job.total_count = 2
        flood = FloodWaitError(request=None, capture=37)
        join = AsyncMock(side_effect=flood)
        with (
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_load_member_groups", new=AsyncMock(return_value={})),
            patch.object(manager, "_join_one_target", new=join),
            patch.object(manager, "send_to_bot_api", self.notifier),
        ):
            await manager._run_group_join_job(self.owner_id, self.job, self.client)
        self.assertEqual(self.job.status, "rate_limited")
        self.assertEqual(self.job.flood_wait_seconds, 37)
        self.assertEqual(self.job.processed, 1)
        join.assert_awaited_once()

    async def test_peer_flood_stops_queue(self):
        flood = PeerFloodError(request=None)
        join = AsyncMock(side_effect=flood)
        with (
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_load_member_groups", new=AsyncMock(return_value={})),
            patch.object(manager, "_join_one_target", new=join),
            patch.object(manager, "send_to_bot_api", self.notifier),
        ):
            await manager._run_group_join_job(self.owner_id, self.job, self.client)
        self.assertEqual(self.job.status, "rate_limited")
        self.assertEqual(self.job.processed, 1)
        join.assert_awaited_once()

    async def test_approval_required_stops_queue(self):
        error = InviteRequestSentError(request=None)
        join = AsyncMock(side_effect=error)
        with (
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_load_member_groups", new=AsyncMock(return_value={})),
            patch.object(manager, "_join_one_target", new=join),
            patch.object(manager, "send_to_bot_api", self.notifier),
        ):
            await manager._run_group_join_job(self.owner_id, self.job, self.client)
        self.assertEqual(self.job.status, "approval_required")
        self.assertEqual(self.job.approval_required, 1)
        join.assert_awaited_once()

    async def test_invite_request_required_is_detected_before_import(self):
        invite = ChatInvite(
            title="Approval group", photo=PhotoEmpty(id=1), participants_count=2,
            color=0, request_needed=True, broadcast=False,
        )
        client = FakeClient(invite_response=invite)
        outcome, entity = await manager._join_one_target(
            client,
            {"kind": "invite", "value": "safehash", "key": "invite:safehash"},
            {},
        )
        self.assertEqual((outcome, entity), ("approval_required", None))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0].__class__.__name__, "CheckChatInviteRequest")

    async def test_pause_and_resume_controls_only_for_live_job(self):
        job = self.job
        job.status = "running"
        job.task = asyncio.create_task(asyncio.sleep(5))
        manager._jobs[self.owner_id] = job
        self.assertTrue(manager.pause_group_join_job(self.owner_id))
        self.assertFalse(job.resume_event.is_set())
        self.assertTrue(manager.resume_group_join_job(self.owner_id))
        self.assertTrue(job.resume_event.is_set())
        self.assertTrue(manager.cancel_group_join_job(self.owner_id))
        self.assertTrue(job.cancel_event.is_set())
        job.task.cancel()
        try:
            await job.task
        except asyncio.CancelledError:
            pass
        manager._jobs.pop(self.owner_id, None)

    def test_monitoring_entry_uses_numeric_chat_id_and_resolves_title(self):
        chat_id = manager.utils.get_peer_id(self.channel)
        pending_row = (77, self.owner_id, str(chat_id), None, None, 1, "pending", None)
        with (
            patch.object(manager, "get_user_groups", side_effect=[[], [pending_row]]),
            patch.object(manager, "count_user_groups", return_value=0),
            patch.object(manager, "add_user_group", return_value=(True, "")) as add,
            patch.object(manager, "resolve_user_group", return_value=True) as resolve,
            patch.object(manager, "toggle_user_group") as toggle,
        ):
            result = manager._add_group_to_monitoring(
                self.owner_id,
                {"kind": "username", "value": "target_group", "key": "username:target_group"},
                self.channel,
            )
        self.assertEqual(result, "added")
        add.assert_called_once_with(self.owner_id, str(chat_id))
        resolve.assert_called_once_with(77, chat_id, "Target Group")
        toggle.assert_called_once_with(77, self.owner_id, 1)

    def test_monitoring_limit_does_not_change_membership_request_result(self):
        with (
            patch.object(manager, "get_user_groups", return_value=[]),
            patch.object(manager, "count_user_groups", return_value=manager.MAX_USER_GROUPS),
            patch.object(manager, "add_user_group") as add,
        ):
            result = manager._add_group_to_monitoring(
                self.owner_id,
                {"kind": "username", "value": "target_group", "key": "username:target_group"},
                self.channel,
            )
        self.assertEqual(result, "limit")
        add.assert_not_called()

    async def test_job_output_never_contains_private_invite_hash(self):
        self.job.targets = [{"kind": "invite", "value": "very_secret_hash", "key": "invite:very_secret_hash"}]
        self.job.total_count = 1
        self.job.status = "running"
        self.job.current = "Yopiq taklif havolasi"
        manager._jobs[self.owner_id] = self.job
        self.assertNotIn("very_secret_hash", manager.group_join_job_text(self.owner_id))
        manager._jobs.pop(self.owner_id, None)

    async def test_start_returns_immediately_and_rejects_parallel_owner_job(self):
        release = asyncio.Event()
        async def wait_worker(owner_id, job, client):
            await release.wait()
            job.status = "completed"
            job.targets.clear()
        with (
            patch.object(manager, "_get_client", return_value=self.client),
            patch.object(manager, "_run_group_join_job", side_effect=wait_worker),
        ):
            started, error = await manager.start_group_join_job(
                self.owner_id,
                [{"kind": "username", "value": "target_group"}],
            )
            self.assertTrue(started)
            self.assertEqual(error, "")
            job = manager.get_group_join_job(self.owner_id)
            self.assertIsNotNone(job)
            await asyncio.sleep(0)
            self.assertFalse(job.task.done())
            started_again, error_again = await manager.start_group_join_job(
                self.owner_id,
                [{"kind": "username", "value": "another_group"}],
            )
            self.assertFalse(started_again)
            self.assertEqual(error_again, "already_running")
            release.set()
            await job.task
        manager._jobs.pop(self.owner_id, None)

    async def test_start_refuses_new_job_during_flood_wait(self):
        manager._flood_wait_until[self.owner_id] = manager.time.time() + 30
        try:
            started, error = await manager.start_group_join_job(
                self.owner_id,
                [{"kind": "username", "value": "target_group"}],
            )
        finally:
            manager._flood_wait_until.pop(self.owner_id, None)
        self.assertFalse(started)
        self.assertTrue(error.startswith("flood_wait:"))

    async def test_safe_target_validation_deduplicates_usernames_and_preserves_invite_case(self):
        targets = manager._safe_targets([
            {"kind": "username", "value": "Target_Group"},
            {"kind": "username", "value": "target_group"},
            {"kind": "invite", "value": "AbCd_123"},
            {"kind": "invite", "value": "abcd_123"},
        ])
        self.assertEqual(len(targets), 3)
        self.assertEqual([item["kind"] for item in targets], [
            "username", "invite", "invite",
        ])


class CooldownPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_cooldown_is_saved_and_survives_memory_clear(self):
        owner_id = 42002
        previous = manager._flood_wait_until.pop(owner_id, None)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                db_path = str(Path(tmpdir) / "cooldown-test.sqlite3")
                with patch.object(database_module, "DB_NAME", db_path):
                    database_module.init_db()
                    remaining = await manager._record_cooldown(owner_id, 90)
                    self.assertGreater(remaining, 0)
                    saved = database_module.get_setting(
                        manager._cooldown_setting_key(owner_id)
                    )
                    self.assertIsNotNone(saved)
                    manager._flood_wait_until.pop(owner_id, None)
                    persisted_remaining = await manager._cooldown_remaining(owner_id)
                    self.assertGreater(persisted_remaining, 0)
                    self.assertLessEqual(persisted_remaining, 90)
        finally:
            manager._flood_wait_until.pop(owner_id, None)
            if previous is not None:
                manager._flood_wait_until[owner_id] = previous

    async def test_cooldown_read_failure_fails_closed(self):
        owner_id = 42003
        with patch.object(manager, "get_setting", side_effect=OSError("unavailable")):
            self.assertIsNone(await manager._cooldown_remaining(owner_id))


if __name__ == "__main__":
    unittest.main()
