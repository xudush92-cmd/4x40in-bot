import asyncio
import html
import logging
import re
import secrets
import time
import weakref

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from config import ADMIN_ID, BOT_TOKEN, missing_settings
from database import (
    MAX_USER_GROUPS,
    block_sender, unblock_sender, list_blocked_senders,
    SCORE_THRESHOLDS,
    add_keyword_checked,
    add_user_group,
    approve_pending_session,
    clear_pending_session,
    clear_session,
    count_user_groups,
    delete_phrase,
    export_phrases_text,
    ensure_user_exists,
    import_phrases,
    keyword_reject_reason,
    delete_user_completely,
    delete_user_group_all,
    get_all_phrases_with_id,
    get_all_user_groups,
    get_lead_review as db_get_lead_review,
    get_phrase,
    get_phrases_full,
    get_feedback_stats,
    get_word_feedback_stats,
    get_keywords_weighted,
    get_match_mode,
    set_match_mode,
    get_score_threshold,
    set_score_threshold,
    update_phrase,
    word_id_by_text,
    get_all_users,
    get_all_users_full,
    get_counter,
    get_keywords,
    get_match_count,
    get_setting,
    get_user,
    get_user_by_phone,
    get_user_counter,
    get_user_full,
    get_user_group,
    get_user_groups,
    get_user_match_count,
    get_user_score_threshold,
    get_own_score_threshold,
    set_user_score_threshold,
    get_user_scanner_enabled,
    init_db,
    is_subscription_active,
    requeue_user_group,
    set_new_term,
    set_pending_session,
    set_registration_info,
    set_user_match_count,
    set_user_scanner_enabled,
    set_setting,
    set_user_blocked,
    toggle_user_group,
    upsert_user,
)
import feedback as fb
import daily_stats
import logbuffer
import review  # eski nazorat slaydini yangilanishda o'chirish uchun

from login_manager import (
    LoginError,
    check_session,
    cleanup as login_cleanup,
    request_code,
    revoke_session,
    sign_in_code,
    sign_in_password,
    take_signed_client,
    validate_account,
    validate_full_name,
    validate_phone,
)
from session_crypto import decrypt_session, encrypt_session
from scan_diagnostics import group_timing
from matcher import (
    canonical_entry,
    parse_key_words,
    parse_weighted_entries,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BTN_WORDS = "🔑 Kalit so'zlar"        # yagona ro'yxat: qo'shish + ko'rish
BTN_ADD = "➕ Kalit so'z qo'shish"     # eski nom (moslik uchun)
BTN_PHRASES = "📋 Kalitlar ro'yxati"   # eski nom (moslik uchun)
BTN_STOPWORDS_OLD = "🚫 Stop-so'zlar"  # eski nom (moslik uchun)
BTN_GROUP_ADD = "➕ Guruh qo'shish"
BTN_GROUPS = "📋 Guruhlarim"
BTN_COUNT = "🔔 Xabar sharti"
BTN_TOGGLE = "⏸/▶️ Tizim (hammaga)"        # butun tizim: barcha skanerlar
BTN_TOGGLE_OLD = "⏸ To'xtatish / ▶️ Davom ettirish"   # eski nom
BTN_TEST = "🧪 Skaner testi"
BTN_USERS = "👥 Foydalanuvchilar"
BTN_STATS = "📊 Statistika"
BTN_BROADCAST = "📣 Xabar yuborish"
BTN_APPLICATIONS = "📝 Arizalar"
BTN_SCAN_GROUPS = "🔎 Akkauntdagi guruhlar"
# Foydalanuvchi tugmalari (boshqaruv tugmalari ularda BO'LMAYDI)
BTN_LOGIN = "🔑 Login"
BTN_ACCOUNT = "📱 Akkaunt holati"
BTN_HELP = "ℹ️ Yordam"
BTN_BLOCKED = "🚫 Bloklanganlar"
BTN_EMOJI_FILTER = "😀 Emoji/stiker filtri"
# Foydalanuvchining UMUMIY skaner boshqaruvi (bitta tugma, menyuda)
# Ikki alohida panel: admin boshqaruvi va skanerning O'Z ishlari
BTN_ADMIN_PANEL = "🛠 Admin panel"
BTN_SCAN_PANEL = "🎛 Skaner paneli"
BTN_MAIN_MENU = "↩️ Asosiy menyu"
BTN_DIAG = "🧾 Diagnostika"            # oxirgi log qatorlari (.txt)
BTN_SCAN_PAUSE = "🔴 ⏸ Stop"
BTN_SCAN_RESUME = "🟢 ▶️ Start"
# Eski nomlar yangi bitta bo'limga yo'naltiriladi
BTN_STOPWORDS = BTN_STOPWORDS_OLD
MENU_BUTTONS = {
    BTN_WORDS, BTN_ADD, BTN_PHRASES, BTN_STOPWORDS_OLD, BTN_GROUP_ADD,
    BTN_GROUPS, BTN_COUNT, BTN_TOGGLE, BTN_TOGGLE_OLD, BTN_TEST,
    BTN_USERS, BTN_STATS,
    BTN_BROADCAST, BTN_APPLICATIONS, BTN_SCAN_GROUPS,
    BTN_LOGIN, BTN_ACCOUNT, BTN_HELP, BTN_BLOCKED, BTN_EMOJI_FILTER, BTN_SCAN_PAUSE, BTN_SCAN_RESUME,
    BTN_ADMIN_PANEL, BTN_SCAN_PANEL, BTN_MAIN_MENU, BTN_DIAG,
}
# Eski menyu tugmalari (yangilangach ham adashmaslik uchun)
_LEGACY_BUTTONS = {
    "➕ Yangi ibora qo'shish", "📋 Iboralar ro'yxati", "📋 Guruhlar ro'yxati",
}


class AdminFilter(BaseFilter):
    """Faqat ADMIN_ID egasiga ruxsat beradi (barcha handlerlarda)."""

    async def __call__(self, event: types.TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        return bool(ADMIN_ID) and user is not None and user.id == ADMIN_ID


class NotAdminFilter(BaseFilter):
    async def __call__(self, event: types.TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        return user is not None and not (
            bool(ADMIN_ID) and user.id == ADMIN_ID
        )


class AddPhrase(StatesGroup):
    waiting_phrase = State()  # kalit so'z(lar) kutilmoqda
    waiting_conflict_confirmation = State()


class SetCount(StatesGroup):
    waiting_count = State()  # nechta so'z topilsa xabar berish soni kutilmoqda


class AddGroup(StatesGroup):
    waiting_group = State()  # eski qo'lda kiritish uchun moslik holati
    searching_dialogs = State()  # akkaunt dialoglaridan guruh qidirilmoqda
    waiting_join_links = State()  # username/taklif havolalari navbati


class ImportWords(StatesGroup):
    waiting_text = State()   # eksport matni qaytarib yuboriladi


class ScanTest(StatesGroup):
    waiting_text = State()  # tekshirish uchun namuna xabar kutilmoqda


class Registration(StatesGroup):
    full_name = State()
    phone = State()
    code = State()       # kod raqamli tugmalarda teriladi
    verifying = State()  # takroriy yuborishlardan himoya
    password = State()   # 2FA parol


class AdminTerm(StatesGroup):
    waiting_days = State()  # admin muddatni raqam bilan yozadi


class Broadcast(StatesGroup):
    choosing_audience = State()
    waiting_message = State()
    confirming = State()


def is_admin(user_id: int | None) -> bool:
    return bool(ADMIN_ID) and user_id is not None and user_id == ADMIN_ID


def main_menu(admin: bool = True) -> ReplyKeyboardMarkup:
    if admin:
        # Tartib: 1) so'zlar va shart  2) guruhlar  3) odamlar
        # 4) xabar/statistika  5) akkaunt va tekshiruv  6) tizim.
        # 🔑 Login va ℹ️ Yordam admin menyusida YO'Q: login kerak bo'lsa
        # 📱 Akkaunt holati ichidagi tugmadan ochiladi.
        # Ikki panel aralashmasin: boshqaruv → 🛠 Admin panel,
        # skanerning o'z ishlari → 🎛 Skaner paneli.
        kb = [
            [KeyboardButton(text=BTN_ADMIN_PANEL), KeyboardButton(text=BTN_SCAN_PANEL)],
            [KeyboardButton(text=BTN_ACCOUNT), KeyboardButton(text=BTN_TOGGLE)],
        ]
    else:
        kb = user_menu_keyboard()
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


CLOSE_BUTTON_TEXT = "❌ Yopish"


def _close_button() -> InlineKeyboardButton:
    """Har bir inline menyuni yopish tugmasi (xabarni o'chiradi)."""
    return InlineKeyboardButton(text=CLOSE_BUTTON_TEXT, callback_data="close")


def admin_panel_keyboard() -> list:
    """🛠 Admin panel: foydalanuvchilar, arizalar, kalitlar, statistika."""
    return [
        [KeyboardButton(text=BTN_WORDS), KeyboardButton(text=BTN_COUNT)],
        [KeyboardButton(text=BTN_USERS), KeyboardButton(text=BTN_APPLICATIONS)],
        [KeyboardButton(text=BTN_BROADCAST), KeyboardButton(text=BTN_STATS)],
        [KeyboardButton(text=BTN_DIAG)],
        [KeyboardButton(text=BTN_MAIN_MENU)],
    ]


def scan_panel_keyboard(uid: int) -> list:
    """🎛 Skaner paneli: o'z guruhlari, test, shaxsiy Stop/Start."""
    toggle = (
        BTN_SCAN_PAUSE
        if get_user_scanner_enabled(uid)
        else BTN_SCAN_RESUME
    )
    return [
        [KeyboardButton(text=toggle)],
        [KeyboardButton(text=BTN_GROUP_ADD), KeyboardButton(text=BTN_GROUPS)],
        [KeyboardButton(text=BTN_TEST), KeyboardButton(text=BTN_BLOCKED)],
        [KeyboardButton(text=BTN_ACCOUNT), KeyboardButton(text=BTN_MAIN_MENU)],
    ]


def user_menu_keyboard(connected: bool = True, scanner_enabled: bool = True):
    """Foydalanuvchi menyusi va shaxsiy skaner boshqaruvi."""
    if not connected:
        return [
            [KeyboardButton(text=BTN_LOGIN)],
            [KeyboardButton(text=BTN_STATS)],
        ]
    toggle = BTN_SCAN_PAUSE if scanner_enabled else BTN_SCAN_RESUME
    return [
        # Umumiy Stop/Start — menyuning ENG TEPASIDA, alohida qatorda
        [KeyboardButton(text=toggle)],
        [KeyboardButton(text=BTN_GROUP_ADD), KeyboardButton(text=BTN_GROUPS)],
        [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_ACCOUNT)],
        [KeyboardButton(text=BTN_BLOCKED)],
    ]


def format_date(ts) -> str:
    if not ts:
        return "—"
    return time.strftime("%d.%m.%Y", time.localtime(int(ts)))


def subscription_text(user_row) -> str:
    """Foydalanuvchi tarif holati matni."""
    now = int(time.time())
    if not user_row:
        return "💳 Tarif: faol emas"
    _uid, _name, _uname, blocked, expires, _created = user_row
    if blocked:
        return "⛔ Hisobingiz bloklangan. Admin bilan bog'laning."
    if expires and expires > now:
        days = (expires - now + 86399) // 86400
        return (
            f"💳 Tarif: ✅ faol\n"
            f"📅 Tugash sanasi: <b>{format_date(expires)}</b> "
            f"({days} kun qoldi)"
        )
    return "💳 Tarif: ❌ faol emas (muddati tugagan yoki yoqilmagan)"


def _tariff_active_for_scan(user_id: int, expires) -> bool:
    """Skaner uchun tarif gate: admin ozod, oddiy foydalanuvchida muddat tekshiriladi."""
    return is_admin(user_id) or bool(expires and int(expires) > int(time.time()))


def _inactive_tariff_scan_note() -> str:
    return (
        "ℹ️ Tarif faol emasligi skanerni o‘zi to‘xtatmaydi. Start, Telegram "
        "sessiyasi, tizim, kuzatuvdagi guruh va filtr shartlari bajarilsa, "
        "mos xabar uchun faqat umumiy bildirishnoma yuborishga uriniladi; "
        "mijoz tafsilotlari yashiriladi. Yetkazilishi Telegram/Bot API ga bog‘liq."
    )


def _scanner_filter_condition(user_id: int, keywords=None) -> tuple[bool, str]:
    """Aniq imkonsiz shartlarni topadi; real xabar mosligini kafolatlamaydi."""
    words = list(get_keywords() if keywords is None else keywords)
    if not words:
        return False, "❌ Kalit so‘zlar kiritilmagan"

    if get_match_mode() == "weight":
        threshold = get_user_score_threshold(user_id)
        positive_ceiling = sum(
            max(0.0, float(weight))
            for _word, weight, _strict in get_keywords_weighted()
        )
        if threshold > positive_ceiling:
            return False, (
                f"⚠️ Ball chegarasi: <b>{threshold:g}</b>, ammo ijobiy "
                f"kalitlarning eng yuqori jami <b>{positive_ceiling:g}</b> — "
                "bu shartdan xabar o‘ta olmaydi"
            )
        return True, (
            f"✅ Ball chegarasi: <b>{threshold:g}</b> "
            f"(ijobiy kalitlarning yuqori chegarasi: {positive_ceiling:g}; "
            f"kalitlar: {len(words)} ta)"
        )

    required = get_user_match_count(user_id)
    if required > len(words):
        return False, (
            f"⚠️ Kamida {required} ta kalit kerak, lekin kalitlar "
            f"{len(words)} ta — shart bajarilmaydi"
        )
    return True, (
        f"✅ Shart: kamida {required} ta kalit mos kelishi kerak "
        f"(kalitlar: {len(words)} ta)"
    )


def _scanner_working_line(
    *, blocked: bool, awaiting: bool, session_enc, session_status: str | None,
    system_on: bool, scanner_enabled: bool, client_online: bool,
    active_group_count: int, condition_ok: bool, tariff_active: bool,
) -> str:
    """Filtr va sessiya gate'lariga mos readiness matni; yetkazishni va'dalamaydi."""
    status = (session_status or "none").lower()
    if not system_on:
        return "⏸ Skaner to‘xtatilgan — admin tizimni umumiy o‘chirgan"
    if blocked:
        return "❌ Ishlamaydi — foydalanuvchi bloklangan"
    if awaiting:
        return "⏳ Ishga tayyor emas — akkaunt admin tasdig‘ini kutmoqda"
    if not session_enc:
        return "❌ Ishlamaydi — Telegram akkaunt ulanmagan"
    if status == "invalid":
        return "❌ Ishlamaydi — Telegram sessiyani bekor qilgan, qayta ulang"
    if status == "mismatch":
        return "❌ Ishlamaydi — sessiya boshqa akkauntga tegishli, qayta ulang"
    if not scanner_enabled:
        return "⏸ Ishlamaydi — foydalanuvchi Stop bosgan; Start bosing"
    if not client_online:
        if status in {"temporary", "error"}:
            return "⏳ Ishga tayyor emas — sessiya vaqtincha uzilgan, qayta ulanish kutilmoqda"
        return "⚠️ Ishga tayyor emas — Telegram sessiya clienti offline"
    if active_group_count <= 0:
        return "❌ Ishlamaydi — faol va kuzatuvga tayyor guruh yo‘q"
    if not condition_ok:
        return "❌ Ishlamaydi — hozirgi kalit/ball shartidan xabar o‘ta olmaydi"
    if not tariff_active:
        return (
            "🟡 Skaner sozlamalari tayyor — tarif faol emas; mos xabar uchun "
            "faqat umumiy bildirishnoma yuborishga uriniladi"
        )
    return "✅ Sozlamalar tayyor — mos xabar uchun bildirishnoma yuborishga uriniladi"


def menu_for(user_id: int):
    """Rolga mos menyu: admin — boshqaruv, oddiy — foydalanuvchi menyusi."""
    if is_admin(user_id):
        return main_menu(admin=True)
    return user_menu_for(user_id)


# Sessiya holatlari: Telegram sessiyani bekor qilgan bo'lsa qayta login kerak
_BROKEN_SESSION_STATES = {"invalid", "mismatch"}


def session_broken(user_id: int) -> bool:
    """Sessiya bor, lekin Telegram uni bekor qilgan (qayta ulash kerak)."""
    row = get_user_full(user_id)
    if not row:
        return False
    return bool(row[8]) and (row[11] or "").lower() in _BROKEN_SESSION_STATES


def user_connected(user_id: int) -> bool:
    """Akkaunt haqiqatan ishlayaptimi (sessiya bor VA bekor qilinmagan)."""
    row = get_user_full(user_id)
    if not row or not row[8] or row[10]:
        return False
    return (row[11] or "").lower() not in _BROKEN_SESSION_STATES


async def _check_saved_session_on_request(user_id: int) -> str:
    try:
        import scanner_manager
        return await scanner_manager.check_owner_session_on_request(user_id)
    except Exception:
        logger.warning("Sessiya holatini tekshirib bo'lmadi")
        return "temporary"


def user_menu_for(user_id: int) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=user_menu_keyboard(
            connected=user_connected(user_id),
            scanner_enabled=get_user_scanner_enabled(user_id),
        ),
        resize_keyboard=True,
    )


def account_status_text(user_id: int) -> str:
    row = get_user_full(user_id)
    if not row:
        return "📱 Akkaunt ulanmagan."
    (_uid, _name, _uname, blocked, expires, _created, full_name,
     phone, session_enc, pending_enc, awaiting, status, _warn, last_found,
     _scanner_on) = row
    status_code = (status or "none").lower()
    if awaiting:
        conn = "⏳ Login qilingan — admin tasdig'i kutilmoqda"
    elif not session_enc:
        conn = "❌ Telegram akkaunt ulanmagan"
    elif status_code == "invalid":
        # Telegram sessiyani bekor qilgan (boshqa qurilmadan chiqarilgan,
        # parol o'zgargan yoki akkaunt cheklangan) — skaner ishlamaydi.
        conn = (
            "❌ bekor qilingan — Telegram bu sessiyani uzib qo'ygan, "
            "shuning uchun xabar kelmaydi. Pastdagi 🔑 tugma bilan "
            "qaytadan ulang"
        )
    elif status_code == "mismatch":
        conn = "⚠️ boshqa akkauntga tegishli — qayta ulash kerak"
    elif status_code in {"temporary", "error"}:
        conn = "⏳ ulanishda vaqtinchalik muammo — qayta ulanishga uriniladi"
    else:
        conn = "✅ Telegram sessiya saqlangan"
    phone_text = phone or "—"
    if phone and len(phone) > 6:
        phone_text = phone[:4] + " *** " + phone[-2:]
    last = (
        time.strftime("%d.%m.%Y %H:%M", time.localtime(last_found))
        if last_found else "hali yo'q"
    )
    groups = get_user_groups(user_id)
    active_group_count = sum(1 for group in groups if group[6] == "ok" and group[5] == 1)
    condition_ok, condition_text = _scanner_filter_condition(user_id)
    try:
        import scanner_manager

        client_online = scanner_manager.is_client_online(user_id)
    except Exception:
        client_online = False
    tariff_active = _tariff_active_for_scan(user_id, expires)
    working_line = _scanner_working_line(
        blocked=bool(blocked), awaiting=bool(awaiting), session_enc=session_enc,
        session_status=status_code, system_on=get_setting("is_active") == "1",
        scanner_enabled=bool(_scanner_on), client_online=client_online,
        active_group_count=active_group_count, condition_ok=condition_ok,
        tariff_active=tariff_active,
    )
    subscription_line = (
        "💳 Tarif: 👑 admin — tarif talab qilinmaydi"
        if is_admin(user_id)
        else subscription_text(get_user(user_id))
        + "\n\nTarif masalasi admin bilan og'zaki hal qilinadi."
    )
    if not is_admin(user_id) and not blocked and not tariff_active:
        subscription_line += "\n\n" + _inactive_tariff_scan_note()
    return (
        "📱 <b>Akkaunt holati</b>\n\n"
        f"👤 Ism: <b>{html.escape(full_name or _name or '—')}</b>\n"
        f"📞 Telefon: <b>{html.escape(phone_text)}</b>\n"
        f"🔐 Sessiya: {conn}\n"
        f"📡 Skaner sozlamasi: {'▶️ yoniq' if _scanner_on else '⏸ oʻchirilgan'}\n"
        f"🧪 Skaner holati: <b>{working_line}</b>\n"
        f"🔔 {condition_text}\n\n"
        f"{subscription_line}\n"
        f"🕐 Oxirgi topilgan xabar: {last}"
    )


def system_on_keyboard():
    """Tizim to'xtatilgan bo'lsa — bir bosishda yoqish tugmasi."""
    if get_setting("is_active") == "1":
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="▶️ Tizimni yoqish", callback_data="sys:on"),
    ]])


def current_status_text() -> str:
    """Menyudagi qisqa holat + to'xtatilgan bo'lsa ogohlantirish."""
    text = (
        f"🔑 Kalitlar soni: <b>{len(get_keywords())}</b> ta\n"
        + (f"🔔 Standart ball chegarasi: <b>{get_score_threshold():g}</b>"
           if get_match_mode() == "weight" else
           f"🔔 Xabar sharti: kamida <b>{get_match_count()}</b> ta kalit")
    )
    if get_setting("is_active") != "1":
        # Eng ko'p uchraydigan chalg'ituvchi holat: tizim o'chirilgan,
        # logda hamma xabar "system: to'xtatilgan" bo'lib turadi.
        text += (
            "\n\n⏸ <b>TIZIM TO'XTATILGAN</b> — hech kimga xabar "
            "berilmayapti.\nYoqish: <b>" + BTN_TOGGLE + "</b> tugmasi."
        )
    return text


class MenuEscapeMiddleware(BaseMiddleware):
    """Menyu tugmasi bosilganda FSM holatini tozalaydi.

    Muammo: odam ➕ Guruh qo'shish ni bosib, keyin boshqa menyu tugmasini
    bossa — matn avvalgi holat handleriga tushib, u jimgina holatni
    tozalab qaytarardi. Natijada tugma "birinchi bosishda ishlamaydi"
    bo'lib qolardi. Endi holat oldindan tozalanadi va tugma darhol
    o'z ishini bajaradi.
    """

    async def __call__(self, handler, event, data):
        state = data.get("state")
        text = (getattr(event, "text", None) or "").strip()
        if state is not None and text in MENU_BUTTONS | _LEGACY_BUTTONS:
            try:
                await state.clear()
                # StateFilter "raw_state" ni data'dan o'qiydi — u yangilangan
                # bo'lishi shart, aks holda eski holat handleri baribir
                # ushlab qoladi va tugma jim qoladi.
                data["raw_state"] = None
            except Exception:
                logger.exception("Holatni tozalash (menyu tugmasi)")
        return await handler(event, data)


class PrivateChatOnlyMiddleware(BaseMiddleware):
    """Guruh va kanalda bot JIM.

    Botning ishi — foydalanuvchi bilan **shaxsiy chatda** ishlash. Guruhda
    u faqat skanerlaydi (skanerlash foydalanuvchining o'z sessiyasi orqali
    bo'ladi), ya'ni guruhga hech qanday menyu, javob yoki tugma yuborilmaydi.
    Ilgari ``Tushunmadim`` va menyular guruhga tushib, uni to'ldirardi.
    """

    @staticmethod
    def _is_private(event) -> bool:
        chat = getattr(event, "chat", None)
        if chat is None:
            message = getattr(event, "message", None)
            chat = getattr(message, "chat", None)
        if chat is None:
            return True
        return getattr(chat, "type", "private") == "private"

    async def __call__(self, handler, event, data):
        if not self._is_private(event):
            logger.info("[GURUH] xabar e'tiborsiz qoldirildi (bot guruhda jim)")
            return None
        return await handler(event, data)


bot = Bot(token=BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()
dp.message.outer_middleware(PrivateChatOnlyMiddleware())
dp.callback_query.outer_middleware(PrivateChatOnlyMiddleware())
dp.message.outer_middleware(MenuEscapeMiddleware())


@dp.callback_query(AdminFilter(), F.data == "sys:on")
async def system_on_callback(callback: types.CallbackQuery):
    """Inline «▶️ Tizimni yoqish» — o'chirgichni bir bosishda yoqadi."""
    set_setting("is_active", "1")
    logger.info("[SYSTEM] admin tomonidan yoqildi (%s)", callback.from_user.id)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            "▶️ <b>Tizim yoqildi</b> — endi skanerlari yoniq guruhlar "
            "ishlaydi.\n\n" + current_status_text(),
            parse_mode="HTML",
            reply_markup=main_menu(admin=True),
        )
    except Exception:
        logger.exception("Tizimni yoqish javobi")
    await callback.answer("▶️ Tizim yoqildi")


@dp.message(AdminFilter(), F.text == BTN_ADMIN_PANEL)
async def open_admin_panel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🛠 <b>Admin panel</b>\n\n"
        "Kalit so'zlar, xabar sharti, foydalanuvchilar, arizalar, "
        "xabar yuborish va statistika.\n\n"
        "🧾 <b>Diagnostika</b> — oxirgi log qatorlari fayl bo'lib keladi.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=admin_panel_keyboard(), resize_keyboard=True
        ),
    )


def state_header() -> str:
    """Diagnostika faylining boshidagi holat qatori.

    Eng ko'p uchraydigan chalg'ituvchi holat — **tizim to'xtatilgan**
    bo'lishi: logda hamma xabar ``skip ... system`` bo'lib turadi.
    Shuning uchun holat faylning eng boshida yoziladi.
    """
    try:
        active = get_setting("is_active") == "1"
        system = "🟢 yoniq" if active else "🔴 TO'XTATILGAN (Tizim tugmasi)"
        keywords = len(get_keywords())
        threshold = get_score_threshold()
        groups = [g for g in get_all_user_groups() if g[5] == 1]
        try:
            import scanner_manager as _sm

            online = len(_sm.online_user_ids())
            diag = _sm.scan_diagnostics(ADMIN_ID)
            events = diag.get("events", 0)
        except Exception:
            online, events = -1, -1
        return (
            f"tizim: {system}\n"
            f"kalitlar: {keywords} ta · chegara: {threshold:g} · "
            f"rejim: {get_match_mode()}\n"
            f"faol guruhlar: {len(groups)} ta · sessiyalar: {online} ta\n"
            f"ko'rilgan xabar: {events}\n"
        )
    except Exception:
        logger.exception("Holat sarlavhasi")
        return ""


@dp.message(AdminFilter(), F.text == BTN_DIAG)
async def send_diagnostics(message: types.Message, state: FSMContext):
    """🧾 Diagnostika — oxirgi log qatorlari ``.txt`` bo'lib keladi."""
    await state.clear()
    text = logbuffer.tail(300)
    if not text.strip():
        await message.answer(
            "🧾 Log hozircha bo'sh.\n\nBot yaqinda qayta ishga tushgan "
            "bo'lishi mumkin — bir necha xabar o'tgach yana urinib ko'ring."
        )
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    body = (
        "# Diagnostika\n"
        f"sana: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"qatorlar: {len(text.splitlines())}\n"
        + state_header()
        + "\n"
        + text
        + "\n"
    ).encode("utf-8")
    await message.answer_document(
        BufferedInputFile(body, filename=f"diagnostika-{stamp}.txt"),
        caption="🧾 Oxirgi log qatorlari (telefon raqamlar [raqam] ga "
                "almashtirilgan).",
    )


@dp.message(AdminFilter(), F.text == BTN_SCAN_PANEL)
async def open_scan_panel(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🎛 <b>Skaner paneli</b>\n\n"
        "O'z guruhlaringiz, skaner testi va shaxsiy Stop/Start shu yerda. "
        "Bu tugmalar faqat sizning akkauntingizga ta'sir qiladi.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=scan_panel_keyboard(message.from_user.id),
            resize_keyboard=True,
        ),
    )


@dp.message(F.text == BTN_MAIN_MENU)
async def back_to_main_menu(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🏠 Asosiy menyu",
        reply_markup=menu_for(message.from_user.id),
    )

@dp.callback_query(F.data == "close")
async def close_inline_menu(callback: types.CallbackQuery, state: FSMContext):
    """❌ Yopish — inline menyu va uning klaviaturasi o'chiriladi."""
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        # Juda eski xabarni Telegram o'chirishga ruxsat bermasligi mumkin.
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    await callback.answer("Yopildi")


# DIQQAT: global admin filtri YO'Q — oddiy foydalanuvchilar ham botni
# ishlatadi. Har bir admin handlerida alohida AdminFilter() turadi.


# --- Handlers ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user = message.from_user
    # Har bir foydalanuvchi bazaga yoziladi (admin ro'yxatda ko'radi)
    is_new = get_user(user.id) is None
    upsert_user(user.id, user.first_name or "", user.username or "")

    if is_admin(user.id):
        await message.answer(
            "Assalomu alaykum, Admin! 👑 Boshqaruv paneli.\n\n"
            + current_status_text(),
            parse_mode="HTML",
            reply_markup=main_menu(admin=True),
        )
        # Tizim to'xtatilgan bo'lsa — bir bosishda yoqish tugmasi.
        extra = system_on_keyboard()
        if extra is not None:
            await message.answer(
                "⏸ <b>Tizim hozir to'xtatilgan</b> — hech kimga xabar "
                "berilmayapti.",
                parse_mode="HTML",
                reply_markup=extra,
            )
        return

    if is_new and ADMIN_ID:
        try:
            await bot.send_message(
                ADMIN_ID,
                "🆕 <b>Yangi foydalanuvchi!</b>\n\n"
                f"👤 {html.escape(user.first_name or '')} "
                f"(@{html.escape(user.username or 'yoʻq')})\n"
                f"🆔 <code>{user.id}</code>\n\n"
                "Tarif yoqish: 👥 Foydalanuvchilar bo'limidan.",
                parse_mode="HTML",
            )
        except Exception:
            logger.exception("Yangi foydalanuvchi haqida adminga yuborilmadi")

    session_check = await _check_saved_session_on_request(user.id)
    row = get_user(user.id)
    session_notice = (
        "\n\n🔑 Telegram sessiyangiz mavjud emas yoki bekor qilingan. Login tugmasi orqali ulang."
        if session_check in {"missing", "invalid"} else
        "\n\n⏳ Sessiya holati hozir tekshirilmadi; keyinroq qayta urinib ko'ring."
        if session_check == "temporary" else ""
    )
    await message.answer(
        "Assalomu alaykum! 👋 Mijozlar xabarlarini qabul qilish "
        "botiga xush kelibsiz.\n\n"
        + subscription_text(row)
        + "\n\nTarif faol bo'lsa, odatiy mos xabar tafsilotlari ko'rinadi; himoyalangan xabarlarda Telegram cheklovlari amal qiladi. Tarif faol bo'lmasa skaner to'xtamaydi va faqat umumiy bildirishnomaga urinadi. Buning uchun sessiya, Start, tizim, faol guruh va filtr shartlari bajarilishi kerak; yetkazilish Telegram/Bot API ga bog'liq."
        + session_notice,
        parse_mode="HTML",
        reply_markup=user_menu_for(user.id),
    )


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    await login_cleanup(message.from_user.id)
    await message.answer(
        "Bekor qilindi.",
        reply_markup=(
            main_menu(admin=True)
            if is_admin(message.from_user.id)
            else user_menu_for(message.from_user.id)
        ),
    )


# --- Oddiy foydalanuvchi: registratsiya (QR siz), akkaunt, guruhlar, statistika ---

def _numpad_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for chunk in (("1", "2", "3"), ("4", "5", "6"), ("7", "8", "9")):
        rows.append([
            InlineKeyboardButton(text=d, callback_data=f"code:{d}") for d in chunk
        ])
    rows.append([
        InlineKeyboardButton(text="⌫", callback_data="code:back"),
        InlineKeyboardButton(text="0", callback_data="code:0"),
        InlineKeyboardButton(text="✅", callback_data="code:ok"),
    ])
    rows.append([InlineKeyboardButton(text="❌ Bekor qilish", callback_data="code:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _numpad_text(buffer: str, length: int = 5) -> str:
    dots = "●" * len(buffer) + "○" * max(0, length - len(buffer))
    return (
        "🔐 <b>Telegram tasdiq kodini kiriting</b>\n\n"
        f"<code>{dots}</code>\n\n"
        "Kod faqat quyidagi raqamli tugmalar bilan teriladi. "
        "Kodni oddiy xabar qilib yubormang."
    )


async def _send_code_pad(message, state, buffer, length):
    sent = await message.answer(_numpad_text(buffer, length), parse_mode="HTML",
                                reply_markup=_numpad_keyboard())
    await state.update_data(code_message_id=sent.message_id)


@dp.message(F.text == BTN_LOGIN)
async def begin_login(message: types.Message, state: FSMContext, user_id: int | None = None):
    uid = user_id or message.from_user.id
    # Admin ham o'z akkauntini ulaydi — shu bilan skaner va xatolarni
    # o'z ko'zi bilan kuzatadi. Tasdiqlash talab qilinmaydi (o'zi admin).
    try:
        row = get_user_full(uid)
        if row is None:
            # Eski menyudan /start siz kirish yoki jarayonda o'chirilgan qator.
            # Faqat yo'q qatorni yaratamiz, mavjud yozuvga tegmaymiz.
            ensure_user_exists(uid)
            row = get_user_full(uid)
    except Exception:
        logger.warning("Login uchun foydalanuvchi qatorini tekshirib bo'lmadi")
        row = None
    if row is None:
        await message.answer("❌ Ro'yxatdan o'tishni boshlashda xato. Admin bilan bog'laning.")
        return
    if row[3]:
        await message.answer("⛔ Hisobingiz bloklangan. Admin bilan bog'laning.")
        return
    if row and row[10]:
        await message.answer(
            "⏳ Arizangiz admin tasdig'ini kutmoqda.",
            reply_markup=menu_for(uid),
        )
        return
    if row and row[8]:
        if session_broken(uid):
            # Telegram sessiyani bekor qilgan: eski yozuvni tozalab, yangi
            # login boshlaymiz. Aks holda "allaqachon ulangan" deb qolib,
            # qayta ulashning iloji bo'lmasdi.
            clear_session(uid)
            await message.answer(
                "♻️ Eski sessiya bekor qilingan — uni tozaladim, endi "
                "qaytadan ulanamiz."
            )
            row = get_user_full(uid)
        else:
            # Tirik sessiya: tasodifan almashtirib yubormaslik uchun
            # tasdiq so'raymiz.
            await message.answer(
                "✅ Akkauntingiz allaqachon ulangan.\n\n"
                + account_status_text(uid),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="🔄 Boshqa akkaunt bilan qayta ulash",
                        callback_data="relogin:1",
                    )
                ]]),
            )
            return
    await login_cleanup(uid)
    if row and row[6] and row[7]:
        # Ism/telefon bor — darhol kod so'raymiz
        try:
            length = await request_code(uid, row[7])
        except LoginError as e:
            await message.answer(str(e), reply_markup=menu_for(uid))
            return
        if length == 0:
            await state.update_data(phone=row[7])
            await state.set_state(Registration.verifying)
            await _try_code(message, state, uid, "")
            return
        await state.set_state(Registration.code)
        await state.update_data(code_buffer="", code_length=length, phone=row[7])
        await _send_code_pad(message, state, "", length)
        return
    await state.set_state(Registration.full_name)
    await message.answer(
        "👤 Ism va familiyangizni <b>bitta xabarda</b> yozing.\n"
        "Masalan: <i>Ali Valiyev</i>\n\nBekor qilish: /cancel",
        parse_mode="HTML",
    )


@dp.message(StateFilter(Registration.full_name), F.text)
async def reg_full_name(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    name = " ".join((message.text or "").split())
    if not validate_full_name(name):
        await message.answer("⚠️ Ism va familiyani to'liq yozing. Masalan: <i>Ali Valiyev</i>", parse_mode="HTML")
        return
    try:
        saved = set_registration_info(message.from_user.id, name)
    except Exception:
        logger.warning("Registratsiya ma'lumotini saqlab bo'lmadi")
        saved = False
    if not saved:
        await state.clear()
        await message.answer("❌ Ma'lumot saqlanmadi. /start ni bosib, loginni qayta boshlang.")
        return
    await state.set_state(Registration.phone)
    await message.answer(
        f"✅ {html.escape(name)}\n\n📱 Telefon raqamingizni yuboring:\n"
        "Format: <code>+998XXXXXXXXX</code>",
        parse_mode="HTML",
    )


@dp.message(StateFilter(Registration.phone), F.text)
async def reg_phone(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    uid = message.from_user.id
    phone = validate_phone(message.text or "")
    if not phone:
        await message.answer("⚠️ Format noto'g'ri. Masalan: <code>+998901234567</code>", parse_mode="HTML")
        return
    owner = get_user_by_phone(phone)
    if owner and owner[0] != uid:
        await message.answer("⚠️ Bu telefon boshqa foydalanuvchiga tegishli.")
        return
    row = get_user_full(uid)
    try:
        saved = bool(row and row[6] and set_registration_info(uid, row[6], phone))
    except Exception:
        logger.warning("Registratsiya ma'lumotini saqlab bo'lmadi")
        saved = False
    if not saved:
        await state.clear()
        await message.answer("❌ Ma'lumot saqlanmadi. /start ni bosib, loginni qayta boshlang.")
        return
    try:
        length = await request_code(uid, phone)
    except LoginError as e:
        await state.clear()
        await message.answer(str(e), reply_markup=user_menu_for(uid))
        return
    if length == 0:
        await state.update_data(phone=phone)
        await state.set_state(Registration.verifying)
        await _try_code(message, state, uid, "")
        return
    await state.set_state(Registration.code)
    await state.update_data(code_buffer="", code_length=length, phone=phone)
    await _send_code_pad(message, state, "", length)


# Bir foydalanuvchining ketma-ket bosishlari FSM holatini bir vaqtda
# o'zgartirmaydi. Zaif havola bo'sh qulflarning cheksiz yig'ilishini oldini oladi.
_code_locks = weakref.WeakValueDictionary()
_code_render_jobs = {}
_code_render_tasks = {}


def _code_lock(uid: int):
    lock = _code_locks.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        _code_locks[uid] = lock
    return lock


def _queue_code_render(uid, state, message):
    previous = _code_render_jobs.get(uid)
    revision = previous[2] + 1 if previous else 1
    _code_render_jobs[uid] = (state, message, revision)
    if uid not in _code_render_tasks:
        _code_render_tasks[uid] = asyncio.create_task(_render_code_pad(uid))


async def _render_code_pad(uid):
    """Tez bosishlarni birlashtirib faqat nuqtalarni yangilaydi; kod loglanmaydi."""
    try:
        while uid in _code_render_jobs:
            await asyncio.sleep(0.15)
            job = _code_render_jobs.get(uid)
            if job is None:
                return
            state, message, revision = job
            if await state.get_state() != Registration.code.state:
                _code_render_jobs.pop(uid, None)
                return
            data = await state.get_data()
            try:
                await message.edit_text(
                    _numpad_text(data.get("code_buffer", ""), int(data.get("code_length") or 5)),
                    parse_mode="HTML", reply_markup=_numpad_keyboard(),
                )
            except Exception:
                # Ekran yangilanmasa ham FSM buferi saqlanadi; maxfiy qiymat loglanmaydi.
                pass
            latest = _code_render_jobs.get(uid)
            if latest is None or latest[2] == revision:
                _code_render_jobs.pop(uid, None)
                return
    finally:
        if _code_render_tasks.get(uid) is asyncio.current_task():
            _code_render_tasks.pop(uid, None)


async def _stop_code_render(uid):
    _code_render_jobs.pop(uid, None)
    task = _code_render_tasks.pop(uid, None)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@dp.callback_query(StateFilter(Registration.code), F.data.startswith("code:"))
async def code_numpad(callback: types.CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    action = callback.data.split(":", 1)[1]
    result = ""
    code = None
    # Qulf olinishi tarmoq javobini kutishdan oldin: har bir callback uchun
    # state tekshiriladi, hatto filter oldinroq o'tgan bo'lsa ham.
    async with _code_lock(uid):
        if await state.get_state() != Registration.code.state:
            result = "inactive"
        else:
            data = await state.get_data()
            buffer = data.get("code_buffer", "")
            length = int(data.get("code_length") or 5)
            if (data.get("code_message_id") is None
                    or getattr(callback.message, "message_id", None) != data["code_message_id"]):
                result = "inactive"
            elif action == "cancel":
                await state.clear()
                result = "cancel"
            elif action == "ok":
                if len(buffer) != length:
                    result = "incomplete"
                else:
                    code = buffer
                    await state.update_data(code_buffer="")
                    await state.set_state(Registration.verifying)
                    result = "verify"
            elif action == "back" or (len(action) == 1 and action in "0123456789"):
                if action == "back":
                    buffer = buffer[:-1]
                elif len(buffer) < length:
                    buffer += action
                await state.update_data(code_buffer=buffer)
                _queue_code_render(uid, state, callback.message)
            else:
                result = "invalid"

    if result == "incomplete":
        await callback.answer("Kodni to'liq kiriting.", show_alert=True)
    elif result in {"inactive", "invalid"}:
        await callback.answer("Bu tugma hozir faol emas.")
    elif result == "cancel":
        await callback.answer("Bekor qilindi")
        await _stop_code_render(uid)
        await login_cleanup(uid)
        await callback.message.edit_text("❌ Login bekor qilindi.")
    elif result == "verify":
        await callback.answer("Tekshirilmoqda...")
        await _stop_code_render(uid)
        await _try_code(callback.message, state, uid, code)
    else:
        await callback.answer()


@dp.callback_query(F.data.startswith("code:"))
async def inactive_code_numpad(callback: types.CallbackQuery):
    await callback.answer("Bu tugma hozir faol emas.")


async def _try_code(message: types.Message, state: FSMContext, uid: int, code: str):
    status, _client, me = await sign_in_code(uid, code)
    if status == "ok":
        error = validate_account(uid, me, (await state.get_data()).get("phone", ""))
        if error:
            await login_cleanup(uid)
            await state.clear()
            await message.answer(error, reply_markup=user_menu_for(uid))
            return
        await _complete_signed_in(message, state, uid)
        return
    if status == "password":
        await state.set_state(Registration.password)
        await message.answer(
            "🔐 Ikki bosqichli parolingizni (2FA) yuboring.\n"
            "Xabaringiz darhol o'chiriladi. Bekor qilish: /cancel"
        )
        return
    if status == "wrong":
        data = await state.get_data()
        length = int(data.get("code_length") or 5)
        await state.update_data(code_buffer="")
        await state.set_state(Registration.code)
        await message.answer(
            "❌ Kod noto'g'ri. Qayta kiriting:",
            parse_mode="HTML",
        )
        await _send_code_pad(message, state, "", length)
        return
    await login_cleanup(uid)
    await state.clear()
    await message.answer(
        "❌ Kod muddati o'tgan yoki urinishlar tugadi. 🔑 Login dan qayta boshlang.",
        reply_markup=user_menu_for(uid),
    )


@dp.message(StateFilter(Registration.code), F.text)
async def code_as_text(message: types.Message, state: FSMContext):
    """Kodni matn qilib yuborsa — o'chiramiz va ogohlantiramiz (xavfsizlik)."""
    try:
        await message.delete()
    except Exception:
        pass
    data = await state.get_data()
    length = int(data.get("code_length") or 5)
    await message.answer(
        "⚠️ Kodni oddiy xabar qilib yubormang! Raqamli tugmalar bilan tering:",
        parse_mode="HTML",
    )
    await _send_code_pad(message, state, data.get("code_buffer", ""), length)


@dp.message(StateFilter(Registration.password), F.text)
async def reg_password(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    password = message.text or ""
    try:
        await message.delete()
    except Exception:
        pass
    status, _client, me = await sign_in_password(uid, password)
    if status == "ok":
        error = validate_account(uid, me, (await state.get_data()).get("phone", ""))
        if error:
            await login_cleanup(uid)
            await state.clear()
            await message.answer(error, reply_markup=user_menu_for(uid))
            return
        await _complete_signed_in(message, state, uid)
        return
    await login_cleanup(uid)
    await state.clear()
    await message.answer(
        "❌ Parol noto'g'ri yoki login buzildi. 🔑 Login dan qayta boshlang.",
        reply_markup=user_menu_for(uid),
    )


async def _complete_signed_in(message: types.Message, state: FSMContext, uid: int):
    """Login tugadi: sessiya pending (shifrlangan) -> admin tasdig'i."""
    client = take_signed_client(uid)
    if client is None:
        await state.clear()
        await message.answer("❌ Login jarayoni buzildi. Qayta urining.",
                             reply_markup=user_menu_for(uid))
        return
    saved = False
    try:
        data = await state.get_data()
        phone = data.get("phone") or ""
        session_str = client.session.save()
        if phone and session_str:
            saved = set_pending_session(uid, encrypt_session(session_str), expected_phone=phone)
    except Exception:
        # Sessiya, parol, kod yoki exception mazmuni logga tushmasin.
        logger.warning("Login sessiyasini saqlab bo'lmadi")
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    await state.clear()
    if not saved:
        await message.answer(
            "❌ Login tasdiqlandi, ammo sessiyani saqlab bo'lmadi. "
            "Ariza yuborilmadi. Admin bilan bog'laning; qayta urinishdan oldin "
            "Telegram Sozlamalar → Qurilmalar bo'limidagi yangi sessiyani tekshiring."
        )
        return

    # Admin o'zini tasdiqlamaydi: sessiya darhol aktiv bo'ladi va
    # skaner clienti ko'tariladi.
    if is_admin(uid):
        if not approve_pending_session(uid):
            await message.answer("❌ Sessiyani faollashtirib bo'lmadi. Akkaunt holatini tekshiring.")
            return
        started = False
        try:
            import scanner_manager

            started = await scanner_manager.start_user_client(uid)
        except Exception:
            logger.warning("Admin client start (login) xatosi")
        text = (
            "✅ <b>Login muvaffaqiyatli!</b>\n\nAkkaunt ulandi, Telegram "
            "sessiya clienti ishga tushdi. Bu bildirishnoma kelishini "
            "kafolatlamaydi: guruh, Start, umumiy tizim va filtr shartlari "
            "ham tayyor bo'lishi kerak. 📱 Akkaunt holatini tekshiring."
            if started else
            "⚠️ Sessiya saqlandi, ammo Telegram client hozir ishga tushmadi. "
            "📱 Akkaunt holatini tekshiring."
        )
        await message.answer(text, parse_mode="HTML", reply_markup=main_menu(admin=True))
        return

    await message.answer(
        "✅ <b>Login muvaffaqiyatli!</b>\n\n"
        "⏳ Endi admin tasdiqlashini kuting. Tasdiqdan keyin sessiya "
        "ishga tushadi; bildirishnoma uchun Start, umumiy tizim, faol guruh "
        "va mos filtr sharti ham kerak. Tarif faol bo'lmasa, faqat umumiy "
        "bildirishnoma yuborishga uriniladi.",
        parse_mode="HTML",
        reply_markup=user_menu_for(uid),
    )
    if ADMIN_ID:
        row = get_user_full(uid)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"regok:{uid}"),
            InlineKeyboardButton(text="❌ Rad etish", callback_data=f"regno:{uid}"),
        ]])
        try:
            await bot.send_message(
                ADMIN_ID,
                "🆕 <b>Ro'yxatdan o'tish arizasi!</b>\n\n"
                f"👤 {html.escape((row[6] or '') if row else '')} "
                f"(@{html.escape((row[2] or 'yoʻq') if row else '')})\n"
                f"📱 {html.escape((row[7] or '') if row else '')}\n"
                f"🆔 <code>{uid}</code>\n\n"
                "Tasdiqlasangiz, sessiya aktiv bo'ladi. Tarif muddatini "
                "keyin foydalanuvchi kartasidan ⏰ orqali berasiz.",
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception:
            logger.exception("Adminga ariza xabari yuborilmadi")


@dp.callback_query(AdminFilter(), F.data.startswith("regok:"))
async def registration_approve(callback: types.CallbackQuery):
    try:
        uid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    row = get_user_full(uid)
    if not row or not row[9]:
        await callback.answer("Pending sessiya topilmadi.", show_alert=True)
        return
    status, me = await check_session(decrypt_session(row[9]))
    if status == "temporary":
        await callback.answer(
            "⏳ Vaqtinchalik xato (Telegram/tarmoq). Sessiya saqlandi — keyinroq qayta bosing.",
            show_alert=True,
        )
        return
    if status != "ok" or not me or me.id != uid:
        # Yaroqsiz yoki boshqa akkaunt: pending tozalanadi, qayta login qiladi
        if status == "ok" and me:
            await revoke_session(decrypt_session(row[9]))
        clear_pending_session(uid)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.answer("❌ Sessiya yaroqsiz/mos emas — tozalandi", show_alert=True)
        try:
            await bot.send_message(uid, "❌ Sessiyangiz tasdiqlanmadi. 🔑 Login dan qayta kiring.")
        except Exception:
            pass
        return
    if not approve_pending_session(uid):
        await callback.answer("Holat o'zgargan.", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("✅ Tasdiqlandi")
    try:
        import scanner_manager
        await scanner_manager.start_user_client(uid)
    except Exception:
        logger.exception("Client start (approve)")
    try:
        await bot.send_message(
            uid,
            "🎉 <b>Hisobingiz tasdiqlandi!</b>\n\n"
            "Endi guruhlaringizni qo'shishingiz mumkin. Tarif faol bo'lsa, odatiy "
            "mos xabar tafsilotlari ko'rinadi; himoyalangan xabarlarda Telegram "
            "cheklovlari amal qiladi. Tarif faol bo'lmasa skaner "
            "to'xtamaydi va faqat umumiy bildirishnoma yuborishga urinadi.\n\n"
            + account_status_text(uid),
            parse_mode="HTML",
            reply_markup=user_menu_for(uid),
        )
    except Exception:
        pass


@dp.callback_query(AdminFilter(), F.data.startswith("regno:"))
async def registration_reject(callback: types.CallbackQuery):
    try:
        uid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    row = get_user_full(uid)
    if row and row[9]:
        await revoke_session(decrypt_session(row[9]))
    delete_user_completely(uid)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("❌ Rad etildi, foydalanuvchi o'chirildi")
    try:
        await bot.send_message(uid, "❌ Ro'yxatdan o'tish arizangiz rad etildi.")
    except Exception:
        pass


# --- Foydalanuvchi: akkaunt holati ---
@dp.message(F.text == BTN_ACCOUNT)
async def account_status(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    session_check = await _check_saved_session_on_request(uid)
    check_note = ("\n\n⏳ Sessiya holati hozir tekshirilmadi; keyinroq qayta urinib ko'ring."
                  if session_check == "temporary" else "")
    # Admin ham o'z akkauntini shu yerdan boshqaradi: menyuda 🔑 Login
    # tugmasi yo'q, u faqat kerak bo'lganda shu ekranda chiqadi.
    if is_admin(uid):
        rows = []
        if user_connected(uid):
            on = get_user_scanner_enabled(uid)
            rows.append([InlineKeyboardButton(
                text="🔴 Skanerimni to'xtatish" if on else "🟢 Skanerimni yoqish",
                callback_data=f"ascan:{1 if on else 0}",
            )])
        else:
            # Sessiya bekor qilingan bo'lsa ham qayta ulash tugmasi shu yerda.
            rows.append([InlineKeyboardButton(
                text="🔑 Akkauntni ulash", callback_data="sess_in")])
        # Sessiya bazada bor, lekin skaner clienti ko'tarilmagan bo'lsa —
        # serverga bormasdan shu yerdan qayta yuklash mumkin.
        rows.append([InlineKeyboardButton(
            text="🔄 Skanerni qayta yuklash", callback_data="sreload")])
        await message.answer(
            account_status_text(uid) + check_note,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
        )
        return
    # Sessiya bekor bo'lsa menyuda 🔑 Login qaytadi — odam qayta ulanadi.
    await message.answer(
        account_status_text(uid) + check_note,
        parse_mode="HTML",
        reply_markup=user_menu_for(uid),
    )


@dp.callback_query(AdminFilter(), F.data == "sreload")
async def scanner_reload_callback(callback: types.CallbackQuery):
    """Skaner clientini qayta yuklaydi (sessiya o'zgarmaydi)."""
    uid = callback.from_user.id
    await callback.answer("Yuklanmoqda...")
    try:
        import scanner_manager

        ok = await scanner_manager.restart_user_client(uid)
    except Exception:
        logger.exception("Skanerni qayta yuklash")
        ok = False
    info = {}
    try:
        import scanner_manager as _sm

        info = _sm.scan_diagnostics(uid)
    except Exception:
        pass
    if ok:
        text = "✅ <b>Skaner qayta yuklandi.</b>\n\n" + account_status_text(uid)
        reply = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🔴 Skanerimni to'xtatish", callback_data="ascan:1")
        ]])
    else:
        reason = info.get("start_error") or "noma'lum sabab"
        text = (
            "❌ <b>Skaner yuklanmadi.</b>\n\n"
            f"Sabab: {html.escape(reason, quote=False)}\n\n"
            "Agar sabab sessiya bilan bog'liq bo'lsa — 🔑 Akkauntni ulash "
            "bilan qayta ulang."
        )
        reply = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔑 Akkauntni ulash", callback_data="sess_in")
        ]])
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=reply)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=reply)


@dp.callback_query(AdminFilter(), F.data.startswith("ascan:"))
async def admin_scanner_toggle(callback: types.CallbackQuery):
    """Admin o'z skanerini yoqadi/o'chiradi (faqat o'ziga ta'sir qiladi)."""
    try:
        current = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato.", show_alert=True)
        return
    enable = current == 0
    set_user_scanner_enabled(callback.from_user.id, enable)
    await callback.answer("🟢 Yoqildi" if enable else "🔴 To'xtatildi")
    try:
        await callback.message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="🔴 Skanerimni to'xtatish" if enable else "🟢 Skanerimni yoqish",
                    callback_data=f"ascan:{1 if enable else 0}",
                )
            ]])
        )
    except Exception:
        pass


@dp.callback_query(F.data == "sess_in")
async def sess_in_callback(callback: types.CallbackQuery, state: FSMContext):
    await callback.answer()
    await begin_login(callback.message, state, user_id=callback.from_user.id)


@dp.callback_query(F.data == "relogin:1")
async def relogin_callback(callback: types.CallbackQuery, state: FSMContext):
    """Mavjud sessiyani tozalab, yangi login boshlaydi."""
    uid = callback.from_user.id
    await callback.answer("Eski sessiya tozalandi")
    try:
        import scanner_manager

        await scanner_manager.stop_user_client(uid)
    except Exception:
        logger.exception("Eski clientni to'xtatish (relogin)")
    clear_session(uid)
    await begin_login(callback.message, state, user_id=uid)


# --- Foydalanuvchi: o'z guruhlari ---
@dp.message(NotAdminFilter(), F.text == BTN_GROUP_ADD)
async def user_ask_group(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if not user_connected(uid):
        await message.answer(
            "Avval Telegram akkauntingizni ulang: 📱 Akkaunt holati → 🔑 Akkauntni ulash",
            reply_markup=user_menu_for(uid),
        )
        return
    await _show_account_groups(message, uid, state)


@dp.message(NotAdminFilter(), StateFilter(AddGroup.waiting_group), F.text)
async def user_save_group(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    uid = message.from_user.id
    value = normalize_group_input(message.text or "")
    if value is None:
        await message.answer("⚠️ Manzil (@username / t.me havola) yoki ID (-100...) yuboring.")
        return
    await state.clear()
    ok, err = add_user_group(uid, value)
    if not ok:
        await message.answer(f"⚠️ {html.escape(err)}", reply_markup=user_menu_for(uid))
        return
    await message.answer(
        f"✅ Guruh qabul qilindi: <b>{html.escape(value)}</b>\n"
        "⏳ Akkauntingiz orqali tekshirilmoqda (odatda 1 daqiqagacha). "
        "Holat: 📋 Guruhlarim",
        parse_mode="HTML",
        reply_markup=user_menu_for(uid),
    )


def _user_group_text(row) -> str:
    gid, owner, input_value, chat_id, title, is_active, status, last_error = row
    name = title or (input_value if _public_group_username(input_value) else "Yopiq guruh")
    if status == "ok" and is_active:
        line = "✅ Kuzatuvda (umumiy Stop menyuda)"
    elif status == "ok":
        line = "⏸ Guruh faol emas"
    elif status == "pending":
        line = "⏳ Tekshirilmoqda..."
    elif status == "left":
        line = (
            "🚪 Ulangan akkaunt guruhda a'zo emas — a'zolik tasdiqlangach "
            "kuzatuv ro'yxatidan avtomatik olinadi."
        )
    elif status == "duplicate":
        line = "🔁 Takror yozuv — bu guruh boshqa qatorda bor, bu yozuv kuzatilmaydi."
    else:
        line = f"⚠️ Xato: {html.escape(str(last_error or 'nomaʼlum'))}"
    return f"👥 <b>{html.escape(name or '')}</b>\n{line}"


def _user_group_keyboard(row) -> InlineKeyboardMarkup:
    # Stop/Start guruhga EMAS — bitta UMUMIY tugma menyuda. Bu yerda
    # faqat o'chirish (va xato bo'lsa qayta tekshirish) qoladi.
    gid, owner, input_value, chat_id, title, is_active, status, last_error = row
    rows = []
    if status in {"ok", "duplicate"}:
        rows.append([
            InlineKeyboardButton(text="🗑 O'chirish", callback_data=f"ugdel:{gid}"),
        ])
    else:
        rows.append([
            InlineKeyboardButton(text="🔄 Qayta tekshirish", callback_data=f"ugrecheck:{gid}"),
            InlineKeyboardButton(text="🗑 O'chirish", callback_data=f"ugdel:{gid}"),
        ])
    rows.append([_close_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(NotAdminFilter(), F.text.in_({BTN_GROUPS, "📋 Guruhlar ro'yxati"}))
async def user_list_groups(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    groups = get_user_groups(uid)
    if not groups:
        await message.answer(
            "Sizda hali guruhlar yo'q. ➕ Guruh qo'shish orqali qo'shing.",
            reply_markup=user_menu_for(uid),
        )
        return
    links = await _load_group_public_links(uid, state)
    text, markup = _group_list_page(groups, 0, links)
    await message.answer(text, parse_mode="HTML", reply_markup=markup,
                         disable_web_page_preview=True)


def _find_user_group(uid: int, gid: int):
    row = get_user_group(gid)
    return row if row and row[1] == uid else None


GROUP_LIST_PAGE_SIZE = 8
GROUP_LIST_LINKS_KEY = "group_list_public_usernames"


async def _load_group_public_links(uid, state):
    """Akkaunt dialoglarini bir marta o'qiydi; keyingi sahifalar shu natijani ishlatadi."""
    try:
        import scanner_manager
        links = await asyncio.wait_for(scanner_manager.list_group_public_usernames(uid), timeout=8)
    except Exception:
        links = None
    await state.update_data(**{GROUP_LIST_LINKS_KEY: links})
    return links


def _public_group_username(value):
    """Faqat ochiq username; maxfiy taklif havolalari ko'rsatilmaydi."""
    value = str(value or '').strip()
    match = re.fullmatch(r'(?:@|https?://t\.me/|t\.me/)([A-Za-z][A-Za-z0-9_]{4,31})/?', value, re.I)
    if match and match.group(1).lower() not in {'joinchat', 'addlist'}:
        return match.group(1)
    return None


def _group_list_page(groups, page, links=None):
    total = len(groups)
    pages = max(1, (total + GROUP_LIST_PAGE_SIZE - 1) // GROUP_LIST_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    start = page * GROUP_LIST_PAGE_SIZE
    active = sum(1 for g in groups if g[6] == 'ok' and g[5])
    lines = [f"📋 <b>Guruhlaringiz — {total} ta</b> (faol: {active})",
             f"Sahifa: {page + 1}/{pages}", ""]
    buttons = []
    for index, row in enumerate(groups[start:start + GROUP_LIST_PAGE_SIZE], start + 1):
        gid, _owner, value, chat_id, title, is_active, status, _error = row
        # Dialoglar olingan bo'lsa faqat aynan shu chat ID ga tegishli joriy
        # username ishlatiladi. Offline paytda eski kiritilgan username tekshirilmagan.
        raw_username = (links.get(str(chat_id)) if chat_id is not None else None) if links is not None else None
        username = _public_group_username('@' + str(raw_username)) if raw_username else None
        if links is None:
            username = _public_group_username(value)
        stored_username = _public_group_username(value)
        name = _short_text(title or ('@' + stored_username if stored_username else f'Guruh #{gid}'), 70)
        display = (f'<a href="https://t.me/{username}">@{html.escape(username)}</a>' if username
                   else ('Ochiq havola yo\'q' if links is not None else 'Havola tekshirilmadi'))
        icon = ('✅' if is_active else '⏸') if status == 'ok' else {
            'pending': '⏳', 'left': '🚪', 'duplicate': '🔁', 'error': '⚠️'
        }.get(status, '⚠️')
        lines.append(f"{index}. {icon} <b>{html.escape(name)}</b>\n   🔗 {display}")
        # Bitta bosishda o'chadi (tasdiqlashsiz). Muammoli guruhda holatni
        # ko'rish va qayta tekshirish uchun yonida ℹ️ tugmasi qoladi.
        row_buttons = [InlineKeyboardButton(text=f"🗑 {index}. {_short_text(name, 38)}",
                                            callback_data=f"ugl:delete:{gid}:{page}")]
        if status not in {'ok', 'duplicate'}:
            row_buttons.append(InlineKeyboardButton(text="ℹ️", callback_data=f"ugl:info:{gid}:{page}"))
        buttons.append(row_buttons)
    if not groups:
        lines.append("Guruhlar ro'yxati bo'sh.")
    lines.extend(["", "✅ Faol · ⏳ Tekshirilmoqda · ⚠️ Xato · 🚪 A'zolik yo'q · 🔁 Takror · ⏸ Faol emas",
                  "Umumiy skaner holati alohida. 🗑 tugmasini bosing — guruh darhol o'chadi."])
    if links is None:
        lines.append("⚠️ Joriy havolalar olinmadi; ko'rsatilgan saqlangan manzillar tekshirilmagan.")
    else:
        lines.append("Ochiq manzili yo'q yoki akkaunt dialogida topilmagan guruhlar havolasiz ko'rsatiladi.")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Oldingi", callback_data=f"ugl:page:{page - 1}"))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(text="Keyingi ➡️", callback_data=f"ugl:page:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="➕ Guruh qo'shish", callback_data="ugl:add:0")])
    buttons.append([_close_button()])
    return '\n'.join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@dp.callback_query(F.data.startswith("ugl:"))
async def group_list_action(callback: types.CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    if not callback.message or callback.message.chat.type != 'private' or callback.message.chat.id != uid:
        await callback.answer("Ro'yxatni shaxsiy chatda oching.", show_alert=True)
        return
    parts = (callback.data or '').split(':')
    try:
        action = parts[1]
        if action in {'page', 'add'} and len(parts) == 3:
            page, gid = int(parts[2]), None
        elif action in {'info', 'ask', 'delete', 'retry'} and len(parts) == 4:
            gid, page = int(parts[2]), int(parts[3])
        else:
            raise ValueError
        if page < 0 or page > 100000 or (gid is not None and gid <= 0):
            raise ValueError
    except (ValueError, IndexError):
        await callback.answer("Noto'g'ri amal.", show_alert=True)
        return
    if action == 'add':
        await _answer_quietly(callback)
        await state.clear()
        await _show_account_groups(callback.message, uid, state)
        return
    if action == 'page':
        await _answer_quietly(callback)
        links = (await state.get_data()).get(GROUP_LIST_LINKS_KEY)
        text, markup = _group_list_page(get_user_groups(uid), page, links)
        await _edit_quietly(callback.message, text, parse_mode='HTML', reply_markup=markup,
                            disable_web_page_preview=True)
        return
    row = _find_user_group(uid, gid)
    if not row:
        await callback.answer("Guruh topilmadi yoki sizniki emas.", show_alert=True)
        return
    # Avval amal bajariladi va tugmaga darhol javob beriladi, keyin xabar
    # yangilanadi: tugma "aylanib" qolmaydi, yangilash xatosi amalni buzmaydi.
    if action in {'delete', 'ask'}:
        # 'ask' — eski xabarlardagi tugma: endi u ham tasdiqlashsiz o'chiradi.
        name = _short_text(row[4] or ('@' + _public_group_username(row[2]) if _public_group_username(row[2]) else f'Guruh #{gid}'), 60)
        delete_user_group_all(gid, uid)
        await _answer_quietly(callback, f"🗑 O'chirildi: {name}")
    elif action == 'retry':
        requeue_user_group(gid, uid)
        await _answer_quietly(callback, "Tekshiruvga qo'yildi")
    else:
        await _answer_quietly(callback)
    if action == 'info':
        buttons = []
        if row[6] not in {'ok', 'duplicate'}:
            buttons.append([InlineKeyboardButton(text="🔄 Qayta tekshirish", callback_data=f"ugl:retry:{gid}:{page}")])
        buttons.append([InlineKeyboardButton(text="🗑 O'chirish", callback_data=f"ugl:delete:{gid}:{page}")])
        buttons.append([InlineKeyboardButton(text="↩️ Ro'yxatga", callback_data=f"ugl:page:{page}")])
        await _edit_quietly(callback.message, _user_group_text(row), parse_mode='HTML',
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
        return
    links = (await state.get_data()).get(GROUP_LIST_LINKS_KEY)
    text, markup = _group_list_page(get_user_groups(uid), page, links)
    await _edit_quietly(callback.message, text, parse_mode='HTML', reply_markup=markup,
                        disable_web_page_preview=True)


async def _answer_quietly(callback: types.CallbackQuery, text: str = "") -> None:
    """Tugmaga javob; kech qolgan javob ("query is too old") amalni buzmaydi."""
    try:
        await callback.answer(text)
    except TelegramBadRequest as exc:
        logger.info("Tugma javobi yuborilmadi: %s", exc)


async def _edit_quietly(message, text: str, **kwargs) -> None:
    """Xabarni yangilaydi; matn o'zgarmagan bo'lsa jim o'tadi.

    Eski xabarni tahrirlab bo'lmasa, yangi xabar sifatida yuboriladi.
    """
    try:
        await message.edit_text(text, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("Xabarni yangilab bo'lmadi, yangisi yuboriladi: %s", exc)
        await message.answer(text, **kwargs)


@dp.callback_query(F.data.startswith("ugdel:"))
async def user_group_delete(callback: types.CallbackQuery):
    uid = callback.from_user.id
    try:
        gid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    row = _find_user_group(uid, gid)
    if not row:
        await callback.answer("Bu guruh sizniki emas.", show_alert=True)
        return
    name = row[4] or row[2]
    delete_user_group_all(gid, uid)
    await _answer_quietly(callback, "O'chirildi")
    await _edit_quietly(
        callback.message,
        f"🗑 Guruh o'chirildi: <b>{html.escape(str(name))}</b>\n"
        "Endi bu guruhdan sizga xabar kelmaydi.",
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("ugrecheck:"))
async def user_group_recheck(callback: types.CallbackQuery):
    uid = callback.from_user.id
    try:
        gid = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    if not _find_user_group(uid, gid):
        await callback.answer("Bu guruh sizniki emas.", show_alert=True)
        return
    requeue_user_group(gid, uid)
    row = get_user_group(gid)
    if row:
        await callback.message.edit_text(
            _user_group_text(row), parse_mode="HTML",
            reply_markup=_user_group_keyboard(row))
    await callback.answer("🔄 Tekshiruvga qo'yildi")


# --- Foydalanuvchi: statistika (faqat o'ziniki) + yordam ---
def _self_stats_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📅 Bugun", callback_data="ustats:today"),
            InlineKeyboardButton(text="🗓 Shu oy", callback_data="ustats:monthly"),
        ],
        [InlineKeyboardButton(text="📊 To'liq", callback_data="ustats:summary")],
        [_close_button()],
    ])


@dp.message(NotAdminFilter(), F.text == BTN_STATS)
async def user_stats(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    groups = get_user_groups(uid)
    active_groups = sum(1 for g in groups if g[6] == "ok" and g[5] == 1)
    text = daily_stats.build_user_stats_text(uid)
    text += (
        f"\n\n👥 Guruhlaringiz: <b>{len(groups)}</b> ta "
        f"(faol: {active_groups} ta)"
    )
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=_self_stats_keyboard(),
    )


@dp.callback_query(NotAdminFilter(), F.data.startswith("ustats:"))
async def user_stats_period(callback: types.CallbackQuery):
    """Foydalanuvchi faqat callback yuborgan o'z akkaunti statistikasini ko'radi."""
    period = callback.data.split(":", 1)[1]
    if period not in {"today", "monthly", "summary"}:
        await callback.answer("Noto'g'ri davr.", show_alert=True)
        return
    await _answer_quietly(callback)
    text = daily_stats.build_user_stats_text(callback.from_user.id, period=period)
    await _edit_quietly(
        callback.message, text, parse_mode="HTML", reply_markup=_self_stats_keyboard()
    )


@dp.message(F.text == BTN_EMOJI_FILTER)
async def removed_emoji_filter_message(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Emoji/stiker filtri olib tashlangan; boshqa filtrlar ishlaydi.",
                         reply_markup=menu_for(message.from_user.id))


@dp.callback_query(F.data.in_({"emoji_filter:on", "emoji_filter:off"}))
async def removed_emoji_filter_callback(callback: types.CallbackQuery):
    await callback.answer("Emoji/stiker filtri olib tashlangan.", show_alert=True)


# --- Foydalanuvchi: UMUMIY Stop/Start (bitta tugma, menyuda) ---
@dp.message(F.text.in_({BTN_SCAN_PAUSE, BTN_SCAN_RESUME}))
async def user_scanner_toggle(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    enable = (message.text or "").strip() == BTN_SCAN_RESUME
    set_user_scanner_enabled(uid, enable)
    if enable:
        # Bu tugma faqat sozlamani o'zgartiradi; sessiya, tarif yoki
        # haqiqiy xabar yetkazilishini tasdiqlamaydi.
        text = ("🟢 <b>Skaner sozlamasi yoqildi.</b>\n"
                "Bu faqat Start sozlamasini o'zgartiradi. Mos bildirishnoma "
                "uchun Telegram sessiyasi onlayn, tizim yoqilgan, guruh "
                "kuzatuvda va filtrga mos xabar bo'lishi kerak. Tarif faol "
                "bo'lmasa ham tarifning o'zi skanerlashni to'xtatmaydi; mos "
                "topilmada mijoz tafsilotlari yashiriladi. Yetkazilishi "
                "Telegram/Bot API ga bog'liq. 📱 Akkaunt holatini tekshiring.")
    else:
        text = ("🔴 <b>Skaner to'xtatildi.</b>\nBarcha guruhlaringizdan "
                "xabar kelishi to'xtaydi (guruhlar o'chmaydi).")
    reply = (
        ReplyKeyboardMarkup(keyboard=scan_panel_keyboard(uid), resize_keyboard=True)
        if is_admin(uid)
        else user_menu_for(uid)
    )
    await message.answer(text, parse_mode="HTML", reply_markup=reply)


# --- Skaner testi: to'liq zanjir hisoboti (test == real skaner) ---
_STATUS_ICON = {"ok": "✅", "fail": "❌", "skip": "⏭", "info": "ℹ️"}
_ORDINAL = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]


def _scan_diag_lines(uid: int) -> list[str]:
    """«Xabar nima uchun kelmayapti?» degan savolga aniq javob.

    Uch holat farqlanadi:
      1. Sessiya guruh xabarlarini UMUMAN ko'rmayapti (0 ta) — muammo
         Telegram/akkaunt tomonda (bildirishnomalar, cheklov, boshqa
         akkaunt), filtrlar aybdor emas.
      2. Ko'ryapti, lekin bizning chat ID ro'yxatida yo'q — guruh
         boshqa akkauntga ulangan yoki chat ID mos emas.
      3. Ko'ryapti va ro'yxatda bor — sabab filtr bosqichlarida.
    """
    try:
        import scanner_manager
    except Exception:
        return []
    try:
        info = scanner_manager.scan_diagnostics(uid)
    except Exception:
        logger.exception("Diagnostika")
        return []

    lines = ["", "📡 <b>Sessiya diagnostikasi</b>"]
    if not info.get("client"):
        reason = info.get("start_error") or ""
        lines.append("❌ Skaner clienti ishga tushmagan (sessiya yuklanmagan)")
        if reason:
            lines.append(f"   Sabab: {html.escape(reason, quote=False)}")
        last_sync = info.get("last_sync") or 0
        if last_sync:
            ago = max(0, int(time.time()) - last_sync)
            lines.append(
                f"   Sync loop: oxirgi tekshiruv {ago} soniya oldin"
            )
        else:
            lines.append(
                "   Sync loop: hali tekshiruv qayd etilmagan; server yaqinda "
                "ishga tushgan bo‘lishi mumkin."
            )
        lines.append(
            "   📱 Akkaunt holati → 🔄 Skanerni qayta yuklash bilan "
            "urinib ko'ring."
        )
        return lines
    if not info.get("connected"):
        lines.append("⚠️ Client yaratilgan, lekin Telegramga ulanmagan")
    update_loop = info.get("update_loop")
    if update_loop == "running":
        lines.append("⚙️ Yangilanish vazifasi ishlayapti; bu xabarlar kelishini kafolatlamaydi.")
    elif update_loop == "stopped":
        lines.append("⚠️ Yangilanish vazifasi to'xtagan; sessiya holatini tekshiring.")
    elif update_loop == "unknown":
        lines.append("ℹ️ Yangilanish vazifasi holati noma'lum.")
    watched = info.get("watched") or []
    lines.append(f"👁 Kuzatilayotgan chatlar: <b>{len(watched)}</b> ta")
    if watched:
        shown = ", ".join(f"<code>{c}</code>" for c in watched[:4])
        more = f" … (+{len(watched) - 4})" if len(watched) > 4 else ""
        lines.append(f"   {shown}{more}")
    seen = info.get("events", 0)
    if seen:
        ts = info.get("last_ts") or 0
        when = (
            time.strftime("%d.%m %H:%M:%S", time.localtime(ts)) if ts else "—"
        )
        lines.append(
            f"📥 Hisoblagich tiklangandan beri ko‘rilgan guruh xabarlari: <b>{seen}</b> ta "
            f"(oxirgisi: {when}, chat <code>{info.get('last_chat')}</code>)"
        )
        last_chat = info.get("last_chat")
        if watched and last_chat not in watched:
            lines.append(
                "⚠️ Oxirgi xabar kelgan chat kuzatuv ro'yxatida <b>yo'q</b> — "
                "guruh boshqa akkauntga ulangan bo'lishi mumkin."
            )
    else:
        lines.append(
            "📥 Shu ishga tushishdan yoki hisoblagich tiklanganidan beri "
            "ko‘rilgan guruh xabarlari: <b>0</b> ta."
        )
        lines.append(
            "Guruhlarda hali yangi xabar bo‘lmagan bo‘lishi mumkin. "
            "Xabar borligiga ishonch hosil qilib, sessiya va guruh holatini "
            "tekshiring; bu raqamning o‘zi sababni aniqlamaydi."
        )
    return lines


def _session_block_note(uid: int) -> str | None:
    """Namuna filtri o'tsa ham skanerni to'sadigan akkaunt/sessiya holati."""
    row = get_user_full(uid)
    if not row:
        return (
            "❌ <b>Akkaunt ulanmagan</b> — guruhlardan xabar umuman "
            "kelmaydi. 📱 Akkaunt holati → 🔑 Akkauntni ulash."
        )
    blocked, session_enc, awaiting = bool(row[3]), row[8], bool(row[10])
    status_code = (row[11] or "none").lower()
    if blocked:
        return "⛔ <b>Hisob bloklangan</b> — skaner bu foydalanuvchi uchun ishlamaydi."
    if awaiting:
        return "⏳ <b>Admin tasdig‘i kutilmoqda</b> — akkaunt tasdiqlanmaguncha skaner tayyor emas."
    if not session_enc:
        return (
            "❌ <b>Akkaunt ulanmagan</b> — guruhlardan xabar umuman "
            "kelmaydi. 📱 Akkaunt holati → 🔑 Akkauntni ulash."
        )
    if status_code == "invalid":
        return (
            "❌ <b>Sessiya bekor qilingan</b> — Telegram akkauntni uzib "
            "qo'ygan, skaner ulana olmaydi. 📱 Akkaunt holati → "
            "🔑 Akkauntni ulash bilan qayta ulang (pastdagi natija faqat "
            "filtrlar bo'yicha)."
        )
    if status_code == "mismatch":
        return (
            "❌ <b>Sessiya akkauntga mos emas</b> — qayta ulash kerak "
            "(pastdagi natija faqat filtrlar bo'yicha)."
        )
    if status_code in {"temporary", "error"}:
        return "⏳ <b>Sessiya ulanmayapti</b> — qayta ulanish kutilmoqda."
    return None


def scan_test_report(uid: int, text: str) -> str:
    """Namuna xabarni HAQIQIY skaner zanjiridan o'tkazib, hisobot beradi.

    filters.evaluate() real skaner bilan bir xil inactive-tariff ruxsati
    bilan chaqiriladi, lekin guruh tekshiruvi va Telegram yetkazilishi alohida.
    """
    from filters import evaluate

    verdict = evaluate(
        uid, text, check_group=False, allow_inactive_subscription=True
    )
    report_user = get_user(uid)
    tariff_active = _tariff_active_for_scan(
        uid, report_user[4] if report_user else 0
    )
    lines = ["🧪 <b>Skaner testi</b>", ""]

    # Filtrlar "o'tdi" desa ham, sessiya bekor bo'lsa xabar kelmaydi —
    # buni eng tepada aytmasak, odam testga ishonib qoladi.
    session_note = _session_block_note(uid)
    if session_note:
        lines += [session_note, ""]
    if verdict.ok:
        lines.append("🎯 <b>NATIJA: matn filtrdan O‘TDI</b>")
    else:
        lines.append(f"❌ <b>NATIJA: matn filtrdan O‘TMADI</b>")
        lines.append(f"Sabab: <b>{html.escape(verdict.detail, quote=False)}</b>")
    lines.append("")

    for index, stage in enumerate(verdict.stages):
        if index >= len(_ORDINAL):
            break
        icon = _STATUS_ICON.get(stage.status, "•")
        lines.append(
            f"{_ORDINAL[index]} {icon} <b>{html.escape(stage.title, quote=False)}</b>: "
            f"{html.escape(stage.text, quote=False)}"
        )

    warn = count_warning(verdict.required) if verdict.mode == "count" else ""
    if warn:
        lines += ["", warn]
    if report_user and not report_user[3] and not tariff_active:
        lines += ["", _inactive_tariff_scan_note()]

    lines += _scan_diag_lines(uid)

    lines.append("")
    if verdict.ok:
        lines.append(
            "Bu faqat filtr tekshiruvi. Guruhga tegishlilik, sessiya "
            "va Telegram orqali yetkazilish alohida tekshirilishi kerak."
        )
    else:
        lines.append(
            "Namuna matn joriy filtr shartidan o‘tmadi; sabab yuqorida."
        )
    return "\n".join(lines)


def _user_scan_status_text(uid: int) -> str:
    groups = get_user_groups(uid)
    ready_groups = sum(1 for g in groups if g[6] == "ok" and g[5] == 1)
    paused_groups = sum(1 for g in groups if g[6] == "ok" and g[5] != 1)
    pending = sum(1 for g in groups if g[6] == "pending")
    errored = sum(1 for g in groups if g[6] == "error")
    try:
        import scanner_manager

        online = scanner_manager.is_client_online(uid)
    except Exception:
        online = False
    row = get_user_full(uid)
    blocked = bool(row and row[3])
    expires = row[4] if row else 0
    session_enc = row[8] if row else None
    awaiting = bool(row and row[10])
    session_status = row[11] if row else "none"
    scanner_enabled = get_user_scanner_enabled(uid)
    system_on = get_setting("is_active") == "1"
    condition_ok, condition_text = _scanner_filter_condition(uid)
    tariff_active = _tariff_active_for_scan(uid, expires)
    working_line = _scanner_working_line(
        blocked=blocked, awaiting=awaiting, session_enc=session_enc,
        session_status=session_status, system_on=system_on,
        scanner_enabled=scanner_enabled, client_online=online,
        active_group_count=ready_groups, condition_ok=condition_ok,
        tariff_active=tariff_active,
    )

    lines = [
        "🧪 <b>Skaner testi — sizning holatingiz</b>",
        "",
        f"📱 Akkaunt: {'✅ ulangan' if user_connected(uid) else '❌ ulanmagan'}",
        f"🔐 Sessiya: {'✅ onlayn' if online else '❌ onlayn emas (server ishga tushganini tekshiring)'}",
        f"📡 Umumiy skaner: {'🟢 yoniq' if scanner_enabled else '🔴 oʻchirilgan — menyu tepasidagi 🟢 ▶️ Start ni bosing'}",
        f"🧪 Skaner holati: <b>{working_line}</b>",
        f"👥 Guruhlar: <b>{len(groups)}</b> ta (kuzatuvda: {ready_groups}, to‘xtatilgan: {paused_groups}, tekshiruvda: {pending}, xato: {errored})",
    ]
    if get_match_mode() == "weight":
        own = get_own_score_threshold(uid)
        lines.append(
            f"🎯 {condition_text}"
            + (" (o'zingizniki)" if own else " (admin standarti)")
        )
    else:
        lines.append(f"🔔 Xabar sharti: {condition_text}")
    if not system_on:
        lines.append("⚠️ Tizim admin tomonidan to'xtatilgan.")
    user_row = get_user(uid)
    lines += ["", subscription_text(user_row)]
    if user_row and not user_row[3] and not tariff_active:
        lines.append(_inactive_tariff_scan_note())
    return "\n".join(lines)


# --- Foydalanuvchi: skaner testi (menyuda, bitta umumiy) ---
@dp.message(NotAdminFilter(), F.text == BTN_TEST)
async def user_scan_test_start(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    if not user_connected(uid):
        await state.clear()
        await message.answer(
            "Avval Telegram akkauntingizni ulang: 📱 Akkaunt holati → 🔑 Akkauntni ulash",
            reply_markup=user_menu_for(uid),
        )
        return
    await state.set_state(ScanTest.waiting_text)
    await message.answer(
        _user_scan_status_text(uid)
        + "\n\n🧪 Endi <b>namuna xabar</b> yozib yuboring — shart "
        "bajarilishini tekshirib beraman. Bekor qilish: /cancel",
        parse_mode="HTML",
    )


@dp.message(NotAdminFilter(), StateFilter(ScanTest.waiting_text), F.text)
async def user_scan_test_check(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    await state.clear()
    uid = message.from_user.id
    await message.answer(
        scan_test_report(uid, message.text or ""),
        parse_mode="HTML",
        reply_markup=user_menu_for(uid),
    )


# --- Foydalanuvchi: O'Z xabar sharti (har kimniki alohida) ---
def _user_count_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=str(n) + (" ⚠️" if n >= TOO_HIGH_COUNT else ""),
            callback_data=f"usetcnt:{n}",
        )
        for n in (1, 2, 3, 4, 5)
    ]
    return InlineKeyboardMarkup(inline_keyboard=[buttons, [_close_button()]])


# Bundan past chegara amalda "hamma xabar mijoz" degani.
LOW_THRESHOLD_WARN = 1.5


def _user_threshold_keyboard(uid: int) -> InlineKeyboardMarkup:
    """Foydalanuvchi uchun chegara tugmalari (ball rejimi)."""
    current = get_user_score_threshold(uid)
    own = get_own_score_threshold(uid)
    rows, chunk = [], []
    for value in SCORE_THRESHOLDS:
        mark = " ✅" if abs(value - current) < 0.001 else ""
        chunk.append(InlineKeyboardButton(
            text=f"{value:g}{mark}", callback_data=f"useth:{value:g}"
        ))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    if own:
        rows.append([InlineKeyboardButton(
            text="↩️ Admin standartiga qaytish",
            callback_data="useth:0",
        )])
    rows.append([_close_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _threshold_advice(uid: int) -> str:
    """Chegara nimani o'zgartirishini oddiy tilda tushuntiradi."""
    return (
        "Chegara qancha <b>past</b> bo'lsa — shuncha ko'p xabar matn "
        "filtridan o'tishi mumkin (lekin keraksizlari ham).\n"
        "Qancha <b>yuqori</b> bo'lsa — kamroq xabar o‘tadi, "
        "lekin ba'zi mijozlar o'tkazib yuborilishi mumkin.\n\n"
        "Bu filtr natijasi bildirishnoma yetkazilishini kafolatlamaydi; "
        "sessiya, Start, tizim va faol guruh ham kerak. Tarif tugasa "
        "filtrlash davom etadi, ammo faqat umumiy xabar yuborishga uriniladi.\n\n"
        "Maslahat: boshlanishiga <b>1.75</b>, shovqin ko'p bo'lsa "
        "— <b>2.5</b>."
    )


@dp.message(NotAdminFilter(), F.text == BTN_COUNT)
async def user_ask_match_count(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    await state.set_state(SetCount.waiting_count)
    if get_match_mode() == "weight":
        own = get_own_score_threshold(uid)
        current = get_user_score_threshold(uid)
        note = (
            f"⚙️ O'z chegarangiz: <b>{current:g}</b>"
            if own else
            f"⚙️ Hozir admin standarti: <b>{current:g}</b>"
        )
        await message.answer(
            f"🔔 <b>Xabar chegarasi</b>\n\n"
            f"{note}\n\n"
            f"{_threshold_advice(uid)}\n\n"
            "Bu faqat <b>sizga</b> ta'sir qiladi.",
            parse_mode="HTML",
            reply_markup=_user_threshold_keyboard(uid),
        )
        return
    await message.answer(
        f"🔔 <b>Sizning xabar shartingiz:</b> matn kamida "
        f"<b>{get_user_match_count(uid)}</b> ta kalit so'zga mos kelsa "
        "kalit filtri o'tadi. Bu o'zi bildirishnoma kelishini "
        "kafolatlamaydi; qolgan skaner holatlari ham tayyor bo'lishi kerak.\n\n"
        "Yangi sonni tugmadan tanlang yoki raqam yozib yuboring "
        "(masalan: 2). Bu faqat <b>sizga</b> ta'sir qiladi.",
        parse_mode="HTML",
        reply_markup=_user_count_keyboard(),
    )


@dp.callback_query(NotAdminFilter(), StateFilter(SetCount.waiting_count),
                   F.data.startswith("useth:"))
async def user_set_threshold_callback(callback: types.CallbackQuery,
                                      state: FSMContext):
    """Foydalanuvchi o'z ball chegarasini tanlaydi (0 = admin standarti)."""
    uid = callback.from_user.id
    try:
        value = float(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    await state.clear()
    set_user_score_threshold(uid, value)
    admin = get_score_threshold()
    if value:
        text = (
            f"✅ Chegarangiz o'rnatildi: <b>{value:g}</b>\n\n"
            f"Ball shu qiymatga yetsa yoki oshsa filtrdan o‘tadi. "
            f"Admin standarti: {admin:g}."
        )
        if value < LOW_THRESHOLD_WARN:
            # O'lchov: 0.5–1.0 da "nechada uchrashamiz?" kabi aloqasiz
            # xabarlar ham o'tib ketadi (ular 1.5 ball oladi).
            text += (
                "\n\n⚠️ <b>Juda past chegara.</b> Bunday qiymatda "
                "guruhdagi umumiy gaplar ham mijoz xabari bo'lib keladi. "
                f"Kamida <b>{LOW_THRESHOLD_WARN:g}</b> tavsiya etiladi."
            )
    else:
        text = (
            f"↩️ Admin standartiga qaytdingiz: <b>{admin:g}</b>"
        )
    await callback.message.answer(
        text, parse_mode="HTML", reply_markup=user_menu_for(uid)
    )
    await callback.answer("Saqlandi!")


async def _apply_user_match_count(message: types.Message, state: FSMContext,
                                  uid: int, value: int):
    total = len(get_keywords())
    await state.clear()
    if value < 1:
        await message.answer("⚠️ Son kamida 1 bo'lishi kerak.",
                             reply_markup=user_menu_for(uid))
        return
    set_user_match_count(uid, value)
    notes = []
    if total and value > total:
        notes.append(
            f"⚠️ Hozir kalitlar {total} ta, shartingiz {value} ta — "
            "bunday holda xabar kelmasligi mumkin."
        )
    warn = count_warning(value)
    if warn:
        notes.append(warn)
    note = ("\n\n" + "\n\n".join(notes)) if notes else ""
    await message.answer(
        f"✅ Filtr sharti o'rnatildi: kamida <b>{value}</b> ta kalit "
        f"mos kelishi kerak.{note}\n\nBu faqat matn filtrini sozlaydi; "
        "sessiya, Start, tizim va guruh holati ham kerak. Tarif tugasa "
        "mos xabarlarga faqat umumiy bildirishnomaga uriniladi.",
        parse_mode="HTML",
        reply_markup=user_menu_for(uid),
    )


@dp.callback_query(NotAdminFilter(), StateFilter(SetCount.waiting_count),
                   F.data.startswith("usetcnt:"))
async def user_set_count_callback(callback: types.CallbackQuery, state: FSMContext):
    try:
        value = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    await _apply_user_match_count(
        callback.message, state, callback.from_user.id, value)
    await callback.answer("Saqlandi!")


@dp.message(NotAdminFilter(), StateFilter(SetCount.waiting_count), F.text)
async def user_set_count_message(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    if not text.isdigit():
        await message.answer("⚠️ Faqat raqam yuboring, masalan: 2")
        return
    await _apply_user_match_count(message, state, message.from_user.id, int(text))


@dp.message(F.text == BTN_HELP)
async def help_user(message: types.Message, state: FSMContext):
    await state.clear()
    if is_admin(message.from_user.id):
        await message.answer("Siz adminsiz — menyudan foydalaning.",
                             reply_markup=main_menu(admin=True))
        return
    await message.answer(
        "ℹ️ <b>Yordam</b>\n\n"
        "• 📱 Akkaunt holati — Telegram akkauntingizni ulaysiz (kod raqamli "
        "tugmalarda teriladi) va skaneringizni yoqasiz/to'xtatasiz.\n"
        "• ➕ Guruh qo'shish — o'z guruhlaringizni kuzatuvga qo'shasiz; "
        "xabarlar faqat sizga keladi.\n"
        "• 🔔 Xabar sharti — faol rejimga qarab kalitlar soni yoki ball "
        "chegarasini o‘zingiz belgilaysiz (faqat sizga taʼsir qiladi).\n"
        "• 🧪 Skaner testi — xabar nima uchun kelayotganini/kelmayotganini "
        "qadamma-qadam ko'rsatadi.\n"
        "• 🚫 Bloklanganlar — faqat sizga tegishli shaxsiy ro‘yxat; "
        "xohlasangiz odamni blokdan chiqarasiz.\n"
        "• ❌ Keraksiz bosilsa, bildirishnoma ko‘rib chiqish uchun "
        "adminga yuboriladi; kalit vazni avtomatik o‘zgarmaydi.\n"
        "• Tarif admin bilan og'zaki kelishiladi — botda to'lov yo'q.\n"
        "• Savollar bo'lsa adminga yozing.",
        parse_mode="HTML",
        reply_markup=user_menu_for(message.from_user.id),
    )



# --- Admin: ro'yxatni eksport / import (zaxira nusxa) ---

EXPORT_HINT = (
    "📤 <b>Nusxa olindi</b>\n\n"
    "Faylni saqlab qo'ying — baza buzilsa yoki tozalashdan keyin "
    "📥 Import bilan qaytarib yuklaysiz.\n\n"
    "Har qatorda bitta yozuv: <code>+3 kerak</code>, <code>-4 joy bor</code>."
)


@dp.callback_query(AdminFilter(), F.data == "wexport")
async def words_export(callback: types.CallbackQuery):
    text = export_phrases_text()
    if not text:
        await callback.answer("Ro'yxat bo'sh.", show_alert=True)
        return
    data = text.encode("utf-8")
    await callback.message.answer_document(
        BufferedInputFile(data, filename="kalit-sozlar.txt"),
        caption=EXPORT_HINT,
        parse_mode="HTML",
    )
    await callback.answer("Nusxa tayyor")


@dp.callback_query(AdminFilter(), F.data == "wimport")
async def words_import_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ImportWords.waiting_text)
    await callback.message.answer(
        "📥 <b>Import</b>\n\n"
        "Eksport faylidagi matnni shu yerga yuboring (faylni ham, matnni "
        "ham). Format: har qatorda bitta yozuv —\n"
        "<code>+3 kerak\n-4 joy bor</code>\n\n"
        "• Mavjud yozuvning vazni <b>yangilanadi</b>\n"
        "• Yangi yozuv <b>qo'shiladi</b>\n"
        "• Bir xil so'zning ikkinchi yozuvi tashlanadi\n\n"
        "Bekor qilish: /cancel",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_close_button()]]),
    )
    await callback.answer()


def _import_report(result: dict) -> str:
    lines = ["📥 <b>Import natijasi</b>", ""]
    lines.append(f"➕ Qo'shildi: <b>{len(result['added'])}</b> ta")
    lines.append(f"♻️ Yangilandi: <b>{len(result['updated'])}</b> ta")
    lines.append(f"⏭ O'tkazildi: <b>{len(result['skipped'])}</b> ta")
    if result["invalid"]:
        lines.append(f"⚠️ Rad etildi: <b>{len(result['invalid'])}</b> ta")
    if result.get("removed"):
        lines.append(f"🗑 O'chirildi: <b>{len(result['removed'])}</b> ta "
                     "(faylda yo'q edi)")
    if result["updated"]:
        lines += ["", "<b>Vazni o'zgarganlar:</b>"]
        for word, old, new in result["updated"][:15]:
            lines.append(f"  • {html.escape(word, quote=False)}: {old:+g} → {new:+g}")
        if len(result["updated"]) > 15:
            lines.append(f"  … (+{len(result['updated']) - 15})")
    if result["invalid"]:
        lines += ["", "<b>Rad etilganlar:</b>"]
        for word, reason in result["invalid"][:10]:
            lines.append(f"  • {html.escape(word, quote=False)} — {reason}")
    lines.append("")
    lines.append(f"🔑 Ro'yxatda jami: <b>{len(get_keywords())}</b> ta")
    return "\n".join(lines)


@dp.message(AdminFilter(), StateFilter(ImportWords.waiting_text))
async def words_import_apply(message: types.Message, state: FSMContext):
    """Import matnini (yoki faylni) qabul qiladi."""
    raw = (message.text or message.caption or "").strip()
    if message.document:
        try:
            file = await message.bot.get_file(message.document.file_id)
            stream = await message.bot.download_file(file.file_path)
            raw = stream.read().decode("utf-8", "replace").strip()
        except Exception:
            logger.exception("Import faylini o'qishda xato")
            await message.answer("⚠️ Faylni o'qib bo'lmadi. Matn sifatida yuboring.")
            return
    if not raw:
        await message.answer(
            "⚠️ Bo'sh. Matn yoki .txt fayl yuboring.",
            reply_markup=main_menu(),
        )
        return
    if raw in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    pairs = parse_weighted_entries(raw)
    if not pairs:
        await message.answer(
            "⚠️ Birorta yozuv topilmadi. Format: <code>+3 kerak</code>",
            parse_mode="HTML",
        )
        return
    # Faylni holatda saqlaymiz — keyingi qadamda qanday qo'llashni tanlaysiz.
    await state.update_data(import_pairs=[[w, wt] for w, wt in pairs])
    current = len(get_keywords())
    file_words = len({w for w, _wt in pairs})
    await message.answer(
        f"📥 <b>Fayl o'qildi</b>\n\n"
        f"Faylda: <b>{file_words}</b> ta yozuv\n"
        f"Bazada hozir: <b>{current}</b> ta\n\n"
        "Qanday qo'llaymiz?\n\n"
        "➕ <b>Qo'shish/yangilash</b> — fayldagi yozuvlar qo'shiladi, "
        "mavjudlarining vazni yangilanadi. Bazadagi boshqa yozuvlar "
        "<b>qoladi</b>.\n\n"
        "🧹 <b>To'liq almashtirish</b> — ro'yxat fayldagi bilan bir xil "
        "bo'ladi: faylda yo'q yozuvlar <b>o'chiriladi</b>.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Qo'shish/yangilash",
                                  callback_data="wimp:merge")],
            [InlineKeyboardButton(text="🧹 To'liq almashtirish",
                                  callback_data="wimp:replace")],
            [_close_button()],
        ]),
    )


async def _apply_import(message: types.Message, state: FSMContext,
                        replace: bool) -> None:
    data = await state.get_data()
    pairs = [tuple(row) for row in (data.get("import_pairs") or [])]
    await state.clear()
    if not pairs:
        await message.answer("⚠️ Fayl topilmadi — qaytadan yuboring.",
                             reply_markup=main_menu())
        return
    result = import_phrases(pairs, replace=replace)
    logger.info(
        "[IMPORT] replace=%s qo'shildi=%s yangilandi=%s o'tkazildi=%s rad=%s o'chirildi=%s",
        replace, len(result["added"]), len(result["updated"]),
        len(result["skipped"]), len(result["invalid"]), len(result["removed"]),
    )
    title = ("🧹 <b>To'liq almashtirildi</b>\n\n" if replace
             else "➕ <b>Qo'shildi/yangilandi</b>\n\n")
    await message.answer(
        title + _import_report(result), parse_mode="HTML", reply_markup=main_menu()
    )


@dp.callback_query(AdminFilter(), F.data.startswith("wimp:"))
async def words_import_apply_mode(callback: types.CallbackQuery,
                                 state: FSMContext):
    mode = callback.data.split(":", 1)[1]
    await _apply_import(callback.message, state, replace=(mode == "replace"))
    await callback.answer("Qo'llanildi")


# --- Admin: KALIT SO'ZLAR (yagona ro'yxat) ---
@dp.message(AdminFilter(), F.text.in_({BTN_WORDS, BTN_ADD, BTN_PHRASES, BTN_STOPWORDS}))
async def words_menu(message: types.Message, state: FSMContext):
    """Bitta umumiy kalit so'zlar ro'yxati — boshqa yordamchi ro'yxat yo'q."""
    await state.clear()
    words = get_all_phrases_with_id()
    total = len(words)
    preview = ", ".join(w for _i, w in words[:15])
    if total > 15:
        preview += f" … (+{total - 15})"
    empty_hint = "ro'yxat bo'sh — pastdagi ➕ So'z qo'shish ni bosing"
    preview_text = html.escape(preview) if preview else empty_hint
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ So'z qo'shish", callback_data="wadd")],
        [InlineKeyboardButton(text="📋 To'liq ro'yxat", callback_data="wlist")],
        [InlineKeyboardButton(text="🔍 Kalit so'zlar tekshiruvi", callback_data="waudit")],
        [
            InlineKeyboardButton(text="📤 Nusxa (eksport)", callback_data="wexport"),
            InlineKeyboardButton(text="📥 Import", callback_data="wimport"),
        ],
        [
            InlineKeyboardButton(
                text="⚖️ Rejim" if get_match_mode() == "count" else "🔢 Rejim",
                callback_data="wmode",
            ),
            InlineKeyboardButton(text="🎯 Chegara", callback_data="wthr"),
        ],
        [_close_button()],
    ])
    await message.answer(
        f"🔑 <b>Kalit so'zlar — {total} ta</b>\n\n"
        f"{preview_text}\n\n"
        f"{_mode_line()}\n\n"
        "ℹ️ Har so'zning vazni bor: ➕ (mijoz belgisi) yoki ➖ "
        "(haydovchi belgisi). 📋 To'liq ro'yxatda yonidagi ➖/➕ "
        "tugmalari bilan 0.5 qadamda o'zgartiring.",
        parse_mode="HTML",
        reply_markup=kb,
    )


_keyword_audit_lock = asyncio.Lock()


@dp.callback_query(AdminFilter(), F.data == "waudit")
async def words_audit(callback: types.CallbackQuery):
    """Baza nusxasini tekshiradi; natijani faqat admin shaxsiy chatiga yuboradi."""
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        await callback.answer("Tekshiruvni botning shaxsiy chatida oching.", show_alert=True)
        return
    if _keyword_audit_lock.locked():
        await callback.answer("Tekshiruv allaqachon davom etmoqda.", show_alert=True)
        return
    async with _keyword_audit_lock:
        entries = get_keywords_weighted()
        if not entries:
            await callback.answer("Kalit so'zlar ro'yxati bo'sh.", show_alert=True)
            return
        mode = get_match_mode()
        threshold = get_user_score_threshold(callback.from_user.id)
        required = get_user_match_count(callback.from_user.id)
        await callback.answer("Tekshiruv boshlandi")
        await callback.message.answer("🔍 Barcha kalitlar tekshirilmoqda. Hisobot fayl bo'lib yuboriladi.")
        from keyword_audit import build_keyword_audit
        try:
            report = await asyncio.to_thread(build_keyword_audit, entries, mode, threshold, required)
            await callback.message.answer_document(
                BufferedInputFile(report.encode("utf-8"), filename="kalitlar-tekshiruvi.txt"),
                caption="Har bir kalit namuna sifatida tekshirildi. Faylda natijalar va cheklovlar bor; kalitlar o'zgartirilmagan.",
            )
        except Exception:
            logger.exception("Kalitlar tekshiruvida xato")
            await callback.message.answer("⚠️ Tekshiruvni bajarib bo'lmadi. Keyinroq qayta urinib ko'ring.")


def get_word_id(word: str) -> int | None:
    """So'zning bazadagi id'si (yo'q bo'lsa None)."""
    canonical = canonical_entry(word)
    for pid, text, _w, _s in get_phrases_full():
        if canonical_entry(text) == canonical:
            return pid
    return None


@dp.callback_query(AdminFilter(), F.data == "wadd")
async def words_add_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AddPhrase.waiting_phrase)
    await callback.message.answer(
        "Kerakli so'zlarni yuboring — bitta xabar bilan bir nechta so'z "
        "yuborsangiz bo'ladi.\n\n"
        "• Har bir so'z alohida kalit bo'ladi\n"
        "• Probel, vergul yoki yangi qator bilan ajrating\n"
        "• Faqat o'zak yozing (qo'shimchasiz), lotin harflarida\n"
        "• Takror so'z o'zi tashlab yuboriladi\n"
        "• Ball rejimida yangi kalitlar mavjud musbat namunalar bilan tekshiriladi; ziddiyatda tasdiq so'raladi\n"
        "• Vaznni so'z oldiga yozasiz: <code>+3 kerak</code>, "
        "<code>-3 reys</code>. Vazn yozilmasa — <b>+1</b>\n"
        "• <b>Musbat</b> = mijoz belgisi, <b>manfiy</b> = haydovchi belgisi\n"
        "• Musbat vaznda bir necha so'z — har biri alohida yozuv\n"
        "• Manfiy vaznda bir necha so'z — <b>ibora</b> "
        "(<code>-4 joy bor</code> «joy bor» bo'lib qidiriladi)\n"
        "• Ibora kerak bo'lsa musbatda ham: <code>+2: kim bor</code>\n\n"
        "Masalan:\n"
        "<code>+3 kerak kerek izl qidir\n"
        "+2.5 bormi\n"
        "+2: kim bor\n"
        "-4 joy bor\n"
        "-3 reys\n"
        "-3.5 qo'ng'iroq qiling</code>\n\n"
        "Vaznni keyin 📋 To'liq ro'yxat dan so'zni bosib ham "
        "o'zgartirasiz.\n\n"
        "Bekor qilish: /cancel",
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data == "wlist")
async def words_list_callback(callback: types.CallbackQuery):
    await _edit_words_page(callback.message, 0)
    await callback.answer()


@dp.message(AdminFilter(), StateFilter(AddPhrase.waiting_phrase), F.text)
async def save_new_phrase(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return

    parsed = parse_weighted_entries(message.text or "")
    if not parsed:
        await message.answer("⚠️ Kamida bitta so'z yozing.")
        return  # holatda qolamiz — qayta yozishi mumkin

    from keyword_conflicts import preview_entries, find_conflicts, format_conflicts

    existing = get_keywords_weighted()
    mode = get_match_mode()
    threshold = get_user_score_threshold(message.from_user.id)
    proposed, changed = preview_entries(existing, parsed, keyword_reject_reason)
    if mode == "weight" and changed:
        found = await asyncio.to_thread(find_conflicts, existing, proposed, changed, threshold)
        if (get_keywords_weighted() != existing or get_match_mode() != mode
                or get_user_score_threshold(message.from_user.id) != threshold):
            await state.clear()
            await message.answer("Tekshiruv vaqtida ro'yxat yoki chegara o'zgardi. Kalitlarni qaytadan kiriting; hech narsa saqlanmadi.")
            return
        if found:
            if message.chat.type != "private" or message.chat.id != message.from_user.id:
                await state.clear()
                await message.answer("⚠️ Ziddiyat aniqlandi. Kalitlarni botning shaxsiy chatida qayta kiriting; hech narsa saqlanmadi.")
                return
            report = format_conflicts(found, threshold)
            token = secrets.token_hex(6)
            await state.update_data(
                pending_keywords=parsed, keyword_token=token,
                keyword_snapshot=[list(row) for row in existing],
                keyword_mode=mode, keyword_threshold=threshold,
            )
            await state.set_state(AddPhrase.waiting_conflict_confirmation)
            await message.answer_document(
                BufferedInputFile(report.encode('utf-8'), filename='kalit-ziddiyatlari.txt'),
                caption=f"⚠️ {len(found)} ta namunada manfiy moslik topildi. Kalitlar hali saqlanmadi. Tafsilotlar faylda.",
            )
            await message.answer(
                "Bu faqat kalitlarning o'zini namuna qilib tekshiradi; barcha xabar variantlari qamrab olinmaydi. Qanday davom etamiz?",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Baribir saqlash", callback_data=f"wconf:save:{token}"),
                    InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"wconf:cancel:{token}"),
                ]]),
            )
            return
    if mode != "weight":
        await message.answer("ℹ️ Son rejimida manfiy ball ishlamaydi; musbat/manfiy ziddiyat tekshirilmadi.")
    await _apply_new_phrases(message, state, parsed)


@dp.callback_query(AdminFilter(), StateFilter(AddPhrase.waiting_conflict_confirmation), F.data.startswith("wconf:"))
async def words_conflict_decision(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    data = await state.get_data()
    if len(parts) != 3 or parts[2] != data.get("keyword_token"):
        await callback.answer("Bu tekshiruv eskirgan.", show_alert=True)
        return
    if parts[1] == "cancel":
        await state.clear()
        await callback.answer("Bekor qilindi")
        await callback.message.answer("Kalitlar saqlanmadi.")
        return
    if parts[1] != "save":
        await callback.answer("Noma'lum amal.", show_alert=True)
        return
    snapshot = [list(row) for row in get_keywords_weighted()]
    if (snapshot != data.get("keyword_snapshot") or get_match_mode() != data.get("keyword_mode")
            or get_user_score_threshold(callback.from_user.id) != data.get("keyword_threshold")):
        await state.clear()
        await callback.answer("Ro'yxat yoki chegara o'zgargan.", show_alert=True)
        await callback.message.answer("Tekshiruv eskirdi. Kalitlarni qaytadan kiriting; hech narsa saqlanmadi.")
        return
    parsed = data.get("pending_keywords") or []
    if not parsed:
        await state.clear()
        await callback.answer("Tekshiruv topilmadi.", show_alert=True)
        return
    await callback.answer("Saqlanmoqda")
    await _apply_new_phrases(callback.message, state, parsed)


async def _apply_new_phrases(message: types.Message, state: FSMContext, parsed):
    await state.clear()
    added, updated, conflicts, rejects = [], [], [], []
    for word, weight in parsed:
        reason = keyword_reject_reason(word)
        if reason:
            rejects.append((word, reason))
            continue
        is_added, where = add_keyword_checked(word, weight=weight)
        if is_added:
            added.append((word, weight))
            continue
        # So'z allaqachon bor: vazn berilgan bo'lsa — yangilaymiz.
        existing = get_word_id(word)
        if existing is not None and weight != 1.0:
            update_phrase(existing, weight=weight)
            updated.append((word, weight))
        else:
            conflicts.append((word, where))

    parts = []
    if added:
        shown = ", ".join(
            w if weight == 1.0 else f"{w} ({weight:+g})"
            for w, weight in added
        )
        parts.append(
            f"✅ Qo'shildi ({len(added)} ta): "
            f"<b>{html.escape(shown, quote=False)}</b>"
        )
    if updated:
        shown = ", ".join(f"{w} ({weight:+g})" for w, weight in updated)
        parts.append(
            f"⚖️ Vazni yangilandi ({len(updated)} ta): "
            f"<b>{html.escape(shown, quote=False)}</b>"
        )
    for word, where in conflicts:
        where_text = ", ".join(where) if where else "bazada"
        parts.append(
            f"⚠️ <b>{html.escape(word, quote=False)}</b> — "
            f"{html.escape(where_text, quote=False)} ro'yxatida bor, "
            "qo'shilmadi."
        )
    for word, reason in rejects:
        parts.append(
            f"🚫 <b>{html.escape(word, quote=False)}</b> — "
            f"{html.escape(reason, quote=False)}"
        )
    parts.append("")
    parts.append(current_status_text())
    await message.answer(
        "\n".join(parts), parse_mode="HTML", reply_markup=main_menu()
    )


# --- Xabar berish sharti (admin belgilaydi / o'zgartiradi) ---
def _count_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=str(n) + (" ⚠️" if n >= TOO_HIGH_COUNT else ""),
            callback_data=f"setcnt:{n}",
        )
        for n in (1, 2, 3, 4, 5)
    ]
    return InlineKeyboardMarkup(inline_keyboard=[buttons, [_close_button()]])


@dp.message(AdminFilter(), F.text == BTN_COUNT)
async def ask_match_count(message: types.Message, state: FSMContext):
    await state.clear()
    if get_match_mode() == "weight":
        # Ball rejimida "nechta kalit" sharti ishlamaydi — chegara muhim.
        await message.answer(
            "🎯 <b>Xabar chegarasi (hammaga)</b>\n\n"
            f"Hozirgi umumiy chegara: <b>{get_score_threshold():g}</b>. "
            "Xabarning balli shu qiymatdan katta yoki teng bo'lsa xabar "
            "beriladi.\n\n"
            "Bu — o'z chegarasini belgilamagan foydalanuvchilar uchun "
            "standart qiymat; har bir foydalanuvchi o'zinikini tanlashi "
            "mumkin.\n\n"
            "ℹ️ Rejim hozir <b>ball</b> — so'zlar vazni yig'iladi. "
            "«Nechta kalit» sharti kerak bo'lsa: 🔑 Kalit so'zlar → "
            "⚖️/🔢 tugmasi.",
            parse_mode="HTML",
            reply_markup=_threshold_kb(),
        )
        return
    await state.set_state(SetCount.waiting_count)
    await message.answer(
        f"Hozirgi UMUMIY (standart) shart: xabarda kamida <b>{get_match_count()}</b> ta "
        "kalit so'z topilsa xabar beriladi. Bu — o'z shartini "
        "belgilamagan foydalanuvchilar uchun standart qiymat.\n\n"
        "Yangi sonni tugmadan tanlang yoki o'zingiz raqam yozib yuboring "
        "(masalan: 6). Kalitlar nechta bo'lishidan qat'iy nazar, shu son ishlatiladi.",
        parse_mode="HTML",
        reply_markup=_count_keyboard(),
    )


async def _apply_match_count(message: types.Message, state: FSMContext, value: int):
    total = len(get_keywords())
    await state.clear()
    if value < 1:
        await message.answer(
            "⚠️ Son kamida 1 bo'lishi kerak.", reply_markup=main_menu()
        )
        return
    set_setting("match_count", value)
    notes = []
    if total and value > total:
        notes.append(
            f"⚠️ Hozir kalitlar {total} ta, shart {value} ta — "
            "kalit qo'shmasangiz hech qachon xabar kelmaydi."
        )
    warn = count_warning(value)
    if warn:
        notes.append(warn)
    note = ("\n\n" + "\n\n".join(notes)) if notes else ""
    await message.answer(
        f"✅ Xabar sharti o'rnatildi: kamida <b>{value}</b> ta kalit so'z "
        f"topilsa xabar beriladi.{note}",
        parse_mode="HTML",
        reply_markup=main_menu(),
    )


@dp.callback_query(AdminFilter(), StateFilter(SetCount.waiting_count), F.data.startswith("setcnt:"))
async def set_count_callback(callback: types.CallbackQuery, state: FSMContext):
    try:
        value = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    await _apply_match_count(callback.message, state, value)
    await callback.answer("Saqlandi!")


@dp.message(AdminFilter(), StateFilter(SetCount.waiting_count), F.text)
async def set_count_message(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if text in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    if not text.isdigit():
        await message.answer("⚠️ Faqat raqam yuboring, masalan: 3")
        return
    await _apply_match_count(message, state, int(text))


WORDS_PER_PAGE = 10


def _weight_badge(weight: float, strict: int = 0) -> str:
    """Tugma oldidagi belgi: ``➕3`` (mijoz) / ``➖4`` (haydovchi)."""
    if weight == 0:
        sign = "⚪"
    else:
        sign = "➕" if weight > 0 else "➖"
    value = abs(weight)
    shown = f"{value:g}"
    return f"{sign}{shown}" + ("🔒" if strict else "")


def _weight_word(weight: float) -> str:
    if weight > 0:
        return "mijoz belgisi"
    if weight < 0:
        return "haydovchi belgisi"
    return "hisobga olinmaydi"


def _weight_color(weight: float) -> str:
    """Telegram tugmasida rang o'rniga ko'rinadigan rangli holat belgisi."""
    if weight > 0:
        return "🟢"
    if weight < 0:
        return "🔴"
    return "⚪"


def _mode_line() -> str:
    mode = get_match_mode()
    if mode == "weight":
        return (
            "⚖️ <b>Rejim: ball</b> — har so'zning vazni yig'iladi, "
            f"chegara <b>{get_score_threshold():g}</b>."
        )
    return (
        f"🔢 <b>Rejim: hisob</b> — kamida <b>{get_match_count()}</b> ta "
        "kalit topilishi kerak."
    )


def _words_page(page: int = 0) -> tuple[str, InlineKeyboardMarkup | None]:
    """Ro'yxatning bitta sahifasi: matn + so'z kartochkalari.

    Ro'yxat sahifalarga bo'linadi, chunki Telegram bitta xabarga cheklangan
    sondagi tugma sig'diradi (112 kalitda hammasi ko'rinmay qolardi).
    Har bir tugmada so'zning vazni ko'rinadi; bosilsa kartochka ochiladi.
    """
    phrases = get_phrases_full()
    total = len(phrases)
    if not phrases:
        return (
            "📋 <b>Ro'yxat bo'sh</b>\n\n"
            "➕ So'z qo'shish bilan kalit so'zlar kiriting.",
            InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="➕ So'z qo'shish", callback_data="wadd")
            ], [_close_button()]]),
        )
    pages = max(1, (total + WORDS_PER_PAGE - 1) // WORDS_PER_PAGE)
    page = max(0, min(page, pages - 1))
    start = page * WORDS_PER_PAGE
    chunk = phrases[start:start + WORDS_PER_PAGE]
    rows = []
    for p_id, word, weight, strict in chunk:
        shown_weight = f"{weight:+g}" if weight else "0"
        word_label = f"{word} {_weight_color(weight)} {shown_weight}"
        if len(word_label) > 64:
            word_label = word_label[:63] + "…"
        # Full-width word row prevents Telegram mobile from clipping the key.
        rows.append([InlineKeyboardButton(
            text=word_label,
            callback_data=f"wcard:{p_id}:{page}",
        )])
        rows.append([
            InlineKeyboardButton(
                text="➖0.5",
                callback_data=f"wqadj:{p_id}:-0.5:{page}",
            ),
            InlineKeyboardButton(
                text=("🔒" if strict else "🔓"),
                callback_data=f"wqtog:{p_id}:{page}",
            ),
            InlineKeyboardButton(
                text="➕0.5",
                callback_data=f"wqadj:{p_id}:0.5:{page}",
            ),
        ])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text="◀️", callback_data=f"wpage:{page - 1}"))
        nav.append(InlineKeyboardButton(
            text=f"{page + 1}/{pages}", callback_data="wnav"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(
                text="▶️", callback_data=f"wpage:{page + 1}"))
        rows.append(nav)
    rows.append([InlineKeyboardButton(
        text="➕ So'z qo'shish", callback_data="wadd")])
    rows.append([
        InlineKeyboardButton(
            text="⚖️ Rejim" if get_match_mode() == "count" else "🔢 Rejim",
            callback_data="wmode",
        ),
        InlineKeyboardButton(
            text="🎯 Chegara", callback_data="wthr",
        ),
        _close_button(),
    ])
    text = (
        f"📋 <b>Kalit so'zlar — {total} ta</b>\n"
        f"Sahifa {page + 1}/{pages}.\n\n"
        f"{_mode_line()}\n\n"
        "ℹ️ 🟢 musbat, 🔴 manfiy vazn. Kalit ostidagi ➖/➕ vaznni "
        "0.5 ga o'zgartiradi, 🔒/🔓 esa qat'iylikni almashtiradi. "
        "Kalitni bossangiz, aniq vazn tanlaysiz."
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_words_page(message: types.Message, page: int = 0) -> None:
    """Ro'yxatni o'sha xabarning o'zida yangilaydi (yangi xabar yubormaydi)."""
    text, kb = _words_page(page)
    try:
        await message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        # Xabar juda eski yoki o'zgarmagan bo'lsa — yangisini yuboramiz.
        await message.answer(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query(AdminFilter(), F.data.startswith("wpage:"))
async def words_page_callback(callback: types.CallbackQuery):
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        page = 0
    await _edit_words_page(callback.message, page)
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data == "wnav")
async def words_page_label(callback: types.CallbackQuery):
    await callback.answer("Sahifani ◀️ ▶️ bilan almashtirasiz")


@dp.callback_query(AdminFilter(), F.data.startswith("wqadj:"))
async def word_list_weight_adjust(callback: types.CallbackQuery):
    """Ro'yxatning o'zida vaznni 0.5 qadam bilan oshiradi/kamaytiradi."""
    parts = callback.data.split(":")
    try:
        pid, delta, page = int(parts[1]), float(parts[2]), int(parts[3])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    if delta not in (-0.5, 0.5):
        await callback.answer("Noto'g'ri qadam.", show_alert=True)
        return
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi.", show_alert=True)
        return
    new_weight = round(max(-10.0, min(10.0, row[2] + delta)), 2)
    if new_weight == row[2]:
        limit = "+10" if delta > 0 else "−10"
        await callback.answer(f"Vazn {limit} chegarasida.")
        return
    update_phrase(pid, weight=new_weight)
    await _edit_words_page(callback.message, page)
    await callback.answer(f"⚖️ {row[1]}: {new_weight:+g}")


@dp.callback_query(AdminFilter(), F.data.startswith("wqtog:"))
async def word_list_strict_toggle(callback: types.CallbackQuery):
    """Ro'yxatdan chiqmasdan kalitning qat'iy/qo'shimchali mosligini o'zgartiradi."""
    parts = callback.data.split(":")
    try:
        pid, page = int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi.", show_alert=True)
        return
    new_strict = 0 if row[3] else 1
    update_phrase(pid, strict=new_strict)
    await _edit_words_page(callback.message, page)
    await callback.answer("🔒 Faqat aniq shakl" if new_strict else "🔓 Shakllar ham mos")


@dp.callback_query(AdminFilter(), F.data.startswith("del:"))
async def delete_phrase_callback(callback: types.CallbackQuery):
    """So'zni o'chiradi va RO'YXATNI O'SHA XABARDA qoldiradi."""
    parts = callback.data.split(":")
    try:
        p_id = int(parts[1])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    page = 0
    if len(parts) > 2:
        try:
            page = int(parts[2])
        except ValueError:
            page = 0
    # O'chirilayotgan so'z nomini eslab qolamiz (javobda ko'rsatamiz)
    name = next(
        (t for i, t in get_all_phrases_with_id() if i == p_id), None
    )
    delete_phrase(p_id)
    await _edit_words_page(callback.message, page)
    await callback.answer(f"🗑 {name} o'chirildi" if name else "🗑 O'chirildi")


# --- So'z kartochkasi: vaznni shu yerdan boshqarish ---

WEIGHT_PRESETS = (
    ("Mijoz ⭐️3", 3.0),
    ("Mijoz 2", 2.0),
    ("Mijoz 1", 1.0),
    ("Neytral 0", 0.0),
    ("Haydovchi −1", -1.0),
    ("Haydovchi −3", -3.0),
    ("Haydovchi −4", -4.0),
)


def _word_card_text(row) -> str:
    _pid, word, weight, strict = row
    esc = html.escape(word, quote=False)
    if weight > 0:
        verdict = "Bu so'z topilsa — xabar <b>mijozniki</b> bo'lish ehtimoli oshadi."
    elif weight < 0:
        verdict = ("Bu so'z topilsa — xabar <b>haydovchiniki</b> bo'lish "
                   "ehtimoli oshadi (ball kamayadi).")
    else:
        verdict = "Vazn 0 — so'z hisobga olinmaydi."
    strict_line = (
        "🔒 Qat'iy: faqat aniq yozuv (o'zak va imlo xatosi hisobga olinmaydi)."
        if strict else
        "🔓 O'zak bo'yicha ham topiladi (``kerak`` ~ ``kerakmi``)."
    )
    return (
        f"⚖️ <b>{esc}</b>\n\n"
        f"Vazn: <b>{weight:+g}</b> — {_weight_word(weight)}\n"
        f"{strict_line}\n\n"
        f"{verdict}\n\n"
        f"{_mode_line()}"
    )


def _word_card_kb(row, page: int) -> InlineKeyboardMarkup:
    pid, _word, weight, strict = row
    rows = [
        [
            InlineKeyboardButton(text="➖0.5", callback_data=f"wadj:{pid}:-0.5:{page}"),
            InlineKeyboardButton(text=f"{weight:+g}", callback_data="wnav"),
            InlineKeyboardButton(text="➕0.5", callback_data=f"wadj:{pid}:0.5:{page}"),
        ],
        [
            InlineKeyboardButton(
                text=label,
                callback_data=f"wval:{pid}:{value:g}:{page}",
            )
            for label, value in WEIGHT_PRESETS[:2]
        ],
        [
            InlineKeyboardButton(
                text=label,
                callback_data=f"wval:{pid}:{value:g}:{page}",
            )
            for label, value in WEIGHT_PRESETS[2:5]
        ],
        [
            InlineKeyboardButton(
                text=label,
                callback_data=f"wval:{pid}:{value:g}:{page}",
            )
            for label, value in WEIGHT_PRESETS[5:]
        ],
        [
            InlineKeyboardButton(
                text=("🔓 Qat'iylikni o'chirish" if strict else "🔒 Qat'iy qilish"),
                callback_data=f"wtog:{pid}:{page}",
            )
        ],
        [
            InlineKeyboardButton(text="🗑 O'chirish", callback_data=f"wdel:{pid}:{page}"),
            _close_button(),
            InlineKeyboardButton(text="◀️ Ro'yxat", callback_data=f"wpage:{page}"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_word_card(callback: types.CallbackQuery, pid: int, page: int,
                          note: str = "") -> None:
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi (o'chirilgan).", show_alert=True)
        return
    text = _word_card_text(row)
    if note:
        text = f"{note}\n\n{text}"
    try:
        await callback.message.edit_text(
            text, parse_mode="HTML", reply_markup=_word_card_kb(row, page)
        )
    except Exception:
        pass


@dp.callback_query(AdminFilter(), F.data.startswith("wcard:"))
async def word_card_callback(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    try:
        pid, page = int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    await _show_word_card(callback, pid, page)
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data.startswith("wadj:"))
async def word_weight_adjust(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    try:
        pid, delta, page = int(parts[1]), float(parts[2]), int(parts[3])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi.", show_alert=True)
        return
    new_weight = round(max(-10.0, min(10.0, row[2] + delta)), 2)
    if new_weight == 0:
        new_weight = 0.5 if delta > 0 else -0.5
    update_phrase(pid, weight=new_weight)
    await _show_word_card(callback, pid, page, note=f"⚖️ {new_weight:+g}")
    await callback.answer(f"Vazn: {new_weight:+g}")


@dp.callback_query(AdminFilter(), F.data.startswith("wval:"))
async def word_weight_set(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    try:
        pid, value, page = int(parts[1]), float(parts[2]), int(parts[3])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    update_phrase(pid, weight=value)
    await _show_word_card(callback, pid, page, note=f"⚖️ {value:+g}")
    await callback.answer(f"Vazn: {value:+g}")


@dp.callback_query(AdminFilter(), F.data.startswith("wtog:"))
async def word_strict_toggle(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    try:
        pid, page = int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi.", show_alert=True)
        return
    update_phrase(pid, strict=0 if row[3] else 1)
    note = "🔓 Qat'iylik o'chirildi" if row[3] else "🔒 Qat'iy rejim yoqildi"
    await _show_word_card(callback, pid, page, note=note)
    await callback.answer(note)


@dp.callback_query(AdminFilter(), F.data.startswith("wdel:"))
async def word_card_delete(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    try:
        pid, page = int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    row = get_phrase(pid)
    delete_phrase(pid)
    # Ro'yxat O'SHA xabarda qaytadi (yopilib qolmaydi).
    await _edit_words_page(callback.message, page)
    await callback.answer(
        f"🗑 {row[1]} o'chirildi" if row else "🗑 O'chirildi"
    )


async def _send_useless_feedback_to_admin(callback: types.CallbackQuery, owner_id: int) -> bool:
    """Faqat egasining oddiy bildirishnomasini tugmalarsiz adminga nusxalaydi."""
    message = callback.message
    chat = getattr(message, "chat", None)
    text = getattr(message, "text", None) or ""
    # Himoyalangan xabarlar kartasida feedback bo'lmaydi; eski yoki boshqa
    # turdagi xabarlarni ham tasodifan nusxalamaymiz.
    if (getattr(chat, "id", None) != owner_id
            or getattr(chat, "type", None) != "private"
            or not text.startswith("🚕 YANGI BUYURTMA / MIJOZ TOPILDI!")):
        logger.warning("[FEEDBACK] adminga nusxa yuborilmadi: xabar mos emas")
        return False
    try:
        copied = await callback.bot.copy_message(
            chat_id=ADMIN_ID, from_chat_id=owner_id, message_id=message.message_id,
        )
        actor = callback.from_user
        name = html.escape(getattr(actor, "full_name", None) or "Nomaʼlum")
        await callback.bot.send_message(
            ADMIN_ID,
            f"❌ <b>Keraksiz deb baholandi</b>\n"
            f"👤 Foydalanuvchi: {name} (<code>{owner_id}</code>)\n"
            "Kalit vaznlari avtomatik o‘zgarmadi.",
            parse_mode="HTML", reply_to_message_id=copied.message_id,
        )
        return True
    except Exception:
        logger.exception("[FEEDBACK] adminga yuborish amalga oshmadi")
        return False


def _feedback_remaining_markup(message):
    """Baho tugmalarini olib, profil va asl xabar havolalarini saqlaydi."""
    markup = getattr(message, "reply_markup", None)
    rows = []
    for row in getattr(markup, "inline_keyboard", ()) or ():
        kept = [button for button in row
                if not (getattr(button, "callback_data", None) or "").startswith("fb:")]
        if kept:
            rows.append(kept)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def _record_group_trial_button(callback, action: str, outcome: str) -> None:
    """Faqat allowlistdagi egalar uchun callback turini, payloadsiz yozadi."""
    try:
        actor = getattr(getattr(callback, "from_user", None), "id", None)
        if actor is not None:
            group_timing.button_action(actor, action=action, outcome=outcome)
    except Exception:
        # Ixtiyoriy diagnostika bot tugmasi yoki authorizationni buzmasin.
        logger.debug("Guruh trial tugma diagnostikasi yozilmadi")


def _block_callback_owner(callback) -> int | None:
    """Shaxsiy chatda faqat o'z ro'yxatini boshqarish mumkin."""
    actor = getattr(getattr(callback, "from_user", None), "id", None)
    chat = getattr(getattr(callback, "message", None), "chat", None)
    if actor and getattr(chat, "type", None) == "private" and getattr(chat, "id", None) == actor:
        return actor
    return None


def _blocked_page(owner_id: int, page: int = 0):
    page = max(0, min(page, 1_000_000))
    ids, total = list_blocked_senders(owner_id, 10, page * 10)
    if page and not ids:
        page = max(0, (total - 1) // 10)
        ids, total = list_blocked_senders(owner_id, 10, page * 10)
    text = ("🚫 <b>Bloklanganlar</b>\n\n"
            "Bu ro‘yxat faqat sizga tegishli. Shaxs Telegram ID bo‘yicha "
            "saqlanadi. Blokdan chiqarish uchun ID tugmasini bosing.\n\n"
            f"Jami: <b>{total}</b> ta")
    rows = [[InlineKeyboardButton(text=f"✅ Blokdan chiqarish: {sid}",
                                  callback_data=f"bsu:{sid}:{page}")]
            for sid in ids]
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"bsl:{page-1}"))
    if (page + 1) * 10 < total:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"bsl:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([_close_button()])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(F.text == BTN_BLOCKED)
async def show_blocked_senders(message: types.Message, state: FSMContext):
    await state.clear()
    text, markup = _blocked_page(message.from_user.id)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.callback_query(F.data.startswith("bsp:"))
async def ask_block_sender(callback: types.CallbackQuery):
    owner = _block_callback_owner(callback)
    try:
        sender_id = int(callback.data.split(":", 1)[1])
        if not 0 < sender_id < 2**63 or sender_id == owner:
            raise ValueError
    except (ValueError, IndexError):
        _record_group_trial_button(callback, "block_prompt", "invalid_data")
        await callback.answer("Yuboruvchi ID noto‘g‘ri.", show_alert=True)
        return
    if owner is None:
        _record_group_trial_button(callback, "block_prompt", "forbidden_context")
        await callback.answer("Faqat shaxsiy chatda ishlaydi.", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(
        f"🚫 <b>{sender_id}</b> ID li yuboruvchini faqat o‘zingiz uchun "
        "bloklaysizmi? Keyin 🚫 Bloklanganlar menyusidan ochishingiz mumkin.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🚫 Ha, bloklash", callback_data=f"bsc:{sender_id}"),
            _close_button(),
        ]]),
    )
    _record_group_trial_button(callback, "block_prompt", "confirmation_requested")


@dp.callback_query(F.data.startswith("bsc:"))
async def confirm_block_sender(callback: types.CallbackQuery):
    owner = _block_callback_owner(callback)
    try:
        sender_id = int(callback.data.split(":", 1)[1])
        if not 0 < sender_id < 2**63 or sender_id == owner:
            raise ValueError
    except (ValueError, IndexError):
        _record_group_trial_button(callback, "block_confirm", "invalid_data")
        await callback.answer("Yuboruvchi ID noto‘g‘ri.", show_alert=True)
        return
    if owner is None:
        _record_group_trial_button(callback, "block_confirm", "forbidden_context")
        await callback.answer("Faqat shaxsiy chatda ishlaydi.", show_alert=True)
        return
    added = block_sender(owner, sender_id)
    _record_group_trial_button(
        callback, "block_confirm", "blocked" if added else "already_blocked",
    )
    await callback.answer("Bloklandi" if added else "Allaqachon bloklangan")
    await callback.message.edit_text(
        f"🚫 <b>{sender_id}</b> siz uchun bloklangan. "
        "Bu boshqa foydalanuvchilarga ta’sir qilmaydi.", parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("bsl:"))
async def blocked_page_callback(callback: types.CallbackQuery):
    owner = _block_callback_owner(callback)
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Sahifa noto‘g‘ri.", show_alert=True)
        return
    if owner is None:
        await callback.answer("Faqat shaxsiy chatda ishlaydi.", show_alert=True)
        return
    text, markup = _blocked_page(owner, page)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer()


@dp.callback_query(F.data.startswith("bsu:"))
async def unblock_sender_callback(callback: types.CallbackQuery):
    owner = _block_callback_owner(callback)
    try:
        _, sender, page = callback.data.split(":")
        sender_id, page = int(sender), int(page)
        if not 0 < sender_id < 2**63:
            raise ValueError
    except (ValueError, IndexError):
        await callback.answer("Ma’lumot noto‘g‘ri.", show_alert=True)
        return
    if owner is None:
        await callback.answer("Faqat shaxsiy chatda ishlaydi.", show_alert=True)
        return
    removed = unblock_sender(owner, sender_id)
    text, markup = _blocked_page(owner, page)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    await callback.answer("Blokdan chiqarildi" if removed else "Ro‘yxatda yo‘q")


@dp.callback_query(F.data.startswith("fb:"))
async def feedback_callback(callback: types.CallbackQuery):
    """«✅ Foydali / ❌ Keraksiz» — statistika va admin tekshiruvi, vazn o'zgarmaydi.

    Kalitlar umumiy bo'lgani uchun vaznni faqat admin kalitlar menyusidagi
    qo'lda boshqaruv tugmalari bilan o'zgartiradi. Fikr bildirishga esa
    bildirishnoma egasi yoki admin haqli.
    """
    parts = callback.data.split(":")
    try:
        review_id, useful = int(parts[1]), parts[2] == "1"
    except (ValueError, IndexError):
        _record_group_trial_button(callback, "lead_feedback", "invalid_data")
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    review = db_get_lead_review(review_id)
    if not review:
        _record_group_trial_button(callback, "lead_feedback", "review_missing")
        await callback.answer("Bildirishnoma topilmadi.", show_alert=True)
        return
    _id, owner_id, _words, _verdict = review
    actor = callback.from_user.id
    if actor != owner_id and actor != ADMIN_ID:
        _record_group_trial_button(callback, "lead_feedback", "not_owner")
        await callback.answer(
            "Bu bildirishnoma sizga tegishli emas.", show_alert=True
        )
        return
    # Kim bosganidan qat'i nazar, bu tugmalar hech qachon vazn o'zgartirmaydi.
    # Vazn faqat adminning kalitlar menyusidagi qo'lda −/+ amali bilan o'zgaradi.
    try:
        status = fb.record_vote(review_id, useful)
    except Exception:
        _record_group_trial_button(callback, "lead_feedback", "error")
        raise
    _record_group_trial_button(
        callback,
        "lead_feedback",
        {"missing": "vote_missing", "done": "already_voted"}.get(status, "accepted"),
    )
    if status == "missing":
        text = "Bu bildirishnoma topilmadi (baza tozalangan bo'lishi mumkin)."
    elif status == "done":
        text = "Bu xabar allaqachon baholangan. Rahmat!"
    else:
        text = "👍 Fikringiz statistikaga yozildi. Kalit vazni o'zgarmadi."
    await callback.answer(text[:190], show_alert=(status != "ok"))
    if status == "ok":
        admin_sent = None
        if not useful and actor != ADMIN_ID:
            admin_sent = await _send_useless_feedback_to_admin(callback, owner_id)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_feedback_remaining_markup(callback.message)
            )
            note = "ℹ️ Kalit vaznini faqat admin qo‘lda o‘zgartiradi."
            if admin_sent is True:
                note += " Keraksiz bildirishnoma adminga yuborildi."
            elif admin_sent is False:
                note += (" ⚠️ Adminga to‘liq yuborib bo‘lmadi; baho statistikaga yozildi. "
                         "Kerak bo‘lsa, adminga o‘zingiz xabar bering.")
            await callback.message.answer(f"{text}\n\n{note}", parse_mode="HTML")
        except Exception:
            logger.exception("Feedback javobi yuborilmadi")


@dp.callback_query(AdminFilter(), F.data == "wmode")
async def words_mode_toggle(callback: types.CallbackQuery):
    """Hisob (nechta kalit) va ball (vaznlar) rejimini almashtiradi."""
    new_mode = "weight" if get_match_mode() == "count" else "count"
    set_match_mode(new_mode)
    await _edit_words_page(callback.message, 0)
    if new_mode == "weight":
        await callback.answer(
            "⚖️ Ball rejimi: so'zlar vazni yig'iladi", show_alert=True
        )
    else:
        await callback.answer(
            "🔢 Hisob rejimi: nechta kalit topilishi hisoblanadi", show_alert=True
        )


def _threshold_kb() -> InlineKeyboardMarkup:
    rows, chunk = [], []
    for value in SCORE_THRESHOLDS:
        mark = " ✅" if abs(value - get_score_threshold()) < 0.001 else ""
        chunk.append(InlineKeyboardButton(
            text=f"{value:g}{mark}", callback_data=f"wth:{value:g}"
        ))
        if len(chunk) == 4:
            rows.append(chunk)
            chunk = []
    if chunk:
        rows.append(chunk)
    rows.append([
        InlineKeyboardButton(text="◀️ Ro'yxat", callback_data="wpage:0"),
        _close_button(),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(AdminFilter(), F.data == "wthr")
async def words_threshold_menu(callback: types.CallbackQuery):
    try:
        await callback.message.edit_text(
            "🎯 <b>Ball chegarasi</b>\n\n"
            "Xabarning balli shu qiymatdan <b>katta yoki teng</b> bo'lsa "
            "o'tadi.\n\n"
            "• past chegara (0.5–1.0) — ko'proq xabar, ko'proq shovqin\n"
            "• yuqori chegara (2.5–4.0) — kamroq xabar, yuqori aniqlik\n\n"
            f"Hozir: <b>{get_score_threshold():g}</b> "
            f"(rejim: {get_match_mode()})",
            parse_mode="HTML",
            reply_markup=_threshold_kb(),
        )
    except Exception:
        pass
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data.startswith("wth:"))
async def words_threshold_set(callback: types.CallbackQuery):
    try:
        value = float(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato qiymat.", show_alert=True)
        return
    set_score_threshold(value)
    try:
        await callback.message.edit_text(
            "🎯 <b>Ball chegarasi</b>\n\n"
            f"Yangi chegara: <b>{value:g}</b>\n\n"
            "Rejim «ball» bo'lsa shu qiymat ishlatiladi "
            "(rejimni 🔑 Kalit so'zlar sahifasidagi ⚖️ tugmasi bilan "
            "almashtirasiz).",
            parse_mode="HTML",
            reply_markup=_threshold_kb(),
        )
    except Exception:
        pass
    await callback.answer(f"Chegara: {value:g}")


def normalize_group_input(text: str) -> str | None:
    """Guruh manzili yoki ID ni yagona ko'rinishga keltiradi.

    Qabul qilinadi: @username, t.me/username havolasi, t.me/+... taklif
    havolasi, raqamli ID (-100...). Aniqlanmasa None.
    """
    t = (text or "").strip()
    if re.fullmatch(r"-?\d{5,}", t):
        return t
    if "t.me/+" in t or "t.me/joinchat/" in t:
        return t
    m = re.search(r"(?:t\.me/|@)([A-Za-z0-9_]{5,})", t)
    if m:
        return "@" + m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_]{5,}", t):
        return "@" + t
    return None


# --- Admin: O'Z guruhlari (admin ham oddiy foydalanuvchi kabi skanerlaydi) ---
# Guruhlar `user_groups` jadvalida, owner_user_id = ADMIN_ID bilan turadi.
# Shu tufayli admin guruhlari boshqa foydalanuvchilarnikidan aralashmaydi.
@dp.message(AdminFilter(), F.text == BTN_GROUP_ADD)
async def admin_ask_group(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if not user_connected(uid):
        await message.answer(
            "Avval Telegram akkauntingizni ulang: 📱 Akkaunt holati → 🔑 Akkauntni ulash",
            reply_markup=main_menu(admin=True),
        )
        return
    await _show_account_groups(message, uid, state)


@dp.message(AdminFilter(), StateFilter(AddGroup.waiting_group), F.text)
async def admin_save_group(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    uid = message.from_user.id
    value = normalize_group_input(message.text or "")
    if value is None:
        await message.answer(
            "⚠️ Manzil (@username / t.me havola) yoki ID (-100...) yuboring."
        )
        return
    await state.clear()
    ok, err = add_user_group(uid, value)
    if not ok:
        await message.answer(
            f"⚠️ {html.escape(err)}", reply_markup=main_menu(admin=True)
        )
        return
    await message.answer(
        f"✅ Guruh qabul qilindi: <b>{html.escape(value)}</b>\n"
        "⏳ Akkauntingiz orqali tekshirilmoqda (odatda 1 daqiqagacha).\n"
        "Holat: 📋 Guruhlarim",
        parse_mode="HTML",
        reply_markup=main_menu(admin=True),
    )


@dp.message(AdminFilter(), F.text == BTN_GROUPS)
async def admin_list_groups(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    groups = get_user_groups(uid)
    if not groups:
        await message.answer(
            "Sizda hali guruh yo'q. ➕ Guruh qo'shish orqali qo'shing.\n\n"
            "Admin ham o'z akkaunti bilan skanerlaydi. Guruh kuzatuvga "
            "tayyor bo'lsa, umumiy tizim va shaxsiy Start yoqilgan, filtrga "
            "mos xabar topilgan taqdirda bildirishnoma shu chatga yuborishga "
            "uriniladi.",
            reply_markup=main_menu(admin=True),
        )
        return
    links = await _load_group_public_links(uid, state)
    text, markup = _group_list_page(groups, 0, links)
    await message.answer(text, parse_mode="HTML", reply_markup=markup,
                         disable_web_page_preview=True)


# --- Admin: akkauntdagi guruhlarni aniqlash (ID taxmin qilmaslik uchun) ---
GROUP_PICKER_TEXT = (
    "➕ <b>Guruh qo'shish</b>\n\n"
    "Akkauntingiz a'zo bo'lgan guruhni tanlasangiz, u bot kuzatuviga qo'shiladi. "
    "Yangi guruhga qo'shilish uchun username yoki taklif havolasini yuboring. "
    "Kuzatuvga qo'shish faqat roziligingiz bilan bo'ladi."
)
DIALOGS_PAGE_SIZE = 15
DIALOGS_CACHE_KEY = "dialog_picker_dialogs"
DIALOGS_SEARCH_KEY = "dialog_picker_search"
DIALOGS_PAGE_KEY = "dialog_picker_page"
PENDING_JOIN_TARGETS_KEY = "group_join_pending_targets"
PENDING_JOIN_LABEL_KEY = "group_join_pending_label"
PENDING_JOIN_TOKEN_KEY = "group_join_pending_token"
PENDING_JOIN_CREATED_AT_KEY = "group_join_pending_created_at"
PENDING_JOIN_TTL_SECONDS = 10 * 60
_pending_join_expiry_tasks: set[asyncio.Task] = set()

GROUP_MANUAL_TEXT = (
    "✍️ Guruh <b>manzili yoki ID</b> sidan birini yuboring:\n\n"
    "• <code>@guruh_nomi</code> yoki <code>https://t.me/guruh_nomi</code>\n"
    "• <code>-1001234567890</code> (raqamli ID)\n\n"
    "⚠️ Ulangan Telegram akkauntingiz shu guruhda a'zo bo'lishi shart.\n"
    "Topilgan xabarlar faqat sizga keladi.\n\n"
    "Bekor qilish: /cancel"
)


def _group_add_link_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔗 Username/taklif havolasi orqali qo'shilish",
            callback_data="gjoin:link",
        )],
        [_close_button()],
    ])


async def _show_account_groups(
    message: types.Message, uid: int, state: FSMContext
) -> None:
    """Akkauntdagi barcha guruhlarni sahifalab tanlash yoki qidirish."""
    menu = menu_for(uid)
    if not user_connected(uid):
        await message.answer(
            "Avval Telegram akkauntingizni ulang: 📱 Akkaunt holati → "
            "🔑 Akkauntni ulash",
            reply_markup=menu,
        )
        return
    try:
        import scanner_manager

        dialogs = await scanner_manager.list_user_dialogs(uid, limit=None)
    except Exception:
        logger.exception("Dialoglar ro'yxati")
        dialogs = None

    fallback_markup = _group_add_link_keyboard()
    if dialogs is None:
        # Dialog so'rovi sessiya bekor qilinganini endigina aniqlagan bo'lishi
        # mumkin; eski klaviatura o'rniga qayta ulash menyusini ko'rsatamiz.
        if not user_connected(uid):
            await message.answer(
                "⚠️ Sessiya ulanmagan yoki bekor qilingan. "
                "🔑 Login orqali qayta ulang.", reply_markup=menu_for(uid),
            )
        else:
            await message.answer(
                "⚠️ Mavjud guruhlar ro'yxati hozir olinmadi.\n"
                "Sessiya va internetni tekshirib, qayta urinib ko'ring. "
                "Yangi guruh uchun username yoki taklif havolasini kiriting.",
                reply_markup=fallback_markup,
            )
        return
    if not dialogs:
        await message.answer(
            "📭 Akkauntingizda ko'rinadigan guruh topilmadi.\n"
            "Avval Telegramda guruhga qo'shiling, keyin qayta urining.",
            reply_markup=fallback_markup,
        )
        return

    await state.update_data(
        **{
            DIALOGS_CACHE_KEY: dialogs,
            DIALOGS_SEARCH_KEY: "",
            DIALOGS_PAGE_KEY: 0,
        }
    )
    await _render_account_groups(message, uid, state, page=0, query="")


def _filter_dialogs(dialogs, query: str = "") -> list[tuple[int, str]]:
    """Guruh nomi yoki ID bo'yicha qidiruv; bo'sh query hammasini qaytaradi."""
    query = (query or "").strip().casefold()
    if not query:
        return list(dialogs)
    return [
        (chat_id, title)
        for chat_id, title in dialogs
        if query in str(title or "").casefold() or query in str(chat_id)
    ]


def _dialogs_keyboard(
    dialogs, added_ids, page: int = 0, search_query: str = ""
) -> InlineKeyboardMarkup:
    pages = max(1, (len(dialogs) + DIALOGS_PAGE_SIZE - 1) // DIALOGS_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    start = page * DIALOGS_PAGE_SIZE
    rows = []
    for chat_id, title in dialogs[start:start + DIALOGS_PAGE_SIZE]:
        mark = "✅ " if chat_id in added_ids else "➕ "
        label = f"{mark}{_short_text(title or chat_id, 30)}"
        rows.append([
            InlineKeyboardButton(text=label, callback_data=f"gadd:{chat_id}")
        ])

    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text="⬅️ Oldingi", callback_data=f"gpage:{page - 1}"
            ))
        nav.append(InlineKeyboardButton(
            text=f"{page + 1}/{pages}", callback_data=f"gpage:{page}"
        ))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(
                text="Keyingi ➡️", callback_data=f"gpage:{page + 1}"
            ))
        rows.append(nav)

    controls = [
        InlineKeyboardButton(text="🔎 Mening guruhlarim", callback_data="gsearch"),
        InlineKeyboardButton(text="🔄 Yangilash", callback_data="grefresh"),
    ]
    if search_query:
        controls.append(InlineKeyboardButton(
            text="📃 Barchasi", callback_data="gshowall"
        ))
    rows.append(controls)
    rows.append([InlineKeyboardButton(
        text="🔗 Username/taklif havolasi orqali qo'shilish", callback_data="gjoin:link"
    )])
    rows.append([_close_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _picker_dialogs(uid: int, state: FSMContext, refresh: bool = False):
    data = await state.get_data()
    dialogs = data.get(DIALOGS_CACHE_KEY)
    if dialogs is None or refresh:
        try:
            import scanner_manager

            dialogs = await scanner_manager.list_user_dialogs(uid, limit=None)
        except Exception:
            logger.exception("Dialoglar ro'yxatini yangilash")
            return None
        if dialogs is None:
            return None
        await state.update_data(**{DIALOGS_CACHE_KEY: dialogs})
    return dialogs


def _dialog_picker_text(total: int, found: int, page: int, pages: int, query: str):
    text = GROUP_PICKER_TEXT
    if query:
        text += f"\n\n🔎 Qidiruv: <code>{html.escape(query)}</code>"
        text += f"\nMos guruhlar: {found} ta"
    else:
        text += f"\n\nJami guruhlar: {total} ta"
    if found:
        text += f"\nSahifa: {page + 1}/{pages}"
    else:
        text += "\n\nBu so'rovga mos guruh topilmadi."
    return text


async def _render_account_groups(
    target, uid: int, state: FSMContext, page: int = 0,
    query: str | None = None, edit: bool = False, refresh: bool = False,
) -> None:
    dialogs = await _picker_dialogs(uid, state, refresh=refresh)
    if dialogs is None:
        text = "⚠️ Guruhlar ro'yxatini hozir olib bo'lmadi. Qayta urinib ko'ring."
        if edit:
            await target.edit_text(text)
        else:
            await target.answer(text)
        return

    data = await state.get_data()
    if query is None:
        query = data.get(DIALOGS_SEARCH_KEY, "")
    filtered = _filter_dialogs(dialogs, query)
    pages = max(1, (len(filtered) + DIALOGS_PAGE_SIZE - 1) // DIALOGS_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    await state.update_data(**{
        DIALOGS_SEARCH_KEY: query,
        DIALOGS_PAGE_KEY: page,
    })
    added = set()
    for group_row in get_user_groups(uid):
        if group_row[3]:
            added.add(group_row[3])
        try:
            added.add(int(group_row[2]))
        except (TypeError, ValueError):
            pass
    markup = _dialogs_keyboard(filtered, added, page, query)
    text = _dialog_picker_text(len(dialogs), len(filtered), page, pages, query)
    if count_user_groups(uid) >= MAX_USER_GROUPS:
        text += (
            f"\n\n⚠️ {MAX_USER_GROUPS} ta guruh limiti to'lgan. "
            "Yangisini qo'shish uchun avval bittasini o'chiring."
        )
    if edit:
        try:
            await target.edit_text(text, parse_mode="HTML", reply_markup=markup)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=markup)


@dp.callback_query(F.data.startswith("gpage:"))
async def dialog_picker_page_callback(
    callback: types.CallbackQuery, state: FSMContext
):
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Sahifa ma'lumoti noto'g'ri.", show_alert=True)
        return
    await callback.answer()
    await _render_account_groups(
        callback.message, callback.from_user.id, state, page=page, edit=True
    )


@dp.callback_query(F.data == "gsearch")
async def dialog_picker_search_callback(
    callback: types.CallbackQuery, state: FSMContext
):
    await state.set_state(AddGroup.searching_dialogs)
    await callback.answer()
    await callback.message.answer(
        "🔎 Ulangan akkaunt a'zo bo'lgan guruhlar orasidan nom yoki ID qismini yozib qidiring.\n"
        "Bekor qilish: /cancel",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_close_button()]]
        ),
    )


@dp.message(StateFilter(AddGroup.searching_dialogs), F.text)
async def search_account_dialogs(message: types.Message, state: FSMContext):
    query = (message.text or "").strip()
    if query.lower() in {"/cancel", "bekor"}:
        await state.clear()
        await message.answer("Qidiruv bekor qilindi.", reply_markup=menu_for(message.from_user.id))
        return
    await state.set_state(None)
    await _render_account_groups(
        message, message.from_user.id, state, page=0, query=query
    )


def _pending_join_is_fresh(created_at, *, now: float | None = None) -> bool:
    if not isinstance(created_at, (int, float)) or isinstance(created_at, bool):
        return False
    try:
        age = (time.time() if now is None else now) - float(created_at)
    except (OverflowError, TypeError, ValueError):
        return False
    return 0 <= age <= PENDING_JOIN_TTL_SECONDS


async def _expire_pending_join_after_timeout(state: FSMContext, token: str) -> None:
    try:
        await asyncio.sleep(PENDING_JOIN_TTL_SECONDS)
        data = await state.get_data()
        if data.get(PENDING_JOIN_TOKEN_KEY) == token:
            await state.update_data(**{
                PENDING_JOIN_TARGETS_KEY: None,
                PENDING_JOIN_LABEL_KEY: None,
                PENDING_JOIN_TOKEN_KEY: None,
                PENDING_JOIN_CREATED_AT_KEY: None,
            })
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Guruh taklifi muddati tugagach xotiradan o'chmadi")


def _schedule_pending_join_expiry(state: FSMContext, token: str) -> None:
    task = asyncio.create_task(_expire_pending_join_after_timeout(state, token))
    _pending_join_expiry_tasks.add(task)
    task.add_done_callback(_pending_join_expiry_tasks.discard)


def _join_confirmation_markup(uid: int, token: str):
    rows = [[InlineKeyboardButton(
        text="✅ Faqat akkauntni guruhga qo'shish",
        callback_data=f"gjconfirm:{token}:only",
    )]]
    if count_user_groups(uid) < MAX_USER_GROUPS:
        rows.append([InlineKeyboardButton(
            text="✅ Qo'shish va kuzatuvga yozish",
            callback_data=f"gjconfirm:{token}:monitor",
        )])
    rows.append([InlineKeyboardButton(
        text="✖️ Bekor qilish", callback_data=f"gjcancel:{token}"
    )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _join_start_error(error: str) -> str:
    if str(error).startswith("flood_wait:"):
        try:
            seconds = max(0, int(str(error).split(":", 1)[1]))
        except ValueError:
            seconds = 0
        return (
            f"Telegram kutish muddati tugamadi ({seconds} soniya qoldi). "
            "Navbat boshlanmadi."
        )
    return {
        "session_offline": "Telegram akkaunt sessiyasi faol emas. Avval akkauntni ulang.",
        "invalid_targets": "Havolalar ro'yxati yaroqsiz yoki 100 ta limitdan oshgan.",
        "cooldown_unavailable": "Telegram kutish holatini tekshirib bo'lmadi. Xavfsizlik uchun navbat boshlanmadi.",
        "already_running": "Bu akkaunt uchun guruh qo'shilish navbati allaqachon ishlayapti.",
    }.get(error, "Guruh qo'shilish navbatini boshlash imkoni bo'lmadi.")


@dp.callback_query(F.data == "gjoin:link")
async def group_join_link_input_callback(callback: types.CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != uid:
        await callback.answer("Bu amalni shaxsiy chatda bajaring.", show_alert=True)
        return
    if not user_connected(uid):
        await callback.answer("Avval Telegram akkauntini ulang.", show_alert=True)
        return
    await state.set_state(AddGroup.waiting_join_links)
    await state.update_data(**{
        PENDING_JOIN_TARGETS_KEY: None,
        PENDING_JOIN_LABEL_KEY: None,
        PENDING_JOIN_TOKEN_KEY: None,
        PENDING_JOIN_CREATED_AT_KEY: None,
    })
    await callback.answer()
    await callback.message.answer(
        "🔗 Username yoki taklif havolalarini yuboring (har biri alohida satrda).\n"
        "Masalan: <code>@guruh_nomi</code> yoki <code>https://t.me/+...</code>. "
        "Ko'pi bilan 100 ta; takrorlari birlashtiriladi.\n"
        "Bekor qilish: /cancel",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_close_button()]]),
    )


@dp.message(StateFilter(AddGroup.waiting_join_links), F.text)
async def parse_join_links_message(message: types.Message, state: FSMContext):
    from group_link_parser import parse_group_link_batch

    text = (message.text or "").strip()
    if text.lower() in {"/cancel", "bekor"}:
        await state.clear()
        await message.answer("Guruh qo'shish bekor qilindi.", reply_markup=menu_for(message.from_user.id))
        return
    parsed = parse_group_link_batch(text)
    # Taklif havolasi kirish kalitidir; bot javobida ko'rsatilmaydi va
    # imkon qadar chat tarixidan ham o'chiriladi.
    deletion_warning = ""
    try:
        await message.delete()
    except Exception:
        deletion_warning = (
            "⚠️ Xabarni o'chira olmadim. Unda yopiq taklif havolasi bo'lsa, "
            "uni chat tarixidan qo'lda o'chiring.\n\n"
        )
    if not parsed.targets:
        await message.answer(
            deletion_warning
            + f"Yaroqli @username yoki taklif havolasi topilmadi. Xato satrlar: {parsed.invalid_lines} ta.\n"
            + "Guruh nomining o'zi yetarli emas; username yoki taklif havolasi kerak.",
            reply_markup=_group_add_link_keyboard(),
        )
        await state.clear()
        return
    targets = [target.as_state() for target in parsed.targets]
    label = ", ".join(target.display for target in parsed.targets[:5])
    if len(parsed.targets) > 5:
        label += f" va yana {len(parsed.targets) - 5} ta"
    confirm_token = secrets.token_urlsafe(5)
    await state.update_data(**{
        PENDING_JOIN_TARGETS_KEY: targets,
        PENDING_JOIN_LABEL_KEY: label,
        PENDING_JOIN_TOKEN_KEY: confirm_token,
        PENDING_JOIN_CREATED_AT_KEY: time.time(),
    })
    _schedule_pending_join_expiry(state, confirm_token)
    await state.set_state(None)
    text = (
        deletion_warning
        + "🔗 <b>Havolalar tekshirildi</b>\n\n"
        + f"Yagona manzil: <b>{len(parsed.targets)}</b> ta\n"
        + f"Takror: <b>{parsed.duplicates}</b> ta · Xato satr: <b>{parsed.invalid_lines}</b> ta"
    )
    if parsed.overflow:
        text += f" · 100 tadan oshib ketgan: <b>{parsed.overflow}</b> ta"
    text += (
        f"\n\n{html.escape(label)}\n\nDavom etish usulini tanlang. "
        f"Tasdiqlash {PENDING_JOIN_TTL_SECONDS // 60} daqiqa amal qiladi."
    )
    if count_user_groups(message.from_user.id) >= MAX_USER_GROUPS:
        text += f"\n\n⚠️ Kuzatuv limiti ({MAX_USER_GROUPS}) to'lgan; kuzatuvga qo'shish tanlovi berilmaydi."
    await message.answer(
        text, parse_mode="HTML",
        reply_markup=_join_confirmation_markup(message.from_user.id, confirm_token),
    )


@dp.callback_query(F.data.startswith("gjconfirm:"))
async def confirm_group_join_callback(callback: types.CallbackQuery, state: FSMContext):
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        await callback.answer("Bu amalni shaxsiy chatda bajaring.", show_alert=True)
        return
    try:
        _prefix, token, mode = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Tasdiqlash tugmasi noto'g'ri.", show_alert=True)
        return
    if mode not in {"only", "monitor"}:
        await callback.answer("Tanlov noto'g'ri.", show_alert=True)
        return
    uid = callback.from_user.id
    data = await state.get_data()
    if token != data.get(PENDING_JOIN_TOKEN_KEY):
        await callback.answer("Bu tasdiqlash eskirgan. Qayta boshlang.", show_alert=True)
        return
    created_at = data.get(PENDING_JOIN_CREATED_AT_KEY)
    if not _pending_join_is_fresh(created_at):
        await state.update_data(**{
            PENDING_JOIN_TARGETS_KEY: None,
            PENDING_JOIN_LABEL_KEY: None,
            PENDING_JOIN_TOKEN_KEY: None,
            PENDING_JOIN_CREATED_AT_KEY: None,
        })
        await callback.answer("Guruh ma'lumotlari eskirgan; xavfsizlik uchun o'chirildi. Qayta yuboring.", show_alert=True)
        return
    add_to_monitoring = mode == "monitor"
    if add_to_monitoring and count_user_groups(uid) >= MAX_USER_GROUPS:
        await callback.answer(
            f"Kuzatuv limiti {MAX_USER_GROUPS} ta. Faqat akkauntni guruhga qo'shishni tanlang.",
            show_alert=True,
        )
        return
    targets = data.get(PENDING_JOIN_TARGETS_KEY)
    if not targets:
        await callback.answer("Tanlangan guruh topilmadi. Qayta qidiring.", show_alert=True)
        return
    label = data.get(PENDING_JOIN_LABEL_KEY, "tanlangan guruh(lar)")
    import group_join_manager

    started, error = await group_join_manager.start_group_join_job(
        uid, targets, add_to_monitoring=add_to_monitoring
    )
    await state.clear()
    if not started:
        await callback.answer(_join_start_error(error), show_alert=True)
        return
    await callback.answer("Navbat boshlandi")
    controls = group_join_manager.group_join_job_controls(uid).get("inline_keyboard", [])
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(**button) for button in row
    ] for row in controls])
    await callback.message.answer(
        f"⏳ <b>Guruh qo'shilish navbati boshlandi</b>\n{html.escape(str(label))}\n\n"
        "Jarayon fonda ishlaydi. Telegram kutishni talab qilsa, navbat xavfsizlik uchun to'xtaydi.",
        parse_mode="HTML",
        reply_markup=markup,
    )


@dp.callback_query(F.data.startswith("gjcancel:"))
async def cancel_pending_group_join_callback(callback: types.CallbackQuery, state: FSMContext):
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        await callback.answer("Bu amalni shaxsiy chatda bajaring.", show_alert=True)
        return
    try:
        _prefix, token = callback.data.split(":", 1)
    except ValueError:
        await callback.answer("Bekor qilish tugmasi noto'g'ri.", show_alert=True)
        return
    data = await state.get_data()
    if token != data.get(PENDING_JOIN_TOKEN_KEY):
        await callback.answer("Bu tasdiqlash eskirgan.", show_alert=True)
        return
    await state.clear()
    await callback.answer("Bekor qilindi")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@dp.callback_query(F.data.startswith("gjob:"))
async def group_join_job_callback(callback: types.CallbackQuery):
    import group_join_manager

    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        await callback.answer("Bu amalni shaxsiy chatda bajaring.", show_alert=True)
        return
    try:
        _prefix, job_id, action = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Navbat tugmasi noto'g'ri.", show_alert=True)
        return
    uid = callback.from_user.id
    job = group_join_manager.get_group_join_job(uid)
    if job is None or job.job_id != job_id:
        await callback.answer("Bu navbat tugmasi eskirgan.", show_alert=True)
        return
    if action == "pause":
        ok = group_join_manager.pause_group_join_job(uid)
        answer = "Pauza so'rovi berildi; joriy so'rov tugagach to'xtaydi." if ok else "Faol navbat yo'q."
    elif action == "resume":
        ok = group_join_manager.resume_group_join_job(uid)
        answer = "Navbat davom etadi." if ok else "Davom ettiriladigan pauzadagi navbat yo'q."
    elif action == "cancel":
        ok = group_join_manager.cancel_group_join_job(uid)
        answer = "Bekor qilish so'rovi berildi; joriy Telegram so'rovi tugashi mumkin." if ok else "Faol navbat yo'q."
    elif action == "status":
        ok = True
        answer = "Holat yangilandi."
    else:
        await callback.answer("Noma'lum amal.", show_alert=True)
        return
    await callback.answer(answer, show_alert=not ok)
    text = group_join_manager.group_join_job_text(uid)
    controls = group_join_manager.group_join_job_controls(uid).get("inline_keyboard", [])
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(**button) for button in row
    ] for row in controls])
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            await callback.message.answer(text, parse_mode="HTML", reply_markup=markup)


@dp.callback_query(F.data == "gshowall")
async def dialog_picker_show_all_callback(
    callback: types.CallbackQuery, state: FSMContext
):
    await callback.answer()
    await _render_account_groups(
        callback.message, callback.from_user.id, state,
        page=0, query="", edit=True,
    )


@dp.callback_query(F.data == "grefresh")
async def dialog_picker_refresh_callback(
    callback: types.CallbackQuery, state: FSMContext
):
    data = await state.get_data()
    await callback.answer("Ro'yxat yangilanmoqda")
    await _render_account_groups(
        callback.message, callback.from_user.id, state,
        page=data.get(DIALOGS_PAGE_KEY, 0), refresh=True, edit=True,
    )


@dp.message(F.text == BTN_SCAN_GROUPS)
async def scan_groups_alias(message: types.Message, state: FSMContext):
    """Eski «🔎 Akkauntdagi guruhlar» tugmasi — endi ➕ bilan bir joyda.

    Tugma menyudan olib tashlandi (➕ Guruh qo'shish o'zi ro'yxatni
    ko'rsatadi), lekin eski klaviaturalarda qolib ketgan bo'lsa ishlaydi.
    """
    await state.clear()
    await _show_account_groups(message, message.from_user.id, state)


@dp.callback_query(F.data == "gmanual")
async def group_manual_callback(callback: types.CallbackQuery, state: FSMContext):
    """«✍️ Qo'lda kiritish» — guruh manzili/ID sini yozish."""
    uid = callback.from_user.id
    if count_user_groups(uid) >= MAX_USER_GROUPS:
        await callback.answer(
            f"Limit: ko'pi bilan {MAX_USER_GROUPS} ta guruh", show_alert=True
        )
        return
    await state.set_state(AddGroup.waiting_group)
    await callback.message.answer(
        GROUP_MANUAL_TEXT,
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_close_button()]]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("gadd:"))
async def admin_add_dialog_group(
    callback: types.CallbackQuery, state: FSMContext
):
    uid = callback.from_user.id
    try:
        chat_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    existing = next(
        (
            group for group in get_user_groups(uid)
            if group[3] == chat_id or str(group[2]) == str(chat_id)
        ),
        None,
    )
    if existing:
        await callback.answer("Bu guruh sizning ro'yxatingizda allaqachon bor.", show_alert=True)
        return
    if count_user_groups(uid) >= MAX_USER_GROUPS:
        await callback.answer(
            f"Limit: avval mavjud guruhlardan birini o'chiring "
            f"({MAX_USER_GROUPS} ta).",
            show_alert=True,
        )
        return
    ok, err = add_user_group(uid, str(chat_id))
    if not ok:
        await callback.answer(err or "Qo'shilmadi", show_alert=True)
        return
    # Darhol hal qilamiz — 60 soniya kutmang
    try:
        import scanner_manager

        client = scanner_manager._clients.get(uid)
        if client is not None:
            await scanner_manager._resolve_owner_groups(uid, client)
    except Exception:
        logger.exception("Guruhni darhol hal qilish")
    await callback.answer("✅ Qo'shildi")
    data = await state.get_data()
    await _render_account_groups(
        callback.message, uid, state,
        page=data.get(DIALOGS_PAGE_KEY, 0), edit=True,
    )


# --- Admin: foydalanuvchilar boshqaruvi (bitta to'liq kartochka) ---
def _short_text(value, limit: int = 38) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _admin_user_card_text(row) -> str:
    """Bitta foydalanuvchi haqida barcha ma'lumot bitta kartochkada.

    Alohida "guruhlar" bo'limi yo'q: guruhlar, shart, skaner holati,
    tarif, sessiya va statistika shu kartochkaning o'zida ko'rsatiladi.
    """
    (uid, first_name, uname, blocked, expires, created, full_name, phone,
     session_enc, pending_enc, awaiting, session_status, _warn,
     last_found, scanner_enabled) = row
    now = int(time.time())
    tariff_active = _tariff_active_for_scan(uid, expires)
    groups = get_user_groups(uid)
    ok_groups = [g for g in groups if g[6] == "ok"]
    pending_groups = [g for g in groups if g[6] == "pending"]
    error_groups = [g for g in groups if g[6] == "error"]

    try:
        import scanner_manager

        client_online = scanner_manager.is_client_online(uid)
    except Exception:
        client_online = False

    if blocked:
        tariff_line = "⛔ Bloklangan"
    elif is_admin(uid):
        tariff_line = "👑 Admin — tarif talab qilinmaydi"
    elif tariff_active:
        days = (expires - now + 86399) // 86400
        tariff_line = (
            f"✅ Faol — {format_date(expires)} gacha ({days} kun qoldi)"
        )
    else:
        tariff_line = "❌ Faol emas / muddati tugagan"

    if awaiting:
        session_line = "⏳ Login qilingan, admin tasdig'i kutilmoqda"
    elif session_enc:
        session_line = (
            f"{'✅ Ulangan, client onlayn' if client_online else '⚠️ Sessiya bor, client offline'}"
            f" ({html.escape(_short_text(session_status or 'unknown', 24))})"
        )
    else:
        session_line = "❌ Telegram akkaunt ulanmagan"

    keywords = get_keywords()
    condition_ok, condition_line = _scanner_filter_condition(uid, keywords)
    system_on = get_setting("is_active") == "1"
    working_line = _scanner_working_line(
        blocked=bool(blocked), awaiting=bool(awaiting), session_enc=session_enc,
        session_status=session_status, system_on=system_on,
        scanner_enabled=bool(scanner_enabled), client_online=client_online,
        active_group_count=sum(1 for g in ok_groups if g[5] == 1),
        condition_ok=condition_ok, tariff_active=tariff_active,
    )

    last_found_text = (
        time.strftime("%d.%m.%Y %H:%M", time.localtime(last_found))
        if last_found else "hali yo'q"
    )
    created_text = format_date(created) if created else "—"
    # Ro'yxatdan o'tish maydonlari foydalanuvchi tomonidan kiritiladi;
    # matn Telegram limitidan oshib ketmasligi uchun ularni cheklaymiz.
    display_name = _short_text(full_name or first_name or "—", 64)
    username = _short_text(uname or "", 40)
    username_text = f"@{html.escape(username)}" if username else "username yo'q"
    phone_text = _short_text(phone or "—", 32)

    return (
        "👤 <b>Foydalanuvchi kartochkasi</b>\n\n"
        f"👤 Ism: <b>{html.escape(display_name)}</b> ({username_text})\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📱 Telefon: <b>{html.escape(phone_text)}</b>\n"
        f"🗓 Ro'yxatdan o'tgan: {created_text}\n\n"
        f"💳 Tarif: {tariff_line}\n"
        f"🔐 Sessiya: {session_line}\n"
        f"📡 Foydalanuvchi skaneri: {'🟢 Start holatida' if scanner_enabled else '🔴 Stop holatida'}\n"
        f"⚙️ Umumiy tizim: {'✅ yoniq' if system_on else '⏸ admin toʻxtatgan'}\n"
        f"🧪 Skaner holati: <b>{working_line}</b>\n"
        + (_inactive_tariff_scan_note() + "\n" if not blocked and not tariff_active else "")
        + "\n"
        f"🔔 Xabar sharti: {condition_line}\n"
        f"🔑 Kalit so'zlar: {len(get_keywords())} ta\n\n"
        f"👥 <b>Guruhlari: {len(groups)} ta</b> "
        f"(ulangan: {len(ok_groups)}, tekshiruvda: {len(pending_groups)}, "
        f"xato: {len(error_groups)})\n"
        "Barcha guruh nomlarini pastdagi «👥 Guruhlar» tugmasidan ko'ring.\n\n"
        "📊 <b>Statistikasi</b>\n"
        f"🚖 Filtrdan o‘tgan xabarlar: <b>{get_user_counter(uid, 'leads_found')}</b> ta\n"
        f"🕐 Oxirgi topilgan xabar: {last_found_text}"
    )



ADMIN_USER_GROUPS_PAGE_SIZE = 6


def _admin_user_groups_page(uid: int, page: int):
    """Admin uchun guruh nomlari va holatlarini kichik sahifalarda ko'rsatadi."""
    user = get_user_full(uid)
    groups = get_user_groups(uid) if user else []
    total = len(groups)
    pages = max(1, (total + ADMIN_USER_GROUPS_PAGE_SIZE - 1) // ADMIN_USER_GROUPS_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    display_name = _short_text((user[6] or user[1] or "Nomsiz") if user else "Noma'lum", 48)
    lines = [
        "👥 <b>Foydalanuvchi guruhlari</b>",
        f"👤 {html.escape(display_name)} · jami {total} ta",
        f"Sahifa: {page + 1}/{pages}",
        "",
    ]
    start = page * ADMIN_USER_GROUPS_PAGE_SIZE
    for index, group in enumerate(
        groups[start:start + ADMIN_USER_GROUPS_PAGE_SIZE], start + 1
    ):
        gid, _owner, _input_value, chat_id, title, is_active, status, last_error = group
        # input_value chiqarilmaydi: unda yopiq taklif havolasi bo'lishi mumkin.
        public_name = _public_group_username(_input_value)
        name = _short_text(title or (f"@{public_name}" if public_name else f"Guruh #{gid}"), 48)
        if status == "ok":
            state = "✅ Ulangan va kuzatuvda" if is_active else "⏸ Ulangan, faol emas"
        elif status == "pending":
            state = "⏳ Tekshiruvda"
        elif status == "left":
            state = "🚪 A'zolik yo'q"
        elif status == "duplicate":
            state = "🔁 Takror yozuv — kuzatilmaydi"
        else:
            state = "⚠️ Xato"
            if last_error:
                state += f": {html.escape(_short_text(last_error, 48))}"
        chat_part = (
            f" · ID <code>{html.escape(_short_text(str(chat_id), 24))}</code>"
            if chat_id is not None else ""
        )
        lines.append(f"{index}. <b>{html.escape(name)}</b>\n   {state}{chat_part}")
    if not groups:
        lines.append("Guruh qo'shilmagan.")

    buttons = []
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text="⬅️ Oldingi", callback_data=f"ugroups:{uid}:{page - 1}"
        ))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(
            text="Keyingi ➡️", callback_data=f"ugroups:{uid}:{page + 1}"
        ))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(
        text="↩️ Kartochkaga qaytish", callback_data=f"ucard:{uid}"
    )])
    buttons.append([InlineKeyboardButton(
        text="👥 Foydalanuvchilar ro'yxati", callback_data="uback"
    )])
    buttons.append([_close_button()])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


def _user_keyboard(uid: int, blocked: int, with_back: bool = True) -> InlineKeyboardMarkup:
    block_btn = (
        InlineKeyboardButton(
            text="✅ Blokdan chiqarish", callback_data=f"ublock:{uid}"
        )
        if blocked
        else InlineKeyboardButton(
            text="⛔ Bloklash", callback_data=f"ublock:{uid}"
        )
    )
    rows = [
        [
            InlineKeyboardButton(
                text="⏰ Muddat berish", callback_data=f"uterm:{uid}"
            ),
            block_btn,
        ],
        [InlineKeyboardButton(
            text="👥 Guruhlar ro'yxati", callback_data=f"ugroups:{uid}:0"
        )],
        [
            InlineKeyboardButton(
                text="🔄 Kartochkani yangilash",
                callback_data=f"urefresh:{uid}",
            ),
            InlineKeyboardButton(
                text="🔌 Sessiyani uzish", callback_data=f"ukick:{uid}"
            ),
        ],
        [
            InlineKeyboardButton(
                text="♻️ Skanerni qayta yuklash",
                callback_data=f"ureload:{uid}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="🗑 Foydalanuvchini o'chirish",
                callback_data=f"udel:{uid}",
            )
        ],
    ]
    if with_back:
        rows.append([
            InlineKeyboardButton(text="⬅️ Orqaga", callback_data="uback"),
            _close_button(),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _users_list_keyboard(users) -> InlineKeyboardMarkup:
    """Ro'yxat: har bir foydalanuvchi — ism-familiya yozilgan tugma."""
    rows = []
    now = int(time.time())
    for row in users:
        uid, blocked, expires, awaiting = row[0], row[3], row[4], row[10]
        if blocked:
            icon = "⛔"
        elif awaiting:
            icon = "⏳"
        elif expires and expires > now:
            icon = "✅"
        else:
            icon = "❌"
        name = _short_text(row[6] or row[1] or "Nomsiz", 30)
        rows.append([InlineKeyboardButton(
            text=f"{icon} {name}", callback_data=f"ucard:{uid}")])
    rows.append([_close_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _users_list_text(users) -> str:
    active_n = sum(
        1 for u in users if is_subscription_active(u[0]) and not u[3]
    )
    return (
        f"👥 <b>Foydalanuvchilar: {len(users)} ta</b> "
        f"(faol tarif: {active_n} ta)\n\n"
        "Kartochkasini ochish uchun ismni bosing 👇"
    )


@dp.message(AdminFilter(), F.text == BTN_USERS)
async def list_users(message: types.Message, state: FSMContext):
    await state.clear()
    users = [u for u in get_all_users_full() if u[0] != ADMIN_ID]
    if not users:
        await message.answer(
            "👥 Hozircha foydalanuvchilar yo'q.\n"
            "Bot havolasini ulashing — /start bosganlar shu yerda chiqadi."
        )
        return
    await message.answer(
        _users_list_text(users),
        parse_mode="HTML",
        reply_markup=_users_list_keyboard(users),
    )


@dp.callback_query(AdminFilter(), F.data.startswith("ucard:"))
async def open_user_card(callback: types.CallbackQuery):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    row = get_user_full(user_id)
    if not row:
        await callback.answer("Foydalanuvchi topilmadi.", show_alert=True)
        return
    await _answer_quietly(callback)
    await _edit_quietly(
        callback.message,
        _admin_user_card_text(row),
        parse_mode="HTML",
        reply_markup=_user_keyboard(row[0], row[3], with_back=True),
    )


@dp.callback_query(AdminFilter(), F.data.startswith("ugroups:"))
async def admin_user_groups_page_callback(callback: types.CallbackQuery):
    try:
        _prefix, uid_text, page_text = (callback.data or "").split(":")
        user_id, page = int(uid_text), int(page_text)
        if user_id <= 0 or page < 0 or page > 10000:
            raise ValueError
    except (ValueError, AttributeError):
        await callback.answer("Noto'g'ri sahifa.", show_alert=True)
        return
    if not get_user_full(user_id):
        await callback.answer("Foydalanuvchi topilmadi.", show_alert=True)
        return
    await _answer_quietly(callback)
    text, markup = _admin_user_groups_page(user_id, page)
    await _edit_quietly(
        callback.message, text, parse_mode="HTML", reply_markup=markup
    )


@dp.callback_query(AdminFilter(), F.data == "uback")
async def back_to_users(callback: types.CallbackQuery):
    users = [u for u in get_all_users_full() if u[0] != ADMIN_ID]
    if not users:
        await callback.message.edit_text("👥 Foydalanuvchilar yo'q.")
        await callback.answer()
        return
    await callback.message.edit_text(
        _users_list_text(users),
        parse_mode="HTML",
        reply_markup=_users_list_keyboard(users),
    )
    await callback.answer()


async def _refresh_user_card(callback: types.CallbackQuery, user_id: int):
    row = get_user_full(user_id)
    if row:
        await _edit_quietly(
            callback.message,
            _admin_user_card_text(row),
            parse_mode="HTML",
            reply_markup=_user_keyboard(row[0], row[3]),
        )


@dp.callback_query(AdminFilter(), F.data.startswith("urefresh:"))
async def refresh_user_card_callback(callback: types.CallbackQuery):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    await _answer_quietly(callback, "🔄 Yangilandi")
    await _refresh_user_card(callback, user_id)



async def _apply_new_term(admin_message: types.Message, target_id: int, days: int):
    """Yangi muddat eskisini BEKOR qiladi (ustiga qo'shilmaydi)."""
    old = get_user(target_id)
    old_text = format_date(old[4]) if old and old[4] else "yo'q edi"
    expiry = set_new_term(target_id, days)
    await admin_message.answer(
        f"✅ Yangi muddat berildi: <b>{format_date(expiry)}</b> gacha "
        f"({days} kun, hozirdan).\nBekor qilingan eski muddat: {old_text}",
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            target_id,
            "⏰ <b>Tarifingiz yangilandi!</b>\n\n"
            f"📅 Amal qilish muddati: <b>{format_date(expiry)}</b> gacha.",
            parse_mode="HTML",
        )
    except Exception:
        pass


@dp.callback_query(AdminFilter(), F.data.startswith("uterm:"))
async def user_term_start(callback: types.CallbackQuery, state: FSMContext):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{d} kun", callback_data=f"utermset:{user_id}:{d}")
         for d in (1, 7, 30)],
        [InlineKeyboardButton(text="90 kun", callback_data=f"utermset:{user_id}:90"),
         InlineKeyboardButton(text="✏️ Qo'lda yozish", callback_data=f"utermwrite:{user_id}")],
    ])
    await callback.message.answer(
        "⏰ Yangi muddat tanlang yoki qo'lda yozing.\n"
        "⚠️ Yangi muddat <b>eskisini bekor qiladi</b> — ustiga qo'shilmaydi.",
        parse_mode="HTML", reply_markup=kb,
    )
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data.startswith("utermset:"))
async def user_term_set(callback: types.CallbackQuery, state: FSMContext):
    try:
        _p, uid_s, days_s = callback.data.split(":")
        user_id, days = int(uid_s), int(days_s)
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    await _apply_new_term(callback.message, user_id, days)
    await callback.answer("✅ Muddat berildi")


@dp.callback_query(AdminFilter(), F.data.startswith("utermwrite:"))
async def user_term_write(callback: types.CallbackQuery, state: FSMContext):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    await state.set_state(AdminTerm.waiting_days)
    await state.update_data(term_target=user_id)
    await callback.message.answer(
        "✏️ Muddatni kun hisobida yozing (masalan: 45).\n"
        "⚠️ Yangi muddat eskisini bekor qiladi. Bekor qilish: /cancel"
    )
    await callback.answer()


@dp.message(AdminFilter(), StateFilter(AdminTerm.waiting_days), F.text)
async def user_term_days_input(message: types.Message, state: FSMContext):
    text = (message.text or "").strip()
    if not text.isdigit() or not (1 <= int(text) <= 3650):
        await message.answer("⚠️ 1 dan 3650 gacha butun son yozing.")
        return
    data = await state.get_data()
    target = data.get("term_target")
    await state.clear()
    if target:
        await _apply_new_term(message, int(target), int(text))


@dp.callback_query(AdminFilter(), F.data.startswith("ukick:"))
async def admin_user_kick_session(callback: types.CallbackQuery):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    try:
        import scanner_manager
        await scanner_manager.stop_user_client(user_id, revoke=True)
    except Exception:
        logger.exception("Admin sessiya uzish")
    clear_session(user_id)
    await callback.answer("🔌 Sessiya uzildi", show_alert=True)


@dp.callback_query(AdminFilter(), F.data.startswith("udel:"))
async def admin_user_delete(callback: types.CallbackQuery):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    try:
        import scanner_manager
        await scanner_manager.stop_user_client(user_id, revoke=True)
    except Exception:
        pass
    row = get_user_full(user_id)
    if row and row[8]:
        await revoke_session(decrypt_session(row[8]))
    delete_user_completely(user_id)
    await callback.message.edit_text("🗑 Foydalanuvchi butunlay o'chirildi.")
    await callback.answer("O'chirildi")


@dp.callback_query(AdminFilter(), F.data.startswith("ureload:"))
async def admin_user_reload_scanner(callback: types.CallbackQuery):
    """Boshqa foydalanuvchining skaner clientini qayta yuklaydi."""
    try:
        target = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato.", show_alert=True)
        return
    await callback.answer("Yuklanmoqda...")
    try:
        import scanner_manager

        ok = await scanner_manager.restart_user_client(target)
        err = scanner_manager.scan_diagnostics(target).get("start_error", "")
    except Exception:
        logger.exception("Foydalanuvchi skanerini qayta yuklash")
        ok, err = False, "ichki xato"
    if ok:
        await callback.answer("✅ Skaner qayta yuklandi", show_alert=True)
    else:
        await callback.answer(
            f"❌ Yuklanmadi: {err or 'nomaʼlum sabab'}", show_alert=True
        )


@dp.callback_query(AdminFilter(), F.data.startswith("ublock:"))
async def user_block_callback(callback: types.CallbackQuery):
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Xato.", show_alert=True)
        return
    row = get_user(user_id)
    if not row:
        await callback.answer("Topilmadi.", show_alert=True)
        return
    set_user_blocked(user_id, not bool(row[3]))
    await _answer_quietly(
        callback, "⛔ Bloklandi" if not row[3] else "✅ Blokdan chiqarildi"
    )
    await _refresh_user_card(callback, user_id)


# --- Admin: ro'yxatdan o'tish arizalari ---
@dp.message(AdminFilter(), F.text == BTN_APPLICATIONS)
async def list_applications(message: types.Message, state: FSMContext):
    await state.clear()
    pending = [u for u in get_all_users_full() if u[10] and u[0] != ADMIN_ID]
    if not pending:
        await message.answer("📝 Tasdiq kutayotgan arizalar yo'q.")
        return
    await message.answer(f"📝 Arizalar: {len(pending)} ta")
    for row in pending:
        uid = row[0]
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"regok:{uid}"),
            InlineKeyboardButton(text="❌ Rad etish", callback_data=f"regno:{uid}"),
        ]])
        await message.answer(
            f"👤 {html.escape(row[6] or row[1] or '—')} "
            f"(@{html.escape(row[2] or 'yoʻq')})\n"
            f"📱 {html.escape(row[7] or '')}\n🆔 <code>{uid}</code>",
            parse_mode="HTML",
            reply_markup=kb,
        )


# --- Admin: foydalanuvchilarga xabar yuborish (broadcast) ---
_BROADCAST_AUDIENCES = {
    "all": "👥 Hammaga",
    "active": "✅ Tarifi faol",
    "expiring": "⏰ Tugayotganlar (3 kun)",
    "expired": "❌ Tarifi tugaganlar",
}


def _broadcast_recipients(kind: str) -> list[int]:
    import time as _t

    now = int(_t.time())
    users = [u for u in get_all_users_full() if u[0] != ADMIN_ID and not u[3]]
    if kind == "active":
        return [u[0] for u in users if (u[4] or 0) > now]
    if kind == "expiring":
        return [u[0] for u in users if now < (u[4] or 0) <= now + 3 * 86400]
    if kind == "expired":
        return [u[0] for u in users if (u[4] or 0) <= now]
    return [u[0] for u in users]


@dp.message(AdminFilter(), F.text == BTN_BROADCAST)
async def broadcast_start(message: types.Message, state: FSMContext):
    await state.set_state(Broadcast.choosing_audience)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"bcast:{key}")]
        for key, label in _BROADCAST_AUDIENCES.items()
    ])
    await message.answer("📣 Kimlarga yuboramiz?", reply_markup=kb)


@dp.callback_query(AdminFilter(), StateFilter(Broadcast.choosing_audience),
                   F.data.startswith("bcast:"))
async def broadcast_audience(callback: types.CallbackQuery, state: FSMContext):
    kind = callback.data.split(":", 1)[1]
    recipients = _broadcast_recipients(kind)
    await state.update_data(bcast_kind=kind, bcast_recipients=recipients)
    await state.set_state(Broadcast.waiting_message)
    await callback.message.answer(
        f"{_BROADCAST_AUDIENCES.get(kind, kind)} — {len(recipients)} kishi.\n"
        "Endi xabarni yuboring (matn yoki rasm+hujjat, izohi bilan)."
    )
    await callback.answer()


@dp.message(AdminFilter(), StateFilter(Broadcast.waiting_message),
            F.text | F.photo | F.document | F.video)
async def broadcast_collect(message: types.Message, state: FSMContext):
    data = await state.get_data()
    recipients = data.get("bcast_recipients") or []
    await state.update_data(
        bcast_from_chat=message.chat.id, bcast_from_msg=message.message_id
    )
    await state.set_state(Broadcast.confirming)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Yuborish", callback_data="bcastgo"),
        InlineKeyboardButton(text="❌ Bekor qilish", callback_data="bcastcancel"),
    ]])
    await message.answer(
        f"📣 Xabar <b>{len(recipients)}</b> kishiga yuboriladi. Tasdiqlaysizmi?",
        parse_mode="HTML",
        reply_markup=kb,
    )


@dp.callback_query(AdminFilter(), StateFilter(Broadcast),
                   F.data == "bcastcancel")
async def broadcast_cancel(callback: types.CallbackQuery, state: FSMContext):
    """Bekor qilish — auditoriya tanlangandan KEYIN ham ishlaydi."""
    await state.clear()
    try:
        await callback.message.edit_text("❌ Xabar yuborish bekor qilindi.")
    except Exception:
        await callback.message.answer("❌ Xabar yuborish bekor qilindi.")
    await callback.answer("Bekor qilindi")


@dp.callback_query(AdminFilter(), StateFilter(Broadcast.confirming),
                   F.data == "bcastgo")
async def broadcast_go(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    recipients = data.get("bcast_recipients") or []
    from_chat, from_msg = data.get("bcast_from_chat"), data.get("bcast_from_msg")
    await state.clear()
    await callback.answer("Yuborilmoqda...")
    sent = failed = 0
    for uid in recipients:
        try:
            await bot.copy_message(
                chat_id=uid, from_chat_id=from_chat, message_id=from_msg
            )
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)  # Telegram limiti uchun pauza
    await callback.message.answer(
        "📣 <b>Xabar yuborildi!</b>\n\n"
        f"✅ Yetkazildi: {sent} ta\n❌ Yetkazilmadi: {failed} ta",
        parse_mode="HTML",
    )


# --- Admin: statistika ---
def _feedback_stats_line() -> str:
    """Statistika uchun feedback qatori (foydali / keraksiz ulushi)."""
    try:
        stats = get_feedback_stats()
    except Exception:
        return ""
    total = stats.get("useful", 0) + stats.get("useless", 0)
    if not total:
        return ""
    pct = round(100 * stats["useful"] / total)
    return (
        f"👍 Fikr-mulohaza: <b>{total}</b> ta baholangan — "
        f"✅ {stats['useful']} ({pct}%), ❌ {stats['useless']}\n"
    )


# --- So'zlar tahlili: qaysi so'z ko'p «keraksiz» bo'lyapti ---

# Tahlilda bir so'z kamida shuncha baholangan xabarda qatnashsin.
STATS_MIN_TOTAL = 2
# Bir bosishda vaznni qancha o'zgartirish (feedback bilan bir xil).
STATS_STEP = 0.25


def _word_stats_text(min_total: int = STATS_MIN_TOTAL) -> str:
    """Tahlil matni: noto'g'ri ishlayotgan so'zlar va maslahat."""
    stats = get_word_feedback_stats(min_total)
    total = stats["total_reviews"]
    if not total:
        return (
            "🔍 <b>So'zlar tahlili</b>\n\n"
            "Hozircha baholangan xabar yo'q.\n\n"
            "Bildirishnomalardagi <b>✅ Foydali</b> / <b>❌ Keraksiz</b> "
            "tugmalarini bosing — 10–15 ta bosishdan keyin bu yerda "
            "qaysi so‘zlar baholangan xabarlarda uchragani ko‘rinadi."
        )

    lines = [
        "🔍 <b>So'zlar tahlili</b>",
        "",
        f"Baholangan xabarlar: <b>{total}</b> ta",
        "",
    ]
    bad = stats["useless"][:8]
    good = stats["useful"][:5]

    if bad:
        lines.append("❌ <b>Ko'p «keraksiz» bo'lgan so'zlar</b> "
                     "— tekshirish uchun:")
        for word, useless, count, rate in bad:
            pid = word_id_by_text(word)
            weight = get_phrase(pid)[2] if pid else 0.0
            lines.append(
                f"  • <b>{html.escape(word, quote=False)}</b> — "
                f"{useless}/{count} ({rate * 100:.0f}%) · vazn {weight:+g}"
            )
    else:
        lines.append("❌ Hozircha «keraksiz» deb belgilangan so'z yo'q.")

    if good:
        lines.append("")
        lines.append("✅ <b>Ko'p «foydali» bo'lgan so'zlar</b> "
                     "— tekshirish uchun:")
        for word, useful, count, rate in good:
            lines.append(
                f"  • <b>{html.escape(word, quote=False)}</b> — "
                f"{useful}/{count} ({rate * 100:.0f}%)"
            )

    lines += [
        "",
        "ℹ️ Baholar so‘zning o‘zi sabab bo‘lganini isbotlamaydi. "
        "Vaznni o‘zgartirishdan avval xabarlarni tekshiring.\n"
        "ℹ️ Quyidagi tugmalar vaznni <b>0.25</b> ga pasaytiradi "
        "(bir bosish = bir qadam). Kerak bo'lsa qayta bosing.",
        "ℹ️ Kamida "
        f"{STATS_MIN_TOTAL} ta xabarda qatnashgan so'zlar ko'rsatiladi — "
        "bitta tasodifiy bosish statistikani buzmasin.",
    ]
    return "\n".join(lines)


def _word_stats_kb(min_total: int = STATS_MIN_TOTAL) -> InlineKeyboardMarkup:
    stats = get_word_feedback_stats(min_total)
    rows = []
    for word, _useless, _count, _rate in stats["useless"][:4]:
        pid = word_id_by_text(word)
        if pid is None:
            continue
        rows.append([InlineKeyboardButton(
            text=f"➖0.25 {word}"[:40],
            callback_data=f"wsadj:{pid}:{min_total}",
        )])
    rows.append([
        InlineKeyboardButton(text="🔄 Yangilash", callback_data=f"wstats:{min_total}"),
        InlineKeyboardButton(text="◀️ Statistika", callback_data="wstback"),
    ])
    rows.append([_close_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(AdminFilter(), F.data.startswith("wstats"))
async def word_stats_callback(callback: types.CallbackQuery):
    """🔍 So'zlar tahlili (statistika sahifasidan ochiladi)."""
    min_total = STATS_MIN_TOTAL
    if ":" in callback.data:
        try:
            min_total = max(1, int(callback.data.split(":", 1)[1]))
        except ValueError:
            min_total = STATS_MIN_TOTAL
    text = _word_stats_text(min_total)
    kb = _word_stats_kb(min_total)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data == "wstback")
async def word_stats_back(callback: types.CallbackQuery):
    """◀️ Statistika — asosiy statistika sahifasiga qaytish."""
    try:
        await callback.message.edit_text(
            _admin_stats_text(), parse_mode="HTML",
            reply_markup=_admin_stats_kb(),
        )
    except Exception:
        await callback.message.answer(
            _admin_stats_text(), parse_mode="HTML",
            reply_markup=_admin_stats_kb(),
        )
    await callback.answer()


@dp.callback_query(AdminFilter(), F.data.startswith("wsadj:"))
async def word_stats_adjust(callback: types.CallbackQuery):
    """Tahlildan turib vaznni pasaytirish (bir bosish = bir qadam)."""
    parts = callback.data.split(":")
    try:
        pid = int(parts[1])
        min_total = int(parts[2]) if len(parts) > 2 else STATS_MIN_TOTAL
    except (ValueError, IndexError):
        await callback.answer("Xato ma'lumot.", show_alert=True)
        return
    row = get_phrase(pid)
    if not row:
        await callback.answer("So'z topilmadi.", show_alert=True)
        return
    old = row[2]
    # Umumiy qoida (feedback._shift): 0 ga o'tilmaydi, belgi almashmaydi,
    # |vazn| MAX_ABS dan oshmaydi — qo'lda bosishda ham xuddi shunday.
    new = fb._shift(old, -STATS_STEP)
    update_phrase(pid, weight=new)
    logger.info(
        "[WSTATS] so'z=%s vazn %s -> %s (admin=%s)",
        row[1], old, new, callback.from_user.id,
    )
    text = _word_stats_text(min_total)
    kb = _word_stats_kb(min_total)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        pass
    await callback.answer(f"⚖️ {row[1]}: {old:+g} → {new:+g}")


def _admin_stats_text() -> str:
    """Admin statistikasi matni (tugmadan ham, inline «orqaga» dan ham)."""
    users = [u for u in get_all_users() if u[0] != ADMIN_ID]
    active_users = sum(1 for u in users if is_subscription_active(u[0]) and not u[3])
    blocked_users = sum(1 for u in users if u[3])
    groups = get_all_user_groups()
    active_groups = sum(1 for g in groups if g[6] == "ok" and g[5] == 1)
    now = int(time.time())
    expiring = sum(
        1
        for u in users
        if u[4] and now < u[4] <= now + 3 * 86400 and not u[3]
    )
    return (
        "📊 <b>Statistika</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{len(users)}</b> ta\n"
        f"✅ Faol tarif: <b>{active_users}</b> ta\n"
        f"⏰ 3 kun ichida tugaydi: <b>{expiring}</b> ta\n"
        f"⛔ Bloklangan: <b>{blocked_users}</b> ta\n\n"
        f"🚖 Filtrdan o‘tgan xabarlar (jami): <b>{get_counter('leads_found')}</b> ta\n"
        f"📨 Telegram qabul qilgan bildirishnomalar: <b>{get_counter('notifications_sent')}</b> ta\n"
        + _feedback_stats_line()
        + daily_stats.build_admin_overview_lines()
        + f"\n🔑 Kalitlar: <b>{len(get_keywords())}</b> ta\n"
        f"👥 Sozlamada faol guruhlar: <b>{active_groups}</b> / {len(groups)} ta\n"
        f"⚙️ Tizim: {'▶️ ishlayapti' if get_setting('is_active') == '1' else '⏸ toʻxtatilgan'}"
    )


def _admin_stats_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="👤 Foydalanuvchilar kesimida",
            callback_data="dstats:users:0",
        )],
        [InlineKeyboardButton(
            text="🔍 So'zlar tahlili (fikr-mulohaza)",
            callback_data="wstats",
        )],
        [_close_button()],
    ])


@dp.message(AdminFilter(), F.text == BTN_STATS)
async def show_stats(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        _admin_stats_text(),
        parse_mode="HTML",
        reply_markup=_admin_stats_kb(),
    )


ADMIN_STATS_USERS_PAGE_SIZE = 8


def _admin_stats_users_page(page: int = 0):
    users = [row for row in get_all_users_full() if row[0] != ADMIN_ID]
    total = len(users)
    pages = max(1, (total + ADMIN_STATS_USERS_PAGE_SIZE - 1) // ADMIN_STATS_USERS_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    start = page * ADMIN_STATS_USERS_PAGE_SIZE
    lines = [
        "👤 <b>Foydalanuvchi statistikasi</b>",
        f"Jami: <b>{total}</b> ta · sahifa {page + 1}/{pages}",
        "Statistikani ochish uchun foydalanuvchini tanlang:",
    ]
    rows = []
    for user in users[start:start + ADMIN_STATS_USERS_PAGE_SIZE]:
        uid = int(user[0])
        name = _short_text(user[6] or user[1] or "Nomsiz", 28)
        label = f"{name} · {uid}"
        rows.append([InlineKeyboardButton(
            text=label[:64], callback_data=f"dstats:user:{uid}"
        )])
    if not users:
        lines.append("\nHozircha foydalanuvchilar yo'q.")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            text="◀️", callback_data=f"dstats:users:{page - 1}"
        ))
    if page + 1 < pages:
        nav.append(InlineKeyboardButton(
            text="▶️", callback_data=f"dstats:users:{page + 1}"
        ))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(
        text="📊 Umumiy statistika", callback_data="dstats:overview"
    )])
    rows.append([_close_button()])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _admin_stats_user_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="📅 Bugun", callback_data=f"dstats:period:{user_id}:today"
            ),
            InlineKeyboardButton(
                text="🗓 Shu oy", callback_data=f"dstats:period:{user_id}:monthly"
            ),
        ],
        [InlineKeyboardButton(
            text="📊 To'liq", callback_data=f"dstats:period:{user_id}:summary"
        )],
        [
            InlineKeyboardButton(
                text="◀️ Foydalanuvchilar", callback_data="dstats:users:0"
            ),
            InlineKeyboardButton(
                text="📈 Umumiy", callback_data="dstats:overview"
            ),
        ],
        [_close_button()],
    ])


def _admin_stats_user_text(user_id: int, period: str = "summary") -> str | None:
    row = get_user_full(user_id)
    if not row:
        return None
    name = _short_text(row[6] or row[1] or "Nomsiz", 64)
    return (
        f"👤 <b>{html.escape(name)}</b> · <code>{user_id}</code>\n\n"
        + daily_stats.build_user_stats_text(
            user_id, period=period, title="📊 Foydalanuvchi statistikasi"
        )
    )


@dp.callback_query(AdminFilter(), F.data.startswith("dstats:users:"))
async def admin_stats_users_callback(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    try:
        page = max(0, int(callback.data.rsplit(":", 1)[1]))
    except (ValueError, IndexError):
        await callback.answer("Xato sahifa.", show_alert=True)
        return
    await _answer_quietly(callback)
    text, markup = _admin_stats_users_page(page)
    await _edit_quietly(
        callback.message, text, parse_mode="HTML", reply_markup=markup
    )


@dp.callback_query(AdminFilter(), F.data.startswith("dstats:user:"))
async def admin_stats_user_callback(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    try:
        user_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Xato foydalanuvchi.", show_alert=True)
        return
    text = _admin_stats_user_text(user_id)
    if text is None:
        await callback.answer("Foydalanuvchi topilmadi.", show_alert=True)
        return
    await _answer_quietly(callback)
    await _edit_quietly(
        callback.message, text, parse_mode="HTML",
        reply_markup=_admin_stats_user_keyboard(user_id),
    )


@dp.callback_query(AdminFilter(), F.data.startswith("dstats:period:"))
async def admin_stats_period_callback(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    try:
        _prefix, _period_tag, user_id_text, period = callback.data.split(":")
        user_id = int(user_id_text)
    except (ValueError, IndexError):
        await callback.answer("Xato statistika so'rovi.", show_alert=True)
        return
    if period not in {"today", "monthly", "summary"}:
        await callback.answer("Noto'g'ri davr.", show_alert=True)
        return
    text = _admin_stats_user_text(user_id, period)
    if text is None:
        await callback.answer("Foydalanuvchi topilmadi.", show_alert=True)
        return
    await _answer_quietly(callback)
    await _edit_quietly(
        callback.message, text, parse_mode="HTML",
        reply_markup=_admin_stats_user_keyboard(user_id),
    )


@dp.callback_query(AdminFilter(), F.data == "dstats:overview")
async def admin_stats_overview_callback(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("Ruxsat yo'q.", show_alert=True)
        return
    await _answer_quietly(callback)
    await _edit_quietly(
        callback.message, _admin_stats_text(), parse_mode="HTML",
        reply_markup=_admin_stats_kb(),
    )


# Xabar sharti juda yuqori bo'lsa, mijoz xabarlari deyarli o'tmaydi.
# Amaliy o'lchov: shart 2 da 12/12, 3 da 10/12, 4 da 1/12 o'tadi.
TOO_HIGH_COUNT = 4


def count_warning(required: int) -> str:
    """Shart yuqori bo'lsa tushunarli ogohlantirish (aks holda '')."""
    if required < TOO_HIGH_COUNT:
        return ""
    return (
        f"⚠️ <b>Shart juda yuqori: {required} ta.</b>\n"
        "Qisqa xabarlar bu shartdan o‘tmasligi mumkin. "
        "Chegarani o‘z xabarlaringiz bilan sinab ko‘ring."
    )


def scanner_status_text() -> str:
    """Diagnostika: nega xabar kelmayotganini bir qarashda ko'rsatadi."""
    groups = get_all_user_groups()
    active = [g for g in groups if g[6] == "ok" and g[5] == 1]
    pending = [g for g in groups if g[6] == "pending"]
    errored = [g for g in groups if g[6] == "error"]
    paused = [g for g in groups if g[6] == "ok" and g[5] != 1]

    # Markaziy userbot yo'q: har bir foydalanuvchi o'z sessiyasi bilan
    # ishlaydi. Shuning uchun "userbot javob bermayapti" o'rniga
    # haqiqiy sessiyalar holati ko'rsatiladi.
    try:
        import scanner_manager

        online_ids = scanner_manager.online_user_ids()
    except Exception:
        online_ids = []

    if online_ids:
        session_line = (
            f"📡 Faol sessiyalar: <b>{len(online_ids)}</b> ta "
            "(Telegramga ulangan; guruhlar alohida tekshiriladi)"
        )
    else:
        session_line = (
            "📡 Faol sessiyalar: <b>0</b> ta — hech kim onlayn emas. "
            "📱 Akkaunt holati → 🔑 Akkauntni ulash (yoki server ishga "
            "tushganini tekshiring)"
        )

    keywords = get_keywords()
    match_mode = get_match_mode()
    if not keywords:
        filter_line = "⚠️ Filtr ishlamaydi — kalit so'zlar kiritilmagan"
    elif match_mode == "weight":
        threshold = get_score_threshold()
        positive_ceiling = sum(
            max(0.0, float(weight))
            for _word, weight, _strict in get_keywords_weighted()
        )
        filter_line = f"🔔 Standart ball chegarasi: <b>{threshold:g}</b>"
        if threshold > positive_ceiling:
            filter_line += (
                f" — ⚠️ ijobiy kalitlarning eng yuqori jami {positive_ceiling:g}; "
                "shartdan xabar o'ta olmaydi"
            )
        else:
            filter_line += f" (ijobiy kalitlarning yuqori chegarasi: {positive_ceiling:g})"
    else:
        required = get_match_count()
        if required > len(keywords):
            filter_line = (
                f"⚠️ Shart bajarilmaydi: {required} ta kalit kerak, "
                f"ro'yxatda esa {len(keywords)} ta"
            )
        else:
            filter_line = (
                f"🔔 Shart: kamida <b>{required}</b> ta kalit mos kelishi kerak"
                + ("  ⚠️ yuqori" if required >= TOO_HIGH_COUNT else "")
            )

    lines = [
        "📊 <b>Skaner holati</b>",
        "",
        f"⚙️ Tizim: {'▶️ ishlayapti' if get_setting('is_active') == '1' else '⏸ TOʻXTATILGAN — ▶️ yoqish kerak'}",
        session_line,
        f"🔑 Kalitlar: <b>{len(keywords)}</b> ta",
        filter_line,
        f"👥 Sozlamada faol guruhlar: <b>{len(active)}</b> ta",
    ]
    if pending:
        lines.append(f"⏳ Tekshiruvdagi guruhlar: {len(pending)} ta")
    if paused:
        lines.append(f"⏸ To'xtatilgan guruhlar: {len(paused)} ta (▶️ yoqing)")
    if errored:
        lines.append(f"⚠️ Xatoli guruhlar: {len(errored)} ta (📋 Guruhlarim da sababi bor)")
    if not groups:
        lines.append("📭 Guruh umuman qo'shilmagan — ➕ Guruh qo'shish dan qo'shing")
    elif not active:
        lines.append("📭 Faol guruh yo'q — guruh ulanganini tekshiring")
    lines += [
        "",
        "ℹ️ Bu umumiy ko‘rinish; har bir foydalanuvchida Start, ishlayotgan "
        "sessiya, kuzatuvdagi faol guruh va mos filtr sharti ham kerak.",
        "💳 Tarif tugashi skanerni to‘xtatmaydi: mos topilma uchun faqat "
        "umumiy bildirishnoma yuborishga uriniladi, mijoz tafsilotlari yashiriladi.",
        "📬 Bildirishnoma guruh egasiga yuboriladi; Bot API/Telegram yetkazishi "
        "alohida va kafolatlanmaydi.",
    ]
    return "\n".join(lines)


@dp.message(AdminFilter(), F.text == BTN_TEST)
async def scan_test_start(message: types.Message, state: FSMContext):
    await state.set_state(ScanTest.waiting_text)
    await message.answer(
        scanner_status_text()
        + "\n\n🧪 <b>Test:</b> endi namuna xabar yozib yuboring — "
        "filtr bosqichlarini tekshirib, mos yoki mos emasligini sabab bilan "
        "ko'rsataman. Bu real guruhdagi yetkazilishni kafolatlamaydi."
        "\n\nBekor qilish: /cancel",
        parse_mode="HTML",
    )


@dp.message(AdminFilter(), StateFilter(ScanTest.waiting_text), F.text)
async def scan_test_check(message: types.Message, state: FSMContext):
    if (message.text or "").strip() in MENU_BUTTONS | _LEGACY_BUTTONS:
        await state.clear()
        return
    await state.clear()
    # Admin ham xuddi foydalanuvchi kabi HAQIQIY zanjirdan o'tkazadi:
    # shu bilan "nega xabar kelmadi" ni o'z ko'zi bilan ko'radi.
    await message.answer(
        scan_test_report(message.from_user.id, message.text or ""),
        parse_mode="HTML",
        reply_markup=main_menu(),
    )


@dp.message(AdminFilter(), F.text.in_({BTN_TOGGLE, BTN_TOGGLE_OLD}))
async def toggle_system(message: types.Message, state: FSMContext):
    """BUTUN tizimni yoqadi/to'xtatadi — barcha foydalanuvchi skanerlariga ta'sir."""
    await state.clear()
    current = get_setting("is_active")
    new_status = "0" if current == "1" else "1"
    set_setting("is_active", new_status)

    if new_status == "0":
        head = "⏸ <b>Butun tizim to'xtatildi</b> — hech kimga xabar bormaydi."
    else:
        head = (
            "▶️ <b>Umumiy tizim yoqildi.</b> Bu xabar kelishini o'zi kafolatlamaydi."
            "\n\nHar bir foydalanuvchida Start, ishlayotgan sessiya, kuzatuvdagi "
            "faol guruh va mos filtr sharti ham kerak. Tarif tugasa skaner "
            "to'xtamaydi; faqat umumiy bildirishnomaga urinadi."
        )
    # Eslatma: bu umumiy o'chirgich. Adminning SHAXSIY skaneri
    # 📱 Akkaunt holati ichidan boshqariladi (u alohida holat).
    await message.answer(
        head
        + "\n\nShaxsiy skaneringiz holati: 📱 Akkaunt holati.",
        parse_mode="HTML",
        reply_markup=main_menu(),
    )


class NotAdminFilter(BaseFilter):
    async def __call__(self, event: types.TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        return user is not None and not is_admin(user.id)


@dp.message(NotAdminFilter(), F.text)
async def user_fallback(message: types.Message, state: FSMContext):
    """Oddiy foydalanuvchiga admin tugmalari ishlamaydi - o'z menyusi chiqadi."""
    await state.clear()
    upsert_user(
        message.from_user.id,
        message.from_user.first_name or "",
        message.from_user.username or "",
    )
    await message.answer(
        "Quyidagi menyudan foydalaning 👇\n\n"
        + subscription_text(get_user(message.from_user.id)),
        parse_mode="HTML",
        reply_markup=user_menu_for(message.from_user.id),
    )


@dp.callback_query()
async def stale_callback(callback: types.CallbackQuery):
    """Eskirgan tugma (bot qayta ishga tushgan, holat yo'qolgan va h.k.).

    Bu handler ENG OXIRIDA turadi: yuqoridagi hech bir handler tugmani
    tanimasa, foydalanuvchi jim qolmaydi — aniq yo'l ko'rsatiladi.
    """
    await callback.answer(
        "⏳ Bu tugma eskirgan (holat yangilangan). Menyudan qaytadan boshlang.",
        show_alert=True,
    )


@dp.message(AdminFilter(), F.text)
async def admin_fallback(message: types.Message, state: FSMContext):
    """Admin notanish matn yozsa ham jim qolmaydi."""
    await message.answer(
        "Tushunmadim 🙂 Quyidagi menyudan foydalaning:",
        reply_markup=main_menu(admin=True),
    )


async def main():
    missing = [m for m in missing_settings() if m in ("BOT_TOKEN", "ADMIN_ID")]
    if missing:
        raise SystemExit(
            "❌ Sozlamalar yetishmaydi: "
            + ", ".join(missing)
            + ". telegram_scanner/.env faylini .env.example asosida to'ldiring."
        )
    logbuffer.install()   # 🧾 Diagnostika: loglar xotirada saqlanadi
    init_db()
    # Avvalgi versiyada nazorat slaydi yoqilgan bo'lsa, uni bir marta yopamiz.
    try:
        await review.disable()
    except Exception:
        logger.warning("Eski nazorat slaydini yopib bo'lmadi", exc_info=True)
    logger.info("Boshqaruv boti ishga tushdi...")

    # MUHIM: sessiya manageri shu yerda ham ishga tushadi. Servis
    # to'g'ridan-to'g'ri bot.py bilan ko'tarilsa, ilgari sync loop umuman
    # ishlamasdi — natijada hech bir sessiya yuklanmay, xabar kelmasdi.
    try:
        import scanner_manager

        scanner_manager.start_background()
        await scanner_manager.sync_now()
    except Exception:
        logger.exception("Sessiya managerini ishga tushirish")

    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot)
    finally:
        # Eski nazorat slaydini yopish uchun ishlatilgan HTTP sessiyasini yopish.
        await review.close_api_session()


if __name__ == "__main__":
    asyncio.run(main())
