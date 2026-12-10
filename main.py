from __future__ import annotations

import asyncio
import os
import logging
import re
import sqlite3
import time
from html import escape
from pathlib import Path
from types import SimpleNamespace

from telegram import (
    BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat,
    CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup,
    InlineQueryResultArticle, InlineQueryResultsButton, InputTextMessageContent, LinkPreviewOptions,
    MessageEntity, Update,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application, ApplicationBuilder, CallbackQueryHandler, ChosenInlineResultHandler,
    CommandHandler, ContextTypes, InlineQueryHandler, MessageHandler, filters,
)

from config import load_settings
from logic import (
    ID_PATTERN, item_label, parse_offer_args, price_label, status_label,
)
from storage import Offer, Store

logger = logging.getLogger('offers_nomini')
logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(name)s | %(message)s')
# HTTPX request URLs contain BOT_TOKEN; don't print them in normal logs.
logging.getLogger('httpx').setLevel(logging.WARNING)
ADMIN_ID = int(os.getenv('ADMIN_ID', '8616758348'))  # Fallback for standalone/original bot; mirror apps override this per application.

def get_admin_id(application: Application) -> int:
    """Return the administrator bound to this bot instance (tenant isolation)."""
    return int(application.bot_data.get('admin_id', ADMIN_ID))
# Новый промокод. Старый shadow_offer остаётся рабочим, но с той же проверкой подписки.
PROMO_CODE = 'shadow_team'
LEGACY_PROMO_CODE = 'shadow_offer'
PROMO_CHANNEL = '@tiktokshadowlink'
ADMIN_RESET_PROMO_CODE = 'shadow_offer_reset'
LINK_ARG = re.compile(r'^(view|accept|decline)_([A-Za-z0-9_-]{10,32})$')
ACTION_CB = re.compile(r'^dec:(accept|decline):([A-Za-z0-9_-]{10,32})$')


# The two custom emoji requested by the administrator. Keep these IDs explicit:
# the old SQLite emoji mapping uses "price" rather than "star" and may be stale.
OFFER_STAR_EMOJI_ID = '5897792062291449826'
OFFER_CLOCK_EMOJI_ID = '5382194935057372936'
# Provided Premium Emoji IDs (with Unicode fallback).
STATUS_EMOJI = {
    'gift': ('6032644646587338669', '🎁'),
    'star': ('5897792062291449826', '⭐️'),
    'gram': ('6007983438294949171', '💎'),
    'profile': ('6035084557378654059', '👤'),
    'decline': ('5774077015388852135', '❌'),
}


# ── ТЕКСТ ПОСЛЕ КНОПКИ «ПРИНЯТЬ» ─────────────────────────────────────────────
# Можно свободно менять ТОЛЬКО текст между кавычками ниже.
# HTML-теги, f-строки и Premium Emoji менять не нужно: бот вставляет их сам.
# Эти фразы описывают принятие предложения, а не подтверждённую оплату.
ACCEPTED_TITLE_RU = 'успешно продан!'
ACCEPTED_NOTE_RU = 'Передайте ваш подарок менеджеру для зачисления'
ACCEPTED_TITLE_EN = 'Successfully sold!'
ACCEPTED_NOTE_EN = 'Pass your gift to the manager to be credited'

# ── ДОПОЛНИТЕЛЬНЫЕ ЯЗЫКИ: ЗАПОЛНЯТЬ СВОИ ТЕКСТЫ ЗДЕСЬ ───────────────────────
# УКРАИНСКИЙ (UA): заголовок после принятия и следующая строка
ACCEPTED_TITLE_UA = 'успішно продано!'  # ← ВВЕДИ ТЕКСТ НА УКРАИНСКОМ
ACCEPTED_NOTE_UA = 'Передайте свій подарунок менеджеру для зарахування'   # ← ВВЕДИ ТЕКСТ НА УКРАИНСКОМ
# КИТАЙСКИЙ (KI): заголовок после принятия и следующая строка
ACCEPTED_TITLE_KI = '成功賣出！'  # ← ВВЕДИ ТЕКСТ НА КИТАЙСКОМ
ACCEPTED_NOTE_KI = '把你的禮物交給經理登記一下'   # ← ВВЕДИ ТЕКСТ НА КИТАЙСКОМ
# АРАБСКИЙ (AR): заголовок после принятия и следующая строка
ACCEPTED_TITLE_AR = 'تم البيع بنجاح!'  # ← ВВЕДИ ТЕКСТ НА АРАБСКОМ
ACCEPTED_NOTE_AR = 'قدّم هديتك للمدير ليتم تسجيلها'   # ← ВВЕДИ ТЕКСТ НА АРАБСКОМ
# Пока строки пустые, используется существующий русский текст.
# ─────────────────────────────────────────────────────────────────────────────


# Стандартные подписи интерфейса. Принятый оффер использует отдельные поля выше.
OFFER_LANG = {
    'RU': dict(title='Предложение на ваш подарок', for_price='за',
               valid='Предложение действует ', hours='ещё 24 часа',
               accept='Принять', decline='Отклонить', confirm='Подтвердить принятие',
               gift='Подарок', transfer='Передать', declined='Предложение отклонено',
               price='Предложенная цена: ', rejected='Получатель отказался от предложения.'),
    'EN': dict(title='Offer for your gift', for_price='for',
               valid='Offer valid for ', hours='another 24 hours',
               accept='Accept', decline='Decline', confirm='Confirm acceptance',
               gift='Gift', transfer='Transfer to guarantor', declined='Offer declined',
               price='Offered price: ', rejected='The recipient declined the offer.'),
    'UA': dict(title='Пропозиція щодо вашого подарунка', for_price='за',
               valid='Пропозиція діє ', hours='ще 24 години',
               accept='Прийняти', decline='Відхилити', confirm='Підтвердити прийняття',
               gift='Подарунок', transfer='Передати', declined='Пропозицію відхилено',
               price='Запропонована ціна: ', rejected='Одержувач відхилив пропозицію.'),
    'KI': dict(title='您礼物的报价', for_price='报价',
               valid='报价有效期：', hours='剩余24小时',
               accept='接受', decline='拒绝', confirm='确认接受',
               gift='礼物', transfer='转交', declined='报价已被拒绝',
               price='报价：', rejected='收件人拒绝了报价。'),
    'AR': dict(title='عرض لشراء هديتك', for_price='مقابل',
               valid='العرض صالح لمدة ', hours='24 ساعة إضافية',
               accept='قبول', decline='رفض', confirm='تأكيد القبول',
               gift='هدية', transfer='نقل', declined='تم رفض العرض',
               price='السعر المعروض: ', rejected='رفض المستلم العرض.'),
}
SUPPORTED_OFFER_LANGUAGES = tuple(OFFER_LANG)


def accepted_writing(language: str) -> tuple[str, str]:
    # Editable accepted-offer copy; use the original RU version until customized.
    variants = {
        'RU': (ACCEPTED_TITLE_RU, ACCEPTED_NOTE_RU),
        'EN': (ACCEPTED_TITLE_EN, ACCEPTED_NOTE_EN),
        'UA': (ACCEPTED_TITLE_UA, ACCEPTED_NOTE_UA),
        'KI': (ACCEPTED_TITLE_KI, ACCEPTED_NOTE_KI),
        'AR': (ACCEPTED_TITLE_AR, ACCEPTED_NOTE_AR),
    }
    title, note = variants.get(language, variants['RU'])
    return title or ACCEPTED_TITLE_RU, note or ACCEPTED_NOTE_RU


def premium(name: str) -> str:
    emoji_id, fallback = STATUS_EMOJI[name]
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


def buyer_profile_url(offer: Offer) -> str:
    username = (offer.buyer_username or '').lstrip('@')
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', username):
        return f'tg://send_gift?to={username}'
    return f'tg://user?id={int(offer.buyer_id)}'  # Works only when Telegram privacy allows it


def _utf16_units(value: str) -> int:
    """Telegram MessageEntity offsets are UTF-16 code units, not Python chars."""
    return len(value.encode('utf-16-le')) // 2


def offer_message_with_entities(offer: Offer) -> tuple[str, tuple[MessageEntity, ...]]:
    """Build the *original inline offer* using actual Telegram entity objects.

    Keeping the text separate from its entities avoids ambiguities in HTML
    markup and makes the exact custom_emoji_id sent to Telegram testable.
    """
    gift_name = (
        offer.gift_url.rstrip('/').rsplit('/', 1)[-1]
        if offer.gift_url and '/nft/' in offer.gift_url
        else item_label(offer)
    )
    amount = offer.amount or str(offer.price_stars)
    parts: list[str] = []
    entities: list[MessageEntity] = []
    position = 0

    def add(value: str, entity_type: str | None = None, **options: str) -> None:
        nonlocal position
        if entity_type:
            entities.append(MessageEntity(type=entity_type,
                                          offset=position,
                                          length=_utf16_units(value),
                                          **options))
        parts.append(value)
        position += _utf16_units(value)

    lang = OFFER_LANG.get(getattr(offer, 'language', 'RU'), OFFER_LANG['RU'])
    add(lang['title'], MessageEntity.BOLD)
    add('\n')
    add(gift_name, MessageEntity.TEXT_LINK, url=offer.gift_url) if offer.gift_url else add(gift_name)
    add(' ')
    add(f"{lang['for_price']} {amount}", MessageEntity.BOLD)
    if offer.currency == 'STARS':
        add(' ')
        add('⭐️', MessageEntity.CUSTOM_EMOJI, custom_emoji_id=OFFER_STAR_EMOJI_ID)
    else:
        # GRAM and TON are separate tokens: use the actual stored currency.
        add(f' {"GRAM" if offer.currency in ("TON", "GRAM") else offer.currency}', MessageEntity.BOLD)
    add('\n\n')
    add(lang['valid'])
    add(lang['hours'], MessageEntity.BOLD)
    return ''.join(parts), tuple(entities)


def _without_custom_emoji(entities: tuple[MessageEntity, ...]) -> tuple[MessageEntity, ...]:
    """Keep bold and URL if Telegram disallows inline custom emoji."""
    return tuple(e for e in entities if e.type != MessageEntity.CUSTOM_EMOJI)


class PromoRegistry:
    """Separate persistent SQLite registry; no migration of the existing offers DB."""
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def _initialize(self):
        with self._connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS promo_users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'PENDING',
                source TEXT NOT NULL DEFAULT 'promo',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                activated_at INTEGER NOT NULL DEFAULT 0
            )''')
            # Existing databases: add only the missing field, preserving every row.
            columns = {row[1] for row in con.execute('PRAGMA table_info(promo_users)')}
            if 'activated_at' not in columns:
                con.execute('ALTER TABLE promo_users ADD COLUMN activated_at INTEGER NOT NULL DEFAULT 0')
                # Historical active promo users were already subscription-verified.
                # Retain older banned promo users in the admin audit list too.
                con.execute('''UPDATE promo_users
                    SET activated_at=CASE WHEN updated_at>0 THEN updated_at ELSE created_at END
                    WHERE source='promo' AND status IN ('ACTIVE', 'BANNED')''')

    async def open(self):
        await asyncio.to_thread(self._initialize)

    def _get(self, user_id):
        with self._connect() as con:
            row = con.execute('SELECT * FROM promo_users WHERE user_id=?', (user_id,)).fetchone()
            return dict(row) if row else None

    async def get(self, user_id):
        return await asyncio.to_thread(self._get, int(user_id))

    def _record(self, user_id, first_name, username):
        now = int(time.time())
        with self._connect() as con:
            con.execute('''INSERT INTO promo_users
                (user_id, first_name, username, status, source, created_at, updated_at)
                VALUES (?, ?, ?, 'PENDING', 'promo', ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    first_name=excluded.first_name,
                    username=excluded.username,
                    updated_at=excluded.updated_at''',
                (int(user_id), first_name or '', username or '', now, now))

    async def record(self, user):
        await asyncio.to_thread(self._record, user.id, getattr(user, 'full_name', '') or user.first_name or '', user.username or '')

    def _set_status(self, user_id, status, source=None):
        now = int(time.time())
        with self._connect() as con:
            con.execute('''UPDATE promo_users SET
                status=?, source=COALESCE(?, source), updated_at=?,
                activated_at=CASE
                    WHEN ?='ACTIVE' AND COALESCE(?, source)='promo' AND activated_at=0
                    THEN ? ELSE activated_at END
                WHERE user_id=?''',
                (status, source, now, status, source, now, int(user_id)))

    async def set_status(self, user_id, status, source=None):
        await asyncio.to_thread(self._set_status, user_id, status, source)

    def _list(self):
        with self._connect() as con:
            return [dict(r) for r in con.execute(
                'SELECT * FROM promo_users ORDER BY updated_at DESC')]

    async def list_all(self):
        return await asyncio.to_thread(self._list)

    def _list_activated(self):
        # Only people who successfully confirmed subscription after promo entry.
        # Retain historical entries when blocked/revoked, so admin can unblock them.
        with self._connect() as con:
            return [dict(row) for row in con.execute('''SELECT * FROM promo_users
                WHERE activated_at > 0
                ORDER BY activated_at DESC, user_id DESC''')]

    async def list_activated(self):
        return await asyncio.to_thread(self._list_activated)


def promo_subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('📢 ПОДПИСАТЬСЯ', url='https://t.me/tiktokshadowlink')],
        [InlineKeyboardButton('✅ ПРОВЕРИТЬ ПОДПИСКУ', callback_data='promo:check')],
    ])


_SUBSCRIPTION_CACHE: dict[int, tuple[float, bool | None]] = {}


async def check_subscription(bot, user_id: int, *, force_refresh: bool = False) -> bool | None:
    """True/False when known; None on API errors (fail closed)."""
    current_time = time.monotonic()
    previous = _SUBSCRIPTION_CACHE.get(user_id)
    # Telegram can send a new inline query on every keystroke; limit API calls.
    if previous and not force_refresh and current_time - previous[0] < 20:
        return previous[1]
    try:
        member = await bot.get_chat_member(chat_id=PROMO_CHANNEL, user_id=user_id)
    except TelegramError as exc:
        logger.warning('CHANNEL MEMBERSHIP CHECK FAILED user=%s reason=%s', user_id, exc)
        _SUBSCRIPTION_CACHE[user_id] = (current_time, None)
        return None
    verified = (member.status in ('creator', 'administrator', 'member') or
                (member.status == 'restricted' and bool(getattr(member, 'is_member', False))))
    _SUBSCRIPTION_CACHE[user_id] = (current_time, verified)
    return verified


async def has_offer_access(user_id: int, application: Application, bot) -> bool:
    """Admin bypasses gate; banned accounts cannot recreate privileges."""
    if user_id == get_admin_id(application):
        return True
    store: Store = application.bot_data['store']
    if not await store.is_team_member(user_id):
        return False
    registry: PromoRegistry = application.bot_data['promo_registry']
    row = await registry.get(user_id)
    if row and row['status'] == 'BANNED':
        return False
    if row and row['source'] == 'promo':
        if row['status'] != 'ACTIVE':
            return False
        return await check_subscription(bot, user_id) is True
    return True  # Existing manually granted members retain their privileges.


async def can_create_offer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    return bool(user and await has_offer_access(user.id, context.application, context.bot))


async def admin_only(update: Update, context: ContextTypes.DEFAULT_TYPE | None = None) -> bool:
    # Real handlers pass context; optional fallback keeps standalone helper compatibility.
    expected_admin = get_admin_id(context.application) if context is not None else ADMIN_ID
    if not update.effective_user or update.effective_user.id != expected_admin:
        return False
    return True


def offer_keyboard(offer: Offer, username: str = '') -> InlineKeyboardMarkup:
    # Both actions stay inside Telegram, without opening a website.
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(OFFER_LANG.get(offer.language, OFFER_LANG['RU'])['decline'],
                             callback_data=f'dec:decline:{offer.id}'),
        InlineKeyboardButton(OFFER_LANG.get(offer.language, OFFER_LANG['RU'])['accept'],
                             callback_data=f'dec:accept:{offer.id}',
                             icon_custom_emoji_id=STATUS_EMOJI['gift'][0]),
    ]])


def decision_keyboard(offer: Offer) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(OFFER_LANG.get(offer.language, OFFER_LANG['RU'])['confirm'],
                             callback_data=f'dec:accept:{offer.id}',
                             icon_custom_emoji_id=STATUS_EMOJI['gift'][0]),
        InlineKeyboardButton(OFFER_LANG.get(offer.language, OFFER_LANG['RU'])['decline'],
                             callback_data=f'dec:decline:{offer.id}'),
    ]])


def link_preview(offer: Offer) -> LinkPreviewOptions:
    if offer.gift_url:
        return LinkPreviewOptions(url=offer.gift_url, is_disabled=False,
                                  show_above_text=True, prefer_large_media=True)
    return LinkPreviewOptions(is_disabled=True)


async def _bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    return (await context.bot.get_me()).username


# ───────────── /start: language picker -> sticker -> photo with caption ─────────────
def welcome_photo_path() -> Path | None:
    """Find welcome image in assets/; preserve the existing BotHost assets."""
    root = Path(__file__).resolve().parent
    override = os.getenv('WELCOME_PHOTO_FILE', '').strip()
    if override:
        file = Path(override)
        if not file.is_absolute():
            file = root / file
        if file.is_file():
            return file
        logger.warning('WELCOME_PHOTO_FILE does not exist: %s', file)
    assets = root / 'assets'
    if not assets.is_dir():
        return None
    photos = sorted((x for x in assets.iterdir()
                     if x.is_file() and x.suffix.lower() in ('.jpg', '.jpeg', '.png')),
                    key=lambda x: x.name.lower())
    for stem in ('welcome', 'welcome_photo', 'start', 'greeting', 'intro'):
        for f in photos:
            if f.stem.lower() == stem:
                return f
    if len(photos) == 1:
        return photos[0]
    if photos:
        logger.warning('Several assets photos found; set WELCOME_PHOTO_FILE to choose: %s',
                       ', '.join(p.name for p in photos))
    return None
WELCOME_STICKER_ID = os.getenv('WELCOME_STICKER_ID', '').strip()

# Premium (custom) emoji: name -> (custom_emoji_id, regular emoji used as fallback).
PREMIUM = {
    'gift':    ('6032644646587338669', '🎁'),
    'star':    ('5897792062291449826', '⭐'),
    'diamond': ('6007983438294949171', '💎'),
    'bolt':    ('5456140674028019486', '⚡'),
    'create':  ('5197269100878907942', '✍️'),
    'send':    ('5445355530111437729', '📤'),
    'check':   ('5206607081334906820', '✔️'),
    'clock':   ('5382194935057372936', '⏱'),
    'bell':    ('5458603043203327669', '🔔'),
    'warn':    ('5447644880824181073', '⚠️'),
    'globe':   ('5447410659077661506', '🌐'),
}


def e(name: str) -> str:
    """Premium emoji as <tg-emoji>; the inner char is shown if premium is unavailable."""
    emoji_id, char = PREMIUM[name]
    return f'<tg-emoji emoji-id="{emoji_id}">{char}</tg-emoji>'


def _plain(html_text: str) -> str:
    """Same text without premium emoji tags (fallback if Telegram rejects them)."""
    return re.sub(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', r'\1', html_text)


def picker_text() -> str:
    return (
        f'{e("globe")} <b>Выберите язык</b>\n'
        '<i>Choose your language</i>'
    )


def picker_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton('🇷🇺 Русский', callback_data='lang:ru'),
        InlineKeyboardButton('🇬🇧 English', callback_data='lang:en'),
    ]])


def welcome_caption(lang: str) -> str:
    if lang == 'en':
        return (
            f'{e("gift")} <b>GiftRelayer</b>\n'
            '<i>A handy service for creating and sending offers on Telegram Gifts</i>\n\n'
            f'<blockquote>{e("star")} <b>Stars</b>  ·  {e("diamond")} <b>GRAM</b>\n'
            f'{e("bolt")} Quick, clear and convenient — deals in a couple of taps</blockquote>\n\n'
            '<b>How it works</b>\n'
            f'{e("create")} <b>Create</b> an offer on a gift\n'
            f'{e("send")} <b>Send</b> it to the owner right through Telegram\n'
            f'{e("check")} The owner reviews it in Telegram and <b>accepts</b> or declines\n\n'
            f'{e("clock")} <b>Every offer has a time limit</b>\n'
            f'{e("bell")} The status is always at hand.'
        )
    return (
        f'{e("gift")} <b>GiftRelayer</b>\n'
        '<i>Удобный сервис для создания и отправки предложений на Telegram Gifts</i>\n\n'
        f'<blockquote>{e("star")} <b>Stars</b>  ·  {e("diamond")} <b>GRAM</b>\n'
        f'{e("bolt")} Быстро, понятно, удобно — оформление сделок в пару касаний</blockquote>\n\n'
        '<b>Как это работает</b>\n'
        f'{e("create")} <b>Создайте</b> предложение на подарок\n'
        f'{e("send")} <b>Отправьте</b> владельцу прямо через Telegram\n'
        f'{e("check")} Владелец смотрит детали в Telegram и <b>принимает</b> или отклоняет\n\n'
        f'{e("clock")} <b>У каждого предложения есть срок действия</b>\n'
        f'{e("bell")} Статус всегда под рукой.'
    )


def welcome_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton('🌐 Change language' if lang == 'en' else '🌐 Сменить язык',
                             callback_data='lang:change'),
    ]])


async def send_language_picker(message) -> None:
    try:
        await message.reply_text(picker_text(), parse_mode=ParseMode.HTML,
                                 reply_markup=picker_keyboard())
    except TelegramError as exc:
        logger.warning('LANGUAGE PICKER PREMIUM EMOJI REJECTED: %s', exc)
        await message.reply_text(_plain(picker_text()), parse_mode=ParseMode.HTML,
                                 reply_markup=picker_keyboard())


async def send_welcome(bot, chat_id: int, lang: str) -> None:
    """Sticker first, then the photo with the caption attached to it."""
    if WELCOME_STICKER_ID:
        try:
            await bot.send_sticker(chat_id=chat_id, sticker=WELCOME_STICKER_ID)
        except TelegramError as exc:
            # File ID may belong to the original bot; never block the greeting.
            logger.warning('WELCOME STICKER FAILED: %s', exc)

    caption = welcome_caption(lang)
    markup = welcome_keyboard(lang)
    variants = (caption, _plain(caption), re.sub(r'<[^>]+>', '', _plain(caption)))
    # 1) photo with caption (premium emoji -> plain emoji -> no formatting at all)
    photo_path = welcome_photo_path()
    if photo_path is not None:
        for i, text in enumerate(variants):
            try:
                with photo_path.open('rb') as photo:
                    await bot.send_photo(chat_id=chat_id, photo=photo, caption=text,
                                         parse_mode=ParseMode.HTML if i < 2 else None,
                                         reply_markup=markup)
                return
            except (TelegramError, OSError) as exc:
                logger.warning('WELCOME PHOTO FAILED (variant=%s): %s', i, exc)
    else:
        logger.warning('WELCOME PHOTO NOT FOUND: add welcome.jpg/png to assets/ or configure WELCOME_PHOTO_FILE')
    # 2) fallback: text only, so the user always gets the greeting
    for i, text in enumerate(variants):
        try:
            await bot.send_message(chat_id=chat_id, text=text,
                                   parse_mode=ParseMode.HTML if i < 2 else None,
                                   reply_markup=markup)
            return
        except TelegramError as exc:
            logger.warning('WELCOME TEXT FAILED (variant=%s): %s', i, exc)


async def on_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.message:
        return
    match = re.fullmatch(r'lang:(ru|en|change)', query.data or '')
    if not match:
        await query.answer()
        return
    choice = match.group(1)
    await query.answer()
    chat_id = query.message.chat_id
    if choice == 'change':
        await send_language_picker(query.message)
        return
    # Persist the selection in SQLite: the next /start and server restarts
    # keep the same language until the user explicitly changes it.
    store: Store = context.application.bot_data['store']
    await store.set_user_language(query.from_user.id, choice)
    try:  # remove the picker so the chat stays clean
        await query.message.delete()
    except TelegramError:
        pass
    await send_welcome(context.bot, chat_id, choice)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if update.effective_chat.type != ChatType.PRIVATE:
        await msg.reply_text('Используйте бота в личных сообщениях.')
        return
    store: Store = context.application.bot_data['store']
    if context.args and context.args[0] in ('activate', 'inline_help'):
        # A deep link alone must not reveal the promo-only channel.
        promo_entry = await context.application.bot_data['promo_registry'].get(user.id)
        if promo_entry and promo_entry['source'] == 'promo':
            await msg.reply_text(
                '🔐 Создание офферов прямо в чате\n\n'
                'Для доступа введите /промо shadow_team, подпишитесь на '
                f'{PROMO_CHANNEL} и подтвердите подписку кнопкой.\n\n'
                'После активации в переписке с получателем используйте:\n'
                '@ИмяБота t.me/nft/ViceCream-279721 900 STARS UA\n\n'
                'Поддерживаемые языки: RU, EN, UA, KI, AR.',
                reply_markup=promo_subscription_keyboard(),
            )
            return
    if user.id != get_admin_id(context.application) and await store.is_team_member(user.id):
        await _set_member_menu(context.application, user.id, True)
    if context.args:
        match = LINK_ARG.fullmatch(context.args[0])
        if match:
            action, offer_id = match.groups()
            await store.expire()
            offer = await store.get(offer_id)
            if offer is None:
                await msg.reply_text('Предложение не найдено.')
                return
            if offer.status != 'ACTIVE':
                await msg.reply_text(('Offer status: ' if offer.language == 'EN' else 'Статус предложения: ') + status_label(offer.status, offer.language) + '.')
                return
            if user.id == offer.buyer_id or (offer.seller_id not in (0, user.id)):
                await msg.reply_text('Это предложение недоступно этому аккаунту.')
                return
            intros = {
                'RU': {
                    'view': 'Ознакомьтесь с предложением и подтвердите решение.',
                    'accept': 'Вы действительно хотите принять это предложение?',
                    'decline': 'Вы действительно хотите отклонить это предложение?',
                },
                'EN': {
                    'view': 'Review the offer and confirm your decision.',
                    'accept': 'Are you sure you want to accept this offer?',
                    'decline': 'Are you sure you want to decline this offer?',
                },
                'UA': {
                    'view': 'Перегляньте пропозицію та підтвердьте рішення.',
                    'accept': 'Ви справді хочете прийняти цю пропозицію?',
                    'decline': 'Ви справді хочете відхилити цю пропозицію?',
                },
                'KI': {
                    'view': '请查看报价并确认您的决定。',
                    'accept': '您确定要接受此报价吗？',
                    'decline': '您确定要拒绝此报价吗？',
                },
                'AR': {
                    'view': 'راجع العرض وأكّد قرارك.',
                    'accept': 'هل أنت متأكد من قبول هذا العرض؟',
                    'decline': 'هل أنت متأكد من رفض هذا العرض؟',
                },
            }
            intro = intros.get(offer.language, intros['RU'])[action]
            await msg.reply_text(
                f'🎁 {item_label(offer)}\n💎 {price_label(offer)}\n'
                + (f'⏱ Time remaining: {max(0, (offer.expires_at - time.time()) / 3600):.1f} h.\n\n'
                   if offer.language == 'EN' else
                   f'⏱ До завершения: {max(0, (offer.expires_at - time.time()) / 3600):.1f} ч.\n\n')
                + f'{intro}\n\n'
                + ('By confirming, your Telegram ID will be linked to this offer.' if offer.language == 'EN'
                   else 'При подтверждении ваш Telegram ID привяжется к предложению.'),
                reply_markup=decision_keyboard(offer),
            )
            return
    saved_language = await store.get_user_language(user.id)
    if saved_language:
        await send_welcome(context.bot, msg.chat_id, saved_language)
    else:
        await send_language_picker(msg)


async def offer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store: Store = context.application.bot_data['store']
    if not await can_create_offer(update, context):
        # Leave the original silent rejection for strangers without /offer access.
        row = await context.application.bot_data['promo_registry'].get(update.effective_user.id)
        if row and row['status'] == 'BANNED':
            return
        if row and row['source'] == 'promo':
            await update.effective_message.reply_text(
                'Для доступа к /offer необходима подписка на @tiktokshadowlink. '
                'Проверьте подписку кнопкой ниже.', reply_markup=promo_subscription_keyboard())
        return
    msg = update.effective_message
    if update.effective_chat.type != ChatType.PRIVATE:
        await msg.reply_text('Используйте /offer в личных сообщениях бота.')
        return
    try:
        args = list(context.args or [])
        language = 'RU'  # Offer language defaults to Russian, regardless of /start language.
        if args and args[-1].upper() in SUPPORTED_OFFER_LANGUAGES:
            language = args.pop().upper()
        # GRAM is the display name; keep legacy TON token for existing parsers.
        # The actual storage and parsing implementations are in logic.py/storage.py.
        normalized_args = ['TON' if a.upper() == 'GRAM' else a for a in args]
        url, title, reference, amount, currency = parse_offer_args(normalized_args)
        if currency == 'TON':
            currency = 'GRAM'
    except ValueError as exc:
        await msg.reply_text(f'❌ {exc}\nПримеры:\n/offer t.me/nft/ViceCream-279721 900 STARS\n/offer t.me/nft/ViceCream-279721 2 GRAM\n/offer t.me/nft/ViceCream-279721 900 STARS EN\n/offer t.me/nft/ViceCream-279721 2 GRAM RU\n/offer t.me/nft/ViceCream-279721 900 STARS UA\n/offer t.me/nft/ViceCream-279721 900 STARS KI\n/offer t.me/nft/ViceCream-279721 900 STARS AR')
        return
    store: Store = context.application.bot_data['store']
    settings = context.application.bot_data['settings']
    offer, secret = await store.create(
        buyer_id=update.effective_user.id, item_title=title, gift_url=url,
        amount=amount, currency=currency, duration_hours=24,
        gift_name=reference,
        buyer_username=(update.effective_user.username or ''),
        buyer_first_name=(update.effective_user.first_name or ''),
        language=language,
    )
    # Не публикуем и не отправляем секретный ключ в Telegram.
    # В SQLite хранится только его SHA-256; исходное значение уничтожается.
    del secret
    username = await _bot_username(context)
    preview_text, preview_entities = offer_message_with_entities(offer)
    try:
        try:
            preview = await context.bot.send_message(
                chat_id=update.effective_user.id,
                text=preview_text,
                entities=preview_entities,
                reply_markup=offer_keyboard(offer, username),
                link_preview_options=link_preview(offer),
            )
        except TelegramError as emoji_exc:
            # Do not disable the offer if Telegram rejects Premium emoji rights.
            # Other genuine send failures will still cancel the new offer below.
            if 'custom emoji' not in str(emoji_exc).lower() and 'custom_emoji' not in str(emoji_exc).lower():
                raise
            logger.warning('OFFER PREMIUM PREVIEW REJECTED offer_id=%s reason=%s',
                           offer.id, str(emoji_exc))
            preview = await context.bot.send_message(
                chat_id=update.effective_user.id,
                text=preview_text,
                entities=_without_custom_emoji(preview_entities),
                reply_markup=plain_status_keyboard(offer_keyboard(offer, username)),
                link_preview_options=link_preview(offer),
            )
        actual_custom_ids = sorted({str(entity.custom_emoji_id) for entity in
                                    (preview.entities or ())
                                    if entity.type == MessageEntity.CUSTOM_EMOJI})
        logger.info('OFFER PREMIUM PREVIEW offer_id=%s custom_emoji_ids=%s',
                    offer.id, actual_custom_ids)
    except TelegramError:
        await store.act(offer.id, update.effective_user.id, 'CANCELLED')
        logger.exception('OFFER PREVIEW SEND FAILED offer_id=%s', offer.id)
        await msg.reply_text('❌ Не удалось отобразить оффер. Создание отменено. Проверьте логи.')
        return
    inline_value = f'@{username} {offer.id}'
    await msg.reply_text(
        (f'Offer created: <code>{offer.id}</code>\n' if language == 'EN' else f'Оффер создан: <code>{offer.id}</code>\n')
        + ('Send in the recipient chat:\n' if language == 'EN' else 'Вставьте в чате получателя:\n')
        + f'<code>@{username} {offer.id}</code>',
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            # Opens Telegram's chat picker with @BotName OFFER_ID already filled in.
            # From there choose your second account and tap the inline offer result.
            [InlineKeyboardButton('📨 Send offer' if language == 'EN' else '📨 Отправить оффер',
                                  switch_inline_query=offer.id)],
            [InlineKeyboardButton('📋 Copy ID' if language == 'EN' else '📋 Скопировать ID', copy_text=CopyTextButton(text=offer.id))],
            [InlineKeyboardButton('📋 Copy inline command' if language == 'EN' else '📋 Скопировать Inline-команду', copy_text=CopyTextButton(text=inline_value))],
        ]),
    )
    logger.info('OFFER CREATED offer_id=%s currency=%s amount=%s', offer.id, currency, amount)


async def myoffers_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Team members are allowed to CREATE/SEND offers only.
    # Listing offers is reserved for the main administrator.
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    store: Store = context.application.bot_data['store']
    await store.expire()
    offers = await store.list_buyer(update.effective_user.id)
    if not offers:
        await update.effective_message.reply_text('Нет предложений.')
        return
    await update.effective_message.reply_text('Последние предложения:\n\n' + '\n'.join(
        f'{o.id} — {item_label(o)} — {price_label(o)} — {status_label(o.status)}' for o in offers))


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Only the main administrator can cancel offers via bot commands.
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    if len(context.args) != 1 or not ID_PATTERN.fullmatch(context.args[0]):
        await update.effective_message.reply_text('Формат: /cancel OFFER_ID')
        return
    result, changed = await context.application.bot_data['store'].act(context.args[0], update.effective_user.id, 'CANCELLED')
    if result == 'OK' and changed:
        await update_inline_messages(context.application, changed)
    await update.effective_message.reply_text({
        'OK': '✅ Отменено.', 'NOT_FOUND': 'Не найдено.',
        'FORBIDDEN': '⛔ У вас нет доступа к данной команде',
        'ALREADY_DONE': 'Оффер завершён или истёк.'
    }[result])


async def verify_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context):
        return
    if len(context.args) != 1:
        await update.effective_message.reply_text('Формат: /verify СЕКРЕТНЫЙ_КЛЮЧ')
        return
    offer = await context.application.bot_data['store'].get_by_secret(context.args[0])
    if not offer:
        await update.effective_message.reply_text('❌ Ключ не найден.')
        return
    await update.effective_message.reply_text(
        f'✅ Ключ действителен.\n'
        f'Оффер: {offer.id}\nНазвание: {item_label(offer)}\n'
        f'Сумма: {price_label(offer)}\nСтатус: {status_label(offer.status)}\n'
        f'Получатель: {offer.seller_id or "ещё не подтвердил"}\n\n'
        'Проверка ключа не подтверждает оплату или передачу предмета.'
    )
    # A Telegram command containing a secret remains in the administrator's private chat history.


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context):
        return
    me = await context.bot.get_me()
    emoji_ids = await context.application.bot_data['store'].get_emojis()
    await update.effective_message.reply_text(
        f'@{me.username}\nInline: {bool(me.supports_inline_queries)}\n'
        'Business API: не используется\n'
        f'Premium Emoji: {len(emoji_ids)}/3 импортировано\n'
        'Получатель: привязывается при первом подтверждении'
    )


async def importemoji_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied:
        await msg.reply_text('Перешлите оригинальное сообщение с Premium Emoji и ответьте на него /importemoji.')
        return
    entities = list(replied.entities or []) + list(replied.caption_entities or [])
    values: dict[str, str] = {}
    sequence = ('gift', 'price', 'clock')
    for ent in entities:
        if ent.type != MessageEntity.CUSTOM_EMOJI or not ent.custom_emoji_id:
            continue
        try:
            glyph = replied.parse_entity(ent) if ent in (replied.entities or ()) else replied.parse_caption_entity(ent)
        except (ValueError, AttributeError):
            glyph = ''
        if '🎁' in glyph or '🎀' in glyph:
            role = 'gift'
        elif '💎' in glyph:
            role = 'price'
        elif any(ch in glyph for ch in ('⏱', '⏰', '⌛', '⏳')):
            role = 'clock'
        else:
            role = next((r for r in sequence if r not in values), None)
        if role:
            values[role] = str(ent.custom_emoji_id)
    if not values:
        await msg.reply_text('Telegram не передал custom_emoji_id в пересланном сообщении. Используйте /setemoji роль ID.')
        return
    await context.application.bot_data['store'].save_emojis(values)
    await msg.reply_text(f'✅ Импортированы роли: {", ".join(values)}. Проверьте /status.')


async def setemoji_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context):
        return
    if len(context.args) != 2 or context.args[0] not in ('gift', 'price', 'clock') or not context.args[1].isdigit():
        await update.effective_message.reply_text('Формат: /setemoji gift|price|clock CUSTOM_EMOJI_ID')
        return
    await context.application.bot_data['store'].save_emojis({context.args[0]: context.args[1]})
    await update.effective_message.reply_text('✅ Emoji ID сохранён.')


# ───────────── Isolated admin-only visual test for the proposed sale wording ─────────────
# This demo does not create a real offer, does not confirm payment or delivery,
# and cannot be triggered by recipients or team members.
TEST_DEMO_CB = re.compile(r'^testdemo:(STARS|GRAM):(accept|decline)$')


def test_accepted_text(currency: str) -> str:
    """Test uses the very same editable lines as the real accepted offer."""
    if currency not in ('STARS', 'GRAM'):
        raise ValueError('Test currency must be STARS or GRAM')
    icon = premium('star' if currency == 'STARS' else 'gram')
    return (f'<b>{premium("gift")}Подарок: <u>Snoop Dogg #172,589</u> — '
            f'{escape(ACCEPTED_TITLE_RU)}\n\n'
            f'{escape(ACCEPTED_NOTE_RU)} {icon}</b>')


def test_declined_text(currency: str) -> str:
    if currency not in ('STARS', 'GRAM'):
        raise ValueError('Test currency must be STARS or GRAM')
    icon = premium('star' if currency == 'STARS' else 'gram')
    price = '1 000 stars' if currency == 'STARS' else '2 GRAM'
    return (f'{premium("decline")} Предложение отклонено\n\n'
            f'{premium("gift")} Snoop Dogg #172,589\n'
            f'{icon} Предложенная цена: {price}\n\n'
            'Получатель отказался от предложения.')


def test_preview_keyboard(currency: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton('Отклонить', callback_data=f'testdemo:{currency}:decline'),
        InlineKeyboardButton('Принять', callback_data=f'testdemo:{currency}:accept'),
    ]])


async def testoffer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    currency = (context.args[0] if context.args else 'STARS').upper()
    if currency not in ('STARS', 'GRAM'):
        await update.effective_message.reply_text('Тест: /testoffer STARS или /testoffer GRAM')
        return
    await update.effective_message.reply_text(
        '🧪 Это приватный тест отображения. Он не создаёт сделку и не подтверждает оплату.')
    icon = premium('star' if currency == 'STARS' else 'gram')
    value = '1 000' if currency == 'STARS' else '2'
    text = (f'<b>Предложение на ваш подарок</b>\n'
            f'Snoop Dogg #172,589 <b>за {value}</b> {icon if currency == "STARS" else "GRAM"}\n\n'
            f'Предложение действует <b>ещё 24 часа</b>')
    try:
        await update.effective_message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=test_preview_keyboard(currency),
            link_preview_options=LinkPreviewOptions(is_disabled=True))
    except TelegramError as exc:
        logger.warning('ADMIN TEST PREMIUM FAILED: %s', exc)
        await update.effective_message.reply_text(
            _plain(text), parse_mode=ParseMode.HTML,
            reply_markup=test_preview_keyboard(currency),
            link_preview_options=LinkPreviewOptions(is_disabled=True))


async def on_test_offer_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    # Button can be forwarded or copied. Never let anyone besides the admin use it.
    if query.from_user.id != get_admin_id(context.application) or not query.message or query.message.chat.type != ChatType.PRIVATE:
        await query.answer('Это приватный тест администратора.', show_alert=True)
        return
    match = TEST_DEMO_CB.fullmatch(query.data or '')
    if not match:
        await query.answer('Неизвестный тест.', show_alert=True)
        return
    currency, action = match.groups()
    text = test_accepted_text(currency) if action == 'accept' else test_declined_text(currency)
    markup = None
    if action == 'accept':
        username = (query.from_user.username or '').lstrip('@')
        profile = (f'https://t.me/{username}'
                   if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', username)
                   else f'tg://user?id={get_admin_id(context.application)}')
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton('Передать', url=profile,
                                 icon_custom_emoji_id=STATUS_EMOJI['profile'][0]),
        ]])
    try:
        await query.edit_message_text(text=text, parse_mode=ParseMode.HTML,
                                      reply_markup=markup,
                                      link_preview_options=LinkPreviewOptions(is_disabled=True))
    except TelegramError as exc:
        logger.warning('ADMIN TEST FALLBACK: %s', exc)
        plain_markup = plain_status_keyboard(markup)
        await query.edit_message_text(text=_plain(text), parse_mode=ParseMode.HTML,
                                      reply_markup=plain_markup,
                                      link_preview_options=LinkPreviewOptions(is_disabled=True))
    await query.answer('Тест завершён.')


# ── ВСПЛЫВАЮЩЕЕ ОКНО ПРОДАВЦУ ПОСЛЕ «ПРИНЯТЬ» ──────────────────────────
# Telegram shows the alert to the person who tapped the button, not the entire chat.
# Payment and gift transfer remain unverified until independently confirmed.
OFFER_ACCEPT_ALERT_CONTACT = '@GiftManager_bank'


def acceptance_alert_text(offer: Offer) -> str:
    # price_label formats a stored STARS amount with thousand separators;
    # for GRAM it retains the currency's own display string.
    amount = price_label(offer)
    if offer.currency == 'STARS':
        amount = re.sub(r'\s+звёзд$', ' ⭐️', amount, flags=re.IGNORECASE)
    templates = {
        'RU': ('✅ - Предложение принято.\n'
               'Следующий шаг:\n'
               'Для завершения сделки передайте ваш подарок администратору {contact}\n'
               '⚠️ Проверяйте получателя перед передачей подарка.'),
        'EN': ('✅ Offer accepted.\n'
               'Offer price: {price}\n'
               'You need to give the gift to the manager: {contact}\n\n'
               'Make sure you send the gift there!'),
        'UA': ('✅ Пропозицію прийнято.\n'
               'Ціна: {price}\n'
               'Передавати подарунок потрібно менеджеру: {contact}\n\n'
               'Переконайся, що подарунок відправляєш туди!'),
        'KI': ('✅ 报价已接受。\n'
               '报价：{price}\n'
               '禮物應該交給經理：{contact}\n\n'
               '確保把禮物寄到那裡！。'),
        'AR': ('✅ تم قبول العرض.\n'
               'السعر: {price}\n'
               'يجب تسليم الهدية للمدير: {contact}\n\n'
               'تأكد أنك ترسل الهدية هناك!.'),
    }
    message = templates.get(offer.language, templates['RU']).format(
        price=amount, contact=OFFER_ACCEPT_ALERT_CONTACT)
    # Telegram Bot API has a strict 200-character maximum for alert text.
    assert len(message) <= 200, 'Acceptance popup exceeds Telegram limit'
    return message


def _admin_user_label(user_id: int, username: str = '', first_name: str = '') -> str:
    clean_username = (username or '').lstrip('@')
    label = f'@{escape(clean_username)}' if clean_username else escape(first_name or 'Без username')
    return f'<a href="tg://user?id={int(user_id)}">{label}</a>'


async def notify_admin_offer_accepted(application: Application, offer: Offer,
                                       seller_id: int, seller_username: str = '',
                                       seller_first_name: str = '') -> None:
    """Send acceptance reporting only to the configured administrator."""
    buyer = _admin_user_label(offer.buyer_id, offer.buyer_username,
                              getattr(offer, 'buyer_first_name', '') or '')
    seller = _admin_user_label(seller_id, seller_username, seller_first_name)
    gift_url = (f'\nПодарок: <a href="{escape(offer.gift_url, quote=True)}">ссылка на подарок</a>'
                if offer.gift_url else '\nПодарок: ссылка отсутствует')
    text = (f'✅ <b>Предложение принято</b>\n'
            f'Покупатель: {buyer} · ID <code>{int(offer.buyer_id)}</code>\n'
            f'Продавец: {seller} · ID <code>{int(seller_id)}</code>'
            f'{gift_url}')
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(
        'Написать покупателю', url=buyer_profile_url(offer))]])
    try:
        await application.bot.send_message(
            get_admin_id(application), text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
            link_preview_options=LinkPreviewOptions(is_disabled=True))
    except TelegramError as exc:
        logger.warning('ADMIN ACCEPTANCE REPORT FAILED offer_id=%s error=%s',
                       offer.id, type(exc).__name__)
async def on_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.from_user:
        return
    match = ACTION_CB.fullmatch(query.data or '')
    if not match:
        await query.answer('Некорректная кнопка.', show_alert=True)
        return

    action, offer_id = match.groups()
    store: Store = context.application.bot_data['store']
    desired_status = 'ACCEPTED' if action == 'accept' else 'DECLINED'
    result, _changed_offer = await store.act(offer_id, query.from_user.id, desired_status)
    logger.info('OFFER DECISION offer_id=%s action=%s result=%s inline=%s',
                offer_id, action, result, bool(query.inline_message_id))

    if result not in ('OK', 'ALREADY_DONE'):
        answers = {'NOT_FOUND': 'Не найдено.',
                   'FORBIDDEN': 'Предложение недоступно этому аккаунту.'}
        await query.answer(answers.get(result, 'Не удалось изменить статус.'), show_alert=True)
        return

    # ALREADY_DONE can mean a previous edit failed AFTER committing the status.
    # Allow retry only by the original recipient and only for the SAME decision.
    offer = await store.get(offer_id)
    if not offer or offer.status != desired_status:
        await query.answer('Предложение уже завершено.' if result == 'ALREADY_DONE'
                           else 'Ошибка: статус не сохранился.', show_alert=True)
        logger.warning('OFFER SYNC SKIPPED id=%s desired=%s actual=%s',
                       offer_id, desired_status, offer.status if offer else 'MISSING')
        return
    if result == 'ALREADY_DONE' and int(offer.seller_id or 0) != query.from_user.id:
        await query.answer('Предложение уже завершено.', show_alert=True)
        return

    # Show Telegram's native alert ONLY to the person who accepted the offer.
    # This is not evidence of payment or transfer of the Telegram gift.
    if action == 'accept' and result == 'OK':
        await query.answer(acceptance_alert_text(offer), show_alert=True, cache_time=0)
    else:
        await query.answer('Обновляю сообщение.' if result == 'ALREADY_DONE'
                           else 'Предложение отклонено.')

    # Save callback's inline ID even if the later edit fails; recovery needs it.
    if query.inline_message_id:
        try:
            await store.add_inline_message(offer.id, query.inline_message_id)
        except Exception:
            logger.exception('INLINE ID SAVE FAILED offer_id=%s', offer.id)

    text, keyboard = inline_status_content(offer)
    logger.info('STATUS CONTENT READY offer_id=%s status=%s length=%s',
                offer.id, offer.status, len(text))

    # First edit the exact message where the button was pressed.
    try:
        did_change = await edit_status_message(query.edit_message_text, text=text,
                                               offer=offer, keyboard=keyboard)
        logger.info('DECISION MESSAGE EDIT RESULT offer_id=%s status=%s changed=%s',
                    offer.id, offer.status, did_change)
    except TelegramError as exc:
        logger.error('DECISION MESSAGE UPDATE FAILED offer_id=%s reason=%s', offer.id, exc)
        if query.inline_message_id:
            try:
                did_change = await edit_status_message(context.bot.edit_message_text, text=text,
                                                       offer=offer, keyboard=keyboard,
                                                       inline_message_id=query.inline_message_id)
                logger.info('DECISION DIRECT INLINE EDIT RESULT offer_id=%s changed=%s',
                            offer.id, did_change)
            except TelegramError as retry_exc:
                logger.error('DECISION DIRECT INLINE UPDATE FAILED offer_id=%s reason=%s',
                             offer.id, retry_exc)

    # Inspect tracking, then update all registered copies.  notify_buyer()
    # already performs the normal sync, so avoid editing the same IDs twice.
    try:
        inline_ids = await store.list_inline_messages(offer.id)
        logger.info('OFFER INLINE SYNC TARGETS offer_id=%s count=%s callback_is_inline=%s',
                    offer.id, len(inline_ids), bool(query.inline_message_id))
    except Exception:
        logger.exception('INLINE TARGETS LOOKUP FAILED offer_id=%s', offer.id)

    if result == 'OK':
        await notify_buyer(context.application, offer)
        if action == 'accept':
            await notify_admin_offer_accepted(
                context.application, offer, query.from_user.id,
                query.from_user.username or '', query.from_user.first_name or '')
    else:
        # Retry changes on an already accepted/declined offer, without an alert.
        try:
            await update_inline_messages(context.application, offer)
        except Exception:
            logger.exception('INLINE RESYNC ERROR offer_id=%s', offer.id)


def inline_status_content(offer: Offer, username: str = '') -> tuple[str, InlineKeyboardMarkup | None]:
    """Build the Telegram-only status (acceptance is NOT payment confirmation)."""
    display_name = escape(item_label(offer))
    gift = (f'<a href="{escape(offer.gift_url, quote=True)}">{display_name}</a>'
            if offer.gift_url else display_name)
    price = escape(price_label(offer))
    english = offer.language == 'EN'
    lang = OFFER_LANG.get(offer.language, OFFER_LANG['RU'])
    curr_icon = premium('star' if offer.currency == 'STARS' else 'gram')
    gift_icon = premium('gift')

    if offer.status == 'ACCEPTED':
        # Keep the original two-paragraph presentation: bold message, clickable
        # underlined gift name, and the matching Premium currency emoji.
        number_fmt = re.sub(r'#(\d{4,})\b',
                            lambda match: '#' + f'{int(match.group(1)):,}',
                            display_name)
        gift = (f'<u><a href="{escape(offer.gift_url, quote=True)}">{number_fmt}</a></u>'
                if offer.gift_url else f'<u>{number_fmt}</u>')
        # Escape the editable strings so even punctuation like <, >, & and
        # braces cannot accidentally break Telegram HTML formatting.
        accepted_title, accepted_note = accepted_writing(offer.language)
        title, note = escape(accepted_title), escape(accepted_note)
        text = (f'<b>{gift_icon}{lang["gift"]}: {gift} — {title}\n\n'
                f'{note} {curr_icon}</b>')
        return text, InlineKeyboardMarkup([[
            InlineKeyboardButton(
                lang['transfer'],
                url='tg://send_gift?to=GiftManager_bank',
                icon_custom_emoji_id=STATUS_EMOJI['profile'][0]
            ),
        ]])

    if offer.status == 'DECLINED':
        if offer.currency == 'STARS':
            price = re.sub(r'\bзвёзд\b', 'stars', price, flags=re.IGNORECASE)
        text = (
            f'{premium("decline")} ' + lang['declined']
            + f'\n\n{gift_icon} {gift}\n'
            + f'{curr_icon} ' + lang['price']
            + f'<b>{price}</b>\n\n'
            + lang['rejected']
        )
        return text, None

    if offer.status == 'CANCELLED':
        return {
            'RU': '🚫 Предложение отменено', 'EN': '🚫 Offer cancelled',
            'UA': '🚫 Пропозицію скасовано', 'KI': '🚫 报价已取消',
            'AR': '🚫 تم إلغاء العرض',
        }.get(offer.language, '🚫 Предложение отменено'), None
    if offer.status == 'EXPIRED':
        return {
            'RU': '⌛ Предложение истекло', 'EN': '⌛ Offer expired',
            'UA': '⌛ Термін пропозиції минув', 'KI': '⌛ 报价已过期',
            'AR': '⌛ انتهت صلاحية العرض',
        }.get(offer.language, '⌛ Предложение истекло'), None
    # Legacy state from an old DB: don't claim payment was verified.
    if offer.status == 'TRANSFER_CONFIRMED':
        return (('🎁 Gift transfer recorded; payment not verified.' if english
                 else '🎁 Передача подарка отмечена; оплата не проверена.'), None)
    raise ValueError('Offer is not in a final state')


def plain_status_keyboard(keyboard: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    if not keyboard:
        return None
    converted = []
    for row in keyboard.inline_keyboard:
        buttons = []
        for button in row:
            if button.icon_custom_emoji_id == STATUS_EMOJI['profile'][0] and button.url:
                buttons.append(InlineKeyboardButton(f'👤 {button.text}', url=button.url))
            elif button.icon_custom_emoji_id:
                buttons.append(InlineKeyboardButton(f'🎁 {button.text}', callback_data=button.callback_data))
            else:
                buttons.append(button)
        converted.append(buttons)
    return InlineKeyboardMarkup(converted)


async def edit_status_message(edit, *, text: str, offer: Offer,
                              keyboard: InlineKeyboardMarkup | None, **extra) -> bool:
    """Edit with logging and a neutral plain-text Russian acceptance fallback.

    The fallback is used only after Telegram rejects every formatted option.
    It never represents an accepted offer as a completed sale or paid order.
    """
    variants = [
        (text, keyboard, link_preview(offer), ParseMode.HTML, 'rich'),
        (_plain(text), plain_status_keyboard(keyboard), link_preview(offer),
         ParseMode.HTML, 'no-premium'),
        (_plain(text), plain_status_keyboard(keyboard),
         LinkPreviewOptions(is_disabled=True), ParseMode.HTML, 'no-preview'),
    ]

    if offer.status == 'ACCEPTED' and offer.language == 'RU':
        # This branch isolates Telegram's formatting/keyboard processing from
        # the acceptance state. It runs only if the rich updates are rejected.
        safe_text = ('✅ Предложение принято\n\n'
                     'Согласуйте дальнейшие действия с покупателем.')
        safe_keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton('Профиль покупателя', url=buyer_profile_url(offer))
        ]])
        variants.extend([
            (safe_text, safe_keyboard, LinkPreviewOptions(is_disabled=True),
             None, 'ru-safe-plain-with-button'),
            (safe_text, None, LinkPreviewOptions(is_disabled=True),
             None, 'ru-safe-plain-no-button'),
        ])

    last_error: TelegramError | None = None
    for candidate_text, candidate_keyboard, preview, parse_mode, mode in variants:
        logger.info('STATUS EDIT ATTEMPT offer_id=%s language=%s status=%s mode=%s',
                    offer.id, offer.language, offer.status, mode)
        try:
            await edit(text=candidate_text, parse_mode=parse_mode,
                       reply_markup=candidate_keyboard,
                       link_preview_options=preview, **extra)
            logger.info('STATUS EDIT SUCCESS offer_id=%s language=%s mode=%s',
                        offer.id, offer.language, mode)
            return True
        except TelegramError as exc:
            if 'message is not modified' in str(exc).lower():
                logger.info('STATUS EDIT UNCHANGED offer_id=%s language=%s mode=%s',
                            offer.id, offer.language, mode)
                return False
            last_error = exc
            logger.warning('STATUS EDIT FAILED offer_id=%s language=%s mode=%s reason=%s',
                           offer.id, offer.language, mode, exc)
    assert last_error is not None
    raise last_error


async def update_inline_messages(application: Application, offer: Offer) -> None:
    """Edit original inline messages whose IDs were delivered by Telegram."""
    store: Store = application.bot_data['store']
    inline_ids = await store.list_inline_messages(offer.id)
    if not inline_ids:
        logger.warning('INLINE STATUS SKIPPED offer_id=%s: no inline IDs saved', offer.id)
        return
    if offer.status == 'ACTIVE':
        return
    username = (await application.bot.get_me()).username
    text, keyboard = inline_status_content(offer, username)
    for inline_id in inline_ids:
        try:
            changed = await edit_status_message(application.bot.edit_message_text, text=text,
                                                offer=offer, keyboard=keyboard,
                                                inline_message_id=inline_id)
            logger.info('INLINE STATUS EDIT RESULT offer_id=%s status=%s changed=%s',
                        offer.id, offer.status, changed)
        except TelegramError as exc:
            if 'message is not modified' not in str(exc).lower():
                logger.warning('INLINE UPDATE FAILED offer_id=%s status=%s reason=%s',
                               offer.id, offer.status, exc)


async def notify_buyer(application: Application, offer: Offer) -> None:
    try:
        await update_inline_messages(application, offer)
    except Exception:
        logger.exception('INLINE UPDATE ERROR offer_id=%s', offer.id)
    try:
        await application.bot.send_message(
            offer.buyer_id,
            (f'🔔 Offer {offer.id} — {status_label(offer.status, offer.language)}.\n'
             f'Recipient: {offer.seller_id}\n'
             f'Price: {price_label(offer)}\n'
             'Accepting or declining is not proof of payment.'
             if offer.language == 'EN' else
             f'🔔 Предложение {offer.id} — {status_label(offer.status)}.\n'
             f'Получатель: {offer.seller_id}\n'
             f'Цена: {price_label(offer)}\n'
             'Это согласие/отказ, не подтверждение оплаты.'),
        )
    except TelegramError as exc:
        logger.warning('BUYER NOTIFICATION FAILED offer_id=%s error=%s', offer.id, type(exc).__name__)


def parse_direct_inline_query(text: str) -> tuple[str, str, str, str, str, str] | None:
    """A complete @bot [optional /offer] LINK AMOUNT CURRENCY LANGUAGE query.

    Language is mandatory for direct inline creation. This avoids generating
    partial offers while the user is still typing the currency and language.
    Existing ID-based inline queries continue working unchanged.
    """
    args = (text or '').strip().split()
    if args and args[0].lower() == '/offer':
        args.pop(0)
    if len(args) != 4 or args[-1].upper() not in SUPPORTED_OFFER_LANGUAGES:
        return None
    try:
        url, title, reference, amount, currency = parse_offer_args(args[:3])
    except ValueError:
        return None
    return url, title, reference, amount, currency, args[-1].upper()


async def inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.inline_query
    if not query:
        return
    store: Store = context.application.bot_data['store']
    sender = query.from_user
    raw = (query.query or '').strip()
    # No inline results or subscription buttons for users without offer access.
    if not await has_offer_access(sender.id, context.application, context.bot):
        await query.answer([], is_personal=True, cache_time=0)
        return

    # Keep the original inline-by-ID flow untouched for /offer users.
    if ID_PATTERN.fullmatch(raw):
        await store.expire()
        offer = await store.get(raw)
        if not offer or offer.buyer_id != sender.id or offer.status != 'ACTIVE':
            await query.answer([], is_personal=True, cache_time=0)
            return
    else:
        parsed = parse_direct_inline_query(raw)
        if not parsed:
            await query.answer([], is_personal=True, cache_time=0)
            return
        url, title, reference, amount, currency, language = parsed
        # A fresh membership check is important right before *creating* an
        # offer, even if a recent keyboard query had been cached.
        registry: PromoRegistry = context.application.bot_data['promo_registry']
        record = await registry.get(sender.id)
        if sender.id != get_admin_id(context.application) and record and record['source'] == 'promo':
            if await check_subscription(context.bot, sender.id, force_refresh=True) is not True:
                await query.answer([], is_personal=True, cache_time=0)
                return
        settings = context.application.bot_data['settings']
        offer = await store.get_or_create_inline_offer(
            buyer_id=sender.id, item_title=title, gift_url=url,
            gift_name=reference, amount=amount, currency=currency, language=language,
            duration_hours=24,
            buyer_username=sender.username or '', buyer_first_name=sender.first_name or '',
        )

    await store.save_buyer_profile(
        offer.id, sender.id,
        username=sender.username or '', first_name=sender.first_name or '')
    me = await context.bot.get_me()
    inline_text, inline_entities = offer_message_with_entities(offer)

    def result_for(entities: tuple[MessageEntity, ...], *, plain_buttons: bool = False) -> InlineQueryResultArticle:
        return InlineQueryResultArticle(
            id=offer.id, title=f'🎁 {item_label(offer)}',
            description=(f'{price_label(offer)} · Tap to send with buttons' if offer.language == 'EN'
                         else f'{price_label(offer)} · Нажмите, чтобы отправить с кнопками'),
            input_message_content=InputTextMessageContent(
                message_text=inline_text,
                entities=entities,
                link_preview_options=link_preview(offer),
            ),
            reply_markup=(plain_status_keyboard(offer_keyboard(offer, me.username)) if plain_buttons
                           else offer_keyboard(offer, me.username)),
        )

    try:
        await query.answer([result_for(inline_entities)], is_personal=True, cache_time=0)
    except TelegramError as exc:
        logger.warning('INLINE RESULT REJECTED offer_id=%s reason=%s; trying plain emoji fallback', offer.id, str(exc))
        try:
            await query.answer([result_for(_without_custom_emoji(inline_entities), plain_buttons=True)],
                               is_personal=True, cache_time=0)
        except TelegramError:
            logger.exception('INLINE RESULT FALLBACK FAILED offer_id=%s', offer.id)


async def chosen_inline_result(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Telegram sends inline_message_id only if Inline Feedback is enabled."""
    chosen = update.chosen_inline_result
    if not chosen:
        return
    offer_id = chosen.result_id
    if not ID_PATTERN.fullmatch(offer_id) or not chosen.inline_message_id:
        return
    store: Store = context.application.bot_data['store']
    offer = await store.get(offer_id)
    if not offer or offer.buyer_id != chosen.from_user.id:
        return
    if await store.add_inline_message(offer_id, chosen.inline_message_id):
        logger.info('INLINE MESSAGE LINKED offer_id=%s', offer_id)
        # An offer may have changed status before Telegram delivered feedback.
        if offer.status != 'ACTIVE':
            await update_inline_messages(context.application, offer)


async def expiry_worker(application: Application) -> None:
    store: Store = application.bot_data['store']
    try:
        while True:
            await asyncio.sleep(45)
            await store.expire()
    except asyncio.CancelledError:
        raise



async def _resolve_member(raw: str, store: Store) -> int | None:
    raw = raw.strip()
    if raw.isascii() and raw.isdecimal():
        result = int(raw)
        return result if 0 < result < 10**16 else None
    if re.fullmatch(r'@[A-Za-z][A-Za-z0-9_]{4,31}', raw):
        return await store.find_team_user(raw[1:])
    return None


async def set_scoped_commands(application: Application, commands: list[BotCommand], scope) -> None:
    for lang in ('', 'ru', 'en', 'uk'):
        try:
            await application.bot.set_my_commands(commands, scope=scope, language_code=lang)
        except TelegramError as exc:
            # If a per-user chat is unavailable, stop trying other languages
            # for the same chat and skip this expected Telegram API response.
            if isinstance(scope, BotCommandScopeChat) and 'chat not found' in str(exc).lower():
                break
            logger.warning('COMMAND MENU SETUP FAILED scope=%s lang=%s: %s', scope, lang, exc)


async def _set_member_menu(application: Application, user_id: int, enabled: bool) -> None:
    # UI visibility does not grant permissions; handlers also check admin ID.
    commands = [BotCommand('start', 'Начало работы')]
    if enabled and user_id != get_admin_id(application):
        commands.append(BotCommand('offer', 'Создать предложение'))
    await set_scoped_commands(application, commands, BotCommandScopeChat(chat_id=user_id))


async def promo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # /промо is Cyrillic, so Telegram treats it as text, not a BotCommand.
    # This handler is deliberately absent from every command menu.
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or update.effective_chat.type != ChatType.PRIVATE:
        return
    text = (msg.text or '').strip()
    if text == f'/промо {ADMIN_RESET_PROMO_CODE}':
        # Only the configured admin can revoke all team /offer permissions.
        if user.id != get_admin_id(context.application):
            return
        store: Store = context.application.bot_data['store']
        revoked = 0
        for member in await store.list_team_members():
            member_id = int(member['user_id'])
            if member_id == get_admin_id(context.application):
                continue
            await store.remove_team_member(member_id)
            await _set_member_menu(context.application, member_id, False)
            revoked += 1
        await msg.reply_text(f'✅ Доступ к /offer отозван у всех участников ({revoked}). Администратор сохранил доступ.')
        return
    if text not in (f'/промо {PROMO_CODE}', f'/промо {LEGACY_PROMO_CODE}'):
        return
    registry: PromoRegistry = context.application.bot_data['promo_registry']
    await registry.record(user)
    entry = await registry.get(user.id)
    if entry['status'] == 'BANNED' and user.id != get_admin_id(context.application):
        await msg.reply_text('⛔ Доступ к созданию офферов заблокирован администратором.')
        return
    await msg.reply_text(
        f'🔒 Доступ к команде /offer открывается после подписки на канал {PROMO_CHANNEL}.\n\n'
        '1. Нажмите «ПОДПИСАТЬСЯ».\n'
        '2. После подписки нажмите «ПРОВЕРИТЬ ПОДПИСКУ».\n\n',
        reply_markup=promo_subscription_keyboard(),
    )


async def on_promo_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.from_user:
        return
    registry: PromoRegistry = context.application.bot_data['promo_registry']
    user = query.from_user
    entry = await registry.get(user.id)
    if not entry:
        await query.answer('Сначала введите /промо shadow_team в личном чате с ботом.', show_alert=True)
        return
    if entry['status'] == 'BANNED' and user.id != get_admin_id(context.application):
        await query.answer('⛔ Доступ заблокирован администратором.', show_alert=True)
        return
    subscribed = await check_subscription(context.bot, user.id, force_refresh=True)
    if subscribed is None:
        await query.answer('Не удалось проверить подписку. Проверьте, что бот — администратор канала.', show_alert=True)
        return
    if not subscribed:
        await query.answer('Вы ещё не подписались на канал.', show_alert=True)
        return
    await registry.record(user)
    await registry.set_status(user.id, 'ACTIVE', source='promo')
    store: Store = context.application.bot_data['store']
    if user.id != get_admin_id(context.application):
        if not await store.is_team_member(user.id):
            await store.add_team_member(user.id, user.username or '')
        await _set_member_menu(context.application, user.id, True)
    await query.answer('Подписка подтверждена!')
    if query.message:
        await query.message.reply_text('✅ Подписка подтверждена. Доступ к /offer открыт.')


async def shteamoffer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    if len(context.args) != 1:
        await update.effective_message.reply_text('Формат: /shteamoffer 123456789')
        return
    store: Store = context.application.bot_data['store']
    target_id = await _resolve_member(context.args[0], store)
    if not target_id:
        await update.effective_message.reply_text(
            'Для первой выдачи укажи числовой Telegram ID. '
            '@username разрешается использовать для уже известных участников команды.')
        return
    if target_id == get_admin_id(context.application):
        await update.effective_message.reply_text('Главный администратор уже имеет полный доступ.')
        return
    record = await context.application.bot_data['promo_registry'].get(target_id)
    if record and record['status'] == 'BANNED':
        await update.effective_message.reply_text('Сначала разблокируйте участника через /teamoffers.')
        return
    await store.add_team_member(target_id, context.args[0].lstrip('@'))
    if record:
        await context.application.bot_data['promo_registry'].set_status(target_id, 'ACTIVE', 'manual')
    await _set_member_menu(context.application, target_id, True)
    await update.effective_message.reply_text(f'Доступ к /offer выдан пользователю {target_id}.')


async def unshteamoffer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    if len(context.args) != 1:
        await update.effective_message.reply_text('Формат: /unshteamoffer 123456789')
        return
    store: Store = context.application.bot_data['store']
    target_id = await _resolve_member(context.args[0], store)
    if not target_id or target_id == get_admin_id(context.application):
        await update.effective_message.reply_text('Укажи ID участника команды (кроме главного админа).')
        return
    await store.remove_team_member(target_id)
    await _set_member_menu(context.application, target_id, False)
    await update.effective_message.reply_text(f'Доступ к /offer отозван у {target_id}.')


# Админ-панель промокода: один список -> карточка -> две действия.
# Никаких пользователей, получивших ручные права, и лишних статусов.
PROMO_ADMIN_PAGE_SIZE = 8


def promo_member_keyboard(user_id: int, username: str, banned: bool,
                          page: int = 1) -> InlineKeyboardMarkup:
    clean_username = username.lstrip('@')
    url = (f'https://t.me/{clean_username}'
           if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', clean_username)
           else f'tg://user?id={user_id}')
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('✅ Разбанить пользователя' if banned else '🚫 Забанить пользователя',
                              callback_data=f'promo:unban:{user_id}:{page}' if banned
                              else f'promo:ban:{user_id}:{page}')],
        [InlineKeyboardButton('✉️ Написать пользователю', url=url)],
        [InlineKeyboardButton('⬅️ К списку пользователей', callback_data=f'promo:list:{page}')],
    ])


def promo_user_card(row: dict, page: int) -> tuple[str, InlineKeyboardMarkup]:
    uid = int(row['user_id'])
    username = str(row.get('username') or '')
    visible_username = f'@{escape(username.lstrip("@"))}' if username else 'Отсутствует'
    body = (f'<b>NAME:</b> {escape(row.get("first_name") or "Не указано")}\n'
            f'<b>USERNAME:</b> {visible_username}\n'
            f'<b>ID:</b> <code>{uid}</code>')
    return body, promo_member_keyboard(uid, username, row['status'] == 'BANNED', page)


async def promo_users_list_view(registry: PromoRegistry, page: int = 1) -> tuple[str, InlineKeyboardMarkup | None]:
    members = await registry.list_activated()
    if not members:
        return '👥 Пока нет пользователей, активировавших промокод.', None
    pages = (len(members) + PROMO_ADMIN_PAGE_SIZE - 1) // PROMO_ADMIN_PAGE_SIZE
    page = max(1, min(page, pages))
    slice_start = (page - 1) * PROMO_ADMIN_PAGE_SIZE
    rows = members[slice_start:slice_start + PROMO_ADMIN_PAGE_SIZE]
    buttons = []
    for row in rows:
        name = (row['first_name'] or row['username'] or str(row['user_id']))
        # Telegram limits button label length; truncate without changing saved name.
        label = f'👤 {name[:38]}'
        buttons.append([InlineKeyboardButton(label, callback_data=f'promo:view:{row["user_id"]}:{page}')])
    pagination = []
    if page > 1:
        pagination.append(InlineKeyboardButton('⬅️ Назад', callback_data=f'promo:list:{page-1}'))
    if page < pages:
        pagination.append(InlineKeyboardButton('Вперёд ➡️', callback_data=f'promo:list:{page+1}'))
    if pagination:
        buttons.append(pagination)
    return (f'👥 <b>Пользователи промокода</b>\n'
            f'Всего: <b>{len(members)}</b> · Страница {page}/{pages}\n\n'
            'Выберите пользователя, чтобы посмотреть его имя, @username и ID:'), InlineKeyboardMarkup(buttons)


async def teamoffers_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Existing admin command now shows ONLY people who activated the promo.
    if not await admin_only(update, context) or update.effective_chat.type != ChatType.PRIVATE:
        return
    try:
        page = int(context.args[0]) if context.args else 1
    except ValueError:
        page = 1
    registry: PromoRegistry = context.application.bot_data['promo_registry']
    body, markup = await promo_users_list_view(registry, page)
    await update.effective_message.reply_text(body, parse_mode=ParseMode.HTML, reply_markup=markup)


async def on_promo_admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    if (query.from_user.id != get_admin_id(context.application) or not query.message or
            query.message.chat.type != ChatType.PRIVATE):
        await query.answer('Команда доступна только администратору.', show_alert=True)
        return
    data = query.data or ''
    registry: PromoRegistry = context.application.bot_data['promo_registry']

    list_match = re.fullmatch(r'promo:list:(\d{1,5})', data)
    view_match = re.fullmatch(r'promo:view:(\d{1,16}):(\d{1,5})', data)
    decision_match = re.fullmatch(r'promo:(ban|unban):(\d{1,16})(?::(\d{1,5}))?', data)
    if list_match:
        body, markup = await promo_users_list_view(registry, int(list_match.group(1)))
    elif view_match:
        uid, page = map(int, view_match.groups())
        row = await registry.get(uid)
        if not row or not int(row.get('activated_at') or 0):
            await query.answer('Пользователь не найден в списке промокодов.', show_alert=True)
            return
        body, markup = promo_user_card(row, page)
    elif decision_match:
        action, raw_id, raw_page = decision_match.groups()
        uid, page = int(raw_id), int(raw_page or '1')
        if uid == get_admin_id(context.application):
            await query.answer('Главного администратора нельзя заблокировать.', show_alert=True)
            return
        row = await registry.get(uid)
        if not row or not int(row.get('activated_at') or 0):
            await query.answer('Пользователь не найден в списке промокодов.', show_alert=True)
            return
        store: Store = context.application.bot_data['store']
        if action == 'ban':
            await registry.set_status(uid, 'BANNED')
            await store.remove_team_member(uid)
            await store.ban_offers(uid)
            await _set_member_menu(context.application, uid, False)
            result = 'Пользователь заблокирован.'
        else:
            await registry.set_status(uid, 'PENDING')
            await store.unban_offers(uid)
            # User must recheck subscription to regain offer-creation rights.
            result = 'Блокировка снята. Для доступа нужна проверка подписки.'
        row = await registry.get(uid)
        body, markup = promo_user_card(row, page)
        await query.answer(result, show_alert=True)
    else:
        await query.answer('Некорректная команда.', show_alert=True)
        return
    if not decision_match:
        await query.answer()
    try:
        await query.edit_message_text(body, parse_mode=ParseMode.HTML, reply_markup=markup)
    except TelegramError as exc:
        if 'message is not modified' not in str(exc).lower():
            logger.warning('ADMIN PROMO PANEL EDIT FAILED: %s', exc)


async def post_init(application: Application) -> None:
    store: Store = application.bot_data['store']
    await store.open()
    await application.bot_data['promo_registry'].open()
    application.bot_data['worker'] = asyncio.create_task(expiry_worker(application))
    me = await application.bot.get_me()
    from telegram import BotCommandScopeDefault, BotCommandScopeAllGroupChats
    public_menu = [BotCommand('start', 'Начало работы')]
    for scope in (BotCommandScopeDefault(), BotCommandScopeAllGroupChats(), BotCommandScopeAllPrivateChats()):
        await set_scoped_commands(application, public_menu, scope)
    admin_menu = [
        BotCommand('start', 'Начало работы'),
        BotCommand('offer', 'Создать предложение'),
        BotCommand('offers', 'Создать оффер'),
        BotCommand('myoffers', 'Мои предложения'),
        BotCommand('verify', 'Проверить ключ'),
        BotCommand('cancel', 'Отменить предложение'),
        BotCommand('importemoji', 'Импорт Premium Emoji'),
        BotCommand('setemoji', 'Установить Emoji ID'),
        BotCommand('status', 'Статус бота'),
        BotCommand('shteamoffer', 'Выдать право создавать офферы'),
        BotCommand('unshteamoffer', 'Забрать доступ'),
        BotCommand('teamoffers', 'Пользователи промокода'),
        BotCommand('testoffer', 'Тест текста принятого оффера'),
    ]
    await set_scoped_commands(application, admin_menu, BotCommandScopeChat(chat_id=get_admin_id(application)))
    for member in await store.list_team_members():
        if member['user_id'] != get_admin_id(application):
            await _set_member_menu(application, int(member['user_id']), True)
    logger.info('OFFERS-NOMINI VERSION=20261026')
    logger.info('BOT STARTED @%s | inline=%s | admin=%s | currency=STARS,GRAM,TON | lang=RU,EN,UA,KI,AR',
                me.username, me.supports_inline_queries, get_admin_id(application))


async def post_shutdown(application: Application) -> None:
    task = application.bot_data.get('worker')
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await application.bot_data['store'].close()


async def ignore_unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    return


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error('Telegram error: %s', context.error, exc_info=context.error)


def build_application(settings=None, admin_id: int | None = None) -> Application:
    settings = settings or load_settings()
    application = (ApplicationBuilder().token(settings.bot_token)
                   .post_init(post_init).post_shutdown(post_shutdown).build())
    application.bot_data.update(settings=settings, admin_id=int(admin_id if admin_id is not None else ADMIN_ID),
                                store=Store(settings.data_dir / 'offers_without_miniapp.sqlite3'),
                                promo_registry=PromoRegistry(settings.data_dir / 'promo_users.sqlite3'))
    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('testoffer', testoffer_command))
    application.add_handler(CommandHandler(['offer', 'offers'], offer_command))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & filters.Regex(r'^/промо(?:\s|$)'), promo_command))
    application.add_handler(CommandHandler('shteamoffer', shteamoffer_command))
    application.add_handler(CommandHandler('unshteamoffer', unshteamoffer_command))
    application.add_handler(CommandHandler('teamoffers', teamoffers_command))
    application.add_handler(CommandHandler('myoffers', myoffers_command))
    application.add_handler(CommandHandler('cancel', cancel_command))
    application.add_handler(CommandHandler('verify', verify_command))
    application.add_handler(CommandHandler('status', status_command))
    application.add_handler(CommandHandler('importemoji', importemoji_command))
    application.add_handler(CommandHandler('setemoji', setemoji_command))
    application.add_handler(CommandHandler('help', status_command))
    application.add_handler(CommandHandler('id', status_command))
    application.add_handler(CallbackQueryHandler(on_test_offer_decision, pattern=r'^testdemo:'))
    application.add_handler(CallbackQueryHandler(on_decision, pattern=r'^dec:'))
    application.add_handler(CallbackQueryHandler(on_promo_check, pattern=r'^promo:check$'))
    application.add_handler(CallbackQueryHandler(on_promo_admin_action, pattern=r'^promo:(?:ban|unban|list|view):'))
    application.add_handler(CallbackQueryHandler(on_language, pattern=r'^lang:'))
    application.add_handler(InlineQueryHandler(inline_query))
    application.add_handler(ChosenInlineResultHandler(chosen_inline_result))
    application.add_handler(MessageHandler(filters.COMMAND, ignore_unknown_command))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    application = build_application()
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()