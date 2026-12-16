"""Bildirishnoma yuborish va uni bezash (markaziy userbot YO'Q).

Bu modul faqat Telegram Bot API orqali xabar yuboradi va xabar matnini
tayyorlaydi. Skanerlash butunlay ``scanner_manager`` da: har bir
foydalanuvchi o'z sessiyasi bilan ishlaydi va topilgan xabar dastlab
faqat shu guruh egasiga boradi. Egasi ❌ Keraksiz desa, oddiy
bildirishnoma nusxasi ko'rib chiqish uchun adminga ham yuboriladi.

Eski "markaziy userbot" rejimi (bitta akkaunt, barcha oluvchilarga
tarqatish) ataylab olib tashlangan: u foydalanuvchilar ma'lumotini
aralashtirib yuborardi.

Fayl ``userbot.py`` deb nomlanmagan, chunki endi bu userbot emas.
"""
import asyncio
import html
import json
import logging
import re

import aiohttp

from config import ADMIN_ID, BOT_TOKEN

logger = logging.getLogger(__name__)

# --- Ishonchli yetkazish ---
# Bitta doimiy HTTP sessiya (har xabarda yangi TCP/TLS ulanish ochilmaydi).
# Tarmoq xatosi, 5xx yoki 429 bo'lsa qayta urinadi: 429 da Telegram
# aytgan ``retry_after`` kutiladi. Bir vaqtda yuborishlar soni cheklangan —
# qolganlari navbatda kutadi va Bot API limitini oshirib yubormaydi.
_SEND_ATTEMPTS = 6            # 1 + 5 qayta urinish (~31 s gacha)
_MAX_RETRY_AFTER = 60.0
_SEND_CONCURRENCY = 20
_API_TIMEOUT_SECONDS = 15
_session = None
_session_loop = None
_send_slots: asyncio.Semaphore | None = None


def _get_session():
    global _session, _session_loop, _send_slots
    loop = asyncio.get_running_loop()
    if (
        _session is None
        or _session_loop is not loop
        or getattr(_session, "closed", False)
    ):
        _session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=_API_TIMEOUT_SECONDS)
        )
        _session_loop = loop
        _send_slots = asyncio.Semaphore(_SEND_CONCURRENCY)
    return _session


def _retry_after(body: str) -> float:
    """429 javobidagi ``parameters.retry_after`` (sekund)."""
    try:
        value = json.loads(body).get("parameters", {}).get("retry_after")
        return min(_MAX_RETRY_AFTER, max(1.0, float(value)))
    except (ValueError, TypeError, AttributeError):
        return 1.0


async def _post(session, url, payload) -> tuple[int | None, str]:
    """Bitta sendMessage; vaqtinchalik xatolarda qayta urinadi.

    Qaytaradi: (HTTP status yoki tarmoq xatosida None, javob matni).
    """
    status, body = None, ""
    for attempt in range(_SEND_ATTEMPTS):
        try:
            async with session.post(url, json=payload) as resp:
                status, body = resp.status, await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            status, body = None, type(exc).__name__
        if status == 429:
            delay = _retry_after(body)
        elif status is None or status >= 500:
            delay = min(16.0, 2.0 ** attempt)
        else:
            return status, body
        if attempt + 1 >= _SEND_ATTEMPTS:
            break
        logger.warning(
            "[NOTIFY] vaqtinchalik xato (%s), %.0f s dan keyin qayta urinish %s/%s",
            status or body, delay, attempt + 1, _SEND_ATTEMPTS - 1,
        )
        await asyncio.sleep(delay)
    return status, body


def _is_transient(status: int | None) -> bool:
    return status is None or status == 429 or status >= 500

# O'zbekiston raqami: 94 111 22 33, +998 94 111 22 33,
# yoki trunk prefiksi bilan 8 94 111 22 33. Raqamli ID ichidan qism
# mosligini oldini olish uchun ikki tomonda ham raqam chegarasi bor.
PHONE_REGEX = re.compile(
    r"(?<!\d)(?:(?:\+?998)[\s().-]*)?(?:8[\s().-]*)?"
    r"\(?\d{2}\)?[\s().-]*\d{3}[\s().-]*\d{2}[\s().-]*\d{2}(?!\d)"
)

def build_feedback_row(review_id: int) -> list[dict]:
    """Bildirishnoma uchun «foydali / keraksiz» tugmalari.

    ``review_id`` — ``database.save_lead_review()`` qaytargan id. Tugma
    bosilganda ovoz faqat statistikaga yoziladi; so'zlar vazni o'zgarmaydi.
    """
    return [
        {"text": "✅ Foydali", "callback_data": f"fb:{review_id}:1"},
        {"text": "❌ Keraksiz", "callback_data": f"fb:{review_id}:0"},
    ]


_ID_PROFILE_LINK_RE = re.compile(
    r'<a href="tg://user\?id=[0-9]+">(.*?)</a>', re.DOTALL
)


def _without_id_profile_text_links(text):
    """ID asosidagi HTML profil havolasini olib, ismni oddiy matn qoldiradi."""
    return _ID_PROFILE_LINK_RE.sub(r'\1', text)


def _without_id_profile_markup(reply_markup):
    """ID profili tugmasini olib, asl xabar va boshqa tugmalarni saqlaydi."""
    if not reply_markup:
        return reply_markup
    rows = []
    changed = False
    for row in reply_markup.get("inline_keyboard", []):
        kept = [button for button in row
                if not str(button.get("url", "")).startswith("tg://user?id=")]
        changed = changed or len(kept) != len(row)
        if kept:
            rows.append(kept)
    if not changed:
        return reply_markup
    return {**reply_markup, "inline_keyboard": rows} if rows else None


def _without_id_profile_links(text, reply_markup):
    """ID havolasi rad etilsa, profilni olib tashlab boshqa ma'lumotni saqlaydi."""
    clean_text = _without_id_profile_text_links(text)
    clean_markup = _without_id_profile_markup(reply_markup)
    if clean_text != text or clean_markup != reply_markup:
        clean_text += "\nℹ️ Profil havolasi mavjud emas — guruhdagi asl xabarni oching."
    return clean_text, clean_markup


async def send_to_bot_api(text, reply_markup=None, chat_id=None) -> bool:
    """Xabarni boshqaruv boti orqali berilgan chatga yuborish.

    chat_id berilmasa — ADMIN_ID (tizim xabarlari faqat adminga).
    Asosiy yuborish xato bersa (tugma/HTML sababli), bildirishnoma
    yo'qolmasligi uchun oddiy matn bilan qayta yuboriladi. Tarmoq xatosi,
    5xx va 429 da esa o'sha xabar o'zi qayta yuboriladi (``_post``).
    """
    target = chat_id or ADMIN_ID
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": target,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    try:
        session = _get_session()
        async with _send_slots:
            status, body = await _post(session, url, payload)
            if status == 200:
                logger.info("[NOTIFY] Yuborildi (chat_id=%s)", target)
                return True
            logger.warning("[NOTIFY] Bot API xatosi (%s): %s", status, body)
            # Qayta urinishlardan keyin ham tarmoq/limit xatosi yoki bot
            # bloklangan (403) bo'lsa, matnni o'zgartirish yordam bermaydi.
            if _is_transient(status) or status == 403:
                logger.error(
                    "[NOTIFY] Yuborilmadi (chat_id=%s, status=%s)", target, status,
                )
                return False
            rejected_status = status
            if rejected_status == 400 and _ID_PROFILE_LINK_RE.search(text):
                # Avval profilning inline tugmasinigina olib tashlaymiz:
                # matndagi ism-ID havolasi saqlanib qolishi mumkin.
                profile_text_markup = _without_id_profile_markup(reply_markup)
                if profile_text_markup != reply_markup:
                    profile_text_payload = {
                        "chat_id": target, "text": text, "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    }
                    if profile_text_markup:
                        profile_text_payload["reply_markup"] = profile_text_markup
                    profile_text_status, profile_text_body = await _post(
                        session, url, profile_text_payload
                    )
                    if profile_text_status == 200:
                        logger.info("[NOTIFY] ID profil havolasi matnda saqlandi")
                        return True
                    logger.warning(
                        "[NOTIFY] ID profil matn havolali zaxira xatosi (%s): %s",
                        profile_text_status, profile_text_body,
                    )

                    # Aksincha, HTML mention rad etilib ID tugmasi ruxsat
                    # etilgan bo'lishi mumkin — ismni oddiy matn qilib sinaymiz.
                    button_only_text = _without_id_profile_text_links(text)
                    button_only_payload = {
                        "chat_id": target, "text": button_only_text,
                        "parse_mode": "HTML", "disable_web_page_preview": True,
                    }
                    if reply_markup:
                        button_only_payload["reply_markup"] = reply_markup
                    button_only_status, button_only_body = await _post(
                        session, url, button_only_payload
                    )
                    if button_only_status == 200:
                        logger.info("[NOTIFY] ID profil tugmasi saqlandi")
                        return True
                    logger.warning(
                        "[NOTIFY] ID profil tugmali zaxira xatosi (%s): %s",
                        button_only_status, button_only_body,
                    )

            # ID havolali variantlar ham rad etilsa, ID havolani olib,
            # asl xabar va boshqa tugmalarni saqlab yuboramiz.
            safe_text, safe_markup = _without_id_profile_links(text, reply_markup)
            if rejected_status == 400 and (safe_text != text or safe_markup != reply_markup):
                safe_payload = {
                    "chat_id": target, "text": safe_text, "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }
                if safe_markup:
                    safe_payload["reply_markup"] = safe_markup
                safe_status, _ = await _post(session, url, safe_payload)
                if safe_status == 200:
                    logger.info("[NOTIFY] ID havolasiz zaxira yuborildi")
                    return True
                logger.warning("[NOTIFY] ID havolasiz zaxira xatosi (%s)", safe_status)
            # Avval inline tugmalarsiz, lekin HTML havolalarini saqlab yuboramiz.
            # Reply markupdagi bitta yaroqsiz URL butun klaviaturani yo'qotmasin.
            html_fallback = {
                "chat_id": target,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            status2, body2 = await _post(session, url, html_fallback)
            if status2 == 200:
                logger.info("[NOTIFY] HTML havolali zaxira xabar yuborildi")
                return True
            logger.warning("[NOTIFY] HTML zaxira xatosi (%s): %s", status2, body2)

            # Oxirgi zaxira: HTMLsiz oddiy matn; ID profili rad etilgan
            # bo'lsa, foydalanuvchiga bu haqda aniq izoh ham qoldiramiz.
            plain_source = (
                safe_text
                if rejected_status == 400 and (safe_text != text or safe_markup != reply_markup)
                else text
            )
            plain = re.sub(r"<[^>]+>", "", plain_source)
            status3, body3 = await _post(
                session, url, {"chat_id": target, "text": plain}
            )
            if status3 == 200:
                logger.info("[NOTIFY] Oddiy matnli zaxira yuborildi")
                return True
            logger.error("[NOTIFY] Zaxira ham yuborilmadi (%s): %s", status3, body3)
    except Exception:
        logger.exception("[NOTIFY] Yuborishda tarmoq xatosi")
    return False


def build_profile_link(username: str | None) -> str | None:
    """Username mavjud bo'lsa, Telegram profilining HTTPS havolasi."""
    value = (username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", value):
        return None
    return f"https://t.me/{value}"


def build_protected_sender_link(
    username: str | None, user_id: int | str | None = None,
) -> str | None:
    """Protected lead egasi uchun public username yoki Telegram ID havolasi."""
    public_link = build_profile_link(username)
    if public_link:
        return public_link
    try:
        numeric_id = int(user_id)
    except (TypeError, ValueError):
        return None
    if numeric_id <= 0:
        return None
    return f"tg://user?id={numeric_id}"


def build_message_link(chat, chat_id, message_id) -> str | None:
    """Xabarning o'ziga olib boradigan havola.

    Ochiq guruhda (username bo'lsa): https://t.me/username/123
    Superguruhda (username bo'lmasa): https://t.me/c/123456/123
    Oddiy yopiq guruhda Telegram to'g'ridan havola bermaydi -> None.
    """
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    raw_id = str(chat_id)
    if raw_id.startswith("-100"):
        return f"https://t.me/c/{raw_id[4:]}/{message_id}"
    return None


# Matndagi Telegram ID'larni telefon raqam deb noto'g'ri tanimaslik uchun.
_TEXT_USER_ID_RE = re.compile(
    r"(?<!\w)(?:(?:telegram|tg)\s+)?(?:user\s+)?id\s*[:#]?\s*"
    r"([0-9]{5,15})(?!\w)",
    re.IGNORECASE,
)


def _text_user_id_matches(raw_text: str):
    return list(_TEXT_USER_ID_RE.finditer(raw_text or ""))


def normalize_phone_number(value: str | int | None) -> str | None:
    """Telefonni qo'ng'iroqqa qulay xalqaro ko'rinishga keltiradi.

    9 xonali O'zbekiston raqamiga +998 qo'shiladi; 8 bilan yozilgan ichki
    trunk prefiksi olib tashlanadi. Ajratkichlar (bo'shliq, qavs, tire) yo'qoladi.
    """
    if value is None:
        return None
    raw = str(value).strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    if raw.startswith("+") and 8 <= len(digits) <= 15:
        return f"+{digits}"
    if len(digits) == 9:
        return f"+998{digits}"
    if len(digits) == 10 and digits.startswith("8"):
        return f"+998{digits[1:]}"
    if len(digits) == 12 and digits.startswith("998"):
        return f"+{digits}"
    # Telegram profilidagi xalqaro raqam ba'zan '+' belgisiz keladi.
    if 10 <= len(digits) <= 15:
        return f"+{digits}"
    return None


def find_text_phone(raw_text: str) -> str | None:
    """Faqat xabarning ko'rinadigan matnidagi telefonni topadi."""
    text = raw_text or ""
    id_spans = [match.span(1) for match in _text_user_id_matches(text)]
    for match in PHONE_REGEX.finditer(text):
        if any(match.start() < end and match.end() > start for start, end in id_spans):
            continue
        phone = normalize_phone_number(match.group(0))
        if phone:
            return phone
    return None


def find_profile_phone(sender=None) -> str | None:
    """Ulangan akkauntga ko'rinadigan yuboruvchi profil raqamini qaytaradi."""
    return normalize_phone_number(getattr(sender, "phone", None))


def find_phone_numbers(raw_text: str, sender=None) -> tuple[str | None, str | None]:
    """(matndagi raqam, profil raqami); manbalar bir-birini bosmaydi."""
    return find_text_phone(raw_text), find_profile_phone(sender)


def find_phone_text(raw_text: str, sender=None) -> str:
    """Eski chaqiruvlar uchun moslik qatlami; imkon bo'lsa birinchi raqam."""
    text_phone, profile_phone = find_phone_numbers(raw_text, sender)
    return text_phone or profile_phone or "Matnda ko'rsatilmagan"


def _notification_phone_lines(
    phone_text: str | None = None,
    profile_phone: str | None = None,
    legacy_phone: str | None = None,
) -> tuple[list[str], list[str]]:
    """Matn va profil raqamlarini alohida qaytaradi; bo'sh/duplikat qator yo'q."""
    if phone_text is None and profile_phone is None:
        phone_text = legacy_phone
    text_number = normalize_phone_number(phone_text)
    profile_number = normalize_phone_number(profile_phone)
    text_lines = []
    profile_lines = []
    if text_number:
        text_lines.append(f"💬 <b>Matn:</b> {html.escape(text_number)}")
    if profile_number and profile_number != text_number:
        profile_lines.append(f"👤 <b>Profil:</b> {html.escape(profile_number)}")
    return text_lines, profile_lines


def _notification_sender_lines(
    sender_name: str | None,
    username: str | None,
    profile_link: str | None,
) -> list[str]:
    """Ism va username'ni yorliqsiz, alohida qatorlarda ko'rsatadi."""
    lines = []
    visible_username = (username or "").strip()
    if visible_username.lower() in {"yo'q", "yo‘q", "yoʼq"}:
        visible_username = ""
    username_link = build_profile_link(visible_username) if visible_username else None

    name = (sender_name or "").strip()
    if name:
        escaped_name = html.escape(name)
        if profile_link and not username_link:
            link = html.escape(profile_link, quote=True)
            lines.append(f'👤 <a href="{link}">{escaped_name}</a>')
        else:
            lines.append(f"👤 {escaped_name}")

    if visible_username:
        if not visible_username.startswith("@"):
            visible_username = "@" + visible_username
        label = html.escape(visible_username)
        if username_link:
            safe_link = html.escape(username_link, quote=True)
            lines.append(f'<a href="{safe_link}">{label}</a>')
        else:
            lines.append(label)
    return lines


def build_protected_notification_markup(
    message_link: str | None,
    username: str | None = None,
    user_id: int | str | None = None,
):
    """Himoyalangan lead uchun profil/ID va asl xabar havolalari."""
    rows = []
    profile_link = build_protected_sender_link(username, user_id)
    if profile_link:
        rows.append([{
            "text": "👤 Profilni ochish",
            "url": profile_link,
        }])
    if message_link:
        rows.append([{
            "text": "↗️ Guruhdagi asl xabarni ochish",
            "url": message_link,
        }])
    return {"inline_keyboard": rows} if rows else None


def _match_condition_lines(match_mode, required_count, score, score_threshold,
                           positive_weights, negative_weights):
    if match_mode == "weight" and score is not None and score_threshold is not None:
        lines = [f"⚖️ <b>Ball:</b> {float(score):g} / {float(score_threshold):g} — o'tdi"]
        details = [f"{float(weight):+g} {html.escape(str(word))}"
                   for weights in (positive_weights or {}, negative_weights or {})
                   for word, weight in weights.items()]
        if details:
            lines.append("🔎 <b>Mosgan vaznlar:</b> " + ", ".join(details))
        return lines
    if match_mode == "count" and required_count is not None:
        return [f"🔔 <b>Shart:</b> kamida {int(required_count)} ta — bajarildi"]
    return []


def build_protected_notification_text(
    *,
    group_title: str,
    message_link: str | None,
    protected: bool = True,
    include_details: bool = False,
    sender_name: str | None = None,
    username: str | None = None,
    user_id: int | str | None = None,
    phone: str | None = None,
    phone_text: str | None = None,
    profile_phone: str | None = None,
    matched_words=None,
    match_mode: str | None = None,
    required_count: int | None = None,
    score: float | None = None,
    score_threshold: float | None = None,
    positive_weights: dict | None = None,
    negative_weights: dict | None = None,
) -> str:
    """Xom matnsiz, faqat ruxsat etilgan ko'rinadigan ma'lumotli ogohlantirish.

    Himoya holati noma'lum bo'lsa ``include_details`` False qoladi va
    maxfiylik uchun umumiy ogohlantirish yuboriladi. Telefon manbalari
    chaqiruvchi tomonidan alohida beriladi; xabar matnining o'zi ko'rsatilmaydi.
    ``phone`` eski chaqiruvlar uchun vaqtinchalik moslik argumentidir.
    """
    esc = html.escape
    include_details = bool(include_details and protected)
    heading = (
        "🔒 <b>HIMOYALANGAN GURUHDA MOS MATN TOPILDI</b>"
        if protected else "🔎 <b>GURUHDA MOS MATN TOPILDI</b>"
    )
    lines = [
        heading,
        "━━━━━━━━━━━━━━━",
        f"📍 <b>Guruh:</b> {esc(group_title or 'Nomaʼlum guruh')}",
    ]
    if include_details:
        safe_username = (username or "").strip()
        profile_link = build_protected_sender_link(safe_username, user_id)
        detail_lines = _notification_sender_lines(
            sender_name, safe_username, profile_link
        )
        text_phone_lines, profile_phone_lines = _notification_phone_lines(
            phone_text, profile_phone, phone
        )
        detail_lines.extend(profile_phone_lines)
        if detail_lines:
            lines.extend(["", *detail_lines])
        words = list(dict.fromkeys(str(word) for word in (matched_words or []) if word))
        lines.extend([
            "",
            f"🔑 <b>Kalit so‘zlar:</b> {esc(', '.join(words)) if words else '—'}",
        ])
        lines.extend(text_phone_lines)
        conditions = _match_condition_lines(
            match_mode, required_count, score, score_threshold,
            positive_weights, negative_weights,
        )
        if conditions:
            lines.extend(["", *conditions])
        lines.extend(["", "🔒 Xabar matni himoya sabab ko'rsatilmaydi."])
    else:
        lines.extend([
            "",
            "Xabar va profil tafsilotlari maxfiylikni saqlash uchun ko'rsatilmaydi.",
        ])
    if message_link:
        lines.extend([
            "",
            f'🔗 <a href="{esc(message_link, quote=True)}">'
            "Guruhdagi asl xabarni ochish</a>",
        ])
    else:
        lines.extend(["", "Guruhni ochib, mos xabarni o'zingiz ko'ring."])
    return "\n".join(lines)


def build_notification_text(
    *,
    group_title: str,
    sender_name: str | None,
    username: str | None,
    user_id=None,
    raw_text: str,
    matched_words,
    required_count: int,
    message_link: str | None,
    phone: str | None = None,
    phone_text: str | None = None,
    profile_phone: str | None = None,
    match_mode: str = "count",
    score: float | None = None,
    score_threshold: float | None = None,
    positive_weights: dict | None = None,
    negative_weights: dict | None = None,
    profile_user_id: int | None = None,
) -> str:
    """Bildirishnoma matni — ixcham format va rejimga mos shart bilan.

    Telegram ID matnda ko'rsatilmaydi; tasdiqlangan ID faqat profil havolasi
    uchun ishlatilishi mumkin. ``phone`` eski chaqiruvlar uchun moslik qatlamidir.
    """
    sep = "━━━━━━━━━━━━━━━"
    esc = html.escape
    profile_link = build_protected_sender_link(username, profile_user_id)
    detail_lines = _notification_sender_lines(sender_name, username, profile_link)
    text_phone_lines, profile_phone_lines = _notification_phone_lines(
        phone_text, profile_phone, phone
    )
    detail_lines.extend(profile_phone_lines)

    lines = [
        "🚕 <b>YANGI BUYURTMA / MIJOZ TOPILDI!</b>",
        sep,
        f"📍 <b>Guruh:</b> {esc(group_title or 'Nomaʼlum guruh')}",
    ]
    if detail_lines:
        lines.extend(["", *detail_lines])
    lines.extend([
        "",
        "💬 <b>Xabar matni:</b>",
        esc(raw_text or ""),
        "",
        f"🔑 <b>Kalit so‘zlar:</b> {esc(', '.join(matched_words)) if matched_words else '—'}",
    ])
    lines.extend(text_phone_lines)
    conditions = _match_condition_lines(
        match_mode, required_count, score, score_threshold,
        positive_weights, negative_weights,
    )
    if conditions:
        lines.extend(["", *conditions])
    lines.append(sep)
    if message_link:
        lines.append(
            f'🔗 <a href="{esc(message_link, quote=True)}">'
            "Guruhdagi asl xabarni ochish</a>"
        )
    return "\n".join(lines)
