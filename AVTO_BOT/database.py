"""
database.py — SQLite asosidagi storage.

JSON fayllar o'rniga yagona SQLite bazada barcha ma'lumotlar saqlanadi.
Afzalliklari:
- Concurrent access xavfsiz (WAL mode)
- Corruption riski deyarli yo'q
- 1000+ foydalanuvchi uchun tez ishlaydi
- Backup = bitta fayl nusxalash
- INSERT ON CONFLICT — atomic upsert (race-free)
- Idempotent migration — JSON fayllar .migrated suffix bilan belgilanadi

ULANISH (connection):
- Ilgari HAR amal yangi aiosqlite.connect() ochardi — bu sekin (har
  chaqiruvda fayl ochish, WAL/PRAGMA sozlash) va yuqori yuklamada
  "database is locked" xavfini oshirardi.
- Endi YAGONA uzoq yashovchi ulanish (_conn) ishlatiladi.
- _op_lock barcha operatsiyalarni serial qiladi: bu BEGIN IMMEDIATE
  tranzaksiyalari bir-biriga aralashib ketmasligini kafolatlaydi
  (aiosqlite allaqachon bitta ishchi thread orqali serial qiladi,
  lock esa tranzaksiya yaxlitligini ta'minlaydi).
- MUHIM: composite funksiyalar (masalan set_session→upsert_user)
  lock'ni O'ZI olmaydi — faqat ulanishga to'g'ridan-to'g'ri tegadigan
  "leaf" funksiyalar oladi. Aks holda reentrant deadlock bo'lardi
  (asyncio.Lock reentrant emas).
"""

import aiosqlite
import asyncio
import contextlib
import json
import os
import time

DB_PATH = os.path.join("data", "avto_bot.db")
os.makedirs("data", exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────
# YAGONA ULANISH (shared connection)
# ─────────────────────────────────────────────────────────────────────────
_conn: aiosqlite.Connection | None = None
_init_lock = asyncio.Lock()   # ulanishni yaratishni himoyalaydi
_op_lock = asyncio.Lock()     # operatsiyalarni serial qiladi (tranzaksiya yaxlitligi)


async def _get_conn() -> aiosqlite.Connection:
    """Yagona ulanishni qaytaradi (birinchi chaqiruvda yaratadi)."""
    global _conn
    if _conn is None:
        async with _init_lock:
            if _conn is None:
                c = await aiosqlite.connect(DB_PATH)
                # row_factory = Row: ham r["col"], ham r[0] ishlaydi
                c.row_factory = aiosqlite.Row
                await c.execute("PRAGMA journal_mode=WAL")
                await c.execute("PRAGMA busy_timeout=5000")
                await c.execute("PRAGMA foreign_keys=ON")
                await c.commit()
                _conn = c
    return _conn


async def close_db() -> None:
    """Ulanishni yopish (graceful shutdown)."""
    global _conn
    async with _init_lock:
        if _conn is not None:
            with contextlib.suppress(Exception):
                await _conn.close()
            _conn = None


async def _ensure_column(db, table: str, column: str, decl: str) -> None:
    """Ustun mavjud bo'lmasa qo'shadi (idempotent migratsiya).

    MUHIM: _op_lock USHLAB TURILGAN holatda chaqiriladi (init_db ichidan),
    shu sababli o'zi lock OLMAYDI."""
    async with db.execute(f"PRAGMA table_info({table})") as cur:
        rows = await cur.fetchall()
    cols = {r[1] for r in rows}  # r[1] = column name
    if column not in cols:
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ─────────────────────────────────────────────────────────────────────────
# INIT
# ─────────────────────────────────────────────────────────────────────────
async def init_db() -> None:
    """Bazani yaratish va jadvallarni sozlash."""
    db = await _get_conn()
    async with _op_lock:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                uid INTEGER PRIMARY KEY,
                name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                session TEXT,                pending_session TEXT,
                is_admin INTEGER DEFAULT 0,
                interval_min INTEGER DEFAULT 5,
                tariff INTEGER DEFAULT 1,
                tariff_expires_at TEXT,
                referred_by INTEGER,
                referral_counted INTEGER DEFAULT 0,
                running INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Eski bazalar uchun idempotent migratsiya: ustun yo'q bo'lsa
        # qo'shamiz (CREATE TABLE IF NOT EXISTS mavjud jadvalni o'zgartirmaydi).
        await _ensure_column(db, "users", "tariff", "INTEGER DEFAULT 1")
        await _ensure_column(db, "users", "tariff_expires_at", "TEXT")
        await _ensure_column(db, "users", "referred_by", "INTEGER")
        await _ensure_column(db, "users", "referral_counted", "INTEGER DEFAULT 0")
        await _ensure_column(db, "users", "phone", "TEXT DEFAULT ''")
        await _ensure_column(db, "users", "awaiting_approval", "INTEGER DEFAULT 0")
        await _ensure_column(db, "users", "expiry_warned", "INTEGER DEFAULT 0")
        await _ensure_column(db, "users", "suspended", "INTEGER DEFAULT 0")
        await _ensure_column(db, "users", "suspended_until", "TEXT")
        await _ensure_column(db, "users", "suspend_reason", "TEXT")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_uid INTEGER NOT NULL,
                target_uid INTEGER,
                action TEXT NOT NULL,
                details TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid INTEGER NOT NULL,
                chat_id TEXT NOT NULL,
                title TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                fail_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                last_attempt_at REAL,
                post_cursor INTEGER NOT NULL DEFAULT 0,
                added_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(uid, chat_id)
            )
        """)
        await _ensure_column(db, "chats", "title", "TEXT DEFAULT ''")
        await _ensure_column(db, "chats", "status", "TEXT NOT NULL DEFAULT 'active'")
        await _ensure_column(db, "chats", "fail_count", "INTEGER NOT NULL DEFAULT 0")
        await _ensure_column(db, "chats", "last_error", "TEXT")
        await _ensure_column(db, "chats", "last_attempt_at", "REAL")
        await _ensure_column(db, "chats", "post_cursor", "INTEGER NOT NULL DEFAULT 0")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid INTEGER NOT NULL,
                text_content TEXT DEFAULT '',
                entities TEXT DEFAULT '[]',
                photo_path TEXT,
                link_preview INTEGER DEFAULT 1,
                added_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS report_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS daily_message_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 0,
                send_time TEXT NOT NULL DEFAULT '10:00',
                active_text TEXT NOT NULL,
                expired_text TEXT NOT NULL
            )
        """)
        await db.execute(
            "INSERT OR IGNORE INTO daily_message_config "
            "(id, enabled, send_time, active_text, expired_text) VALUES (1, 0, '10:00', ?, ?)",
            (
                "👥 Do'stlaringizni referal havolangiz orqali taklif qiling!\n\n"
                "🎁 Admin faol referal uchun qo'shimcha tarif kunlari bilan rag'batlantirishi mumkin.\n\n"
                "🔗 Shaxsiy havolangiz: {referral_link}",
                "⏰ Tarifingiz muddati tugadi.\n\n"
                "Botni qayta faollashtirish uchun admin bilan bog'laning: {admin_phone}",
            ),
        )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS daily_message_deliveries (
                uid INTEGER NOT NULL,
                segment TEXT NOT NULL CHECK (segment IN ('active', 'expired')),
                delivery_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'attempted',
                detail TEXT DEFAULT '',
                attempted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (uid, delivery_date)
            )
        """)

        # Indekslar — tezroq query
        await db.execute("CREATE INDEX IF NOT EXISTS idx_chats_uid ON chats(uid)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_chats_uid_status ON chats(uid, status)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_posts_uid ON posts(uid)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_audit_target_created "
            "ON admin_audit(target_uid, created_at DESC)"
        )

        await db.commit()


# ─────────────────────────────────────────────────────────────────────────
# USERS
# ─────────────────────────────────────────────────────────────────────────
# Default qiymatlar — birinchi marta yaratilganda ishlatiladi
_USER_DEFAULTS = {
    "name": "",
    "username": "",
    "session": None,
    "pending_session": None,
    "is_admin": 0,
    "interval_min": 5,
    "tariff": 1,
    "running": 0,
    "suspended": 0,
}


async def get_user(uid: int) -> dict | None:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute("SELECT * FROM users WHERE uid=?", (uid,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def upsert_user(uid: int, **kwargs) -> None:
    """
    Foydalanuvchini yaratish yoki yangilash — atomic, race-free.

    INSERT OR IGNORE bilan satr borligini ta'minlaymiz, keyin UPDATE
    qilamiz.
    """
    db = await _get_conn()
    async with _op_lock:
        # 1) Satr yo'q bo'lsa yaratamiz (default qiymatlar bilan)
        await db.execute(
            "INSERT OR IGNORE INTO users (uid) VALUES (?)", (uid,)
        )

        # 2) Yangilanadigan field bo'lsa — UPDATE
        if kwargs:
            sets = ", ".join(f"{k}=?" for k in kwargs.keys())
            vals = list(kwargs.values()) + [uid]
            await db.execute(f"UPDATE users SET {sets} WHERE uid=?", vals)

        await db.commit()


async def delete_user(uid: int) -> None:
    """Foydalanuvchini va u bilan bog'liq barcha ma'lumotni o'chirish."""
    db = await _get_conn()
    async with _op_lock:
        await db.execute("BEGIN IMMEDIATE")
        try:
            await db.execute("DELETE FROM chats WHERE uid=?", (uid,))
            await db.execute("DELETE FROM posts WHERE uid=?", (uid,))
            await db.execute("DELETE FROM users WHERE uid=?", (uid,))
            await db.commit()
        except Exception:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise


# ─────────────────────────────────────────────────────────────────────────
# Sessions / pending
# ─────────────────────────────────────────────────────────────────────────
async def get_session(uid: int) -> str | None:
    user = await get_user(uid)
    return user["session"] if user else None


async def set_session(uid: int, sess: str) -> None:
    await upsert_user(uid, session=sess)


async def del_session(uid: int) -> None:
    await upsert_user(uid, session=None)


async def get_pending(uid: int) -> str | None:
    user = await get_user(uid)
    return user["pending_session"] if user else None


async def set_pending(uid: int, sess: str) -> None:
    await upsert_user(uid, pending_session=sess)


async def del_pending(uid: int) -> None:
    await upsert_user(uid, pending_session=None)


# ─────────────────────────────────────────────────────────────────────────
# Adminlar
# ─────────────────────────────────────────────────────────────────────────
async def get_admins() -> list[int]:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE is_admin=1 "
            "ORDER BY CASE WHEN trim(COALESCE(name, '')) = '' THEN 1 ELSE 0 END, "
            "lower(trim(COALESCE(name, ''))), uid"
        ) as cur:
            rows = await cur.fetchall()
            return [r[0] for r in rows]


async def add_admin(uid: int) -> None:
    await upsert_user(uid, is_admin=1)


async def remove_admin(uid: int) -> None:
    await upsert_user(uid, is_admin=0)


async def is_admin(uid: int) -> bool:
    user = await get_user(uid)
    return bool(user and user["is_admin"])


async def get_user_info(uid: int) -> dict:
    user = await get_user(uid)
    if not user:
        return {}
    return {"name": user["name"], "username": user["username"]}


async def set_user_info(uid: int, name: str, username: str) -> None:
    await upsert_user(uid, name=name, username=username)


async def get_phone(uid: int) -> str:
    """Foydalanuvchi telefon raqami (tasdiqdan oldin saqlanadi)."""
    user = await get_user(uid)
    return (user.get("phone") or "") if user else ""


async def set_phone(uid: int, phone: str) -> None:
    await upsert_user(uid, phone=phone)


async def is_awaiting_approval(uid: int) -> bool:
    """Foydalanuvchi ro'yxatdan o'tib, admin tasdiqlashini kutyaptimi?"""
    user = await get_user(uid)
    return bool(user and user.get("awaiting_approval"))


async def set_awaiting_approval(uid: int, value: bool) -> None:
    await upsert_user(uid, awaiting_approval=1 if value else 0)


async def search_users(
    query: str = "", limit: int = 8, offset: int = 0, exclude_uid: int | None = None
) -> list[dict]:
    """ID, ism, username yoki telefon bo'yicha izlaydi; natijani ism bo'yicha saralaydi."""
    db = await _get_conn()
    query = (query or "").strip()
    params: list = []
    conditions: list[str] = []
    if query and query != "*":
        needle = query.lstrip("@").lower()
        pattern = f"%{needle}%"
        clauses = [
            "lower(COALESCE(name, '')) LIKE ?",
            "lower(COALESCE(username, '')) LIKE ?",
            "COALESCE(phone, '') LIKE ?",
        ]
        query_params = [pattern, pattern, pattern]
        if query.isdigit():
            clauses.insert(0, "uid = ?")
            query_params.insert(0, int(query))
        conditions.append("(" + " OR ".join(clauses) + ")")
        params.extend(query_params)
    if exclude_uid is not None:
        conditions.append("uid != ?")
        params.append(int(exclude_uid))
    where = " WHERE " + " AND ".join(conditions) if conditions else ""

    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    async with _op_lock:
        async with db.execute(
            "SELECT * FROM users" + where +
            " ORDER BY CASE WHEN trim(COALESCE(name, '')) = '' THEN 1 ELSE 0 END, "
            "lower(trim(COALESCE(name, ''))), uid LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


async def count_search_users(query: str = "", exclude_uid: int | None = None) -> int:
    """Foydalanuvchilar qidiruvi uchun umumiy natijalar soni."""
    db = await _get_conn()
    query = (query or "").strip()
    params: list = []
    conditions: list[str] = []
    if query and query != "*":
        needle = query.lstrip("@").lower()
        pattern = f"%{needle}%"
        clauses = [
            "lower(COALESCE(name, '')) LIKE ?",
            "lower(COALESCE(username, '')) LIKE ?",
            "COALESCE(phone, '') LIKE ?",
        ]
        query_params = [pattern, pattern, pattern]
        if query.isdigit():
            clauses.insert(0, "uid = ?")
            query_params.insert(0, int(query))
        conditions.append("(" + " OR ".join(clauses) + ")")
        params.extend(query_params)
    if exclude_uid is not None:
        conditions.append("uid != ?")
        params.append(int(exclude_uid))
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    async with _op_lock:
        async with db.execute("SELECT COUNT(*) FROM users" + where, params) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


_TARIFF_SEGMENT_WHERE = {
    "active": (
        "is_admin=1 AND tariff_expires_at IS NOT NULL "
        "AND datetime(tariff_expires_at) >= datetime('now')"
    ),
    "expired": (
        "is_admin=1 AND tariff_expires_at IS NOT NULL "
        "AND datetime(tariff_expires_at) < datetime('now')"
    ),
}


async def get_users_by_tariff_segment(
    segment: str,
    limit: int = 8,
    offset: int = 0,
    exclude_uid: int | None = None,
) -> list[dict]:
    """Tarifi amalda yoki muddati tugagan tasdiqlangan foydalanuvchilarni oladi."""
    if segment not in _TARIFF_SEGMENT_WHERE:
        raise ValueError("Noma'lum tarif segmenti")
    db = await _get_conn()
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    where = _TARIFF_SEGMENT_WHERE[segment]
    params: list = []
    if exclude_uid is not None:
        where += " AND uid != ?"
        params.append(int(exclude_uid))
    async with _op_lock:
        async with db.execute(
            "SELECT * FROM users WHERE " + where +
            " ORDER BY CASE WHEN trim(COALESCE(name, '')) = '' THEN 1 ELSE 0 END, "
            "lower(trim(COALESCE(name, ''))), uid LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


async def count_users_by_tariff_segment(
    segment: str, exclude_uid: int | None = None
) -> int:
    """Tarif segmentidagi foydalanuvchilar soni."""
    if segment not in _TARIFF_SEGMENT_WHERE:
        raise ValueError("Noma'lum tarif segmenti")
    db = await _get_conn()
    where = _TARIFF_SEGMENT_WHERE[segment]
    params: list = []
    if exclude_uid is not None:
        where += " AND uid != ?"
        params.append(int(exclude_uid))
    async with _op_lock:
        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE " + where, params
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def set_user_suspended(
    uid: int, suspended_until: str | None = None, reason: str = ""
) -> None:
    """Foydalanuvchini vaqtincha yoki qo'lda qayta yoqilguncha to'xtatadi."""
    await upsert_user(
        uid,
        suspended=1,
        suspended_until=suspended_until,
        suspend_reason=reason[:300],
        running=0,
    )


async def resume_user(uid: int) -> None:
    """To'xtatishni bekor qiladi. Posting ataylab avtomatik boshlanmaydi."""
    await upsert_user(
        uid, suspended=0, suspended_until=None, suspend_reason=None, running=0
    )


async def is_suspended(uid: int) -> bool:
    """Faol to'xtatishni tekshiradi; muddati o'tgan yozuvni janitor tozalaydi."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT suspended, suspended_until FROM users WHERE uid=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
        if not row or not row["suspended"]:
            return False
        until = row["suspended_until"]
        if until:
            async with db.execute(
                "SELECT datetime(?) <= datetime('now')", (until,)
            ) as cur:
                expired = bool((await cur.fetchone())[0])
            # The expiry loop clears the persisted flag and notifies the user.
            # Until then, treat an elapsed suspension as inactive without
            # losing the opportunity to send that one-time notification.
            if expired:
                return False
        return True


async def release_expired_suspensions() -> list[int]:
    """Muddati tugagan to'xtatishlarni ochib, UID ro'yxatini qaytaradi."""
    db = await _get_conn()
    async with _op_lock:
        await db.execute("BEGIN IMMEDIATE")
        try:
            async with db.execute(
                "SELECT uid FROM users WHERE suspended=1 AND suspended_until IS NOT NULL "
                "AND datetime(suspended_until) <= datetime('now')"
            ) as cur:
                uids = [int(row[0]) for row in await cur.fetchall()]
            if uids:
                await db.executemany(
                    "UPDATE users SET suspended=0, suspended_until=NULL, "
                    "suspend_reason=NULL WHERE uid=?",
                    [(uid,) for uid in uids],
                )
            await db.commit()
            return uids
        except Exception:
            await db.rollback()
            raise


async def get_broadcast_targets(segment: str, exclude_uid: int) -> list[int]:
    """Xabar yuborish auditoriyasi. Segment nomlari faqat ichki allowlist'dan."""
    clauses = {
        "all": "uid != ?",
        "active": (
            "uid != ? AND is_admin=1 "
            "AND (COALESCE(suspended, 0)=0 OR "
            "(suspended=1 AND suspended_until IS NOT NULL "
            "AND datetime(suspended_until) <= datetime('now'))) "
            "AND (tariff_expires_at IS NULL OR datetime(tariff_expires_at) >= datetime('now'))"
        ),
        "expired": (
            "uid != ? AND is_admin=1 AND tariff_expires_at IS NOT NULL "
            "AND datetime(tariff_expires_at) < datetime('now')"
        ),
        "suspended": (
            "uid != ? AND COALESCE(suspended, 0)=1 "
            "AND (suspended_until IS NULL OR datetime(suspended_until) > datetime('now'))"
        ),
        "pending": (
            "uid != ? AND is_admin=0 AND "
            "(COALESCE(awaiting_approval, 0)=1 OR pending_session IS NOT NULL)"
        ),
    }
    if segment not in clauses:
        raise ValueError("Noma'lum broadcast segmenti")
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE " + clauses[segment] + " ORDER BY uid",
            (exclude_uid,),
        ) as cur:
            return [int(row[0]) for row in await cur.fetchall()]


_DAILY_MESSAGE_TEXT_COLUMNS = {
    "active": "active_text",
    "expired": "expired_text",
}


async def get_daily_message_config() -> dict:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT enabled, send_time, active_text, expired_text "
            "FROM daily_message_config WHERE id=1"
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}


async def set_daily_messages_enabled(enabled: bool) -> None:
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "UPDATE daily_message_config SET enabled=? WHERE id=1",
            (int(bool(enabled)),),
        )
        await db.commit()


async def set_daily_message_text(segment: str, text: str) -> None:
    column = _DAILY_MESSAGE_TEXT_COLUMNS.get(segment)
    if column is None:
        raise ValueError("Noma'lum kunlik xabar turi")
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            f"UPDATE daily_message_config SET {column}=? WHERE id=1", (text,)
        )
        await db.commit()


async def get_daily_message_targets(
    segment: str, exclude_uid: int, delivery_date: str | None = None
) -> list[int]:
    """Kunlik xabar auditoriyasi: faqat muddati bor faol yoki muddati o'tgan tariflar."""
    clauses = {
        "active": (
            "uid != ? AND is_admin=1 AND tariff_expires_at IS NOT NULL "
            "AND datetime(tariff_expires_at) >= datetime('now') "
            "AND (COALESCE(suspended, 0)=0 OR "
            "(suspended=1 AND suspended_until IS NOT NULL "
            "AND datetime(suspended_until) <= datetime('now')))"
        ),
        "expired": (
            "uid != ? AND is_admin=1 AND tariff_expires_at IS NOT NULL "
            "AND datetime(tariff_expires_at) < datetime('now')"
        ),
    }
    if segment not in clauses:
        raise ValueError("Noma'lum kunlik xabar auditoriyasi")
    db = await _get_conn()
    where = clauses[segment]
    params: tuple = (exclude_uid,)
    if delivery_date is not None:
        where += (
            " AND NOT EXISTS (SELECT 1 FROM daily_message_deliveries d "
            "WHERE d.uid=users.uid AND d.delivery_date=?)"
        )
        params += (delivery_date,)
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE " + where + " ORDER BY uid", params
        ) as cur:
            return [int(row[0]) for row in await cur.fetchall()]


async def claim_daily_message_delivery(uid: int, segment: str, delivery_date: str) -> bool:
    """Bir userga shu segmentdan shu kuni yuborish urinishini bir marta oladi."""
    if segment not in _DAILY_MESSAGE_TEXT_COLUMNS:
        raise ValueError("Noma'lum kunlik xabar turi")
    db = await _get_conn()
    async with _op_lock:
        cur = await db.execute(
            "INSERT OR IGNORE INTO daily_message_deliveries "
            "(uid, segment, delivery_date, status) VALUES (?, ?, ?, 'attempted')",
            (uid, segment, delivery_date),
        )
        await db.commit()
        return cur.rowcount == 1


async def finish_daily_message_delivery(
    uid: int, segment: str, delivery_date: str, status: str, detail: str = ""
) -> None:
    if status not in {"sent", "failed"}:
        raise ValueError("Kunlik xabar holati noto'g'ri")
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "UPDATE daily_message_deliveries SET status=?, detail=? "
            "WHERE uid=? AND segment=? AND delivery_date=?",
            (status, detail[:500], uid, segment, delivery_date),
        )
        await db.commit()


async def record_admin_action(
    admin_uid: int, target_uid: int | None, action: str, details: str = ""
) -> None:
    """Admin amallarini audit jadvaliga yozadi (xabar mazmunini yozmaydi)."""
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "INSERT INTO admin_audit (admin_uid, target_uid, action, details) "
            "VALUES (?, ?, ?, ?)",
            (admin_uid, target_uid, action[:80], details[:1000]),
        )
        await db.commit()


async def get_admin_actions(target_uid: int, limit: int = 5) -> list[dict]:
    db = await _get_conn()
    limit = max(1, min(int(limit), 20))
    async with _op_lock:
        async with db.execute(
            "SELECT admin_uid, action, details, created_at FROM admin_audit "
            "WHERE target_uid=? ORDER BY id DESC LIMIT ?",
            (target_uid, limit),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


# ─────────────────────────────────────────────────────────────────────────
# Interval
# ─────────────────────────────────────────────────────────────────────────
async def get_interval(uid: int) -> int:
    user = await get_user(uid)
    return user["interval_min"] if user else _USER_DEFAULTS["interval_min"]


async def set_interval(uid: int, minutes: int) -> None:
    await upsert_user(uid, interval_min=minutes)


# ─────────────────────────────────────────────────────────────────────────
# Tarif (tariff) — chat/post limitlari shu raqamga bog'liq
# ─────────────────────────────────────────────────────────────────────────
async def get_tariff(uid: int) -> int:
    user = await get_user(uid)
    return int(user["tariff"]) if user and user.get("tariff") else _USER_DEFAULTS["tariff"]


async def set_tariff(uid: int, tariff: int) -> None:
    await upsert_user(uid, tariff=int(tariff))


async def get_tariff_expires(uid: int) -> str | None:
    """Tarif amal qilish muddati (ISO format str yoki None=cheksiz)."""
    user = await get_user(uid)
    return user.get("tariff_expires_at") if user else None


async def set_tariff_expires(uid: int, expires_at: str | None) -> None:
    """Tarif muddatini o'rnatish. None = cheksiz.

    Yangi muddat qo'yilganda `expiry_warned` reset qilinadi — shunda yangi
    davrda foydalanuvchi yana bir marta ogohlantiriladi.
    """
    await upsert_user(uid, tariff_expires_at=expires_at, expiry_warned=0)


async def set_tariff_and_expiry(uid: int, tariff: int, expires_at: str) -> None:
    """Tarif va tugash sanasini bitta atomic user update'da almashtiradi."""
    await upsert_user(
        uid,
        tariff=int(tariff),
        tariff_expires_at=expires_at,
        expiry_warned=0,
    )


async def get_expiring_users(days: int) -> list[int]:
    """Muddati `days` kun ICHIDA tugaydigan, running=1 va HALI ogohlantirilmagan
    (expiry_warned=0) foydalanuvchilar ro'yxati.

    Ogohlantirish bir martaga cheklanadi: mark_expiry_warned() chaqirilgach,
    bu user qayta qaytmaydi (tarif uzaytirilib flag reset bo'lmaguncha).
    """
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE tariff_expires_at IS NOT NULL "
            "AND tariff_expires_at > datetime('now') "
            "AND tariff_expires_at <= datetime('now', ?) "
            "AND running = 1 AND is_admin = 1 "
            "AND COALESCE(expiry_warned, 0) = 0",
            (f"+{int(days)} days",),
        ) as cur:
            rows = await cur.fetchall()
            return [r[0] for r in rows]


async def mark_expiry_warned(uid: int) -> None:
    """Foydalanuvchi muddat ogohlantirishi yuborilganini belgilaydi (takrorni oldini oladi)."""
    await upsert_user(uid, expiry_warned=1)


async def get_expired_users() -> list[int]:
    """Muddati o'tgan (expired) va hali running=1 bo'lgan userlar."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE tariff_expires_at IS NOT NULL "
            "AND tariff_expires_at < datetime('now') "
            "AND running = 1 AND is_admin = 1"
        ) as cur:
            rows = await cur.fetchall()
            return [r[0] for r in rows]


async def is_tariff_expired(uid: int) -> bool:
    """Foydalanuvchi tarifi muddati tugaganmi. True = tugagan (kutish rejimi).

    tariff_expires_at NULL bo'lsa (cheksiz, masalan super admin) — False.
    """
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT 1 FROM users WHERE uid=? AND tariff_expires_at IS NOT NULL "
            "AND tariff_expires_at < datetime('now')",
            (uid,),
        ) as cur:
            return await cur.fetchone() is not None


# ─────────────────────────────────────────────────────────────────────────
# REFERAL — taklif tizimi (bonus yo'q, faqat aniq hisoblash)
#
# referred_by        — bu userni kim taklif qilgan (referrer uid)
# referral_counted   — referal sifatida hisoblanganmi (takror oldini olish)
# Referal FAQAT taklif qilingan user admin tomonidan tasdiqlanganda hisoblanadi.
# ─────────────────────────────────────────────────────────────────────────
async def set_referrer(uid: int, referrer_uid: int) -> bool:
    """Yangi userga uni kim taklif qilganini yozadi.
    Faqat: o'zini taklif qilmasa, ilgari referrer yo'q bo'lsa, referrer mavjud bo'lsa.
    True qaytarsa — yozildi."""
    if uid == referrer_uid:
        return False
    db = await _get_conn()
    async with _op_lock:
        # referrer haqiqatan mavjudmi?
        async with db.execute("SELECT uid FROM users WHERE uid=?", (referrer_uid,)) as cur:
            if await cur.fetchone() is None:
                return False
        # bu user uchun referred_by allaqachon bormi?
        await db.execute("INSERT OR IGNORE INTO users (uid) VALUES (?)", (uid,))
        async with db.execute("SELECT referred_by FROM users WHERE uid=?", (uid,)) as cur:
            row = await cur.fetchone()
            if row and row[0] is not None:
                return False  # allaqachon biriktirilgan — o'zgartirmaymiz
        await db.execute(
            "UPDATE users SET referred_by=? WHERE uid=?", (referrer_uid, uid)
        )
        await db.commit()
        return True


async def get_referrer(uid: int) -> int | None:
    """Bu userni kim taklif qilgan (referrer uid yoki None)."""
    user = await get_user(uid)
    return user.get("referred_by") if user else None


async def try_count_referral(uid: int) -> int | None:
    """Tasdiqlangan user uchun referalni BIR MARTA hisoblaydi.
    Qaytaradi: referrer uid (agar yangi hisoblangan bo'lsa) yoki None.
    Takror chaqirilsa None qaytaradi (referral_counted=1 bo'lib qoladi)."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT referred_by, referral_counted FROM users WHERE uid=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        referrer, counted = row[0], row[1]
        if referrer is None or counted:
            return None  # referrer yo'q yoki allaqachon hisoblangan
        await db.execute(
            "UPDATE users SET referral_counted=1 WHERE uid=?", (uid,)
        )
        await db.commit()
        return int(referrer)


async def count_referrals(referrer_uid: int) -> int:
    """Berilgan user nechta FAOL (hisoblangan) referal jalb qilgan."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE referred_by=? AND referral_counted=1",
            (referrer_uid,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def get_referrals(referrer_uid: int) -> list[dict]:
    """Referallar ro'yxati (faol=hisoblangan va kutilayotgan)."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid, name, referral_counted FROM users WHERE referred_by=? ORDER BY referral_counted DESC, uid",
            (referrer_uid,),
        ) as cur:
            rows = await cur.fetchall()
            return [
                {"uid": r[0], "name": r[1] or "Noma'lum", "counted": bool(r[2])}
                for r in rows
            ]


async def get_running(uid: int) -> bool:
    user = await get_user(uid)
    return bool(user and user["running"])


async def set_running(uid: int, value: bool) -> None:
    await upsert_user(uid, running=int(value))


# ─────────────────────────────────────────────────────────────────────────
# CHATS — atomic count + insert (race-safe)
# ─────────────────────────────────────────────────────────────────────────
async def get_chats(uid: int) -> list[str]:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT chat_id FROM chats WHERE uid=? ORDER BY id", (uid,)
        ) as cur:
            rows = await cur.fetchall()
            return [r[0] for r in rows]


async def get_active_chats(uid: int) -> list[str]:
    """Yuborish huquqi tasdiqlangan va faol holatdagi chatlar."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT chat_id FROM chats WHERE uid=? AND status='active' ORDER BY id",
            (uid,),
        ) as cur:
            return [row[0] for row in await cur.fetchall()]


async def get_active_chat_schedules(uid: int) -> list[dict]:
    """Faol chatlar va ularning alohida yuborish jadvalini qaytaradi."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT chat_id, last_attempt_at, post_cursor "
            "FROM chats WHERE uid=? AND status='active' "
            "ORDER BY COALESCE(last_attempt_at, 0), id",
            (uid,),
        ) as cur:
            rows = await cur.fetchall()
    return [
        {
            "chat_id": row["chat_id"],
            "last_attempt_at": (
                float(row["last_attempt_at"])
                if row["last_attempt_at"] is not None else None
            ),
            "post_cursor": int(row["post_cursor"] or 0),
        }
        for row in rows
    ]


async def get_chat_records(uid: int) -> list[dict]:
    """Foydalanuvchining chatlari, nomi va navbat holati bilan."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT chat_id, title, status, fail_count, last_error, "
            "last_attempt_at, post_cursor FROM chats WHERE uid=? ORDER BY id",
            (uid,),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]


async def count_chats(uid: int) -> int:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT COUNT(*) FROM chats WHERE uid=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def count_waiting_chats(uid: int) -> int:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT COUNT(*) FROM chats WHERE uid=? AND status='waiting'", (uid,)
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def add_chat(
    uid: int,
    chat_id: str,
    max_chats: int | None = None,
    *,
    status: str = "active",
    title: str = "",
) -> tuple[bool, str]:
    """
    Chat qo'shadi (atomic). Kutishdagi chatlar ham tarif limitiga kiradi.

    Returns:
        (True, "ok") — qo'shildi
        (False, "duplicate") — allaqachon mavjud
        (False, "limit") — max_chats limitidan oshib ketdi
    """
    if status not in {"active", "waiting"}:
        raise ValueError("chat status 'active' yoki 'waiting' bo'lishi kerak")
    db = await _get_conn()
    async with _op_lock:
        # Transaction ichida count + insert — atomic
        await db.execute("BEGIN IMMEDIATE")
        try:
            if max_chats is not None:
                async with db.execute(
                    "SELECT COUNT(*) FROM chats WHERE uid=?", (uid,)
                ) as cur:
                    row = await cur.fetchone()
                    cnt = int(row[0]) if row else 0
                if cnt >= max_chats:
                    await db.rollback()
                    return False, "limit"

            try:
                await db.execute(
                    "INSERT INTO chats (uid, chat_id, title, status) VALUES (?, ?, ?, ?)",
                    (uid, chat_id, (title or "")[:200], status),
                )
                await db.commit()
                return True, "ok"
            except aiosqlite.IntegrityError:
                await db.rollback()
                return False, "duplicate"
        except Exception:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise


async def update_chat_status(
    uid: int, chat_id: str, status: str, *, title: str | None = None
) -> bool:
    """Chatni active/waiting holatiga o'tkazib, xatolar sonini yangilaydi."""
    if status not in {"active", "waiting"}:
        raise ValueError("chat status 'active' yoki 'waiting' bo'lishi kerak")
    db = await _get_conn()
    async with _op_lock:
        if title is None:
            cur = await db.execute(
                "UPDATE chats SET status=?, fail_count=0, last_error=NULL, "
                "last_attempt_at=CASE WHEN ?='active' THEN NULL ELSE last_attempt_at END "
                "WHERE uid=? AND chat_id=?",
                (status, status, uid, chat_id),
            )
        else:
            cur = await db.execute(
                "UPDATE chats SET status=?, title=?, fail_count=0, last_error=NULL, "
                "last_attempt_at=CASE WHEN ?='active' THEN NULL ELSE last_attempt_at END "
                "WHERE uid=? AND chat_id=?",
                (status, (title or "")[:200], status, uid, chat_id),
            )
        await db.commit()
        return cur.rowcount > 0


async def record_chat_failure(
    uid: int,
    chat_id: str,
    error: str,
    *,
    threshold: int = 3,
    attempted_at: float | None = None,
) -> tuple[int, bool]:
    """Xatoni sanaydi va keyingi urinish vaqtini belgilaydi."""
    db = await _get_conn()
    error = (error or "Noma'lum xato")[:300]
    attempted_at = time.time() if attempted_at is None else float(attempted_at)
    async with _op_lock:
        await db.execute("BEGIN IMMEDIATE")
        try:
            async with db.execute(
                "SELECT fail_count, status FROM chats WHERE uid=? AND chat_id=?",
                (uid, chat_id),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                await db.rollback()
                return 0, False
            count = int(row[0] or 0) + 1
            moved_to_waiting = row[1] == "active" and count >= max(1, int(threshold))
            await db.execute(
                "UPDATE chats SET fail_count=?, last_error=?, status=?, last_attempt_at=? "
                "WHERE uid=? AND chat_id=?",
                (
                    count,
                    error,
                    "waiting" if moved_to_waiting else row[1],
                    attempted_at,
                    uid,
                    chat_id,
                ),
            )
            await db.commit()
            return count, moved_to_waiting
        except Exception:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise


async def record_chat_attempt(
    uid: int, chat_id: str, *, attempted_at: float | None = None
) -> None:
    """FloodWait kabi xatoda guruhni darhol qayta urinishdan saqlaydi."""
    attempted_at = time.time() if attempted_at is None else float(attempted_at)
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "UPDATE chats SET last_attempt_at=? WHERE uid=? AND chat_id=?",
            (attempted_at, uid, chat_id),
        )
        await db.commit()


async def record_chat_success(
    uid: int,
    chat_id: str,
    *,
    attempted_at: float | None = None,
    post_cursor: int | None = None,
) -> None:
    """Muvaffaqiyat, yuborish vaqti va keyingi post navbatini saqlaydi."""
    attempted_at = time.time() if attempted_at is None else float(attempted_at)
    if post_cursor is not None:
        post_cursor = max(0, int(post_cursor))
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "UPDATE chats SET fail_count=0, last_error=NULL, last_attempt_at=?, "
            "post_cursor=COALESCE(?, post_cursor) WHERE uid=? AND chat_id=?",
            (attempted_at, post_cursor, uid, chat_id),
        )
        await db.commit()


async def remove_chat(uid: int, index: int) -> str | None:
    """Index bo'yicha chatni o'chiradi. O'chirilgan chat_id qaytaradi."""
    chats = await get_chats(uid)
    if 0 <= index < len(chats):
        chat_id = chats[index]
        db = await _get_conn()
        async with _op_lock:
            await db.execute(
                "DELETE FROM chats WHERE uid=? AND chat_id=?", (uid, chat_id)
            )
            await db.commit()
        return chat_id
    return None


async def remove_chat_by_value(uid: int, chat_id: str) -> bool:
    """Chat qiymati (username/id) bo'yicha o'chiradi (spam himoya uchun).
    O'chirilgan bo'lsa True qaytaradi."""
    db = await _get_conn()
    async with _op_lock:
        cur = await db.execute(
            "DELETE FROM chats WHERE uid=? AND chat_id=?", (uid, chat_id)
        )
        await db.commit()
        return cur.rowcount > 0 if hasattr(cur, "rowcount") else True


async def clear_chats(uid: int) -> None:
    db = await _get_conn()
    async with _op_lock:
        await db.execute("DELETE FROM chats WHERE uid=?", (uid,))
        await db.commit()


# ─────────────────────────────────────────────────────────────────────────
# POSTS — atomic count + insert (race-safe)
# ─────────────────────────────────────────────────────────────────────────
async def get_posts(uid: int) -> list[dict]:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT * FROM posts WHERE uid=? ORDER BY id", (uid,)
        ) as cur:
            rows = await cur.fetchall()
            return [
                {
                    "id": r["id"],
                    "text": r["text_content"],
                    "entities": json.loads(r["entities"]),
                    "photo": r["photo_path"],
                    "link_preview": bool(r["link_preview"]),
                }
                for r in rows
            ]


async def count_posts(uid: int) -> int:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT COUNT(*) FROM posts WHERE uid=?", (uid,)
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def add_post(
    uid: int,
    text: str,
    entities: list,
    photo_path: str | None,
    max_posts: int | None = None,
) -> tuple[bool, str, int | None]:
    """
    Post qo'shadi (atomic).

    Returns:
        (True, "ok", post_id) — qo'shildi
        (False, "limit", None) — max_posts limitidan oshib ketdi
    """
    db = await _get_conn()
    async with _op_lock:
        await db.execute("BEGIN IMMEDIATE")
        try:
            if max_posts is not None:
                async with db.execute(
                    "SELECT COUNT(*) FROM posts WHERE uid=?", (uid,)
                ) as cur:
                    row = await cur.fetchone()
                    cnt = int(row[0]) if row else 0
                if cnt >= max_posts:
                    await db.rollback()
                    return False, "limit", None

            cur = await db.execute(
                "INSERT INTO posts (uid, text_content, entities, photo_path) VALUES (?, ?, ?, ?)",
                (uid, text, json.dumps(entities, ensure_ascii=False), photo_path),
            )
            post_id = cur.lastrowid
            await db.commit()
            return True, "ok", post_id
        except Exception:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise


async def get_post(post_id: int) -> dict | None:
    """ID bo'yicha bitta postni qaytaradi."""
    db = await _get_conn()
    async with _op_lock:
        async with db.execute("SELECT * FROM posts WHERE id=?", (post_id,)) as cur:
            r = await cur.fetchone()
            if not r:
                return None
            return {
                "id": r["id"],
                "text": r["text_content"],
                "entities": json.loads(r["entities"]),
                "photo": r["photo_path"],
                "link_preview": bool(r["link_preview"]),
            }


async def update_post(post_id: int, text: str, entities: list, photo_path: str | None) -> None:
    """Mavjud postni yangi mazmun bilan to'liq almashtiradi."""
    db = await _get_conn()
    async with _op_lock:
        await db.execute(
            "UPDATE posts SET text_content=?, entities=?, photo_path=? WHERE id=?",
            (text, json.dumps(entities, ensure_ascii=False), photo_path, post_id),
        )
        await db.commit()


async def remove_post(uid: int, index: int) -> dict | None:
    """Index bo'yicha postni o'chiradi."""
    posts = await get_posts(uid)
    if 0 <= index < len(posts):
        post = posts[index]
        db = await _get_conn()
        async with _op_lock:
            await db.execute("DELETE FROM posts WHERE id=?", (post["id"],))
            await db.commit()
        return post
    return None


async def clear_posts(uid: int) -> list[dict]:
    """Barcha postlarni o'chiradi. O'chirilgan postlar ro'yxatini qaytaradi."""
    posts = await get_posts(uid)
    db = await _get_conn()
    async with _op_lock:
        await db.execute("DELETE FROM posts WHERE uid=?", (uid,))
        await db.commit()
    return posts


# ─────────────────────────────────────────────────────────────────────────
# ALL RUNNING USERS (restart-dan keyin tiklash uchun)
# ─────────────────────────────────────────────────────────────────────────
async def get_all_running() -> list[int]:
    db = await _get_conn()
    async with _op_lock:
        async with db.execute(
            "SELECT uid FROM users WHERE running=1 AND session IS NOT NULL AND is_admin=1"
        ) as cur:
            rows = await cur.fetchall()
            return [r[0] for r in rows]


# ─────────────────────────────────────────────────────────────────────────
# MIGRATION — JSON'dan SQLite'ga ko'chirish (idempotent)
#
# Har bir muvaffaqiyatli o'qilgan JSON fayl ".migrated" suffix bilan
# rename qilinadi. Shu sababli keyingi restartlarda qayta o'qilmaydi
# va post/chat dublikatlari yaratilmaydi.
# ─────────────────────────────────────────────────────────────────────────
async def migrate_from_json() -> dict:
    """
    Eski JSON fayllarini SQLite'ga ko'chiradi.

    Returns:
        Statistika dict: {"users": N, "chats": N, "posts": N, "files": [...]}
    """
    stats = {"users": 0, "chats": 0, "posts": 0, "files": []}
    json_dir = "data"

    def _path(name: str) -> str:
        return os.path.join(json_dir, name)

    def _is_pending(name: str) -> bool:
        """Fayl bor va hali migratsiya qilinmagan."""
        p = _path(name)
        return os.path.exists(p) and not os.path.exists(p + ".migrated")

    def _mark_migrated(name: str) -> None:
        """Faylga .migrated qo'shamiz (qayta o'qilmasligi uchun)."""
        p = _path(name)
        try:
            os.rename(p, p + ".migrated")
            stats["files"].append(name)
        except OSError:
            pass

    # Sessions
    if _is_pending("sessions.json"):
        try:
            with open(_path("sessions.json"), "r", encoding="utf-8") as f:
                sessions = json.load(f)
            for uid_str, sess in sessions.items():
                await upsert_user(int(uid_str), session=sess, is_admin=1)
                stats["users"] += 1
            _mark_migrated("sessions.json")
        except Exception:
            pass

    # Pending
    if _is_pending("pending.json"):
        try:
            with open(_path("pending.json"), "r", encoding="utf-8") as f:
                pending = json.load(f)
            for uid_str, sess in pending.items():
                await upsert_user(int(uid_str), pending_session=sess)
            _mark_migrated("pending.json")
        except Exception:
            pass

    # Users info
    if _is_pending("users.json"):
        try:
            with open(_path("users.json"), "r", encoding="utf-8") as f:
                users = json.load(f)
            for uid_str, info in users.items():
                await upsert_user(
                    int(uid_str),
                    name=info.get("name", ""),
                    username=info.get("username", ""),
                )
            _mark_migrated("users.json")
        except Exception:
            pass

    # Intervals
    if _is_pending("intervals.json"):
        try:
            with open(_path("intervals.json"), "r", encoding="utf-8") as f:
                intervals = json.load(f)
            for uid_str, val in intervals.items():
                await upsert_user(int(uid_str), interval_min=int(val))
            _mark_migrated("intervals.json")
        except Exception:
            pass

    # Schedule — endi ishlatilmaydi (vaqt oynasi funksiyasi olib tashlangan),
    # lekin eski schedule.json bo'lsa qayta o'qilmasligi uchun belgilab qo'yamiz.
    if _is_pending("schedule.json"):
        _mark_migrated("schedule.json")

    # Chats — UNIQUE(uid, chat_id) tufayli dubl bo'lmaydi
    if _is_pending("chats.json"):
        try:
            with open(_path("chats.json"), "r", encoding="utf-8") as f:
                all_chats = json.load(f)
            for uid_str, chat_list in all_chats.items():
                uid = int(uid_str)
                for chat_id in chat_list:
                    ok, _ = await add_chat(uid, chat_id)
                    if ok:
                        stats["chats"] += 1
            _mark_migrated("chats.json")
        except Exception:
            pass

    # Posts — UNIQUE constraint yo'q, lekin .migrated suffix tufayli
    # qayta import bo'lmaydi
    if _is_pending("posts.json"):
        try:
            with open(_path("posts.json"), "r", encoding="utf-8") as f:
                all_posts = json.load(f)
            for uid_str, post_list in all_posts.items():
                uid = int(uid_str)
                for post in post_list:
                    ok, _, _ = await add_post(
                        uid,
                        post.get("text", ""),
                        post.get("entities", []),
                        post.get("photo"),
                    )
                    if ok:
                        stats["posts"] += 1
            _mark_migrated("posts.json")
        except Exception:
            pass

    # Running
    if _is_pending("running.json"):
        try:
            with open(_path("running.json"), "r", encoding="utf-8") as f:
                running = json.load(f)
            for uid_str, val in running.items():
                if val:
                    await upsert_user(int(uid_str), running=1)
            _mark_migrated("running.json")
        except Exception:
            pass

    return stats
