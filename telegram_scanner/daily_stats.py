"""Toshkent vaqtiga asoslangan kunlik va oylik foydalanuvchi statistikasi."""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from config import ADMIN_ID
from database import (
    claim_daily_report,
    finish_daily_report,
    get_all_users_full,
    get_counter,
    get_filtered_message_total,
    get_setting,
    get_user_counter,
    get_user_full,
    get_user_subscription_started_at,
)

logger = logging.getLogger(__name__)
TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
DAILY_REPORT_HOUR = 21


def local_datetime(value: datetime | date | None = None) -> datetime:
    """Berilgan vaqtni Asia/Tashkent'ga o'tkazadi (naive qiymat mahalliy deb olinadi)."""
    if value is None:
        return datetime.now(TASHKENT_TZ)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=TASHKENT_TZ)
        return value.astimezone(TASHKENT_TZ)
    return datetime.combine(value, time(12, 0), tzinfo=TASHKENT_TZ)


def _iso_day(value: date) -> str:
    return value.isoformat()


def _month_start(value: date) -> date:
    return date(value.year, value.month, 1)


def format_local_datetime(timestamp: int | float | None) -> str:
    if not timestamp:
        return "—"
    return datetime.fromtimestamp(timestamp, TASHKENT_TZ).strftime("%d.%m.%Y %H:%M")


def _format_elapsed(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    if days:
        return f"{days} kun {hours} soat"
    if hours:
        return f"{hours} soat {minutes} daqiqa"
    if seconds < 60:
        return f"{seconds} soniya"
    return f"{minutes} daqiqa"


def _tracking_note() -> str:
    raw = get_setting("daily_stats_started_at")
    try:
        started_at = int(raw or 0)
    except (TypeError, ValueError):
        started_at = 0
    if started_at:
        return (
            "ℹ️ Kunlik/oylik arxiv "
            f"<b>{format_local_datetime(started_at)}</b> dan yuritiladi. "
            "Undan oldingi kunlik taqsimot mavjud emas; jami hisoblagich "
            "alohida saqlangan."
        )
    return (
        "ℹ️ Kunlik/oylik arxiv yangi hisob yuritish boshlangan vaqtdan "
        "yig'iladi; oldingi kunlik taqsimot mavjud emas."
    )


def _tariff_lines(user_id: int, profile: tuple, now: datetime) -> list[str]:
    blocked, expires_at = bool(profile[3]), int(profile[4] or 0)
    started_at = get_user_subscription_started_at(user_id)
    now_ts = int(now.timestamp())

    if blocked:
        status = "⛔ Bloklangan"
    elif expires_at and expires_at > now_ts:
        status = "✅ Faol"
    elif expires_at:
        status = "❌ Muddati tugagan"
    else:
        status = "— Faol tarif belgilanmagan"

    start_text = (
        format_local_datetime(started_at)
        if started_at
        else "saqlanmagan (eski tarif bo'lishi mumkin)"
    )
    expiry_text = format_local_datetime(expires_at) if expires_at else "—"
    if not started_at or (expires_at and expires_at < started_at):
        elapsed = "aniqlab bo'lmaydi"
    else:
        elapsed_end = min(now_ts, expires_at) if expires_at else now_ts
        elapsed = _format_elapsed(max(0, elapsed_end - started_at))

    return [
        f"💳 Tarif: <b>{status}</b>",
        f"   Boshlanishi: {start_text}",
        f"   Tugashi: {expiry_text}",
        f"   Foydalanilgan vaqt: {elapsed}",
    ]


def build_user_stats_text(
    user_id: int,
    *,
    period: str = "summary",
    now: datetime | date | None = None,
    report_date: date | None = None,
    title: str = "📊 Sizning statistikangiz",
) -> str:
    """Bitta foydalanuvchining o'zi uchun ko'rishi mumkin bo'lgan statistika."""
    profile = get_user_full(user_id)
    if not profile:
        return "📊 Foydalanuvchi statistikasi topilmadi."

    local_now = local_datetime(now)
    target_day = report_date or local_now.date()
    next_day = target_day + timedelta(days=1)
    month_start = _month_start(target_day)
    today_total = get_filtered_message_total(
        _iso_day(target_day), _iso_day(next_day), user_id
    )
    month_total = get_filtered_message_total(
        _iso_day(month_start), _iso_day(next_day), user_id
    )
    lifetime_total = get_user_counter(user_id, "leads_found")

    normalized_period = {
        "day": "today", "daily": "today", "month": "monthly", "all": "summary"
    }.get(period, period)
    lines = [title, ""]
    if normalized_period in {"summary", "today"}:
        lines.append(
            f"📅 Bugun ({target_day.strftime('%d.%m.%Y')}): "
            f"<b>{today_total}</b> ta filtrdan o'tgan xabar"
        )
    if normalized_period in {"summary", "monthly"}:
        lines.append(
            f"🗓 Shu oy ({month_start.strftime('%d.%m')}–{target_day.strftime('%d.%m.%Y')}): "
            f"<b>{month_total}</b> ta"
        )
    if normalized_period not in {"summary", "today", "monthly"}:
        raise ValueError(f"Noma'lum statistika davri: {period}")
    lines.extend([
        f"📈 Jami hisoblagich: <b>{lifetime_total}</b> ta",
        "",
        f"🗓 Botda ro'yxatdan o'tgan: {format_local_datetime(profile[5])}",
        "🕐 Oxirgi faollik (mos xabar): "
        f"{format_local_datetime(profile[13]) if profile[13] else 'hali mos xabar topilmagan'}",
    ])
    lines.extend(_tariff_lines(user_id, profile, local_now))
    lines.extend(["", _tracking_note()])
    return "\n".join(lines)


def build_admin_overview_lines(now: datetime | date | None = None) -> str:
    local_now = local_datetime(now)
    today = local_now.date()
    next_day = today + timedelta(days=1)
    month_start = _month_start(today)
    today_total = get_filtered_message_total(_iso_day(today), _iso_day(next_day))
    month_total = get_filtered_message_total(_iso_day(month_start), _iso_day(next_day))
    return (
        f"\n🚖 Filtrdan o'tgan xabarlar — bugun: <b>{today_total}</b> ta"
        f"\n🗓 Shu oy boshidan: <b>{month_total}</b> ta"
        f"\n\n{_tracking_note()}"
    )


def build_admin_daily_report(report_date: date | str) -> str:
    """Admin uchun avtomatik hisobot: belgilangan kun va shu oy yig'indisi."""
    if isinstance(report_date, str):
        report_date = date.fromisoformat(report_date)
    next_day = report_date + timedelta(days=1)
    month_start = _month_start(report_date)
    day_total = get_filtered_message_total(_iso_day(report_date), _iso_day(next_day))
    month_total = get_filtered_message_total(_iso_day(month_start), _iso_day(next_day))
    lifetime_total = get_counter("leads_found")
    user_count = sum(1 for row in get_all_users_full() if row[0] != ADMIN_ID and not row[3])
    return "\n".join([
        f"📊 <b>Kunlik umumiy hisobot — {report_date.strftime('%d.%m.%Y')}</b>",
        "",
        f"🚖 Filtrdan o'tgan xabarlar: <b>{day_total}</b> ta",
        f"🗓 Shu kalendar oy boshidan: <b>{month_total}</b> ta",
        f"📈 Tarixiy jami hisoblagich: <b>{lifetime_total}</b> ta",
        f"👥 Bloklanmagan foydalanuvchilar: <b>{user_count}</b> ta",
        "",
        _tracking_note(),
    ])


async def send_due_daily_reports(
    bot_send,
    *,
    now: datetime | date | None = None,
) -> int:
    """21:00 dan so'ng foydalanuvchi va admin hisobotlarini bir marta yuboradi."""
    local_now = local_datetime(now)
    if local_now.time().replace(tzinfo=None) < time(DAILY_REPORT_HOUR, 0):
        return 0

    report_day = local_now.date()
    report_day_text = _iso_day(report_day)
    timestamp = int(local_now.timestamp())
    recipients = [
        (int(row[0]), False)
        for row in get_all_users_full()
        if row[0] != ADMIN_ID and not row[3]
    ]
    if ADMIN_ID:
        recipients.append((int(ADMIN_ID), True))

    sent_count = 0
    for recipient_id, is_admin in recipients:
        if not claim_daily_report(report_day_text, recipient_id, timestamp):
            continue
        sent = False
        try:
            if is_admin:
                text = build_admin_daily_report(report_day)
            else:
                text = build_user_stats_text(
                    recipient_id,
                    now=local_now,
                    report_date=report_day,
                    title=f"📊 Kunlik hisobot — {report_day.strftime('%d.%m.%Y')}",
                )
            sent = bool(await bot_send(text, chat_id=recipient_id))
        except Exception:
            logger.exception(
                "Kunlik statistika hisoboti yuborilmadi recipient=%s date=%s",
                recipient_id, report_day_text,
            )
        finally:
            finish_daily_report(report_day_text, recipient_id, sent, timestamp)
        if sent:
            sent_count += 1
    return sent_count
