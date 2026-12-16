#!/usr/bin/env python3
"""Offline aggregate report for opt-in group traces; no message contents."""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


_TRACE_STAGES = {
    "group_message_received", "group_monitor", "group_dispatch", "group_stop",
    "group_evaluation", "group_notification_attempt", "group_notification",
}
_BUTTON_ACTIONS = {"block_prompt", "block_confirm", "lead_feedback"}
_BUTTON_OUTCOMES = {
    "invalid_data", "forbidden_context", "confirmation_requested", "blocked",
    "already_blocked", "review_missing", "not_owner", "vote_missing",
    "already_voted", "accepted", "error",
}
_SOURCE_CODES = {"push", "shared_push", "fallback_poll", "edit", "other"}
_FILTER_CODES = {"system", "tariff", "scanner", "group", "emoji", "keywords", "ok", "other"}
_FILTER_REASONS = {
    "passed", "system_paused", "subscription_ineligible", "account_blocked", "scanner_paused",
    "group_not_active", "keywords_not_configured", "match_count_below_required",
    "score_below_threshold", "other_filter_stop", "other",
}
_DISPATCH_OUTCOMES = {"queued", "skipped"}
_DISPATCH_REASONS = {
    "dispatch_queued", "share_disabled", "missing_message", "missing_message_id",
    "non_supergroup", "watcher_inactive", "client_unavailable", "access_blocked",
    "duplicate", "poll_disabled", "poll_unassigned", "other",
}
_STOP_REASONS = {
    "late_own_push_after_shared", "hidden_edit", "unchanged_edit",
    "no_text_or_sticker", "blocked_sender", "duplicate_notification",
    "filter_error", "sender_lookup_error", "notification_build_error", "other",
}


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    # Nearest-rank percentile.
    from math import ceil
    return values[max(0, ceil(p * len(values)) - 1)]


def _read_jsonl(path: Path):
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        continue
                    stamp = datetime.fromisoformat(
                        row["logged_at_utc"].replace("Z", "+00:00")
                    )
                    if stamp.tzinfo is None:
                        continue
                    yield row, stamp
                except (ValueError, KeyError, TypeError, AttributeError,
                        json.JSONDecodeError, OverflowError):
                    continue
    except OSError:
        return


def summarize(directory: Path, cutoff: datetime, now: datetime):
    groups = defaultdict(lambda: {
        "source": [], "pre_filter": [], "filter": [], "pre_send": [], "send": [], "total": [],
        "matched": 0, "attempts": 0, "attempt_started": 0,
        "notification_results": 0, "failed": 0, "stages": Counter(),
        "sources": Counter(), "dispatch": Counter(), "stops": Counter(),
        "monitor": None, "monitor_samples": 0, "_monitor_stamp": None,
        "_attempt_ids": set(), "_source_ids": set(),
    })
    seen_times = []
    for path in sorted(directory.glob("owner_*.jsonl*")):
        for row, stamp in _read_jsonl(path):
            if stamp < cutoff or stamp > now:
                continue
            stage = row.get("stage")
            if not isinstance(stage, str) or stage not in _TRACE_STAGES:
                continue
            try:
                key = (int(row["owner_id"]), int(row["chat_id"]))
                owner_id = key[0]
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            entry = groups[key]
            try:
                message_id = int(row.get("message_id"))
                if message_id <= 0:
                    message_id = None
            except (TypeError, ValueError, OverflowError):
                message_id = None
            source_key = (key, message_id) if message_id is not None else None

            if stage == "group_message_received":
                source_name = row.get("source", "other")
                if not isinstance(source_name, str) or source_name not in _SOURCE_CODES:
                    source_name = "other"
                entry["sources"][source_name] += 1
                source_ms = row.get("source_to_receive_ms")
                if isinstance(source_ms, (int, float)):
                    if source_key is None or source_key not in entry["_source_ids"]:
                        entry["source"].append(float(source_ms))
                        if source_key is not None:
                            entry["_source_ids"].add(source_key)
            elif stage == "group_monitor":
                monitor = {
                    name: row.get(name) if isinstance(row.get(name), bool) else None
                    for name in (
                        "group_active", "client_present", "connected", "poll_enabled",
                        "poll_supported", "poll_assigned", "poll_assigned_to_owner",
                        "poll_worker_running", "poll_ready", "access_blocked",
                    )
                }
                update_loop = row.get("update_loop")
                monitor["update_loop"] = (
                    update_loop
                    if isinstance(update_loop, str)
                    and update_loop in {"running", "stopped", "unknown"}
                    else "unknown"
                )
                if entry["_monitor_stamp"] is None or stamp >= entry["_monitor_stamp"]:
                    entry["monitor"] = monitor
                    entry["_monitor_stamp"] = stamp
                entry["monitor_samples"] += 1
            elif stage == "group_dispatch":
                source_name = row.get("source", "other")
                outcome = row.get("outcome", "other")
                reason = row.get("reason", "other")
                if not isinstance(source_name, str) or source_name not in _SOURCE_CODES:
                    source_name = "other"
                if not isinstance(outcome, str) or outcome not in _DISPATCH_OUTCOMES:
                    outcome = "other"
                if not isinstance(reason, str) or reason not in _DISPATCH_REASONS:
                    reason = "other"
                entry["dispatch"][(source_name, outcome, reason)] += 1
            elif stage == "group_stop":
                reason = row.get("reason", "other")
                if not isinstance(reason, str) or reason not in _STOP_REASONS:
                    reason = "other"
                entry["stops"][reason] += 1
            elif stage == "group_evaluation":
                source_ms = row.get("source_to_receive_ms")
                if isinstance(source_ms, (int, float)):
                    if source_key is None or source_key not in entry["_source_ids"]:
                        entry["source"].append(float(source_ms))
                        if source_key is not None:
                            entry["_source_ids"].add(source_key)
                try:
                    entry["pre_filter"].append(float(row["before_filter_ms"]))
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
                try:
                    entry["filter"].append(float(row["filter_ms"]))
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
                entry["matched"] += bool(row.get("matched"))
                filter_stage = row.get("filter_stage", "other")
                if not isinstance(filter_stage, str) or filter_stage not in _FILTER_CODES:
                    filter_stage = "other"
                entry["stages"][filter_stage] += 1
                reason = row.get("stop_reason", "passed" if row.get("matched") else "other")
                if not isinstance(reason, str) or reason not in _FILTER_REASONS:
                    reason = "other"
                if reason != "passed":
                    entry["stops"][reason] += 1
            elif stage == "group_notification_attempt":
                entry["attempt_started"] += 1
                if source_key is not None:
                    entry["_attempt_ids"].add(source_key)
                try:
                    entry["pre_send"].append(float(row["before_send_ms"]))
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
            elif stage == "group_notification":
                entry["notification_results"] += 1
                if source_key is not None:
                    entry["_attempt_ids"].add(source_key)
                try:
                    entry["send"].append(float(row["send_ms"]))
                    before_send_ms = float(row["before_send_ms"])
                    source_ms = row.get("source_to_receive_ms")
                    if isinstance(source_ms, (int, float)):
                        entry["total"].append(
                            float(source_ms) + before_send_ms + float(row["send_ms"])
                        )
                except (KeyError, TypeError, ValueError, OverflowError):
                    pass
                result = row.get("outcome")
                if (isinstance(result, str) and result in {"failed", "error"}) or not bool(row.get("success")):
                    entry["failed"] += 1
            seen_times.append(stamp)

    for entry in groups.values():
        # Count attempted messages once even though each usually has both a
        # start and result row; result-only records remain backwards-compatible.
        entry["attempts"] = max(entry["attempt_started"], len(entry["_attempt_ids"]))
        entry.pop("_attempt_ids", None)
        entry.pop("_source_ids", None)
        entry.pop("_monitor_stamp", None)
    return groups, seen_times


def summarize_button_actions(directory: Path, cutoff: datetime, now: datetime):
    """Counts only fixed action/outcome codes; never reads callback payloads."""
    actions = defaultdict(Counter)
    seen_times = []
    for path in sorted(directory.glob("owner_*.jsonl*")):
        for row, stamp in _read_jsonl(path):
            if stamp < cutoff or stamp > now or row.get("stage") != "button_action":
                continue
            action, outcome = row.get("action"), row.get("outcome")
            if (
                not isinstance(action, str) or action not in _BUTTON_ACTIONS
                or not isinstance(outcome, str) or outcome not in _BUTTON_OUTCOMES
            ):
                continue
            try:
                owner_id = int(row["owner_id"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            actions[owner_id][(action, outcome)] += 1
            seen_times.append(stamp)
    return actions, seen_times


def fmt(values):
    if not values:
        return "yo‘q"
    return (
        f"n={len(values)}, median={percentile(values, .5):.0f}, "
        f"p95={percentile(values, .95):.0f}, max={max(values):.0f} ms"
    )


def _counts(counter, *, limit=8):
    if not counter:
        return "yo‘q"
    items = sorted(counter.items(), key=lambda item: (-item[1], str(item[0])))
    def label(key):
        return "/".join(str(part) for part in key) if isinstance(key, tuple) else str(key)
    text = ", ".join(f"{label(key)}={count}" for key, count in items[:limit])
    if len(items) > limit:
        text += f", … (+{len(items) - limit} tur)"
    return text


def main():
    parser = argparse.ArgumentParser(description="Tanlangan guruhlar timing hisoboti")
    parser.add_argument("--hours", type=float, default=1)
    parser.add_argument("--show-ids", action="store_true", help="Faqat mahalliy tekshiruv uchun shaxsiy IDlarni ko‘rsatadi")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--list-owner", type=int, help="Faqat shu egasining faol guruhlarini mahalliy terminalda ko‘rsatadi")
    select.add_argument("--list-admin", action="store_true", help="ADMIN_ID uchun mahalliy guruhlar")
    parser.add_argument("--db", help="Standartdan boshqa baza yo‘li; faqat --list-owner bilan")
    args = parser.parse_args()
    if not 0 < args.hours <= 168:
        parser.error("--hours 0 dan katta va 168 dan oshmasligi kerak")
    from config import BASE_DIR
    if args.list_owner is not None or args.list_admin:
        import sqlite3
        from config import DB_NAME, ADMIN_ID
        owner_id = ADMIN_ID if args.list_admin else args.list_owner
        if owner_id <= 0:
            parser.error("--list-owner musbat ID bo‘lishi kerak")
        path = Path(args.db or DB_NAME).resolve()
        if not path.is_file():
            parser.error("Baza topilmadi; servisning SCANNER_DB_PATH sozlamasini tekshiring")
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
            rows = conn.execute(
                "SELECT chat_id, title, input_value FROM user_groups "
                "WHERE owner_user_id=? AND is_active=1 AND status='ok' AND chat_id IS NOT NULL "
                "ORDER BY id", (owner_id,)
            ).fetchall()
        print("Mahalliy shaxsiy ma’lumot — ulashishdan oldin tekshiring:")
        for chat, title, original in rows:
            name = (title or original or "Guruh").replace("\n", " ").replace("\r", " ")
            print(f"{owner_id}:{chat}  {name}")
        print("Jami:", len(rows))
        return
    if args.db:
        parser.error("--db faqat guruh ro‘yxati bilan")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=args.hours)
    directory = BASE_DIR / "diagnostics" / "group_trials"
    groups, times = summarize(directory, cutoff, now)
    buttons, button_times = summarize_button_actions(directory, cutoff, now)
    all_times = times + button_times
    print("Guruhlar:", len(groups))
    if all_times:
        print("Mavjud yozuvlar UTC:", min(all_times).isoformat(), "—", max(all_times).isoformat())
    else:
        print("Tanlangan oraliqda yozuv yo‘q.")

    sorted_groups = sorted(groups.items())
    owner_ids = sorted({owner for (owner, _chat) in groups} | set(buttons))
    owner_alias = {owner: f"O{index}" for index, owner in enumerate(owner_ids, 1)}
    group_alias = {key: f"G{index}" for index, (key, _entry) in enumerate(sorted_groups, 1)}
    for (owner, chat), entry in sorted_groups:
        label = group_alias[(owner, chat)]
        if args.show_ids:
            label += f" (owner={owner}, chat={chat})"
        monitor = entry["monitor"]
        print(
            f"\n{label}: qabul={sum(entry['sources'].values())}, "
            f"filtrlangan={len(entry['filter'])}, mos={entry['matched']}, "
            f"yuborish urinishlari={entry['attempts']}, natija={entry['notification_results']}, "
            f"API qabul={max(0, entry['notification_results'] - entry['failed'])}, "
            f"xato={entry['failed']}"
        )
        if monitor:
            print(
                "  Kuzatuv: "
                f"guruh faol={monitor['group_active']}, "
                f"client={monitor['client_present']}/{monitor['connected']}, "
                f"update_loop={monitor['update_loop']}, "
                f"push kutilyapti={bool(monitor['group_active'] and monitor['connected'])}, "
                f"poll={monitor['poll_enabled']} (qo'llab-quvvatlanadi={monitor['poll_supported']}, "
                f"assigned={monitor['poll_assigned']}, worker={monitor['poll_worker_running']}, "
                f"tayyor={monitor['poll_ready']}), "
                f"access_blocked={monitor['access_blocked']}"
            )
            print(f"  Monitor snapshots: {entry['monitor_samples']}")
        print("  Xabar manbasi:", _counts(entry["sources"]))
        print("  Yo'naltirish:", _counts(entry["dispatch"]))
        print("  To'xtash sabablari:", _counts(entry["stops"]))
        print("  Telegram vaqti → handler:", fmt(entry["source"]))
        print("  Handler → filtr:", fmt(entry["pre_filter"]))
        print("  Filtr:", fmt(entry["filter"]))
        print("  Handler → yuborish boshlanishi:", fmt(entry["pre_send"]))
        print("  Bot API yuborish:", fmt(entry["send"]))
        print("  Telegram vaqti → Bot API javobi:", fmt(entry["total"]))
        print("  Filtr bosqichlari:", _counts(entry["stages"]))

    if buttons:
        print("\nTegishli tugma amallari (faqat tanlangan ownerlar):")
        for owner in sorted(buttons):
            label = owner_alias.get(owner, "O?")
            if args.show_ids:
                label += f" (owner={owner})"
            print(f"  {label}: {_counts(buttons[owner])}")
    else:
        print("\nTegishli tugma amallari: yo‘q")

    print("\nEslatma: faqat yozilgan hodisalar; rotatsiya sabab oraliq to‘liq bo‘lmasligi mumkin.")
    print("VPS soati va Telegram timestamp aniqligi ta'sir qiladi; Bot API qabul qilishi telefon ekranida ko'rinishini kafolatlamaydi.")
    print("Bot tugmalari faqat tur va natija kodi bilan sanaladi; callback payload va xabar mazmuni hisobotga olinmaydi.")


if __name__ == "__main__":
    main()
