"""Kechikkan guruh xabarlarini maxfiy, per-owner fayllarga qayd etish.

Faqat Telegram vaqt belgilari, ichki ishlov davomiyligi va zarur IDlar yoziladi.
Xabar matni, kalit so'zlar, yuboruvchi/telefon, sessiya yoki token yozilmaydi.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


DELAY_THRESHOLD_SECONDS = 10.0
DEFAULT_NO_UPDATES_TIMEOUT_SECONDS = 15 * 60
MIN_NO_UPDATES_TIMEOUT_SECONDS = 60
MAX_NO_UPDATES_TIMEOUT_SECONDS = 15 * 60
NO_UPDATES_TIMEOUT_ENV = "SCANNER_TELETHON_NO_UPDATES_TIMEOUT_SECONDS"
MATCH_TIMING_ENV = "SCANNER_MATCH_TIMING_ENABLED"
GROUP_TIMING_ENV = "SCANNER_GROUP_TIMING_PAIRS"
GROUP_TIMING_UNTIL_ENV = "SCANNER_GROUP_TIMING_UNTIL_UTC"
_MAX_FILE_BYTES = 256 * 1024
_BACKUP_COUNT = 2


def _utc_iso(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """Rotating JSONL fayllarini faqat servis egasiga o'qiladigan yaratadi."""

    def _open(self):
        fd = os.open(
            self.baseFilename,
            os.O_APPEND | os.O_CREAT | os.O_WRONLY,
            0o600,
        )
        os.chmod(self.baseFilename, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)


@dataclass(frozen=True)
class DelayedMessageTrace:
    owner_id: int
    chat_id: int
    message_id: int
    message_date_utc: str
    received_at_utc: str
    source_to_receive_ms: int
    received_monotonic: float


class ScanDiagnostics:
    """Har bir egaga alohida JSONL faylga kechikish bosqichlarini yozadi."""

    def __init__(
        self,
        directory: str | Path,
        *,
        threshold_seconds: float = DELAY_THRESHOLD_SECONDS,
        namespace: str = "owner",
        max_file_bytes: int = _MAX_FILE_BYTES,
        backup_count: int = _BACKUP_COUNT,
    ) -> None:
        self.directory = Path(directory)
        self.threshold_seconds = max(0.0, float(threshold_seconds))
        self.namespace = namespace
        self.max_file_bytes = max_file_bytes
        self.backup_count = backup_count
        self._loggers: dict[int, logging.Logger] = {}
        self._lock = threading.Lock()

    def _owner_logger(self, owner_id: int) -> logging.Logger:
        owner_id = int(owner_id)
        with self._lock:
            cached = self._loggers.get(owner_id)
            if cached is not None:
                return cached

            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.directory, 0o700)
            logger = logging.getLogger(f"scan_diagnostics.{self.namespace}.{owner_id}")
            logger.setLevel(logging.INFO)
            logger.propagate = False
            if not logger.handlers:
                path = self.directory / f"owner_{owner_id}.jsonl"
                handler = _PrivateRotatingFileHandler(
                    path,
                    maxBytes=self.max_file_bytes,
                    backupCount=self.backup_count,
                    encoding="utf-8",
                )
                handler.setFormatter(logging.Formatter("%(message)s"))
                logger.addHandler(handler)
            self._loggers[owner_id] = logger
            return logger

    def _write(self, owner_id: int, record: dict[str, Any]) -> None:
        try:
            payload = {
                "logged_at_utc": _utc_iso(dt.datetime.now(dt.timezone.utc)),
                "owner_id": int(owner_id),
                **record,
            }
            self._owner_logger(owner_id).info(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            )
        except Exception:
            # Diagnostika buzilsa, skanerlashni to'xtatmasin.
            logging.getLogger(__name__).warning(
                "Kechikish diagnostikasini faylga yozib bo'lmadi"
            )

    def begin_trace(
        self,
        *,
        owner_id: int,
        chat_id: int,
        message_id: int,
        message_date: dt.datetime | None,
        received_at: dt.datetime | None = None,
        received_monotonic: float | None = None,
    ) -> DelayedMessageTrace | None:
        """Faqat belgilangan chegaradan kech kelgan guruh xabarini boshlaydi."""
        if not isinstance(message_date, dt.datetime):
            return None
        received_at = received_at or dt.datetime.now(dt.timezone.utc)
        if message_date.tzinfo is None:
            message_date = message_date.replace(tzinfo=dt.timezone.utc)
        if received_at.tzinfo is None:
            received_at = received_at.replace(tzinfo=dt.timezone.utc)
        delay_ms = int(
            (received_at.astimezone(dt.timezone.utc)
             - message_date.astimezone(dt.timezone.utc)).total_seconds() * 1000
        )
        if delay_ms < self.threshold_seconds * 1000:
            return None

        trace = DelayedMessageTrace(
            owner_id=int(owner_id),
            chat_id=int(chat_id),
            message_id=int(message_id),
            message_date_utc=_utc_iso(message_date),
            received_at_utc=_utc_iso(received_at),
            source_to_receive_ms=delay_ms,
            received_monotonic=(
                time.monotonic() if received_monotonic is None else received_monotonic
            ),
        )
        self._write(owner_id, {
            "stage": "received",
            "chat_id": trace.chat_id,
            "message_id": trace.message_id,
            "message_date_utc": trace.message_date_utc,
            "received_at_utc": trace.received_at_utc,
            "source_to_receive_ms": trace.source_to_receive_ms,
        })
        return trace

    def record_evaluation(
        self,
        trace: DelayedMessageTrace | None,
        *,
        matched: bool,
        filter_duration_ms: float,
        handler_to_filter_ms: float,
    ) -> None:
        if trace is None:
            return
        self._write(trace.owner_id, {
            "stage": "evaluated",
            "chat_id": trace.chat_id,
            "message_id": trace.message_id,
            "source_to_receive_ms": trace.source_to_receive_ms,
            "handler_to_filter_ms": round(max(0.0, handler_to_filter_ms), 1),
            "filter_duration_ms": round(max(0.0, filter_duration_ms), 1),
            "matched": bool(matched),
        })

    def record_notification(
        self,
        trace: DelayedMessageTrace | None,
        *,
        success: bool,
        duration_ms: float,
    ) -> None:
        if trace is None:
            return
        self._write(trace.owner_id, {
            "stage": "notification",
            "chat_id": trace.chat_id,
            "message_id": trace.message_id,
            "source_to_receive_ms": trace.source_to_receive_ms,
            "duration_ms": round(max(0.0, duration_ms), 1),
            "success": bool(success),
        })

    def record_match_notification(
        self, owner_id: int, *, message_date, received_at, before_send_ms: float,
        send_ms: float, success: bool,
    ) -> None:
        """Ixtiyoriy: faqat yuborilayotgan alert vaqtlari, mazmun va IDlarsiz."""
        if os.getenv(MATCH_TIMING_ENV, "").strip() != "1":
            return
        source_ms = None
        if isinstance(message_date, dt.datetime):
            if message_date.tzinfo is None:
                message_date = message_date.replace(tzinfo=dt.timezone.utc)
            if received_at.tzinfo is None:
                received_at = received_at.replace(tzinfo=dt.timezone.utc)
            source_ms = round((received_at.astimezone(dt.timezone.utc) -
                               message_date.astimezone(dt.timezone.utc)).total_seconds() * 1000, 1)
        self._write(owner_id, {
            "stage": "matched_notification_timing",
            "source_to_receive_ms": source_ms,
            "before_send_ms": round(max(0.0, before_send_ms), 1),
            "send_ms": round(max(0.0, send_ms), 1),
            "success": bool(success),
        })

    def record_loop_lag(self, owner_id: int, lag_ms: float) -> None:
        """Faqat sezilarli asyncio event-loop kechikishini qayd etadi."""
        if lag_ms < 250:
            return
        self._write(owner_id, {
            "stage": "event_loop_lag",
            "lag_ms": round(max(0.0, lag_ms), 1),
        })

    def record_session_event(self, owner_id: int, *, event: str) -> None:
        if event not in {"reconnect_attempt", "reconnect_succeeded", "reconnect_failed"}:
            return
        self._write(owner_id, {"stage": "session_event", "event": event})

    def record_session_health(self, owner_id: int, *, connection: str, update_loop: str) -> None:
        """Faqat cheklangan holat kodlari; exception yoki session qiymatlari yo'q."""
        if connection not in {"connected", "disconnected", "unknown"}:
            connection = "unknown"
        if update_loop not in {"running", "stopped", "unknown"}:
            update_loop = "unknown"
        self._write(owner_id, {
            "stage": "session_health",
            "connection": connection,
            "update_loop": update_loop,
        })

    def record_channel_difference(
        self,
        owner_id: int,
        *,
        channel_id: int,
        request_pts: int | None,
        started_at: dt.datetime,
        duration_ms: float,
        response: Any = None,
        error_type: str | None = None,
    ) -> None:
        """Xabar mazmunisiz channel-difference RPC natijasini qayd etadi."""
        messages = getattr(response, "new_messages", ()) or ()
        other_updates = getattr(response, "other_updates", ()) or ()
        now = dt.datetime.now(dt.timezone.utc)
        ages_ms = []
        for message in messages:
            message_date = getattr(message, "date", None)
            if isinstance(message_date, dt.datetime):
                if message_date.tzinfo is None:
                    message_date = message_date.replace(tzinfo=dt.timezone.utc)
                ages_ms.append(int((now - message_date.astimezone(dt.timezone.utc)).total_seconds() * 1000))
        oldest_message_age_ms = max(ages_ms, default=None)
        duration_ms = max(0.0, duration_ms)

        # TooLong oddiy tez javob emas: Telethon 1.34 undagi qisman
        # xabarlarni dispatch qilmasligi mumkin. Matn/payloadni yozmaymiz.
        response_type = type(response).__name__ if response is not None else None
        is_too_long = response_type == "ChannelDifferenceTooLong"
        if not is_too_long and not error_type and duration_ms < 1000 and (oldest_message_age_ms or 0) < self.threshold_seconds * 1000:
            return

        self._write(owner_id, {
            "stage": "channel_difference",
            "channel_id": int(channel_id),
            "request_pts": request_pts,
            "started_at_utc": _utc_iso(started_at),
            "completed_at_utc": _utc_iso(now),
            "duration_ms": round(duration_ms, 1),
            "response_type": response_type,
            "new_message_count": len(messages),
            "other_update_count": len(other_updates),
            "oldest_message_age_ms": oldest_message_age_ms,
            "server_timeout_s": getattr(response, "timeout", None),
            "error_type": error_type,
        })


def parse_group_timing_pairs(value: str) -> tuple[tuple[int, int], ...]:
    """Strict allowlist: owner:negative-chat pairs, at most 10, or disabled."""
    if not value.strip():
        return ()
    pairs = []
    try:
        for item in value.split(","):
            owner, chat = item.strip().split(":")
            owner_id, chat_id = int(owner), int(chat)
            if not (0 < owner_id < 2**63 and -(2**63) < chat_id < 0):
                raise ValueError
            pair = (owner_id, chat_id)
            if pair not in pairs:
                pairs.append(pair)
        if len(pairs) > 10:
            raise ValueError
    except (ValueError, TypeError):
        logging.getLogger(__name__).warning(
            "Guruh timing ro'yxati noto'g'ri (maksimal 10 ta); diagnostika o'chirilgan"
        )
        return ()
    return tuple(pairs)


def _source_age_ms(message_date, received_at):
    if not isinstance(message_date, dt.datetime) or not isinstance(received_at, dt.datetime):
        return None
    if message_date.tzinfo is None:
        message_date = message_date.replace(tzinfo=dt.timezone.utc)
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=dt.timezone.utc)
    return round((received_at.astimezone(dt.timezone.utc) -
                  message_date.astimezone(dt.timezone.utc)).total_seconds() * 1000, 1)


class GroupTimingDiagnostics:
    """Qisqa allowlist sinovida maxfiy bo'lmagan, per-owner yo'l izlari."""

    SOURCES = {"push", "shared_push", "fallback_poll", "edit", "other"}
    FILTER_STAGES = {
        "system", "tariff", "scanner", "group", "emoji", "keywords", "ok", "other",
    }
    FILTER_REASONS = {
        "passed", "system_paused", "subscription_ineligible", "account_blocked", "scanner_paused",
        "group_not_active", "keywords_not_configured", "match_count_below_required",
        "score_below_threshold", "other_filter_stop", "other",
    }
    DISPATCH_OUTCOMES = {"queued", "skipped"}
    DISPATCH_REASONS = {
        "dispatch_queued", "share_disabled", "missing_message", "missing_message_id",
        "non_supergroup", "watcher_inactive", "client_unavailable", "access_blocked",
        "duplicate", "poll_disabled", "poll_unassigned", "other",
    }
    STOP_REASONS = {
        "late_own_push_after_shared", "hidden_edit", "unchanged_edit",
        "no_text_or_sticker", "blocked_sender", "duplicate_notification",
        "filter_error", "sender_lookup_error", "notification_build_error", "other",
    }
    BUTTON_ACTIONS = {"block_prompt", "block_confirm", "lead_feedback"}
    BUTTON_OUTCOMES = {
        "invalid_data", "forbidden_context", "confirmation_requested", "blocked",
        "already_blocked", "review_missing", "not_owner", "vote_missing",
        "already_voted", "accepted", "error",
    }

    def __init__(self, directory: str | Path, targets, duration_seconds: float = 3600):
        self.targets = frozenset((int(owner), int(chat)) for owner, chat in targets)
        self.deadline = time.monotonic() + max(0.0, min(float(duration_seconds), 7200.0))
        # Include instance identity so temporary/test writers cannot inherit a
        # handler pointing at another diagnostics directory.
        namespace = f"group_trial.{id(self):x}"
        self.writer = ScanDiagnostics(
            directory, namespace=namespace, max_file_bytes=1024 * 1024, backup_count=4,
        )
        self._monitor_state: dict[tuple[int, int], tuple[float, tuple]] = {}

    def enabled(self, owner_id: int, chat_id: int) -> bool:
        try:
            pair = (int(owner_id), int(chat_id))
        except (TypeError, ValueError, OverflowError):
            return False
        return time.monotonic() < self.deadline and pair in self.targets

    def enabled_for_owner(self, owner_id: int) -> bool:
        try:
            owner_id = int(owner_id)
        except (TypeError, ValueError, OverflowError):
            return False
        return time.monotonic() < self.deadline and any(
            owner == owner_id for owner, _chat in self.targets
        )

    def owners_for_chat(self, chat_id: int) -> tuple[int, ...]:
        try:
            chat_id = int(chat_id)
        except (TypeError, ValueError, OverflowError):
            return ()
        if time.monotonic() >= self.deadline:
            return ()
        return tuple(sorted(owner for owner, chat in self.targets if chat == chat_id))

    @staticmethod
    def _source(value) -> str:
        return value if isinstance(value, str) and value in GroupTimingDiagnostics.SOURCES else "other"

    @staticmethod
    def _message_id(value) -> int | None:
        try:
            message_id = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return message_id if message_id > 0 else None

    def message_received(self, owner_id, chat_id, message_id, message_date, received_at,
                         source):
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        self.writer._write(owner_id, {
            "stage": "group_message_received", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "source_to_receive_ms": _source_age_ms(message_date, received_at),
        })

    def dispatch(self, owner_id, chat_id, message_id, *, source, outcome, reason):
        """Push-share yoki fallback-poll tarqatish qarori; boshqa egalar yashiriladi."""
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        outcome = outcome if isinstance(outcome, str) and outcome in self.DISPATCH_OUTCOMES else "skipped"
        reason = reason if isinstance(reason, str) and reason in self.DISPATCH_REASONS else "other"
        self.writer._write(owner_id, {
            "stage": "group_dispatch", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "outcome": outcome, "reason": reason,
        })

    def stop(self, owner_id, chat_id, message_id, *, source, reason):
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        reason = reason if isinstance(reason, str) and reason in self.STOP_REASONS else "other"
        self.writer._write(owner_id, {
            "stage": "group_stop", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "reason": reason,
        })

    def evaluation(self, owner_id, chat_id, message_id, message_date, received_at,
                   filter_ms, before_filter_ms, matched, filter_stage, *,
                   source="push", stop_reason=None):
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        # Hech qachon verdict.detail, xabar matni, kalitlar yoki yuboruvchi yozilmaydi.
        stage = filter_stage if isinstance(filter_stage, str) and filter_stage in self.FILTER_STAGES else "other"
        default_reason = "passed" if matched else {
            "system": "system_paused", "tariff": "subscription_ineligible",
            "scanner": "scanner_paused", "group": "group_not_active",
            "keywords": "other_filter_stop",
        }.get(stage, "other_filter_stop")
        reason = (
            stop_reason
            if isinstance(stop_reason, str) and stop_reason in self.FILTER_REASONS
            else default_reason
        )
        self.writer._write(owner_id, {
            "stage": "group_evaluation", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "received_at_utc": _utc_iso(received_at),
            "source_to_receive_ms": _source_age_ms(message_date, received_at),
            "before_filter_ms": round(max(0.0, before_filter_ms), 1),
            "filter_ms": round(max(0.0, filter_ms), 1),
            "matched": bool(matched), "filter_stage": stage,
            "stop_reason": reason,
        })

    def notification_attempt(self, owner_id, chat_id, message_id, message_date,
                             received_at, before_send_ms, *, source):
        """Bot API so'rovi boshlanishini alohida qayd etadi (javob keyin kelishi mumkin)."""
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        self.writer._write(owner_id, {
            "stage": "group_notification_attempt", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "source_to_receive_ms": _source_age_ms(message_date, received_at),
            "before_send_ms": round(max(0.0, before_send_ms), 1),
        })

    def notification(self, owner_id, chat_id, message_id, message_date, received_at,
                     before_send_ms, send_ms, success, *, source="push", outcome=None):
        if not self.enabled(owner_id, chat_id):
            return
        message_id = self._message_id(message_id)
        if message_id is None:
            return
        outcome = (
            outcome
            if isinstance(outcome, str) and outcome in {"accepted", "failed", "error"}
            else ("accepted" if success else "failed")
        )
        self.writer._write(owner_id, {
            "stage": "group_notification", "chat_id": int(chat_id),
            "message_id": message_id, "source": self._source(source),
            "source_to_receive_ms": _source_age_ms(message_date, received_at),
            "before_send_ms": round(max(0.0, before_send_ms), 1),
            "send_ms": round(max(0.0, send_ms), 1),
            "success": bool(success), "outcome": outcome,
        })

    def monitor_snapshot(self, owner_id, chat_id, *, group_active, client_present,
                         connected, update_loop, poll_enabled, poll_supported,
                         poll_assigned, poll_assigned_to_owner, poll_worker_running,
                         poll_ready, access_blocked):
        """Group/akkaunt kuzatuv holatini o'zgarishda yoki daqiqada bir yozadi."""
        if not self.enabled(owner_id, chat_id):
            return
        update_loop = (
            update_loop
            if isinstance(update_loop, str) and update_loop in {"running", "stopped", "unknown"}
            else "unknown"
        )
        state = (
            bool(group_active), bool(client_present), bool(connected), update_loop,
            bool(poll_enabled), bool(poll_supported), bool(poll_assigned),
            bool(poll_assigned_to_owner), bool(poll_worker_running),
            bool(poll_ready), bool(access_blocked),
        )
        key = (int(owner_id), int(chat_id))
        now = time.monotonic()
        previous = self._monitor_state.get(key)
        if previous and previous[1] == state and now - previous[0] < 60:
            return
        self._monitor_state[key] = (now, state)
        self.writer._write(owner_id, {
            "stage": "group_monitor", "chat_id": int(chat_id),
            "group_active": state[0], "client_present": state[1],
            "connected": state[2], "update_loop": state[3],
            "poll_enabled": state[4], "poll_supported": state[5],
            "poll_assigned": state[6], "poll_assigned_to_owner": state[7],
            "poll_worker_running": state[8], "poll_ready": state[9],
            "access_blocked": state[10],
        })

    def button_action(self, owner_id, *, action, outcome):
        """Notificationdan kelgan tegishli callback oilalari; payload saqlanmaydi."""
        if not self.enabled_for_owner(owner_id):
            return
        if (
            not isinstance(action, str) or action not in self.BUTTON_ACTIONS
            or not isinstance(outcome, str) or outcome not in self.BUTTON_OUTCOMES
        ):
            return
        self.writer._write(owner_id, {
            "stage": "button_action", "action": action, "outcome": outcome,
        })


def group_timing_configuration() -> tuple[tuple[tuple[int, int], ...], float]:
    """Fail closed unless a valid allowlist and an expiry within 2 hours exist."""
    targets = parse_group_timing_pairs(os.getenv(GROUP_TIMING_ENV, ""))
    if not targets:
        return (), 0.0
    try:
        until = dt.datetime.fromisoformat(
            os.getenv(GROUP_TIMING_UNTIL_ENV, "").strip().replace("Z", "+00:00")
        )
        if until.tzinfo is None:
            raise ValueError
        remaining = (until.astimezone(dt.timezone.utc) - dt.datetime.now(dt.timezone.utc)).total_seconds()
        if not 0 < remaining <= 7200:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        logging.getLogger(__name__).warning(
            "Guruh timing muddati noto'g'ri yoki tugagan; diagnostika o'chirilgan"
        )
        return (), 0.0
    return targets, remaining


# Config papkasidagi diagnostics/ ichida, egasi bo'yicha alohida fayllar.
from config import BASE_DIR  # noqa: E402  (module init stays dependency-light above)

scan_diagnostics = ScanDiagnostics(BASE_DIR / "diagnostics")
_group_timing_targets, _group_timing_duration = group_timing_configuration()
group_timing = GroupTimingDiagnostics(
    BASE_DIR / "diagnostics" / "group_trials", _group_timing_targets,
    duration_seconds=_group_timing_duration,
)


def configure_telethon_no_updates_timeout() -> int:
    """Temporarily tune Telethon's shared no-updates deadline via env.

    This affects channel and account update deadlines. The 60-second floor
    avoids an overly aggressive poll loop; default behavior remains 15 minutes.
    """
    raw_value = os.getenv(NO_UPDATES_TIMEOUT_ENV, "").strip()
    if not raw_value:
        return DEFAULT_NO_UPDATES_TIMEOUT_SECONDS
    try:
        seconds = int(raw_value)
    except ValueError:
        logging.getLogger(__name__).warning(
            "%s yaroqsiz; Telethon default muddati ishlatiladi",
            NO_UPDATES_TIMEOUT_ENV,
        )
        return DEFAULT_NO_UPDATES_TIMEOUT_SECONDS
    if not MIN_NO_UPDATES_TIMEOUT_SECONDS <= seconds <= MAX_NO_UPDATES_TIMEOUT_SECONDS:
        logging.getLogger(__name__).warning(
            "%s 60..900 oralig'ida bo'lishi kerak; default ishlatiladi",
            NO_UPDATES_TIMEOUT_ENV,
        )
        return DEFAULT_NO_UPDATES_TIMEOUT_SECONDS
    try:
        from telethon._updates import messagebox
        messagebox.NO_UPDATES_TIMEOUT = seconds
    except Exception:
        logging.getLogger(__name__).exception(
            "Telethon no-updates muddati sozlanmadi; default ishlatiladi"
        )
        return DEFAULT_NO_UPDATES_TIMEOUT_SECONDS
    return seconds


def instrument_telethon_client(client, owner_id: int) -> bool:
    """Safely time GetChannelDifference RPCs for this client only.

    Uses the pinned Telethon 1.34 ``_call`` hook, but records only request
    metadata and response counts/types; never serializes update objects.
    """
    if getattr(client, "_scan_difference_timing_attached", False):
        return False
    try:
        from telethon.tl.functions.updates import GetChannelDifferenceRequest
    except Exception:
        return False

    original_call = client._call

    async def _timed_call(sender, request, ordered=False, flood_sleep_threshold=None):
        if not isinstance(request, GetChannelDifferenceRequest):
            return await original_call(
                sender,
                request,
                ordered=ordered,
                flood_sleep_threshold=flood_sleep_threshold,
            )

        started_at = dt.datetime.now(dt.timezone.utc)
        started_monotonic = time.monotonic()
        channel_id = getattr(getattr(request, "channel", None), "channel_id", 0)
        request_pts = getattr(request, "pts", None)
        try:
            response = await original_call(
                sender,
                request,
                ordered=ordered,
                flood_sleep_threshold=flood_sleep_threshold,
            )
        except Exception as exc:
            try:
                scan_diagnostics.record_channel_difference(
                    owner_id,
                    channel_id=channel_id,
                    request_pts=request_pts,
                    started_at=started_at,
                    duration_ms=(time.monotonic() - started_monotonic) * 1000,
                    error_type=type(exc).__name__,
                )
            except Exception:
                logging.getLogger(__name__).warning("Difference diagnostikasini yozib bo'lmadi")
            raise

        try:
            scan_diagnostics.record_channel_difference(
                owner_id,
                channel_id=channel_id,
                request_pts=request_pts,
                started_at=started_at,
                duration_ms=(time.monotonic() - started_monotonic) * 1000,
                response=response,
            )
        except Exception:
            logging.getLogger(__name__).warning("Difference diagnostikasini yozib bo'lmadi")
        return response

    client._call = _timed_call
    client._scan_difference_timing_attached = True
    return True
