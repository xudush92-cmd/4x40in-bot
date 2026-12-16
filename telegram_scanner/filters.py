"""Filtr zanjiri — skaner ham, test ham AYNAN shu koddan foydalanadi.

Bitta umumiy kalit so'zlar ro'yxati. Boshqa yordamchi ro'yxat yo'q
(stop-so'zlar va mijoz so'zlari olib tashlangan): admin faqat kerakli
so'zlarni yozadi, ortiqcha ro'yxat ko'paytirilmaydi.

Tartib BITTA joyda — ``evaluate()`` da:

    1. Tizim (admin) to'xtatmaganmi
    2. Hisob bloklanmaganmi; skaner yo'lida tarif faolligi faqat tafsilotlarga ta'sir qiladi
    3. Foydalanuvchining umumiy Stop/Start holati
    4. Xabar shu foydalanuvchining faol guruhidanmi
    5. Kalit so'zlar soni yoki ball shartga yetadimi

    Production skaner va unga mos test ``allow_inactive_subscription=True``
    ishlatadi: muddati tugagan tarif mos xabarni to'xtatmaydi, bildirishnomani
    umumiy qiladi. Oddiy ``evaluate()`` chaqiruvi tarif tugaganda to'xtaydi.

Emoji va stiker mavjudligi alohida bloklash yoki ball kamaytirish sababi emas.

Skaner faqat ``verdict.ok`` ni ko'radi; test esa ``verdict.stages`` ni
ko'rsatib, qaysi bosqichda to'xtaganini aytadi.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field

from config import ADMIN_ID
from database import (
    get_keywords,
    get_keywords_weighted,
    get_match_count,
    get_match_mode,
    get_owner_active_chat_ids,
    get_score_threshold,
    get_user_score_threshold,
    get_setting,
    get_user_match_count,
    get_user,
    get_user_scanner_enabled,
    cached_read_connection,
)
from matcher import match_keywords, score_text

# Bosqich nomlari — testda shu tartibda ko'rsatiladi
STAGE_TITLES = [
    ("system", "Tizim (admin) holati"),
    ("tariff", "Tarif / bloklanish"),
    ("scanner", "Umumiy skaner"),
    ("group", "Guruh"),
    ("keywords", "Kalit so'zlar"),
]

OK = "ok"          # bosqich o'tdi
FAIL = "fail"      # shu bosqichda to'xtadi
SKIP = "skip"      # oldingi bosqichda to'xtagani uchun tekshirilmadi
INFO = "info"      # o'tkazib yuboriladigan ma'lumot (masalan, guruh tekshiruvi)


@dataclass
class Stage:
    key: str
    status: str
    text: str
    title: str = ""


@dataclass
class Verdict:
    ok: bool
    stage: str = ""
    detail: str = ""
    stages: list[Stage] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    required: int = 0
    total_keywords: int = 0
    # Vaznli rejim ma'lumotlari (matn/ro'yxat uchun)
    mode: str = "count"
    score: float = 0.0
    threshold: float = 0.0
    own_threshold: bool = False
    tariff_active: bool = True
    account_blocked: bool = False
    positives: dict = field(default_factory=dict)
    negatives: dict = field(default_factory=dict)


def _fmt(words) -> str:
    return ", ".join(words) if words else "—"


# Bitta xabar bir necha marta baholanadi: guruhni kuzatayotgan har bir
# ega uchun, push va zaxira orqali, tahrirda. Kalit so'zlar va shart
# o'zgarmagan bo'lsa natija bir xil — qayta hisoblanmaydi. Kalit
# (matn, kalitlar, shart) bo'yicha: ro'yxat o'zgarsa natija yangidan olinadi.
_RESULT_CACHE_MAX = 2048
_result_cache: OrderedDict = OrderedDict()


def _cached_result(key, compute):
    """Natija faqat o'qiladi (chaqiruvchilar nusxa oladi), shuning uchun ulashiladi."""
    value = _result_cache.get(key)
    if value is not None:
        _result_cache.move_to_end(key)
        return value
    value = compute()
    _result_cache[key] = value
    if len(_result_cache) > _RESULT_CACHE_MAX:
        _result_cache.popitem(last=False)
    return value


def evaluate(
    owner_id: int,
    text: str,
    *,
    is_sticker: bool = False,
    chat_id: int | None = None,
    check_group: bool = True,
    allow_inactive_subscription: bool = False,
) -> Verdict:
    """Xabar egasiga yuboriladimi — to'liq zanjir bo'yicha.

    Production skaner va shu zanjirni tekshiruvchi namuna testi
    ``allow_inactive_subscription=True`` ishlatadi: tarif bo'lmasa
    keyin Start/guruh/kalit filtrlari davom etadi, verdict esa tafsilotlarni
    yashirish kerakligini ``tariff_active`` bilan bildiradi. Boshqa
    chaqiruvlarda standart ``False`` muddati tugagan tarifda to'xtaydi.
    O'qishlar keshdan beriladi; baza o'zgarsa kesh darhol yangilanadi.
    """
    with cached_read_connection() as conn:
        return _evaluate_with_connection(
            owner_id,
            text,
            conn=conn,
            is_sticker=is_sticker,
            chat_id=chat_id,
            check_group=check_group,
            allow_inactive_subscription=allow_inactive_subscription,
        )


def _evaluate_with_connection(
    owner_id: int,
    text: str,
    *,
    conn,
    is_sticker: bool = False,
    chat_id: int | None = None,
    check_group: bool = True,
    allow_inactive_subscription: bool = False,
) -> Verdict:
    """Bitta SQLite ulanishini zanjirning barcha DB o'qishlarida ishlatadi.

    ``check_group=False`` — test rejimi: guruh noma'lum, shu bosqich
    ma'lumot sifatida ko'rsatiladi (xabar guruhdan kelmagan).
    """
    stages: list[Stage] = []
    verdict = Verdict(ok=False)

    titles = dict(STAGE_TITLES)

    def add(key: str, status: str, text_: str) -> None:
        stages.append(Stage(key, status, text_, titles.get(key, key)))

    def finish(key: str, detail: str) -> Verdict:
        add(key, FAIL, detail)
        verdict.stage, verdict.detail = key, detail
        # Qolgan bosqichlarni "tekshirilmadi" deb to'ldiramiz
        done = {s.key for s in stages}
        for k, _title in STAGE_TITLES:
            if k not in done:
                add(k, SKIP, "tekshirilmadi")
        verdict.stages = stages
        return verdict

    # 1. Tizim
    if get_setting("is_active", conn=conn) != "1":
        return finish("system", "tizim admin tomonidan ⏸ to'xtatilgan")
    add("system", OK, "🟢 yoniq")

    # 2. Tarif (admin uchun talab qilinmaydi)
    if owner_id == ADMIN_ID:
        verdict.tariff_active = True
        add("tariff", INFO, "admin — tarif talab qilinmaydi")
    else:
        row = get_user(owner_id, conn=conn)
        if row and row[3]:
            # Bloklangan foydalanuvchiga xabar ketmasligi shart.
            verdict.account_blocked = True
            return finish("tariff", "hisobingiz bloklangan")
        expires = row[4] if row else 0
        import time as _time

        if not expires or expires <= int(_time.time()):
            verdict.tariff_active = False
            if not allow_inactive_subscription:
                detail = (
                    "tarif berilmagan — admin muddat bermagan"
                    if not expires else "tarif muddati tugagan"
                )
                return finish("tariff", detail)
            detail = "tarif faol emas — mijoz tafsilotlari yashiriladi"
            add("tariff", INFO, detail)
        else:
            verdict.tariff_active = True
            days = (expires - int(_time.time()) + 86399) // 86400
            add("tariff", OK, f"faol, {days} kun qoldi")

    # 3. Umumiy Stop/Start
    if not get_user_scanner_enabled(owner_id, conn=conn):
        return finish("scanner", "🔴 to'xtatilgan — menyudagi ▶️ Start ni bosing")
    add("scanner", OK, "🟢 yoniq")

    # 4. Guruh egasiniki mi
    if check_group:
        if chat_id is None or chat_id not in get_owner_active_chat_ids(
            owner_id, conn=conn
        ):
            return finish(
                "group", "bu guruh sizning faol guruhlaringiz ro'yxatida yo'q"
            )
        add("group", OK, "egasiniki, kuzatuvda")
    else:
        # Test rejimi: aniq guruh noma'lum, LEKIN umuman faol guruh
        # bo'lmasa hech qanday xabar kelmaydi — buni yashirmaymiz.
        active_ids = get_owner_active_chat_ids(owner_id, conn=conn)
        if not active_ids:
            return finish(
                "group",
                "faol guruh yo'q — avval ➕ Guruh qo'shish dan guruh "
                "qo'shing va u ✅ Kuzatuvda bo'lishi kerak",
            )
        add("group", INFO, f"faol guruhlar: {len(active_ids)} ta (test rejimi)")

    # 5. Kalit so'zlar (yagona ro'yxat) — ikki rejim
    mode = get_match_mode(conn=conn)
    verdict.mode = mode
    if mode == "weight":
        return _evaluate_weighted(owner_id, text, verdict, stages, add, finish, conn)

    keywords = get_keywords(conn=conn)
    required = get_user_match_count(owner_id, conn=conn)
    verdict.required, verdict.total_keywords = required, len(keywords)
    if not keywords:
        return finish("keywords", "ro'yxat bo'sh — admin kalit so'z kiritmagan")
    strict_words = [
        word for word, _weight, strict in get_keywords_weighted(conn=conn) if strict
    ]
    result = _cached_result(
        ("count", text, tuple(keywords), required, tuple(strict_words)),
        lambda: match_keywords(text, keywords, required, strict_words=strict_words),
    )
    verdict.matched = list(result.matched_words)
    if result.matched_count < required:
        return finish(
            "keywords",
            f"{result.matched_count} ta kalit, shart — {required} ta"
            + (f" ({_fmt(result.matched_words)})" if result.matched_words else ""),
        )
    add(
        "keywords",
        OK,
        f"{result.matched_count} ta: {_fmt(result.matched_words)} (shart: {required})",
    )

    verdict.ok = True
    verdict.stage = "ok"
    verdict.detail = "Barcha bosqichlar o'tdi"
    verdict.stages = stages
    return verdict


def _evaluate_weighted(owner_id, text, verdict, stages, add, finish, conn) -> Verdict:
    """6-bosqich, vaznli rejim: ball yig'indisi chegaradan o'tadimi.

    Har bir kalit so'zning bazada vazni bor (musbat — mijoz, manfiy —
    haydovchi). Manfiy yozuvlar qat'iy moslik bilan qidiriladi, shuning
    uchun "xizmat kerak" (mijoz) kabi xabar "xizmat ko'rsatamiz"
    (haydovchi) belgisi bilan o'chirilmaydi.
    """
    entries = get_keywords_weighted(conn=conn)
    # Har foydalanuvchi o'z chegarasini tanlashi mumkin; belgilamagan
    # bo'lsa — adminning umumiy chegarasi ishlatiladi.
    admin_threshold = get_score_threshold(conn=conn)
    threshold = get_user_score_threshold(owner_id, conn=conn)
    verdict.own_threshold = threshold != admin_threshold
    verdict.threshold = threshold
    verdict.total_keywords = len(entries)
    if not entries:
        return finish("keywords", "ro'yxat bo'sh — admin kalit so'z kiritmagan")
    result = _cached_result(
        ("weight", text, tuple(entries), threshold),
        lambda: score_text(text, entries, threshold),
    )
    verdict.score = result.score
    verdict.positives = dict(result.positives)
    verdict.negatives = dict(result.negatives)
    verdict.matched = list(result.positives) + list(result.negatives)

    plus = ", ".join(f"+{w} {n}" for n, w in result.positives.items())
    minus = ", ".join(f"{w} {n}" for n, w in result.negatives.items())
    detail = f"ball {result.score:g} (chegara {threshold:g})"
    if plus or minus:
        detail += f": {plus}{('; ' if plus and minus else '')}{minus}"
    if not result.is_match:
        return finish("keywords", detail)
    add("keywords", OK, detail)
    verdict.ok = True
    verdict.stage = "ok"
    verdict.detail = "Barcha bosqichlar o'tdi"
    verdict.stages = stages
    return verdict


def summary_line(verdict: Verdict) -> str:
    """Log uchun qisqa izoh."""
    if verdict.ok:
        return "o'tdi"
    return f"{verdict.stage}: {verdict.detail}"
