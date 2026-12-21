import asyncio
import html
import json
import logging
import os
import random
import secrets
import sqlite3
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types.error_event import ErrorEvent
from aiogram.filters import CommandStart, Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    FSInputFile,
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from yt_dlp import YoutubeDL


# ================= НАСТРОЙКИ =================

# Токен берётся только из переменной окружения TELEGRAM_BOT_TOKEN.
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "Yamolte")
BOT_NAME = "Dazika"
BOT_VERSION = "4.0"
DB_PATH = os.getenv("DB_PATH", "bot_data.sqlite3")

# Обязательная подписка на канал
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "-1003877535418"))
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/worlika")

MAX_SIZE = 49 * 1024 * 1024
MAX_FILES = 10

if (not TOKEN or ":" not in TOKEN):
    raise RuntimeError(
        "Задай токен от BotFather в переменную окружения TELEGRAM_BOT_TOKEN!"
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("Dazika")

bot = Bot(
    TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher(storage=MemoryStorage())
BOT_USERNAME = ""

DIVIDER = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"
CHANGELOG = [
    "🎄 Новогоднее обновление: снежинки и магазин",
    "❄️ Снежинки капают за кейсы, друзей и бонус дня",
    "🛒 Магазин: 5 ❄️ → кейс, 30 ❄️ → NFT Dazika",
    "🎁 Новые призы в рулетке: Снежинка и Подарок Деда Мороза",
    "🎟 Промокод DAZIKA2027 — 3 кейса каждому",
]


# ================= ОБЯЗАТЕЛЬНАЯ ПОДПИСКА =================

def subscription_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_sub")],
    ])


async def is_subscribed(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status in ("creator", "administrator", "member") or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception:
        logger.exception("Не удалось проверить подписку на канал")
        return False


class SubscriptionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: Update, data: dict):
        message = event.message
        callback = event.callback_query

        # Проверка подписки должна быть доступна даже тем, кто ещё не подписан.
        if callback and callback.data == "check_sub":
            return await handler(event, data)

        user = (message.from_user if message else callback.from_user if callback else None)

        # Сохраняем реферала ещё до подписки на канал — иначе приглашение
        # терялось, потому что /start не доходил до обработчика.
        if message and message.text and message.text.startswith("/start") and user:
            parts = message.text.split(maxsplit=1)
            if len(parts) > 1 and parts[1].startswith("ref_"):
                try:
                    save_pending_ref(user.id, int(parts[1][4:]))
                except (ValueError, TypeError):
                    pass

        # Владелец бота не должен зависеть от подписки на канал.
        if user and is_admin(user):
            return await handler(event, data)

        if user and not await is_subscribed(user.id):
            text = (
                "🔒 <b>Для использования бота нужно подписаться на наш канал.</b>\n\n"
                "1. Нажми «Подписаться на канал».\n"
                "2. Вернись сюда и нажми «Проверить подписку»."
            )
            if message:
                await message.answer(text, reply_markup=subscription_keyboard())
            elif callback:
                await callback.answer("Сначала подпишись на канал!", show_alert=True)
                if callback.message:
                    await callback.message.answer(text, reply_markup=subscription_keyboard())
            return

        return await handler(event, data)


dp.update.outer_middleware(SubscriptionMiddleware())


# ================= СОСТОЯНИЯ =================

class PromoCreate(StatesGroup):
    waiting_for_data = State()


class PromoActivate(StatesGroup):
    waiting_for_code = State()


class GiveCases(StatesGroup):
    waiting_for_data = State()


class Broadcast(StatesGroup):
    waiting_for_text = State()


# ================= АДМИН =================

def is_admin(user):
    return (user.username or "").lower() == OWNER_USERNAME.lower()


# ================= БАЗА ДАННЫХ =================

def connect():
    return sqlite3.connect(DB_PATH, timeout=20)


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def init_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                referrals INTEGER DEFAULT 0,
                cases INTEGER DEFAULT 0,
                opened INTEGER DEFAULT 0,
                daily_streak INTEGER DEFAULT 0,
                last_daily TEXT,
                joined TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_id INTEGER,
                invited_id INTEGER UNIQUE
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS promos (
                code TEXT PRIMARY KEY,
                cases INTEGER NOT NULL,
                max_uses INTEGER NOT NULL,
                uses INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS promo_activations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                activated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(code, user_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS pending_refs (
                user_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS nft_claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                claimed INTEGER DEFAULT 0,
                claimed_at TEXT
            )
        """)

        # Миграция старой базы: добавляем недостающие колонки.
        user_columns = _columns(db, "users")
        for column, ddl in (
            ("opened", "ALTER TABLE users ADD COLUMN opened INTEGER DEFAULT 0"),
            ("daily_streak", "ALTER TABLE users ADD COLUMN daily_streak INTEGER DEFAULT 0"),
            ("last_daily", "ALTER TABLE users ADD COLUMN last_daily TEXT"),
            ("snow", "ALTER TABLE users ADD COLUMN snow INTEGER DEFAULT 0"),
        ):
            if column not in user_columns:
                db.execute(ddl)


def register_user(user):
    with connect() as db:
        db.execute("""
            INSERT OR IGNORE INTO users (user_id, username, first_name)
            VALUES (?, ?, ?)
        """, (user.id, user.username or "", user.first_name or ""))
        db.execute("""
            UPDATE users SET username = ?, first_name = ?
            WHERE user_id = ?
        """, (user.username or "", user.first_name or "", user.id))


def get_user(user_id):
    with connect() as db:
        return db.execute("""
            SELECT user_id, username, first_name, referrals, cases, opened,
                   daily_streak, last_daily, snow
            FROM users WHERE user_id = ?
        """, (user_id,)).fetchone()


def all_user_ids():
    with connect() as db:
        return [row[0] for row in db.execute("SELECT user_id FROM users").fetchall()]


def get_stats():
    with connect() as db:
        users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        refs = db.execute("SELECT COUNT(*) FROM referrals").fetchone()[0]
        cases = db.execute("SELECT COALESCE(SUM(cases), 0) FROM users").fetchone()[0]
        opened = db.execute("SELECT COALESCE(SUM(opened), 0) FROM users").fetchone()[0]
        promos = db.execute("SELECT COUNT(*) FROM promos").fetchone()[0]
        activations = db.execute(
            "SELECT COUNT(*) FROM promo_activations"
        ).fetchone()[0]
    return users, refs, cases, opened, promos, activations


def get_setting(key, default=None):
    with connect() as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    with connect() as db:
        db.execute("""
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, str(value)))


# ================= РАНГИ =================

RANKS = [
    (0, "🪶", "Новичок"),
    (5, "🥉", "Бронза"),
    (15, "🥈", "Серебро"),
    (30, "🥇", "Золото"),
    (60, "💎", "Алмаз"),
    (120, "👑", "Легенда"),
]


def get_rank(opened):
    opened = opened or 0
    current = RANKS[0]
    nxt = None
    for index, rank in enumerate(RANKS):
        if opened >= rank[0]:
            current = rank
            nxt = RANKS[index + 1] if index + 1 < len(RANKS) else None
    return current, nxt


def progress_bar(value, total, size=10):
    if total is None or total <= 0:
        return "▰" * size
    filled = int(size * min(value, total) / total)
    return "▰" * filled + "▱" * (size - filled)


# ================= БОНУС ДНЯ =================

def _parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def peek_daily(user_id):
    with connect() as db:
        row = db.execute(
            "SELECT last_daily, daily_streak FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        return {"ready": True, "left": timedelta(0), "streak": 0}
    last = _parse_dt(row[0])
    streak = row[1] or 0
    if not last:
        return {"ready": True, "left": timedelta(0), "streak": streak}
    left = timedelta(hours=24) - (datetime.now(timezone.utc) - last)
    return {"ready": left.total_seconds() <= 0, "left": max(left, timedelta(0)), "streak": streak}


def claim_daily(user_id):
    with connect() as db:
        row = db.execute(
            "SELECT last_daily, daily_streak FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        last = _parse_dt(row[0])
        streak = row[1] or 0
        now = datetime.now(timezone.utc)
        if last:
            delta = now - last
            if delta < timedelta(hours=24):
                return {"ok": False, "left": timedelta(hours=24) - delta, "streak": streak}
            streak = streak + 1 if delta <= timedelta(hours=48) else 1
        else:
            streak = 1

        bonus = 1 + (2 if streak % 7 == 0 else 0)
        db.execute(
            "UPDATE users SET cases = cases + ?, snow = COALESCE(snow, 0) + 1, "
            "last_daily = ?, daily_streak = ? WHERE user_id = ?",
            (bonus, now.isoformat(timespec="seconds"), streak, user_id),
        )
    return {"ok": True, "bonus": bonus, "streak": streak}


def fmt_left(delta):
    total = int(delta.total_seconds())
    hours, minutes = total // 3600, (total % 3600) // 60
    if hours:
        return f"{hours} ч {minutes} мин"
    return f"{max(minutes, 1)} мин"


# ================= РЕФЕРАЛЫ =================

def add_referral(referrer_id, invited_id):
    if referrer_id == invited_id:
        return False

    with connect() as db:
        if not db.execute(
            "SELECT 1 FROM users WHERE user_id = ?", (referrer_id,)
        ).fetchone():
            return False

        try:
            db.execute("""
                INSERT INTO referrals (referrer_id, invited_id)
                VALUES (?, ?)
            """, (referrer_id, invited_id))
        except sqlite3.IntegrityError:
            return False

        db.execute("""
            UPDATE users SET referrals = referrals + 1,
                             snow = COALESCE(snow, 0) + 1
            WHERE user_id = ?
        """, (referrer_id,))
        db.execute("""
            UPDATE users SET cases = cases + 1
            WHERE user_id = ? AND referrals % 2 = 0
        """, (referrer_id,))
    return True


def save_pending_ref(user_id, referrer_id):
    """Запоминаем реферала, даже если он ещё не подписан на канал."""
    if not referrer_id or referrer_id == user_id:
        return
    with connect() as db:
        if not db.execute(
            "SELECT 1 FROM users WHERE user_id = ?", (referrer_id,)
        ).fetchone():
            return
        db.execute("""
            INSERT INTO pending_refs (user_id, referrer_id) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET referrer_id = excluded.referrer_id
        """, (user_id, referrer_id))


def apply_pending_ref(user_id):
    """Засчитываем сохранённого реферала. Возвращает id пригласившего."""
    with connect() as db:
        row = db.execute(
            "SELECT referrer_id FROM pending_refs WHERE user_id = ?", (user_id,)
        ).fetchone()
    if not row:
        return None
    referrer_id = row[0]
    if add_referral(referrer_id, user_id):
        with connect() as db:
            db.execute("DELETE FROM pending_refs WHERE user_id = ?", (user_id,))
        return referrer_id
    return None


# ================= NFT =================

NFT_REF_GOAL = 5
NFT_TITLE = "NFT Dazika за 5 000 ₽"


def create_nft_drop(user_id):
    with connect() as db:
        db.execute(
            "INSERT INTO nft_claims (user_id, claimed) VALUES (?, 0)",
            (user_id,),
        )


def has_active_nft(user_id):
    with connect() as db:
        return db.execute(
            "SELECT id FROM nft_claims WHERE user_id = ? AND claimed = 0 "
            "ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone() is not None


def has_nft(user_id):
    with connect() as db:
        return db.execute(
            "SELECT 1 FROM nft_claims WHERE user_id = ? AND claimed = 1 LIMIT 1",
            (user_id,),
        ).fetchone() is not None


def claim_nft(user_id):
    """Забираем NFT, если приглашено достаточно друзей."""
    with connect() as db:
        row = db.execute(
            "SELECT referrals FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if not row or (row[0] or 0) < NFT_REF_GOAL:
            return False
        nft = db.execute(
            "SELECT id FROM nft_claims WHERE user_id = ? AND claimed = 0 "
            "ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not nft:
            return False
        db.execute(
            "UPDATE nft_claims SET claimed = 1, claimed_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (nft[0],),
        )
        db.execute(
            "UPDATE users SET cases = cases + 5 WHERE user_id = ?", (user_id,)
        )
    return True


# ================= СНЕЖИНКИ И МАГАЗИН =================

SHOP_CASE_PRICE = 5
SHOP_NFT_PRICE = 30


def add_snow(user_id, amount):
    if not amount:
        return
    with connect() as db:
        db.execute(
            "UPDATE users SET snow = COALESCE(snow, 0) + ? WHERE user_id = ?",
            (amount, user_id),
        )


def get_snow(user_id):
    with connect() as db:
        row = db.execute(
            "SELECT snow FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
    return (row[0] or 0) if row else 0


def buy_case_for_snow(user_id):
    with connect() as db:
        cur = db.execute(
            "UPDATE users SET snow = snow - ?, cases = cases + 1 "
            "WHERE user_id = ? AND COALESCE(snow, 0) >= ?",
            (SHOP_CASE_PRICE, user_id, SHOP_CASE_PRICE),
        )
        return cur.rowcount == 1


def buy_nft_for_snow(user_id):
    with connect() as db:
        if db.execute(
            "SELECT 1 FROM nft_claims WHERE user_id = ? AND claimed = 1 LIMIT 1",
            (user_id,),
        ).fetchone():
            return False
        cur = db.execute(
            "UPDATE users SET snow = snow - ? "
            "WHERE user_id = ? AND COALESCE(snow, 0) >= ?",
            (SHOP_NFT_PRICE, user_id, SHOP_NFT_PRICE),
        )
        if cur.rowcount != 1:
            return False
        db.execute(
            "INSERT INTO nft_claims (user_id, claimed, claimed_at) "
            "VALUES (?, 1, CURRENT_TIMESTAMP)",
            (user_id,),
        )
    return True


def get_top(by, limit=10):
    column = "referrals" if by == "refs" else "opened"
    with connect() as db:
        return db.execute(f"""
            SELECT first_name, username, referrals, opened
            FROM users ORDER BY {column} DESC, referrals DESC LIMIT ?
        """, (limit,)).fetchall()


# ================= КЕЙСЫ =================

def use_case(user_id):
    with connect() as db:
        cur = db.execute("""
            UPDATE users SET cases = cases - 1
            WHERE user_id = ? AND cases > 0
        """, (user_id,))
        return cur.rowcount == 1


def mark_opened(user_id):
    with connect() as db:
        db.execute("UPDATE users SET opened = opened + 1 WHERE user_id = ?", (user_id,))


def give_cases(user_id, amount):
    if amount <= 0:
        return False
    with connect() as db:
        exists = db.execute(
            "SELECT 1 FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if not exists:
            return False
        db.execute(
            "UPDATE users SET cases = cases + ? WHERE user_id = ?",
            (amount, user_id),
        )
    return True


def give_cases_to_all(amount):
    with connect() as db:
        db.execute("UPDATE users SET cases = cases + ?", (amount,))
        return db.execute("SELECT COUNT(*) FROM users").fetchone()[0]


# ================= ПРОМОКОДЫ =================

def create_promo(case_count, max_uses):
    if case_count < 1 or max_uses < 1:
        raise ValueError
    code = "DAZIKA-" + secrets.token_hex(4).upper()
    with connect() as db:
        db.execute("""
            INSERT INTO promos (code, cases, max_uses)
            VALUES (?, ?, ?)
        """, (code, case_count, max_uses))
    return code


def redeem_promo(user_id, code):
    code = code.strip().upper()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        promo = db.execute("""
            SELECT cases, max_uses, uses, active
            FROM promos WHERE code = ?
        """, (code,)).fetchone()

        if not promo:
            return False, "Промокод не найден."

        case_count, max_uses, uses, active = promo
        if not active:
            return False, "Этот промокод отключён."
        if uses >= max_uses:
            return False, "Лимит активаций исчерпан."

        try:
            db.execute("""
                INSERT INTO promo_activations (code, user_id)
                VALUES (?, ?)
            """, (code, user_id))
        except sqlite3.IntegrityError:
            return False, "Ты уже активировал этот промокод."

        db.execute(
            "UPDATE users SET cases = cases + ? WHERE user_id = ?",
            (case_count, user_id),
        )
        db.execute(
            "UPDATE promos SET uses = uses + 1 WHERE code = ?",
            (code,),
        )
    return True, f"Успешно! Начислено {case_count} кейс(ов)."


def get_promos():
    with connect() as db:
        return db.execute("""
            SELECT code, cases, max_uses, uses, active
            FROM promos ORDER BY created_at DESC LIMIT 30
        """).fetchall()


def toggle_promo(code):
    with connect() as db:
        row = db.execute("SELECT active FROM promos WHERE code = ?", (code,)).fetchone()
        if not row:
            return None
        new_state = 0 if row[0] else 1
        db.execute("UPDATE promos SET active = ? WHERE code = ?", (new_state, code))
    return bool(new_state)


def ensure_public_promo():
    """Новогодний промокод для всех — создаётся один раз."""
    code = "DAZIKA2027"
    with connect() as db:
        row = db.execute("SELECT 1 FROM promos WHERE code = ?", (code,)).fetchone()
        if row:
            return
        db.execute(
            "INSERT INTO promos (code, cases, max_uses) VALUES (?, ?, ?)",
            (code, 3, 1000),
        )


# ================= КЛАВИАТУРЫ =================

def main_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
            InlineKeyboardButton(text="🎁 Кейсы", callback_data="cases"),
        ],
        [
            InlineKeyboardButton(text="🎁 Бонус дня", callback_data="daily"),
            InlineKeyboardButton(text="🏆 Топ", callback_data="top"),
        ],
        [
            InlineKeyboardButton(text="🔗 Рефералы", callback_data="referral"),
            InlineKeyboardButton(text="🎟 Промокод", callback_data="activate_promo"),
        ],
        [InlineKeyboardButton(text="🛒 Магазин за снежинки", callback_data="shop")],
        [
            InlineKeyboardButton(text="📥 Скачать видео", callback_data="download"),
            InlineKeyboardButton(text="✨ Что нового", callback_data="changelog"),
        ],
    ])


def back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")]
    ])


def cases_keyboard(cases_count):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"🎰 Крутить рулетку ({cases_count})",
            callback_data="open_case",
        )],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
    ])


def top_keyboard(mode="refs"):
    refs_label = "• По рефералам •" if mode == "refs" else "По рефералам"
    opened_label = "• По открытиям •" if mode == "opened" else "По открытиям"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=refs_label, callback_data="top:refs"),
            InlineKeyboardButton(text=opened_label, callback_data="top:opened"),
        ],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
    ])


def admin_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎟 Создать промокод", callback_data="admin_create_promo"),
            InlineKeyboardButton(text="📋 Промокоды", callback_data="admin_promos"),
        ],
        [
            InlineKeyboardButton(text="➕ Выдать кейсы", callback_data="admin_give_cases"),
            InlineKeyboardButton(text="🎁 Кейсы всем", callback_data="admin_give_all"),
        ],
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="👥 Последние рефералы", callback_data="admin_referrals")],
    ])


# ================= УТИЛИТЫ UI =================

async def safe_edit(message, text, reply_markup=None):
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):
            return
        await message.answer(text, reply_markup=reply_markup)


def menu_text():
    return (
        f"<b>🌙 {BOT_NAME.upper()}</b>   <i>v{BOT_VERSION}</i>\n"
        f"{DIVIDER}\n"
        "📥 Скачивание видео\n"
        "🎁 Кейсы и рулетка\n"
        "🛒 Магазин за снежинки\n"
        "🔗 Реферальная система\n"
        "🎟 Промокоды и бонусы\n"
        f"{DIVIDER}\n"
        "<i>Выбери раздел ниже 👇</i>"
    )


def welcome_text():
    return (
        f"🌙 <b>Добро пожаловать в {BOT_NAME}!</b>\n"
        f"{DIVIDER}\n"
        "📥 Скачивай видео по ссылке\n"
        "🎁 Открывай кейсы и крути рулетку\n"
        "🛒 Копи снежинки и обменивай в магазине\n"
        "🔗 Приглашай друзей и получай награды\n"
        "🎟 Активируй промокоды\n"
        "🎁 Не забывай про ежедневный бонус\n"
        f"{DIVIDER}\n"
        "Выбери нужный раздел:"
    )


# ================= СТАРТ =================

@dp.callback_query(F.data == "check_sub")
async def check_subscription_callback(call: CallbackQuery):
    if not await is_subscribed(call.from_user.id):
        await call.answer(
            "Подписка пока не найдена. Подпишись на канал и проверь ещё раз.",
            show_alert=True,
        )
        return

    register_user(call.from_user)

    referrer_id = apply_pending_ref(call.from_user.id)
    if referrer_id:
        try:
            await bot.send_message(
                referrer_id,
                "🎉 По твоей ссылке зарегистрировался новый пользователь!\n"
                "👥 Прогресс смотри в «🔗 Рефералы».",
            )
        except Exception:
            logger.exception("Ошибка уведомления реферера")

    await call.answer("Подписка подтверждена!")
    if call.message:
        await call.message.edit_text(welcome_text(), reply_markup=main_keyboard())


@dp.message(CommandStart())
async def start(message: Message):
    register_user(message.from_user)
    args = message.text.split(maxsplit=1)

    # Реферал мог быть сохранён до подтверждения подписки на канал.
    referrer_id = apply_pending_ref(message.from_user.id)

    if not referrer_id and len(args) > 1 and args[1].startswith("ref_"):
        try:
            candidate = int(args[1][4:])
        except (ValueError, TypeError):
            candidate = None
        if candidate and add_referral(candidate, message.from_user.id):
            referrer_id = candidate

    if referrer_id:
        try:
            await bot.send_message(
                referrer_id,
                "🎉 По твоей ссылке зарегистрировался новый пользователь!\n"
                "👥 Прогресс смотри в «🔗 Рефералы».",
            )
        except Exception:
            logger.exception("Ошибка уведомления реферера")

    await message.answer(welcome_text(), reply_markup=main_keyboard())


# ================= ПРОФИЛЬ =================

@dp.callback_query(F.data == "profile")
async def profile(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    user = get_user(call.from_user.id)
    opened = user[5] or 0
    rank, nxt = get_rank(opened)
    daily = peek_daily(call.from_user.id)

    if nxt:
        rank_line = (
            f"{rank[1]} <b>{rank[2]}</b>  {progress_bar(opened, nxt[0])}\n"
            f"<i>до «{nxt[2]}»: {max(nxt[0] - opened, 0)} открытий</i>"
        )
    else:
        rank_line = f"{rank[1]} <b>{rank[2]}</b>  {progress_bar(1, 1)}\n<i>максимальный ранг!</i>"

    if daily["ready"]:
        daily_line = "🎁 <b>готов к получению!</b>"
    else:
        daily_line = f"⏳ через {fmt_left(daily['left'])} (стрик: {daily['streak']})"

    if has_nft(call.from_user.id):
        nft_line = "🏆 <b>NFT есть</b>"
    elif has_active_nft(call.from_user.id):
        nft_line = f"🎁 ждёт {NFT_REF_GOAL} друзей"
    else:
        nft_line = "—"

    text = (
        f"👤 <b>ТВОЙ ПРОФИЛЬ</b>\n"
        f"{DIVIDER}\n"
        f"Имя: <b>{html.escape(user[2] or '')}</b>\n"
        f"Username: @{html.escape(user[1] or 'не указан')}\n"
        f"ID: <code>{call.from_user.id}</code>\n"
        f"{DIVIDER}\n"
        f"🏅 Ранг: {rank_line}\n"
        f"👥 Приглашено: <b>{user[3]}</b>\n"
        f"📦 Кейсов: <b>{user[4]}</b>\n"
        f"❄️ Снежинки: <b>{user[8] or 0}</b>\n"
        f"🎰 Открыто: <b>{opened}</b>\n"
        f"💎 {NFT_TITLE}: {nft_line}\n"
        f"{DIVIDER}\n"
        f"Бонус дня: {daily_line}"
    )
    await safe_edit(
        call.message,
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Забрать бонус", callback_data="daily")],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
        ]),
    )
    await call.answer()


# ================= БОНУС ДНЯ =================

@dp.callback_query(F.data == "daily")
async def daily_bonus(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)

    result = claim_daily(call.from_user.id)
    if result is None:
        await call.answer("Профиль не найден, нажми /start", show_alert=True)
        return

    if not result["ok"]:
        await call.answer(
            f"Бонус уже получен. Возвращайся через {fmt_left(result['left'])}!",
            show_alert=True,
        )
        return

    user = get_user(call.from_user.id)
    streak = result["streak"]
    text = (
        "🎁 <b>БОНУС ДНЯ ПОЛУЧЕН!</b>\n"
        f"{DIVIDER}\n"
        f"✨ Начислено: <b>+{result['bonus']} кейс(ов)</b>\n"
        f"❄️ Снежинок: <b>+1</b> (всего {(user[8] or 0)})\n"
        f"🔥 Стрик: <b>{streak} дн.</b>\n"
        f"📦 Всего кейсов: <b>{user[4]}</b>\n"
        f"{DIVIDER}\n"
        "<i>Заходи каждый день: на 7-й день стрика бонус ×3!</i>"
    )
    await safe_edit(
        call.message,
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Открыть кейсы", callback_data="cases")],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
        ]),
    )
    await call.answer("Бонус получен! 🎉")


# ================= РЕФЕРАЛЫ =================

@dp.callback_query(F.data == "referral")
async def referral(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    user = get_user(call.from_user.id)
    link = f"https://t.me/{BOT_USERNAME}?start=ref_{call.from_user.id}"
    refs = user[3] or 0
    nft_note = ""
    if has_active_nft(call.from_user.id):
        nft_note = (
            f"{DIVIDER}\n"
            f"🏆 <b>{NFT_TITLE}</b>\n"
            f"Друзей: <b>{refs}/{NFT_REF_GOAL}</b> {progress_bar(refs, NFT_REF_GOAL)}\n"
            + ("<b>Условие выполнено — забирай NFT в кейсах!</b>\n"
               if refs >= NFT_REF_GOAL else
               f"<i>Осталось пригласить: {NFT_REF_GOAL - refs}</i>\n")
        )

    await safe_edit(
        call.message,
        "🔗 <b>РЕФЕРАЛЬНАЯ СИСТЕМА</b>\n"
        f"{DIVIDER}\n"
        "Приглашай друзей по своей ссылке.\n"
        "За каждого друга — <b>1 ❄️</b>, за каждых <b>2</b> — <b>1 кейс</b>.\n"
        f"{DIVIDER}\n"
        f"👥 Приглашено: <b>{refs}</b>\n"
        f"❄️ Снежинки: <b>{user[8] or 0}</b>\n"
        f"📦 Кейсов: <b>{user[4]}</b>\n"
        f"{nft_note}"
        f"{DIVIDER}\n"
        f"Твоя ссылка:\n<code>{link}</code>",
        reply_markup=back_keyboard(),
    )
    await call.answer()


# ================= ТОП =================

@dp.callback_query(F.data.startswith("top"))
async def top(call: CallbackQuery):
    mode = "refs"
    if ":" in (call.data or ""):
        mode = call.data.split(":", 1)[1]
    if mode not in ("refs", "opened"):
        mode = "refs"

    rows = get_top(mode)
    title = "ПО РЕФЕРАЛАМ" if mode == "refs" else "ПО ОТКРЫТИЯМ"
    medals = ["🥇", "🥈", "🥉"]

    if not rows:
        body = "<i>Пока пусто. Стань первым!</i>"
    else:
        lines = []
        for index, (first_name, username, refs, opened) in enumerate(rows, start=1):
            place = medals[index - 1] if index <= 3 else f"<b>{index}.</b>"
            name = html.escape(first_name or "Пользователь")
            handle = f" @{html.escape(username)}" if username else ""
            value = refs if mode == "refs" else opened
            suffix = "чел." if mode == "refs" else "откр."
            lines.append(f"{place} {name}{handle} — <b>{value}</b> {suffix}")
        body = "\n".join(lines)

    await safe_edit(
        call.message,
        f"🏆 <b>ТОП-10 {title}</b>\n"
        f"{DIVIDER}\n"
        f"{body}\n"
        f"{DIVIDER}\n"
        "<i>Обновляется в реальном времени</i>",
        reply_markup=top_keyboard(mode),
    )
    await call.answer()


# ================= КЕЙСЫ И РУЛЕТКА =================

REWARDS = [
    ("😢", "Пусто", 977, "В следующий раз повезёт!"),
    ("🐻", "Мишка", 5, "Милый улов!"),
    ("❄️", "Снежинка", 8, "Морозная находка! +3 снежинки"),
    ("🎁", "Подарок Деда Мороза", 3, "Внутри ещё один кейс! +1 кейс"),
    ("💎", "Алмаз", 4, "Блестяще!"),
    ("💠", "Большой алмаз", 1, "ДЖЕКПОТ! Невероятная удача!"),
    ("🏆", "NFT Dazika", 2, "ОГО! Тебе выпал NFT за 5 000 ₽!"),
]


@dp.callback_query(F.data == "cases")
async def cases_menu(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    user = get_user(call.from_user.id)

    await safe_edit(
        call.message,
        "🎰 <b>РУЛЕТКА DAZIKA</b>\n"
        f"{DIVIDER}\n"
        f"📦 Твои кейсы: <b>{user[4]}</b>\n"
        f"🎰 Открыто всего: <b>{user[5] or 0}</b>\n"
        f"{DIVIDER}\n"
        "<b>Возможные награды:</b>\n"
        "😢 Пусто — очень часто\n"
        "🐻 Мишка — редко\n"
        "❄️ Снежинка (+3 ❄️) — редко\n"
        "🎁 Подарок Деда Мороза (+1 кейс) — редко\n"
        "💎 Алмаз — очень редко\n"
        "💠 Большой алмаз — легендарно\n"
        "🏆 NFT за 5 000 ₽ — мифический приз\n"
        f"{DIVIDER}\n"
        "Жми кнопку и испытай удачу!",
        reply_markup=cases_keyboard(user[4]),
    )
    await call.answer()


@dp.callback_query(F.data == "open_case")
async def open_case(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)

    # Списываем кейс до начала прокрутки, чтобы нельзя было открыть бесплатно.
    if not use_case(call.from_user.id):
        await call.answer("У тебя пока нет кейсов! Забери бонус дня 🎁", show_alert=True)
        return

    emoji, name, _, flavor = random.choices(
        REWARDS, weights=[reward[2] for reward in REWARDS], k=1
    )[0]

    reel = ["😢", "🐻", "🏆", "😢", "💎", "😢", "🐻", "😢", "💠", "😢"]
    await call.answer("🎰 Рулетка запущена!")

    # Сначала быстро, затем медленнее — эффект замедления.
    for index in range(10):
        shown = reel[index]
        delay = 0.12 + (index * 0.055)
        try:
            await call.message.edit_text(
                "🎰 <b>РУЛЕТКА DAZIKA</b>\n\n"
                f"{DIVIDER}\n"
                f"       {shown}\n"
                f"{DIVIDER}\n\n"
                "🎁 Крутим...",
            )
        except Exception:
            pass
        await asyncio.sleep(delay)

    mark_opened(call.from_user.id)
    add_snow(call.from_user.id, 1)
    extra_line = ""
    if name == "Снежинка":
        add_snow(call.from_user.id, 3)
        extra_line = "\n❄️ Начислено: <b>+3 снежинки</b>"
    elif name == "Подарок Деда Мороза":
        give_cases(call.from_user.id, 1)
        extra_line = "\n🎁 Возвращён <b>+1 кейс</b>"
    user = get_user(call.from_user.id)
    rank, _ = get_rank(user[5] or 0)

    if name == "NFT Dazika":
        create_nft_drop(call.from_user.id)
        refs = user[3] or 0
        await call.message.edit_text(
            "🎰 <b>РУЛЕТКА ОСТАНОВИЛАСЬ!</b>\n"
            f"{DIVIDER}\n"
            f"🏆 <b>{emoji} {NFT_TITLE.upper()}</b>\n"
            f"<b>ОГО! Тебе выпал {NFT_TITLE}!</b>\n\n"
            f"🔓 Чтобы забрать его, пригласи <b>{NFT_REF_GOAL}</b> друзей.\n"
            f"👥 Друзей: <b>{refs}/{NFT_REF_GOAL}</b> "
            f"{progress_bar(refs, NFT_REF_GOAL)}\n"
            + (f"<b>Условие выполнено — жми «Забрать NFT»!</b>\n"
               if refs >= NFT_REF_GOAL else
               f"<i>Осталось пригласить: {NFT_REF_GOAL - refs}</i>\n")
            + f"{DIVIDER}\n"
            f"📦 Осталось кейсов: <b>{user[4]}</b>\n"
            f"🏅 Ранг: {rank[1]} <b>{rank[2]}</b>\n\n"
            "<i>NFT виртуальный: выдаётся только после условия.</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎁 Забрать NFT", callback_data="claim_nft")],
                [InlineKeyboardButton(text="🔗 Пригласить друзей", callback_data="referral")],
                [InlineKeyboardButton(text="🎰 Ещё раз", callback_data="cases")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
            ]),
        )
        return

    await call.message.edit_text(
        "🎰 <b>РУЛЕТКА ОСТАНОВИЛАСЬ!</b>\n"
        f"{DIVIDER}\n"
        f"🏆 <b>{emoji} {name}</b>\n"
        f"<i>{flavor}</i>"
        f"{extra_line}\n"
        f"{DIVIDER}\n"
        f"📦 Осталось кейсов: <b>{user[4]}</b>\n"
        f"❄️ Снежинки: <b>{user[8] or 0}</b>\n"
        f"🏅 Ранг: {rank[1]} <b>{rank[2]}</b>\n\n"
        "Все награды в рулетке виртуальные.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎰 Ещё раз", callback_data="cases")],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
        ]),
    )


@dp.callback_query(F.data == "claim_nft")
async def claim_nft_handler(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)

    user = get_user(call.from_user.id)
    refs = user[3] or 0
    if refs < NFT_REF_GOAL:
        await call.answer(
            f"Нужно пригласить {NFT_REF_GOAL} друзей. У тебя {refs}/{NFT_REF_GOAL}.",
            show_alert=True,
        )
        return

    if not claim_nft(call.from_user.id):
        await call.answer("NFT уже забран или не найден.", show_alert=True)
        return

    user = get_user(call.from_user.id)
    await call.answer("NFT твой! 🏆")
    await safe_edit(
        call.message,
        "🏆 <b>NFT ЗАБРАН!</b>\n"
        f"{DIVIDER}\n"
        f"🎉 Ты выполнил условие и получил <b>{NFT_TITLE}</b>!\n"
        "🎁 Бонус: <b>+5 кейсов</b>\n"
        f"{DIVIDER}\n"
        f"👥 Приглашено: <b>{user[3]}</b>\n"
        f"📦 Кейсов: <b>{user[4]}</b>\n\n"
        "<i>Сертификат NFT хранится в твоём профиле.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")],
            [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
        ]),
    )


# ================= МАГАЗИН =================

def shop_text(user_id):
    snow = get_snow(user_id)
    if has_nft(user_id):
        nft_line = "🏆 NFT Dazika — <b>уже твой</b>"
    else:
        nft_line = f"🏆 NFT Dazika — <b>{SHOP_NFT_PRICE} ❄️</b>"
    return (
        "🛒 <b>МАГАЗИН DAZIKA</b>\n"
        f"{DIVIDER}\n"
        f"❄️ Твои снежинки: <b>{snow}</b>\n"
        f"{DIVIDER}\n"
        "<b>Товары:</b>\n"
        f"📦 Кейс — <b>{SHOP_CASE_PRICE} ❄️</b>\n"
        f"{nft_line}\n"
        f"{DIVIDER}\n"
        "<i>Снежинки дают за каждый открытый кейс, за друзей и за бонус дня.</i>"
    )


def shop_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"📦 Купить кейс ({SHOP_CASE_PRICE} ❄️)",
            callback_data="shop_case",
        )],
        [InlineKeyboardButton(
            text=f"🏆 Купить NFT ({SHOP_NFT_PRICE} ❄️)",
            callback_data="shop_nft",
        )],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
    ])


@dp.callback_query(F.data == "shop")
async def shop(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    await safe_edit(
        call.message, shop_text(call.from_user.id), reply_markup=shop_keyboard()
    )
    await call.answer()


@dp.callback_query(F.data == "shop_case")
async def shop_case(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    if not buy_case_for_snow(call.from_user.id):
        snow = get_snow(call.from_user.id)
        await call.answer(
            f"Не хватает снежинок: нужно {SHOP_CASE_PRICE} ❄️, у тебя {snow}.",
            show_alert=True,
        )
        return
    await call.answer("Кейс куплен! 📦")
    user = get_user(call.from_user.id)
    await safe_edit(
        call.message,
        "📦 <b>Кейс куплен!</b>\n"
        f"{DIVIDER}\n"
        f"❄️ Осталось снежинок: <b>{get_snow(call.from_user.id)}</b>\n"
        f"📦 Кейсов: <b>{(user[4] if user else 0)}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Открыть кейсы", callback_data="cases")],
            [InlineKeyboardButton(text="🛒 В магазин", callback_data="shop")],
        ]),
    )


@dp.callback_query(F.data == "shop_nft")
async def shop_nft(call: CallbackQuery):
    if not get_user(call.from_user.id):
        register_user(call.from_user)
    if has_nft(call.from_user.id):
        await call.answer("NFT Dazika уже в твоём профиле 🏆", show_alert=True)
        return
    if not buy_nft_for_snow(call.from_user.id):
        snow = get_snow(call.from_user.id)
        await call.answer(
            f"Нужно {SHOP_NFT_PRICE} ❄️, у тебя {snow}.", show_alert=True
        )
        return
    await call.answer("NFT Dazika твой! 🏆")
    await safe_edit(
        call.message,
        "🏆 <b>NFT DAZIKA КУПЛЕН!</b>\n"
        f"{DIVIDER}\n"
        "🎉 Поздравляем, NFT теперь в твоём профиле!\n"
        f"{DIVIDER}\n"
        f"❄️ Осталось снежинок: <b>{get_snow(call.from_user.id)}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")],
            [InlineKeyboardButton(text="🛒 В магазин", callback_data="shop")],
        ]),
    )


# ================= ПРОМОКОД: КНОПКА И ТЕКСТ =================

@dp.callback_query(F.data == "activate_promo")
async def activate_promo_button(call: CallbackQuery, state: FSMContext):
    await state.set_state(PromoActivate.waiting_for_code)
    await call.message.answer(
        "🎟 <b>АКТИВАЦИЯ ПРОМОКОДА</b>\n\n"
        "Отправь промокод одним сообщением."
    )
    await call.answer()


@dp.message(StateFilter(PromoActivate.waiting_for_code))
async def activate_promo_message(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Отправь промокод текстом.")
        return
    if not get_user(message.from_user.id):
        register_user(message.from_user)

    success, result = redeem_promo(message.from_user.id, message.text)
    await state.clear()
    await message.answer(
        ("✅ " if success else "❌ ") + result,
        reply_markup=main_keyboard(),
    )


@dp.message(Command("activate"))
async def activate_promo_command(message: Message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Использование: <code>/activate ПРОМОКОД</code>")
        return
    if not get_user(message.from_user.id):
        register_user(message.from_user)

    success, result = redeem_promo(message.from_user.id, parts[1])
    await message.answer(("✅ " if success else "❌ ") + result)


# ================= ЧТО НОВОГО =================

@dp.callback_query(F.data == "changelog")
async def changelog(call: CallbackQuery):
    text = (
        f"✨ <b>ЧТО НОВОГО В v{BOT_VERSION}</b>\n"
        f"{DIVIDER}\n"
        + "\n".join(CHANGELOG)
        + f"\n{DIVIDER}\n"
        "<i>Спасибо, что пользуешься ботом! 🌙</i>"
    )
    await safe_edit(call.message, text, reply_markup=back_keyboard())
    await call.answer()


# ================= АДМИН-ПАНЕЛЬ =================

@dp.message(Command("admin"))
async def admin(message: Message, state: FSMContext):
    await state.clear()
    if not is_admin(message.from_user):
        await message.answer("⛔ Доступ запрещён.")
        return
    await message.answer(
        "🛠 <b>АДМИН-ПАНЕЛЬ DAZIKA</b>\n\nВыбери действие:",
        reply_markup=admin_keyboard(),
    )


@dp.callback_query(F.data.startswith("admin_"))
async def admin_callbacks(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user):
        await call.answer("Доступ запрещён!", show_alert=True)
        return

    action = call.data

    if action == "admin_create_promo":
        await state.set_state(PromoCreate.waiting_for_data)
        await call.message.answer(
            "🎟 <b>СОЗДАНИЕ ПРОМОКОДА</b>\n\n"
            "Отправь два числа: <code>КЕЙСЫ ЛИМИТ</code>\n"
            "Например: <code>2 10</code>"
        )

    elif action == "admin_give_cases":
        await state.set_state(GiveCases.waiting_for_data)
        await call.message.answer(
            "➕ <b>ВЫДАЧА КЕЙСОВ</b>\n\n"
            "Отправь ID и количество: <code>ID КОЛИЧЕСТВО</code>\n"
            "Например: <code>123456789 5</code>"
        )

    elif action == "admin_broadcast":
        await state.set_state(Broadcast.waiting_for_text)
        await call.message.answer(
            "📣 <b>РАССЫЛКА</b>\n\n"
            "Отправь текст сообщения (можно с HTML-разметкой).\n"
            "Отмена: /cancel"
        )

    elif action == "admin_give_all":
        count = give_cases_to_all(1)
        await call.message.answer(
            f"✅ Начислено <b>1</b> кейс всем пользователям.\n"
            f"👥 Затронуто: <b>{count}</b>",
            reply_markup=admin_keyboard(),
        )

    elif action == "admin_promos":
        promos = get_promos()
        if not promos:
            text = "📋 <b>ПРОМОКОДОВ ПОКА НЕТ</b>"
            markup = admin_keyboard()
        else:
            text = "📋 <b>ПОСЛЕДНИЕ ПРОМОКОДЫ</b>\n\n"
            buttons = []
            for code, cases_count, maximum, uses, active in promos:
                text += (
                    f"🎟 <code>{html.escape(code)}</code>\n"
                    f"Кейсов: {cases_count} · Активаций: {uses}/{maximum}\n"
                    f"Статус: {'🟢 активен' if active else '🔴 отключён'}\n\n"
                )
                buttons.append([InlineKeyboardButton(
                    text=f"{'🔴 Отключить' if active else '🟢 Включить'} {code}",
                    callback_data=f"admin_toggle_{code}",
                )])
            buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin_menu")])
            markup = InlineKeyboardMarkup(inline_keyboard=buttons)
        await call.message.answer(text, reply_markup=markup)

    elif action == "admin_menu":
        await call.message.answer(
            "🛠 <b>АДМИН-ПАНЕЛЬ DAZIKA</b>",
            reply_markup=admin_keyboard(),
        )

    elif action == "admin_stats":
        users, refs, cases_count, opened, promos, activations = get_stats()
        await call.message.answer(
            "📊 <b>СТАТИСТИКА DAZIKA</b>\n"
            f"{DIVIDER}\n"
            f"👥 Пользователей: <b>{users}</b>\n"
            f"🔗 Приглашений: <b>{refs}</b>\n"
            f"🎁 Кейсов у пользователей: <b>{cases_count}</b>\n"
            f"🎰 Всего открытий: <b>{opened}</b>\n"
            f"🎟 Промокодов: <b>{promos}</b>\n"
            f"✅ Активаций: <b>{activations}</b>\n"
            f"⚙️ Версия: <b>v{BOT_VERSION}</b>",
            reply_markup=admin_keyboard(),
        )

    elif action == "admin_referrals":
        with connect() as db:
            rows = db.execute("""
                SELECT referrer_id, invited_id FROM referrals
                ORDER BY id DESC LIMIT 15
            """).fetchall()
        if rows:
            text = "👥 <b>ПОСЛЕДНИЕ РЕФЕРАЛЫ</b>\n\n"
            for referrer_id, invited_id in rows:
                text += (
                    f"Пригласивший: <code>{referrer_id}</code>\n"
                    f"Новый пользователь: <code>{invited_id}</code>\n\n"
                )
        else:
            text = "Пока нет приглашений."
        await call.message.answer(text, reply_markup=admin_keyboard())

    await call.answer()


@dp.callback_query(F.data.startswith("admin_toggle_"))
async def admin_toggle_promo(call: CallbackQuery):
    if not is_admin(call.from_user):
        await call.answer("Доступ запрещён!", show_alert=True)
        return
    code = call.data[len("admin_toggle_"):]
    state = toggle_promo(code)
    if state is None:
        await call.answer("Промокод не найден", show_alert=True)
        return
    await call.answer("Промокод включён 🟢" if state else "Промокод отключён 🔴")


# ================= СОЗДАНИЕ ПРОМОКОДА =================

@dp.message(StateFilter(PromoCreate.waiting_for_data))
async def create_promo_message(message: Message, state: FSMContext):
    if not is_admin(message.from_user):
        await state.clear()
        return
    if not message.text:
        await message.answer("Отправь два числа текстом.")
        return

    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError
        case_count, max_uses = map(int, parts)
        if not (1 <= case_count <= 10000 and 1 <= max_uses <= 100000):
            raise ValueError

        code = create_promo(case_count, max_uses)
        await state.clear()
        await message.answer(
            "✅ <b>ПРОМОКОД СОЗДАН!</b>\n"
            f"{DIVIDER}\n"
            f"🎟 Код: <code>{code}</code>\n"
            f"🎁 Кейсов за активацию: <b>{case_count}</b>\n"
            f"👥 Лимит активаций: <b>{max_uses}</b>",
            reply_markup=admin_keyboard(),
        )
    except ValueError:
        await message.answer("❌ Неверный формат. Пример: <code>2 10</code>")


# ================= ВЫДАЧА КЕЙСОВ АДМИНОМ =================

@dp.message(StateFilter(GiveCases.waiting_for_data))
async def give_cases_message(message: Message, state: FSMContext):
    if not is_admin(message.from_user):
        await state.clear()
        return
    if not message.text:
        await message.answer("Отправь ID и количество текстом.")
        return

    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError
        user_id, amount = map(int, parts)
        if not (1 <= amount <= 10000):
            raise ValueError
        if not give_cases(user_id, amount):
            await message.answer("❌ Пользователь не найден в базе.")
            return

        await state.clear()
        await message.answer(
            "✅ <b>КЕЙСЫ ВЫДАНЫ</b>\n"
            f"{DIVIDER}\n"
            f"Пользователь: <code>{user_id}</code>\n"
            f"Количество: <b>{amount}</b>",
            reply_markup=admin_keyboard(),
        )
        try:
            await bot.send_message(
                user_id,
                f"🎁 Администрация начислила тебе {amount} кейс(ов)!",
            )
        except Exception:
            logger.exception("Не удалось уведомить пользователя")
    except ValueError:
        await message.answer("❌ Формат: <code>123456789 5</code>")


# ================= РАССЫЛКА =================

@dp.message(StateFilter(Broadcast.waiting_for_text))
async def broadcast_message_handler(message: Message, state: FSMContext):
    if not is_admin(message.from_user):
        await state.clear()
        return
    if not message.text:
        await message.answer("Отправь текст сообщения.")
        return

    await state.clear()
    status = await message.answer("📣 Рассылка запущена...")
    sent, failed = await broadcast(message.text)
    await status.edit_text(
        "✅ <b>РАССЫЛКА ЗАВЕРШЕНА</b>\n"
        f"{DIVIDER}\n"
        f"Доставлено: <b>{sent}</b>\n"
        f"Ошибок: <b>{failed}</b>",
        reply_markup=admin_keyboard(),
    )


async def broadcast(text, reply_markup=None):
    sent = failed = 0
    for user_id in all_user_ids():
        try:
            await bot.send_message(user_id, text, reply_markup=reply_markup)
            sent += 1
            await asyncio.sleep(0.05)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.send_message(user_id, text, reply_markup=reply_markup)
                sent += 1
            except Exception:
                failed += 1
        except TelegramForbiddenError:
            failed += 1
        except Exception:
            failed += 1
            logger.exception("Не удалось отправить user_id=%s", user_id)
    return sent, failed


# ================= СКАЧИВАНИЕ =================

def valid_url(url):
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed = (
            "tiktok.com", "instagram.com", "youtube.com", "youtu.be",
            "vk.com", "vkvideo.ru",
        )
        return (
            parsed.scheme in ("http", "https")
            and any(host == domain or host.endswith("." + domain)
                    for domain in allowed)
        )
    except Exception:
        return False


def download_content(url, folder):
    """Скачивает видео через yt-dlp. Не обходит ограничения сайтов."""
    host = (urlparse(url).hostname or "").lower()

    # TikTok часто отдаёт 403 на серверные IP, поэтому сначала пробуем
    # открытый API, который возвращает прямую ссылку на видео.
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        try:
            return download_tiktok(url, folder)
        except Exception:
            logger.exception("TikTok API не сработал, пробуем yt-dlp")

    output = str(Path(folder) / "%(title).80s.%(ext)s")
    options = {
        "format": "best[ext=mp4]/best",
        "outtmpl": output,
        "noplaylist": True,
        "max_filesize": MAX_SIZE,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "merge_output_format": "mp4",
        "windowsfilenames": True,
        "nocheckcertificate": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        },
        "extractor_args": {
            "tiktok": {"api_hostname": ["api16-normal-c-useast1a.tiktokv.com"]},
        },
    }

    try:
        with YoutubeDL(options) as ydl:
            ydl.download([url])
    except Exception:
        logger.exception("yt-dlp не смог скачать %s", url)
        raise

    found = []
    for path in Path(folder).iterdir():
        if (
            path.is_file()
            and path.stat().st_size <= MAX_SIZE
            and path.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")
        ):
            found.append(path)

    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found[:MAX_FILES]


TIKTOK_API = "https://www.tikwm.com/api/"
UA_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}


def download_tiktok(url, folder):
    """Прямое скачивание TikTok без водяного знака через открытый API."""
    api_url = TIKTOK_API + "?hd=1&url=" + urllib.parse.quote(url, safe="")
    request = urllib.request.Request(api_url, headers=UA_HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))

    if payload.get("code") != 0:
        raise RuntimeError(payload.get("msg") or "TikTok API вернул ошибку")

    data = payload.get("data") or {}
    play_url = data.get("hdplay") or data.get("play")
    if not play_url:
        raise RuntimeError(
            "Это TikTok-пост без видео (фото/слайдшоу) — такое не скачивается."
        )
    if play_url.startswith("/"):
        play_url = "https://www.tikwm.com" + play_url

    dest = Path(folder) / "tiktok.mp4"
    video_request = urllib.request.Request(play_url, headers=UA_HEADERS)
    total = 0
    with urllib.request.urlopen(video_request, timeout=60) as response, open(
        dest, "wb"
    ) as handle:
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_SIZE:
                raise RuntimeError("Видео больше 49 МБ — отправлю не смогу.")
            handle.write(chunk)

    if total == 0:
        raise RuntimeError("TikTok вернул пустой файл.")

    logger.info("TikTok скачан через API: %s байт", total)
    return [dest]


@dp.callback_query(F.data == "download")
async def download_button(call: CallbackQuery):
    await call.message.answer(
        "📥 <b>СКАЧИВАНИЕ ВИДЕО</b>\n"
        f"{DIVIDER}\n"
        "Отправь ссылку на видео из:\n"
        "• TikTok\n"
        "• Instagram\n"
        "• YouTube\n"
        "• VK\n"
        f"{DIVIDER}\n"
        "<i>Лимит: 49 МБ на файл</i>"
    )
    await call.answer()


# ================= СТАТИСТИКА =================

@dp.message(Command("stats"))
async def stats(message: Message):
    if not is_admin(message.from_user):
        await message.answer("⛔ Доступ запрещён.")
        return
    users, refs, cases_count, opened, promos, activations = get_stats()
    await message.answer(
        "📊 <b>СТАТИСТИКА DAZIKA</b>\n"
        f"{DIVIDER}\n"
        f"Пользователей: {users}\n"
        f"Приглашений: {refs}\n"
        f"Кейсов: {cases_count}\n"
        f"Открытий: {opened}\n"
        f"Промокодов: {promos}\n"
        f"Активаций: {activations}"
    )


@dp.message(Command("cancel"))
async def cancel_state(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Отменено.", reply_markup=main_keyboard())


@dp.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "🌙 <b>ПОМОЩЬ</b>\n"
        f"{DIVIDER}\n"
        "/start — главное меню\n"
        "/activate КОД — активировать промокод\n"
        "/help — эта справка\n"
        f"{DIVIDER}\n"
        "Просто отправь ссылку на видео, чтобы скачать его.",
        reply_markup=main_keyboard(),
    )


# ================= НАЗАД В МЕНЮ =================

@dp.callback_query(F.data == "menu")
async def menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(call.message, menu_text(), reply_markup=main_keyboard())
    await call.answer()


# ================= ОБРАБОТКА ССЫЛОК =================

@dp.message(F.text)
async def handle_link(message: Message):
    url = message.text.strip()
    if url.startswith("/"):
        return
    if "://" not in url and "." in url:
        url = "https://" + url
    if not valid_url(url):
        await message.answer(
            "❌ Отправь ссылку на TikTok, Instagram, YouTube или VK."
        )
        return

    status = await message.answer("⏳ Обрабатываю ссылку...")
    try:
        with tempfile.TemporaryDirectory() as folder:
            files = await asyncio.to_thread(download_content, url, folder)
            if not files:
                await status.edit_text(
                    "❌ Не удалось скачать видео. Возможно, оно недоступно "
                    "или превышает лимит размера."
                )
                return

            await status.edit_text(f"📤 Отправляю {len(files)} файл(ов)...")
            for file_path in files:
                await message.answer_video(
                    video=FSInputFile(file_path),
                    caption=f"🌙 {BOT_NAME}",
                    supports_streaming=True,
                )
            await status.delete()
    except Exception as exc:
        logger.exception("Download error")
        error_text = str(exc).lower()
        if "пост без видео" in error_text:
            user_text = (
                "❌ Это фото или слайдшоу из TikTok — такое бот не скачивает. "
                "Пришли ссылку именно на видео."
            )
        elif "больше 49" in error_text or "too large" in error_text or "filesize" in error_text:
            user_text = "❌ Видео больше 49 МБ — Telegram не даст его отправить."
        elif "приват" in error_text or "private" in error_text or "not available" in error_text:
            user_text = "❌ Видео приватное или недоступно."
        elif "403" in error_text or "forbidden" in error_text:
            user_text = (
                "❌ Сайт отклонил запрос (HTTP 403). Это ограничение сайта, "
                "а не ошибка бота. Попробуй позже или другую ссылку."
            )
        elif "unsupported url" in error_text:
            user_text = (
                "❌ Этот тип ссылки пока не поддерживается. "
                "Некоторые посты (например, фото TikTok) не скачиваются."
            )
        else:
            user_text = "❌ Не удалось скачать файл. Попробуй другую ссылку позже."
        await status.edit_text(user_text)


# ================= ОШИБКИ =================

@dp.errors()
async def on_error(event: ErrorEvent):
    logger.exception("Необработанная ошибка: %s", event.exception)
    return True


# ================= ВЕБ-СЕРВЕР ДЛЯ ХОСТИНГА =================

async def start_health_server():
    """Мини-сервер, чтобы бесплатные хостинги (Render/Koyeb) видели живой сервис."""
    port = os.getenv("PORT")
    if not port:
        return None

    from aiohttp import web

    async def ok(request):
        return web.Response(text="Dazika bot is running ✅")

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(port))
    await site.start()
    logger.info("Health server запущен на порту %s", port)
    return runner


# ================= ЗАПУСК =================

async def main():
    global BOT_USERNAME
    init_db()

    runner = await start_health_server()
    try:
        me = await bot.get_me()
        BOT_USERNAME = me.username or ""
        logger.info("Bot started: @%s (v%s)", BOT_USERNAME, BOT_VERSION)

        await bot.delete_webhook(drop_pending_updates=True)

        # Подарок прилетает только при обновлении версии, а не при каждом рестарте.
        if get_setting("last_version") != BOT_VERSION:
            count = give_cases_to_all(1)
            ensure_public_promo()
            set_setting("last_version", BOT_VERSION)
            await broadcast(
                f"🚀 <b>{BOT_NAME} обновился до v{BOT_VERSION}!</b>\n"
                f"{DIVIDER}\n"
                "🎁 Всем пользователям начислен <b>1 кейс</b>!\n\n"
                "✨ <b>Что нового:</b>\n"
                + "\n".join(CHANGELOG)
                + f"\n{DIVIDER}\n"
                "🎟 Промокод на <b>3 кейса</b> для всех: "
                "<code>DAZIKA2027</code>\n"
                "<i>Отправь <code>/activate DAZIKA2027</code> в чат с ботом.</i>\n"
                "Загляни в меню 👇",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🛒 Магазин", callback_data="shop")],
                    [InlineKeyboardButton(text="🎁 Открыть кейсы", callback_data="cases")],
                    [InlineKeyboardButton(text="🌙 В меню", callback_data="menu")],
                ]),
            )
            logger.info("Обновление разослано пользователям: %s", count)

        try:
            await bot.send_message(
                int(os.getenv("OWNER_ID", "0")) or me.id,
                f"✅ Бот @{BOT_USERNAME} запущен (v{BOT_VERSION})",
            )
        except Exception:
            pass

        await dp.start_polling(bot)
    finally:
        if runner:
            await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped")
