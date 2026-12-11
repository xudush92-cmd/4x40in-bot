"""Isolated, background Telegram group join queue.

The normal scanner continues to use its existing Telegram clients and update
handlers. This module only joins, archives, and optionally monitors groups after
the user submits links following a clear notice. Telegram restrictions stop the
job without retries. Private invite hashes stay in memory, are never logged or
echoed, and are discarded when a job ends.
"""
from __future__ import annotations

import asyncio
import html
import logging
import secrets
import time
from dataclasses import dataclass, field

from telethon import utils
from telethon.errors import (
    AuthKeyError,
    AuthKeyNotFound,
    FloodWaitError,
    InviteRequestSentError,
    PeerFloodError,
    UnauthorizedError,
    UserAlreadyParticipantError,
)
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.folders import EditPeerFoldersRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import (
    Channel,
    ChannelForbidden,
    Chat,
    ChatForbidden,
    ChatInvite,
    ChatInviteAlready,
    InputFolderPeer,
)

from database import (
    MAX_USER_GROUPS,
    add_user_group,
    count_user_groups,
    delete_user_group,
    get_setting,
    get_user_groups,
    resolve_user_group,
    set_setting,
    toggle_user_group,
)
from group_link_parser import MAX_GROUP_JOIN_LINKS, parse_group_link_batch
from notifier import send_to_bot_api

logger = logging.getLogger(__name__)

MAX_JOIN_TARGETS = MAX_GROUP_JOIN_LINKS
JOIN_RPC_TIMEOUT_SECONDS = 30
# Conservative spacing applies between actual membership-join RPCs, not to
# groups already present in the account. Telegram may still impose a longer wait;
# FloodWait/PeerFlood stops the job and is never bypassed or auto-retried.
JOIN_GAP_SECONDS = 60

_jobs: dict[int, "GroupJoinJob"] = {}
_flood_wait_until: dict[int, float] = {}


@dataclass
class GroupJoinJob:
    owner_id: int
    targets: list[dict[str, str]]
    add_to_monitoring: bool
    total_count: int
    archive_after_join: bool = False
    job_id: str = field(default_factory=lambda: secrets.token_urlsafe(5))
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    resume_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    last_join_request_at: float | None = None
    status: str = "queued"
    processed: int = 0
    joined: int = 0
    already_member: int = 0
    duplicate_chat: int = 0
    archived: int = 0
    archive_failed: int = 0
    tracked_added: int = 0
    tracked_existing: int = 0
    tracking_failed: int = 0
    monitoring_skip_reason: str = ""
    approval_required: int = 0
    skipped: int = 0
    failed: int = 0
    joined_untracked: int = 0
    current: str = ""
    last_error: str = ""
    stop_reason: str = ""
    flood_wait_seconds: int = 0

    def __post_init__(self) -> None:
        self.resume_event.set()

    @property
    def active(self) -> bool:
        return self.status in {"queued", "running", "pausing", "paused", "stopping"}


def _get_client(owner_id: int):
    # Late import avoids coupling bot startup to scanner module initialization.
    try:
        import scanner_manager

        return scanner_manager.get_user_client(owner_id)
    except Exception:
        return None


def _client_connected(client) -> bool:
    try:
        return bool(client and client.is_connected())
    except Exception:
        return False


def _owner_job_busy(owner_id: int) -> bool:
    job = _jobs.get(owner_id)
    return bool(job and (job.active or (job.task is not None and not job.task.done())))


def _is_session_error(exc: Exception) -> bool:
    return isinstance(exc, (UnauthorizedError, AuthKeyError, AuthKeyNotFound)) or (
        type(exc).__name__ in {
            "SessionRevokedError", "SessionExpiredError", "AuthKeyUnregisteredError",
            "AuthKeyInvalidError", "AuthKeyDuplicatedError", "UserDeactivatedError",
            "UserDeactivatedBanError", "PhoneNumberBannedError",
        }
    )


def _cooldown_setting_key(owner_id: int) -> str:
    return f"group_join_cooldown_until:{int(owner_id)}"


async def _cooldown_remaining(owner_id: int) -> int | None:
    memory_until = _flood_wait_until.get(owner_id, 0.0)
    try:
        saved = await asyncio.to_thread(get_setting, _cooldown_setting_key(owner_id))
        stored_until = float(saved or 0)
    except Exception:
        remaining = memory_until - time.time()
        if remaining > 0:
            return int(remaining + 0.999)
        return None
    remaining = max(memory_until, stored_until) - time.time()
    if remaining <= 0:
        _flood_wait_until.pop(owner_id, None)
        return 0
    return int(remaining + 0.999)


async def _record_cooldown(owner_id: int, seconds: int) -> int:
    seconds = max(1, int(seconds or 0))
    until = time.time() + seconds
    _flood_wait_until[owner_id] = max(_flood_wait_until.get(owner_id, 0.0), until)
    try:
        await asyncio.to_thread(
            set_setting, _cooldown_setting_key(owner_id), str(_flood_wait_until[owner_id])
        )
    except Exception as exc:
        logger.warning("FloodWait saqlanmadi owner=%s type=%s", owner_id, type(exc).__name__)
    return max(0, int(_flood_wait_until[owner_id] - time.time() + 0.999))


def _safe_targets(targets) -> list[dict[str, str]] | None:
    if not isinstance(targets, (list, tuple)) or not targets or len(targets) > MAX_JOIN_TARGETS:
        return None
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in targets:
        if not isinstance(item, dict):
            return None
        kind = str(item.get("kind", ""))
        value = str(item.get("value", ""))
        if kind == "username":
            parsed = parse_group_link_batch("@" + value, max_links=1)
        elif kind == "invite":
            parsed = parse_group_link_batch("https://t.me/+" + value, max_links=1)
        else:
            return None
        if not parsed.targets:
            return None
        target = parsed.targets[0]
        if target.kind != kind:
            return None
        if target.key in seen:
            continue
        seen.add(target.key)
        cleaned.append(target.as_state())
    return cleaned or None


async def start_group_join_job(
    owner_id: int,
    targets,
    *,
    add_to_monitoring: bool = False,
    archive_after_join: bool = False,
) -> tuple[bool, str]:
    """Create a background job. This function makes no Telegram request."""
    safe = _safe_targets(targets)
    if safe is None:
        return False, "invalid_targets"
    memory_remaining = _flood_wait_until.get(owner_id, 0.0) - time.time()
    if memory_remaining > 0:
        return False, f"flood_wait:{int(memory_remaining + 0.999)}"
    persisted_remaining = await _cooldown_remaining(owner_id)
    if persisted_remaining is None:
        return False, "cooldown_unavailable"
    if persisted_remaining:
        return False, f"flood_wait:{persisted_remaining}"
    client = _get_client(owner_id)
    if not _client_connected(client):
        return False, "session_offline"
    if _owner_job_busy(owner_id):
        return False, "already_running"
    job = GroupJoinJob(
        owner_id=owner_id,
        targets=safe,
        add_to_monitoring=bool(add_to_monitoring),
        total_count=len(safe),
        archive_after_join=bool(archive_after_join),
    )
    _jobs[owner_id] = job
    job.task = asyncio.create_task(_run_group_join_job(owner_id, job, client))
    return True, ""


def get_group_join_job(owner_id: int) -> GroupJoinJob | None:
    return _jobs.get(owner_id)


def get_group_join_job_status(owner_id: int) -> dict | None:
    job = _jobs.get(owner_id)
    if job is None:
        return None
    return {
        "status": job.status,
        "total": job.total_count,
        "processed": job.processed,
        "joined": job.joined,
        "already_member": job.already_member,
        "duplicate_chat": job.duplicate_chat,
        "archived": job.archived,
        "archive_failed": job.archive_failed,
        "tracked_added": job.tracked_added,
        "tracked_existing": job.tracked_existing,
        "tracking_failed": job.tracking_failed,
        "monitoring_skip_reason": job.monitoring_skip_reason,
        "approval_required": job.approval_required,
        "skipped": job.skipped,
        "failed": job.failed,
        "joined_untracked": job.joined_untracked,
        "current": job.current,
        "last_error": job.last_error,
        "stop_reason": job.stop_reason,
        "flood_wait_seconds": job.flood_wait_seconds,
        "add_to_monitoring": job.add_to_monitoring,
        "archive_after_join": job.archive_after_join,
    }


def pause_group_join_job(owner_id: int) -> bool:
    job = _jobs.get(owner_id)
    if not job or job.status not in {"queued", "running", "pausing"}:
        return False
    job.resume_event.clear()
    job.status = "pausing" if job.current else "paused"
    return True


def resume_group_join_job(owner_id: int) -> bool:
    job = _jobs.get(owner_id)
    if not job or job.status not in {"pausing", "paused"}:
        return False
    job.resume_event.set()
    job.status = "running"
    return True


def cancel_group_join_job(owner_id: int) -> bool:
    job = _jobs.get(owner_id)
    if not job or not job.active:
        return False
    job.status = "stopping"
    job.cancel_event.set()
    job.resume_event.set()
    return True


def group_join_job_text(owner_id: int) -> str:
    job = _jobs.get(owner_id)
    if job is None:
        return "Hozircha guruhlarga qo'shilish jarayoni yo'q."
    statuses = {
        "queued": "Navbatda",
        "running": "Bajarilmoqda",
        "pausing": "Joriy so'rov tugagach pauza qilinadi",
        "paused": "Pauzada",
        "stopping": "To'xtatilmoqda",
        "completed": "Tugadi",
        "cancelled": "Bekor qilindi",
        "rate_limited": "Telegram cheklovi sababli to'xtadi",
        "session_error": "Sessiya xatosi sababli to'xtadi",
        "account_limited": "Akkaunt limiti sababli to'xtadi",
        "approval_required": "Guruh tasdig'i kutilmoqda",
        "stopped_error": "Xavfsizlik uchun to'xtatildi",
    }
    text = (
        "🔗 <b>Guruhga qo'shilish</b>\n\n"
        f"Holat: <b>{statuses.get(job.status, 'Noma’lum')}</b>\n"
        f"Ko'rib chiqildi: <b>{job.processed}/{job.total_count}</b>\n"
        f"Yangi a'zolik: <b>{job.joined}</b>\n"
        f"Allaqachon a'zo: <b>{job.already_member}</b>\n"
        f"Bir xil chat ID bo'yicha o'tkazildi: <b>{job.duplicate_chat}</b>\n"
    )
    if job.archive_after_join:
        text += f"Arxivga o'tkazildi: <b>{job.archived}</b>\n"
        if job.archive_failed:
            text += f"Arxivga o'tkazib bo'lmadi: <b>{job.archive_failed}</b>\n"
    text += (
        f"Kuzatuvga qo'shildi: <b>{job.tracked_added}</b>\n"
        f"Kuzatuvda oldindan bor: <b>{job.tracked_existing}</b>\n"
        f"Tasdiq kutilmoqda: <b>{job.approval_required}</b>\n"
        f"O'tkazib yuborildi: <b>{job.skipped}</b>\n"
        f"Xato: <b>{job.failed}</b>\n"
    )
    if not job.add_to_monitoring:
        text += "\nKuzatuvga qo'shish tanlanmagan; monitoring yozuvlari yaratilmagan.\n"
    elif job.active:
        text += "\nKuzatuv barcha manzillar muvaffaqiyatli bajarilgach boshlanadi.\n"
    if job.archive_after_join and job.active:
        text += "Arxivlash barcha a'zoliklar tasdiqlangandan keyin bajariladi.\n"
    if job.add_to_monitoring and job.tracking_failed:
        text += f"Kuzatuvga qo'shib bo'lmadi: <b>{job.tracking_failed}</b>\n"
    if job.add_to_monitoring and job.monitoring_skip_reason:
        text += f"\nKuzatuv boshlanmadi: {html.escape(job.monitoring_skip_reason)}\n"
    if job.joined_untracked:
        text += f"A'zo bo'lindi, chat aniqlanmadi: <b>{job.joined_untracked}</b>\n"
    if job.current and job.active:
        text += f"\nJoriy: <code>{html.escape(job.current)}</code>"
    if job.flood_wait_seconds:
        text += (
            f"\n\nTelegram {job.flood_wait_seconds} soniya kutishni talab qildi. "
            "Navbat davom ettirilmadi; avtomatik qayta urinish yo'q."
        )
    if job.last_error:
        text += f"\n\nOxirgi xabar: {html.escape(job.last_error)}"
    if job.stop_reason:
        text += f"\n\n{html.escape(job.stop_reason)}"
    return text


def group_join_job_controls(owner_id: int) -> dict:
    job = _jobs.get(owner_id)
    job_id = job.job_id if job else "none"
    rows = [[{"text": "📊 Holat", "callback_data": f"gjob:{job_id}:status"}]]
    if job and job.status in {"running", "queued", "pausing"}:
        rows.append([
            {"text": "⏸ Pauza", "callback_data": f"gjob:{job_id}:pause"},
            {"text": "✖️ Bekor qilish", "callback_data": f"gjob:{job_id}:cancel"},
        ])
    elif job and job.status == "paused":
        rows.append([
            {"text": "▶️ Davom ettirish", "callback_data": f"gjob:{job_id}:resume"},
            {"text": "✖️ Bekor qilish", "callback_data": f"gjob:{job_id}:cancel"},
        ])
    return {"inline_keyboard": rows}


def _member_username_map(members: dict[int, object]) -> dict[str, object]:
    """Index usernames already present in the account's dialog snapshot."""
    result: dict[str, object] = {}
    for entity in members.values():
        usernames = [getattr(entity, "username", None)]
        usernames.extend(
            getattr(item, "username", None)
            for item in (getattr(entity, "usernames", None) or ())
            if getattr(item, "active", True)
        )
        for username in usernames:
            normalized = str(username or "").strip().lstrip("@").casefold()
            if normalized:
                result.setdefault(normalized, entity)
    return result


async def _archive_groups(client, entities: list[object]) -> None:
    """Move the supplied dialogs to Telegram's built-in Archive folder."""
    if not entities:
        return
    folder_peers = [
        InputFolderPeer(peer=utils.get_input_peer(entity), folder_id=1)
        for entity in entities
    ]
    await asyncio.wait_for(
        client(EditPeerFoldersRequest(folder_peers=folder_peers)),
        timeout=JOIN_RPC_TIMEOUT_SECONDS,
    )


def _matching_user_group_rows(target, chat_id: int, rows) -> list[tuple]:
    target_key = str(target.get("key", ""))
    matches = []
    for row in rows:
        same = str(row[3] or "") == str(chat_id) or str(row[2]) == str(chat_id)
        if not same and row[2] and target_key:
            parsed = parse_group_link_batch(str(row[2]), max_links=1)
            same = any(item.key == target_key for item in parsed.targets)
        if same:
            matches.append(row)
    return matches


def _monitoring_slots_needed(owner_id: int, targets_by_chat: dict[int, tuple]) -> int:
    rows = get_user_groups(owner_id)
    return sum(
        not _matching_user_group_rows(target, chat_id, rows)
        for chat_id, (target, _entity) in targets_by_chat.items()
    )


async def _run_group_join_job(owner_id: int, job: GroupJoinJob, client) -> None:
    try:
        if not await _wait_for_resume(job):
            job.status = "cancelled"
            return
        job.status = "running"
        if _get_client(owner_id) is not client or not _client_connected(client):
            job.status = "session_error"
            job.stop_reason = "Ulangan akkaunt sessiyasi faol emas; havolalar bajarilmadi."
            return
        remaining = await _cooldown_remaining(owner_id)
        if remaining is None:
            job.status = "stopped_error"
            job.stop_reason = "FloodWait holatini tekshirib bo'lmadi; Telegramga so'rov yuborilmadi."
            return
        if remaining:
            job.status = "rate_limited"
            job.flood_wait_seconds = remaining
            job.stop_reason = "Oldingi Telegram FloodWait muddati hali tugamagan; yangi so'rov yuborilmadi."
            return
        try:
            members = await _load_member_groups(client)
        except FloodWaitError as exc:
            await _stop_flood_wait(job, exc, "A'zolik ro'yxatini tekshirish")
            return
        except (UnauthorizedError, AuthKeyError, AuthKeyNotFound):
            job.status = "session_error"
            job.stop_reason = "Telegram sessiyasi yaroqsiz yoki uzilgan."
            return
        except Exception as exc:
            if _is_session_error(exc):
                job.status = "session_error"
                job.stop_reason = "Telegram akkaunti faol emas yoki sessiyasi bekor qilingan."
                return
            logger.warning("Guruhlar ro'yxati xato owner=%s type=%s", owner_id, type(exc).__name__)
            job.status = "stopped_error"
            job.stop_reason = "A'zolik ro'yxatini tekshirib bo'lmadi; qo'shilish bajarilmadi."
            return

        targets_by_chat: dict[int, tuple[dict[str, str], object]] = {}
        member_usernames = _member_username_map(members)
        loop = asyncio.get_running_loop()

        async def before_join_request() -> bool:
            if not await _wait_join_gap(job):
                return False
            job.last_join_request_at = loop.time()
            return True

        for target in list(job.targets):
            if not await _wait_for_resume(job):
                job.status = "cancelled"
                break
            if _get_client(owner_id) is not client or not _client_connected(client):
                job.status = "session_error"
                job.stop_reason = "Sessiya uzildi; qolgan havolalar bajarilmadi."
                break
            job.current = (
                "@" + target["value"] if target["kind"] == "username"
                else "Yopiq taklif havolasi"
            )
            try:
                username_key = str(target.get("value", "")).strip().lstrip("@").casefold()
                known_member = (
                    member_usernames.get(username_key)
                    if target.get("kind") == "username" else None
                )
                if known_member is not None:
                    outcome, entity = "already_member", known_member
                else:
                    outcome, entity = await _join_one_target(
                        client, target, members, before_join=before_join_request
                    )
            except FloodWaitError as exc:
                job.processed += 1
                job.failed += 1
                await _stop_flood_wait(job, exc, "Telegram so'rovi")
                break
            except PeerFloodError:
                job.processed += 1
                job.failed += 1
                job.status = "rate_limited"
                job.stop_reason = "Telegram akkauntga qo'shilish cheklovi berdi; navbat to'xtadi."
                break
            except (UnauthorizedError, AuthKeyError, AuthKeyNotFound):
                job.processed += 1
                job.failed += 1
                job.status = "session_error"
                job.stop_reason = "Telegram sessiyasi yaroqsiz yoki uzilgan; navbat to'xtadi."
                break
            except InviteRequestSentError:
                job.processed += 1
                job.approval_required += 1
                job.status = "approval_required"
                job.stop_reason = "Telegram join request yubordi; qolgan havolalar bajarilmadi."
                break
            except Exception as exc:
                job.processed += 1
                if _is_session_error(exc):
                    job.failed += 1
                    job.status = "session_error"
                    job.stop_reason = "Telegram akkaunti faol emas yoki sessiyasi bekor qilingan."
                    break
                error = _safe_join_error(exc)
                if error is None:
                    job.failed += 1
                    job.status = "stopped_error"
                    job.last_error = "Kutilmagan Telegram xatosi."
                    job.stop_reason = "Xavfsizlik uchun navbat qayta urinishsiz to'xtatildi."
                    logger.warning("Join job to'xtadi owner=%s type=%s", owner_id, type(exc).__name__)
                    break
                job.failed += 1
                job.last_error = error
                if type(exc).__name__ == "ChannelsTooMuchError":
                    job.status = "account_limited"
                    job.stop_reason = "Akkaunt guruhlarga qo'shilish limitiga yetdi."
                    break
                continue

            if outcome == "cancelled":
                job.processed += 1
                job.status = "cancelled"
                job.stop_reason = "Guruhga qo'shilish so'rovidan oldin navbat bekor qilindi."
                break

            job.processed += 1
            if outcome == "approval_required":
                job.approval_required += 1
                job.status = "approval_required"
                job.stop_reason = "Guruh admini qo'shilishni tasdiqlashi kerak; navbat to'xtatildi."
                break
            if outcome == "unsupported":
                job.skipped += 1
                job.last_error = "Havola guruh emas yoki Telegram uni ochiq manzil orqali ochmadi."
                continue
            if outcome == "joined_untracked":
                job.joined += 1
                job.joined_untracked += 1
                job.last_error = "A'zo bo'lindi, lekin Telegram chat ID qaytarmadi."
                continue
            if outcome == "already_untracked":
                job.already_member += 1
                job.joined_untracked += 1
                job.last_error = "Akkaunt a'zo, lekin guruh chat ID aniqlanmadi."
                continue
            if outcome not in {"joined", "already_member"} or entity is None:
                job.skipped += 1
                continue

            try:
                chat_id = int(utils.get_peer_id(entity))
            except Exception:
                job.joined_untracked += int(outcome == "joined")
                job.skipped += int(outcome == "already_member")
                continue
            if chat_id in targets_by_chat:
                job.duplicate_chat += 1
                continue
            targets_by_chat[chat_id] = (target, entity)
            members[chat_id] = entity
            member_usernames.update(_member_username_map({chat_id: entity}))
            if outcome == "joined":
                job.joined += 1
            else:
                job.already_member += 1

        all_targets_joined = (
            job.status in {"running", "pausing", "paused"}
            and job.processed == job.total_count
            and not job.failed
            and not job.skipped
            and not job.approval_required
            and not job.joined_untracked
            and bool(targets_by_chat)
        )
        if not all_targets_joined:
            if job.archive_after_join and not job.stop_reason:
                job.stop_reason = (
                    "Barcha havolalar bo'yicha a'zolik tasdiqlanmagani uchun "
                    "guruhlar arxivlanmadi."
                )
            if job.add_to_monitoring:
                job.monitoring_skip_reason = (
                    "Barcha havolalar bo'yicha a'zolik tasdiqlanmagani uchun "
                    "kuzatuv boshlanmadi."
                )
        else:
            phase_ok = True
            if not await _wait_for_resume(job):
                job.status = "cancelled"
                job.stop_reason = "Arxivlash va kuzatuv boshlanishidan oldin navbat bekor qilindi."
                phase_ok = False

            if phase_ok and job.cancel_event.is_set():
                job.status = "cancelled"
                job.stop_reason = "Arxivlash va kuzatuv boshlanishidan oldin navbat bekor qilindi."
                phase_ok = False

            if phase_ok and job.archive_after_join:
                job.current = "Guruhlarni Telegram arxiviga o'tkazish"
                try:
                    await _archive_groups(
                        client, [entity for _target, entity in targets_by_chat.values()]
                    )
                    job.archived = len(targets_by_chat)
                except FloodWaitError as exc:
                    job.archive_failed = len(targets_by_chat)
                    await _stop_flood_wait(job, exc, "Guruhlarni arxivga o'tkazish")
                    job.monitoring_skip_reason = (
                        "Telegram kutish cheklovi sababli arxivlash tugamadi; "
                        "kuzatuv boshlanmadi."
                    )
                    phase_ok = False
                except PeerFloodError:
                    job.archive_failed = len(targets_by_chat)
                    job.status = "rate_limited"
                    job.stop_reason = (
                        "Telegram akkauntga cheklov berdi; arxivlash va navbat to'xtadi."
                    )
                    job.monitoring_skip_reason = "Telegram cheklovi sababli kuzatuv boshlanmadi."
                    phase_ok = False
                except (UnauthorizedError, AuthKeyError, AuthKeyNotFound):
                    job.archive_failed = len(targets_by_chat)
                    job.status = "session_error"
                    job.stop_reason = "Sessiya xatosi sababli guruhlarni arxivlash bajarilmadi."
                    job.monitoring_skip_reason = "Arxivlash bajarilmagani uchun kuzatuv boshlanmadi."
                    phase_ok = False
                except Exception as exc:
                    job.archive_failed = len(targets_by_chat)
                    if _is_session_error(exc):
                        job.status = "session_error"
                        job.stop_reason = "Sessiya xatosi sababli guruhlarni arxivlash bajarilmadi."
                    else:
                        job.status = "stopped_error"
                        job.stop_reason = "Guruhlarni arxivlash xatosi sababli navbat to'xtadi."
                        logger.warning(
                            "Guruh arxivlash xato owner=%s type=%s",
                            owner_id, type(exc).__name__,
                        )
                    job.monitoring_skip_reason = "Arxivlash bajarilmagani uchun kuzatuv boshlanmadi."
                    phase_ok = False

            if phase_ok and job.add_to_monitoring:
                if not await _wait_for_resume(job):
                    job.status = "cancelled"
                    job.monitoring_skip_reason = "Navbat bekor qilindi; kuzatuv yozuvlari to'liq yaratilmagan."
                    phase_ok = False
                else:
                    job.current = "Guruhlarni kuzatuvga yozish"

            if phase_ok and job.add_to_monitoring:
                try:
                    available_count = count_user_groups(owner_id)
                    slots_needed = _monitoring_slots_needed(owner_id, targets_by_chat)
                except Exception as exc:
                    logger.warning(
                        "Kuzatuv joyi tekshirilmadi owner=%s type=%s",
                        owner_id, type(exc).__name__,
                    )
                    job.tracking_failed = len(targets_by_chat)
                    job.monitoring_skip_reason = (
                        "Kuzatuv limiti tekshirilmagani uchun xavfsizlik maqsadida "
                        "birorta guruh yozilmadi."
                    )
                    phase_ok = False
                else:
                    if available_count + slots_needed > MAX_USER_GROUPS:
                        job.tracking_failed = len(targets_by_chat)
                        job.monitoring_skip_reason = (
                            f"Kuzatuv limiti ({MAX_USER_GROUPS}) uchun joy yetarli emas; "
                            "birorta guruh kuzatuvga yozilmadi."
                        )
                        phase_ok = False

            if phase_ok and job.add_to_monitoring:
                for target, entity in targets_by_chat.values():
                    await asyncio.sleep(0)
                    if not await _wait_for_resume(job):
                        job.status = "cancelled"
                        job.monitoring_skip_reason = (
                            "Navbat bekor qilindi; kuzatuv yozuvlari qisman yaratilgan bo'lishi mumkin."
                        )
                        break
                    try:
                        track_result = _add_group_to_monitoring(owner_id, target, entity)
                    except Exception as exc:
                        logger.warning(
                            "Monitoring yozuvi xato owner=%s type=%s",
                            owner_id, type(exc).__name__,
                        )
                        track_result = "error"
                    if track_result == "added":
                        job.tracked_added += 1
                    elif track_result in {"existing", "restored"}:
                        job.tracked_existing += 1
                    else:
                        job.tracking_failed += 1
                        if track_result == "limit":
                            job.last_error = f"Kuzatuv limiti ({MAX_USER_GROUPS}) to'lgan; a'zolik saqlandi."
                        else:
                            job.last_error = "A'zolik bo'ldi, lekin kuzatuv yozuvi yaratilmadi."

        if job.status == "stopping":
            job.status = "cancelled"
        elif job.status in {"running", "pausing", "paused", "queued"}:
            job.status = "completed"
    except asyncio.CancelledError:
        job.status = "cancelled"
        job.stop_reason = "Jarayon to'xtatildi."
        raise
    except Exception as exc:
        job.status = "stopped_error"
        job.stop_reason = "Ichki xato sababli navbat to'xtatildi."
        logger.warning("Join worker xato owner=%s type=%s", owner_id, type(exc).__name__)
    finally:
        job.current = ""
        # Invite hashes are access tokens. Drop all raw targets once finished.
        job.targets.clear()
        try:
            await send_to_bot_api(
                group_join_job_text(owner_id),
                reply_markup=group_join_job_controls(owner_id),
                chat_id=owner_id,
            )
        except Exception:
            logger.warning("Join job yakuniy xabari yuborilmadi owner=%s", owner_id)


async def _load_member_groups(client) -> dict[int, object]:
    dialogs = await asyncio.wait_for(
        client.get_dialogs(limit=None), timeout=JOIN_RPC_TIMEOUT_SECONDS
    )
    result = {}
    for dialog in dialogs:
        entity = getattr(dialog, "entity", None)
        if not _is_joinable_group(entity) or not _is_active_member(entity):
            continue
        try:
            result[int(utils.get_peer_id(entity))] = entity
        except Exception:
            continue
    return result


async def _join_one_target(
    client,
    target: dict[str, str],
    members: dict[int, object],
    *,
    before_join=None,
):
    if target["kind"] == "username":
        entity = await asyncio.wait_for(
            client.get_entity(target["value"]), timeout=JOIN_RPC_TIMEOUT_SECONDS
        )
        if not _is_joinable_group(entity):
            return "unsupported", None
        chat_id = int(utils.get_peer_id(entity))
        if chat_id in members:
            return "already_member", entity
        if not isinstance(entity, Channel):
            return "unsupported", None
        if before_join is not None and not await before_join():
            return "cancelled", None
        try:
            await asyncio.wait_for(
                client(JoinChannelRequest(entity)), timeout=JOIN_RPC_TIMEOUT_SECONDS
            )
        except UserAlreadyParticipantError:
            members[chat_id] = entity
            return "already_member", entity
        members[chat_id] = entity
        return "joined", entity

    if target["kind"] != "invite":
        return "unsupported", None
    invite = await asyncio.wait_for(
        client(CheckChatInviteRequest(target["value"])),
        timeout=JOIN_RPC_TIMEOUT_SECONDS,
    )
    if isinstance(invite, ChatInviteAlready):
        entity = invite.chat
        if not _is_joinable_group(entity):
            return "unsupported", None
        members[int(utils.get_peer_id(entity))] = entity
        return "already_member", entity
    if not isinstance(invite, ChatInvite) or not _invite_is_group(invite):
        return "unsupported", None
    if getattr(invite, "request_needed", False):
        return "approval_required", None

    if before_join is not None and not await before_join():
        return "cancelled", None
    previous_ids = set(members)
    try:
        joined = await asyncio.wait_for(
            client(ImportChatInviteRequest(target["value"])),
            timeout=JOIN_RPC_TIMEOUT_SECONDS,
        )
    except UserAlreadyParticipantError:
        refreshed = await _load_member_groups(client)
        invite_title = str(getattr(invite, "title", "") or "").casefold()
        matches = [item for item in refreshed.values()
                   if str(getattr(item, "title", "") or "").casefold() == invite_title]
        members.update(refreshed)
        if len(matches) == 1:
            return "already_member", matches[0]
        return "already_untracked", None
    entity = _joined_entity(joined)
    if entity is None:
        refreshed = await _load_member_groups(client)
        new_entities = [item for chat_id, item in refreshed.items() if chat_id not in previous_ids]
        invite_title = str(getattr(invite, "title", "") or "").casefold()
        same_title = [item for item in new_entities
                      if str(getattr(item, "title", "") or "").casefold() == invite_title]
        if len(same_title) == 1:
            entity = same_title[0]
        elif len(new_entities) == 1:
            entity = new_entities[0]
        members.update(refreshed)
    if entity is None or not _is_joinable_group(entity):
        return "joined_untracked", None
    members[int(utils.get_peer_id(entity))] = entity
    return "joined", entity


def _joinable_type(entity) -> bool:
    return isinstance(entity, Chat) or (
        isinstance(entity, Channel) and bool(getattr(entity, "megagroup", False))
    )


def _is_joinable_group(entity) -> bool:
    return _joinable_type(entity) and not isinstance(entity, (ChannelForbidden, ChatForbidden))


def _is_active_member(entity) -> bool:
    if not _is_joinable_group(entity):
        return False
    if getattr(entity, "left", False) or getattr(entity, "deactivated", False):
        return False
    if getattr(entity, "migrated_to", None) is not None:
        return False
    rights = getattr(entity, "banned_rights", None)
    return not (rights is not None and getattr(rights, "view_messages", False))


def _invite_is_group(invite) -> bool:
    if getattr(invite, "broadcast", False):
        return False
    if getattr(invite, "channel", False) and not getattr(invite, "megagroup", False):
        return False
    return True


def _joined_entity(updates):
    for entity in getattr(updates, "chats", ()) or ():
        if _is_joinable_group(entity):
            return entity
    return None


def _add_group_to_monitoring(owner_id: int, target: dict[str, str], entity) -> str:
    """Add after the user submits links following the auto-monitoring notice."""
    try:
        chat_id = int(utils.get_peer_id(entity))
    except Exception:
        return "error"
    title = str(getattr(entity, "title", "") or getattr(entity, "username", "") or "Guruh")

    def matching_rows():
        return _matching_user_group_rows(target, chat_id, get_user_groups(owner_id))

    def restore(rows):
        active = [row for row in rows if row[6] == "ok" and row[5]]
        if active:
            return "existing"
        if not rows:
            return None
        priority = {"left": 0, "pending": 1, "error": 2, "duplicate": 3, "ok": 4}
        row = min(rows, key=lambda item: (priority.get(item[6], 5), item[0]))
        if not resolve_user_group(row[0], chat_id, title):
            return "error"
        toggle_user_group(row[0], owner_id, 1)
        return "restored"

    existing_result = restore(matching_rows())
    if existing_result:
        return existing_result
    if count_user_groups(owner_id) >= MAX_USER_GROUPS:
        return "limit"
    added, _error = add_user_group(owner_id, str(chat_id))
    if not added:
        # A parallel handler may have inserted the same chat after our check.
        existing_result = restore(matching_rows())
        if existing_result:
            return existing_result
        return "limit" if count_user_groups(owner_id) >= MAX_USER_GROUPS else "error"
    row = next(
        (item for item in reversed(get_user_groups(owner_id)) if str(item[2]) == str(chat_id)),
        None,
    )
    if row is None or not resolve_user_group(row[0], chat_id, title):
        if row is not None:
            delete_user_group(row[0], owner_id)
        return "error"
    toggle_user_group(row[0], owner_id, 1)
    return "added"


def _safe_join_error(exc: Exception) -> str | None:
    """Fixed display strings only: exception text may contain private links."""
    return {
        "InviteHashExpiredError": "Taklif havolasi muddati tugagan.",
        "InviteHashInvalidError": "Taklif havolasi yaroqsiz yoki bekor qilingan.",
        "UsernameInvalidError": "Guruh username'i noto'g'ri.",
        "UsernameNotOccupiedError": "Guruh username'i topilmadi.",
        "ChannelPrivateError": "Guruh yopiq yoki akkauntga ruxsat yo'q.",
        "ChatAdminRequiredError": "Guruhga qo'shilish uchun qo'shimcha ruxsat kerak.",
        "UserBannedInChannelError": "Akkaunt bu guruhga qo'shila olmaydi.",
        "ChannelsTooMuchError": "Akkaunt ruxsat etilgan guruhlar soni limitiga yetdi.",
    }.get(type(exc).__name__)


async def _stop_flood_wait(job: GroupJoinJob, exc: FloodWaitError, action: str) -> None:
    job.status = "rate_limited"
    job.flood_wait_seconds = await _record_cooldown(
        job.owner_id, int(getattr(exc, "seconds", 0) or 0)
    )
    job.stop_reason = (
        f"{action} vaqtida Telegram kutishni talab qildi; navbat shu yerda to'xtadi. "
        "Avtomatik takrorlanmaydi; kutish tugamaguncha qo'lda ham qayta urinmang."
    )


async def _wait_for_resume(job: GroupJoinJob) -> bool:
    while not job.resume_event.is_set():
        if job.cancel_event.is_set():
            return False
        job.status = "paused"
        cancel_task = asyncio.create_task(job.cancel_event.wait())
        resume_task = asyncio.create_task(job.resume_event.wait())
        done, pending = await asyncio.wait(
            {cancel_task, resume_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if job.cancel_event.is_set():
            return False
    if job.status == "paused":
        job.status = "running"
    return not job.cancel_event.is_set()


async def _wait_join_gap(job: GroupJoinJob) -> bool:
    loop = asyncio.get_running_loop()
    last_request = job.last_join_request_at
    deadline = loop.time() if last_request is None else last_request + JOIN_GAP_SECONDS
    while True:
        if not await _wait_for_resume(job):
            return False
        remaining = deadline - loop.time()
        if remaining <= 0:
            return True
        try:
            await asyncio.wait_for(job.cancel_event.wait(), timeout=min(remaining, 1.0))
        except asyncio.TimeoutError:
            continue
        return False
