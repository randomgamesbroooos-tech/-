# -*- coding: utf-8 -*-
"""
Бот для одной группы (лудка): слоты 🎰, ячейки с призами, кейс, вывод,
заявки админу, бесплатный мишка, автопост, поддержка, чистка чата, админ-панель.

ВАЖНО по правилам игры:
  * Баланс пополняется ТОЛЬКО бесплатно (кейс, выигрыши, продажа призов).
    Подарками, Stars и платными сообщениями баланс пополнить нельзя.
  * Донаты («поддержка») ничего не дают в игре: ни баланса, ни прокрутов, ни шансов.
  * Результат слота определяет Telegram, бот на него не влияет.
  * Ячейки раскладываются случайно в точном соотношении из админки.

Переменные окружения: BOT_TOKEN, ADMIN_ID, DB_PATH (необязательно, лучше /data/bot.db).
"""
import asyncio
import html
import json
import logging
import os
import random
import re
import sqlite3
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyParameters,
)

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
DB_PATH = os.environ.get("DB_PATH", "bot.db")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ludka")

RNG = random.SystemRandom()
BOT_USERNAME = ""
VERSION = "v3 · 12.12"


# ----------------------------------------------------------------------------
# Шрифт (Unicode, работает только для латиницы и цифр)
# ----------------------------------------------------------------------------
def fancy(s: str) -> str:
    out = []
    for ch in s:
        if "A" <= ch <= "Z":
            out.append(chr(0x1D5D4 + ord(ch) - 65))
        elif "a" <= ch <= "z":
            out.append(chr(0x1D5EE + ord(ch) - 97))
        elif "0" <= ch <= "9":
            out.append(chr(0x1D7EC + ord(ch) - 48))
        else:
            out.append(ch)
    return "".join(out)


def esc(s) -> str:
    return html.escape(str(s or ""))


def mention(uid: int, name: str) -> str:
    return f'<a href="tg://user?id={uid}">{esc(name)}</a>'


# ----------------------------------------------------------------------------
# База данных
# ----------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT, username TEXT, balance INTEGER DEFAULT 0,
  spins INTEGER DEFAULT 0, wins INTEGER DEFAULT 0, banned INTEGER DEFAULT 0,
  last_case INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS games(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, combo TEXT, cells TEXT,
  state TEXT DEFAULT 'new', picked INTEGER, prize TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, username TEXT,
  kind TEXT, item TEXT, amount INTEGER DEFAULT 0, urgent INTEGER DEFAULT 0,
  status TEXT DEFAULT 'new', note TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS texts(k TEXT PRIMARY KEY, body TEXT, photo TEXT);
CREATE TABLE IF NOT EXISTS recent(user_id INTEGER PRIMARY KEY, name TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS donations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, amount INTEGER, ts INTEGER);
"""


class DB:
    def __init__(self, path):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.c = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(SCHEMA)

    def q(self, sql, *a):
        return self.c.execute(sql, a)

    def one(self, sql, *a):
        return self.c.execute(sql, a).fetchone()

    def all(self, sql, *a):
        return self.c.execute(sql, a).fetchall()


db = DB(DB_PATH)
for _col in ("pub_chat INTEGER", "pub_msg INTEGER"):
    try:
        db.q("ALTER TABLE requests ADD COLUMN " + _col)
    except sqlite3.OperationalError:
        pass

DEFAULTS = {
    "spin_cost": "1",
    "case_min": "2",
    "case_max": "5",
    "case_hours": "24",
    "withdraw": "15,25,50,100",
    "prices": json.dumps({"bear": 15, "heart": 15, "rose": 25, "rocket": 50, "cake": 50, "ring": 100, "trophy": 100}),
    "stars_prize": "15",
    "board_777": json.dumps({"empty": 10, "bear": 10, "heart": 5, "rose": 2, "rocket": 1, "stars": 2}),
    "board_bar": json.dumps({"empty": 5, "bear": 5}),
    "board_lemon": json.dumps({"empty": 10, "bear": 5}),
    "cleanup_on": "1",
    "notify_reject": "1",
    "autopost_on": "1",
    "autopost_min": "20",
    "autopost_last": "0",
    "bear_on": "1",
    "bear_min": "70",
    "bear_max": "90",
    "bear_count": "0",
    "bear_threshold": "0",
    "bear_floor": "0",
    "bear_caption": "Бесплатный мишка от @ugxed 🧸",
    "gift_caption": "Приз от лудки 🎁",
    "donate_on": "1",
    "donate_hours": "6",
    "donate_last": "0",
    "donate_tiers": "10,50,100,250",
    "donate_gifts": "100=bear,250=rocket",
    "group_id": "0",
    "reply_every": "5",
    "idle_on": "1",
    "idle_min": "2",
    "cell_colors": "1",
    "cell_icons": "{}",
    "win_extra_on": "0",
    "event_secs": "180",
    "event_remind": "60",
    "event_marks": "60,30",
    "event_state": "",
    "wd_tiers": "15=bear;25=rose;50=rocket,cake;100=ring,trophy",
    "wd_group": "0",
    "sub_chat": "",
    "sub_link": "",
}


class Settings:
    def __init__(self, database):
        self.db = database
        self.cache = {r["k"]: r["v"] for r in database.all("SELECT k,v FROM settings")}

    def get(self, k):
        return self.cache.get(k, DEFAULTS.get(k, ""))

    def set(self, k, v):
        v = str(v)
        self.cache[k] = v
        self.db.q(
            "INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, v
        )

    def int(self, k, default=0):
        try:
            return int(float(self.get(k)))
        except (TypeError, ValueError):
            return default

    def json(self, k):
        try:
            return json.loads(self.get(k))
        except (TypeError, ValueError):
            return json.loads(DEFAULTS[k])


S = Settings(db)


def gid() -> int:
    return S.int("group_id")


# ----------------------------------------------------------------------------
# Слот: расшифровка значения 1..64
# ----------------------------------------------------------------------------
BAR, GRAPE, LEMON, SEVEN = 0, 1, 2, 3


def decode(v: int):
    n = v - 1
    return (n & 3, (n >> 2) & 3, (n >> 4) & 3)


def classify(v: int) -> str:
    if v == 64:
        return "777"
    if v == 1:
        return "bar"
    if v == 43:
        return "lemon"
    reels = decode(v)
    if reels.count(SEVEN) == 2:
        return "almost7"
    if reels.count(BAR) == 2:
        return "almostbar"
    return "lose"


# ----------------------------------------------------------------------------
# Призы и ячейки
# ----------------------------------------------------------------------------
PRIZE_EMOJI = {"empty": "❌", "stars": "⭐", "bear": "🧸", "heart": "💝", "rose": "🌹", "rocket": "🚀",
               "cake": "🎂", "ring": "💍", "trophy": "🏆", "nft": "🖼"}
PRIZE_NAME = {"bear": "мишка", "heart": "сердечко", "rose": "роза", "rocket": "ракета",
              "cake": "торт", "ring": "колечко", "trophy": "кубок", "nft": "NFT"}
GIFT_EMOJI = {"bear": ["🧸"], "heart": ["💝", "❤️"], "rose": ["🌹"], "rocket": ["🚀"],
              "cake": ["🎂"], "ring": ["💍"], "trophy": ["🏆"]}
GIFT_COST = {"bear": 15, "heart": 15, "rose": 25, "rocket": 50, "cake": 50, "ring": 100, "trophy": 100}
GIFT_KINDS = ("gift", "free_bear", "event", "wd")
IDLE = {"last": 0.0, "sent": True}
SPIN_N = {}
SUB_CACHE = {}
WARN_TS = {}
EV = {}


def prize_label(p):
    return f"{PRIZE_EMOJI.get(p, chr(127873))} {PRIZE_NAME.get(p, p)}"


def fmt_secs(n):
    n = max(int(n), 0)
    if n >= 60:
        return f"{n // 60} мин" + (f" {n % 60} сек" if n % 60 else "")
    return f"{n} сек"


def make_board(combo: str):
    comp = S.json("board_" + combo)
    cells = []
    for k, n in comp.items():
        if k in PRIZE_EMOJI:
            cells += [k] * int(n)
    RNG.shuffle(cells)
    return cells


def cell_btn(text, data, style=None, icon=None):
    kw = {"text": text, "callback_data": data}
    if style and S.get("cell_colors") == "1":
        kw["style"] = style
    if icon:
        kw["icon_custom_emoji_id"] = icon
        kw["text"] = "·"
    return InlineKeyboardButton(**kw)


def board_kb(game_id, cells, picked=None, extra=None):
    icons = S.json("cell_icons")
    rows, row = [], []
    for i, c in enumerate(cells):
        if picked is None:
            btn = cell_btn("⬛", f"c:{game_id}:{i}")
        else:
            style = "primary" if i == picked else ("danger" if c == "empty" else "success")
            btn = cell_btn(PRIZE_EMOJI.get(c, "❌"), "noop", style, icons.get(c))
        row.append(btn)
        if len(row) == 5:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    if extra:
        rows.append(extra)
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ----------------------------------------------------------------------------
# Тексты (редактируются в админке, к любому можно прикрепить фото)
# ----------------------------------------------------------------------------
TEXTS = {
    "win777": ("Выиграл 777", "{name} Попал! 🎉\nПоздравляем! 🥳\n👇 Выбери ячейку"),
    "winbar": ("Выиграл BAR BAR BAR", "{name} Попал! 🎉\nПоздравляем! 🥳\n👇 Выбери ячейку"),
    "winlemon": ("Выиграл три лимона", "{name} Попал! 🎉\nПоздравляем! 🥳\n👇 Выбери ячейку"),
    "win_extra": ("Второе сообщение при выигрыше (по желанию)", "Поздравляю!!! 🥳\nНапиши админу, чтобы забрать приз!!!"),
    "almost7": ("Две семёрки", "{name}, почти... 7️⃣7️⃣ Крути ещё!"),
    "almostbar": ("Два BAR", "{name}, почти... " + fancy("BAR BAR") + " Крути ещё!"),
    "lose": ("Не попал", "{name} не попал! В следующий раз повезёт."),
    "nobalance": ("Не хватает ⭐ на прокрут", "⚠️ {name}, недостаточно ⭐. Баланс: {balance} ⭐\nНапиши «кейс», чтобы получить бесплатные ⭐."),
    "cell_empty": ("Пустая ячейка", "😔 {name}, пусто. Не повезло — крути ещё!"),
    "cell_stars": ("Ячейка со звёздами", "⭐ {name}, +{amount} ⭐ на баланс!\nБаланс: {balance} ⭐"),
    "cell_gift": ("Ячейка с подарком", "🎁 {name}, тебе выпало {prize}!\nПродать за {price} ⭐ на баланс или вывести?"),
    "sold": ("Подарок продан", "💰 {name}, продано! +{price} ⭐\nБаланс: {balance} ⭐"),
    "gift_req_sent": ("Заявка на подарок отправлена", "📤 {name}, заявка на {prize} отправлена. Ожидай."),
    "case_ok": ("Кейс открыт", "🎁 Кейс открыт! {name} +{amount} ⭐\nБаланс: {balance} ⭐"),
    "case_wait": ("Кейс уже открыт", "⏳ {name}, кейс уже открыт. Следующий через {left}."),
    "balance": ("Баланс", "💰 {name}, твой баланс: {balance} ⭐"),
    "withdraw_pick": ("Выбор суммы вывода", "💸 {name}, выбери сумму вывода.\nБаланс: {balance} ⭐"),
    "withdraw_low": ("Мало для вывода", "{name}, для вывода нужно минимум {min} ⭐. Баланс: {balance} ⭐"),
    "request_sent": ("Заявка на вывод отправлена", "✅ {name}, заявка на вывод {gift} ({amount} ⭐) отправлена. Следи за группой выводов."),
    "withdraw_gift_pick": ("Выбор подарка для вывода", "🎁 {name}, выбери подарок за {amount} ⭐:"),
    "need_sub": ("Нужна подписка", "📢 {name}, чтобы продолжить, подпишись на канал и нажми «Проверить»."),
    "idle": ("Тишина в чате (гифка/фото)", "😴 Что-то тихо... Крути 🎰 и выбивай " + fancy("777") + "!"),
    "event_start": ("Ивент: объявление", "🏁 " + fancy("EVENT") + "!\n🎁 Приз: {prize}\nПиши и крути что угодно, каждое сообщение перебивает предыдущее. Если за {time} никто не перебьёт, приз твой!"),
    "event_remind": ("Ивент: напоминание (пока никто не участвует)", "⏳ Ивент идёт! Приз: {prize}\nПиши в чат: кто продержится {time} без перебива, забирает подарок!"),
    "event_status": ("Ивент: статус", "👑 Держит: {holder}\n⏱ Осталось: {left}\n🎁 Приз: {prize}"),
    "event_mark": ("Ивент: напоминание на отметке", "⏰ Осталось {left}! {holder} держит приз {prize}. Перебей его!"),
    "event_win": ("Ивент: победитель", "🏆 Ивент завершён! Победитель: {name}\n🎁 Приз: {prize}"),
    "paid_done": ("Приз выдан", "✅ {name}, твой приз выдан!"),
    "rejected": ("Заявка отклонена", "❌ {name}, заявка отклонена."),
    "autopost": (
        "Автопост (каждые N минут)",
        "🎁 Забери свой приз!\nКрути 🎰 — выбивай " + fancy("777") + ", " + fancy("BAR BAR BAR") + " или три 🍋, открывай ячейки и забирай подарки.\nБесплатные ⭐ — слово «кейс» раз в сутки.",
    ),
    "bear_win": ("Бесплатный мишка выдан", "🧸 Бесплатный мишка от @ugxed уходит {name}! Поздравляем!"),
    "need_start": ("Нужно нажать /start", "{name}, нажми /start в боте {bot}, чтобы получить подарок."),
    "donate": (
        "Рассылка поддержки",
        "💛 Поддержи бота!\nЭто добровольно и в игре ничего не даёт.\nЗвёзды идут на баланс бота для подарков.\n{tiers}",
    ),
    "thanks": ("Спасибо за донат", "💛 Спасибо, {name}! Это очень помогает боту."),
    "no_member": ("Не участник группы", "Бот работает только для участников группы."),
    "start": (
        "Приветствие в личке (/start)",
        "⚫ " + fancy("KP | GAMES") + "\n\nКоманды:\n• кейс — бесплатные ⭐ раз в сутки\n• баланс — твой баланс\n• вывести — вывод призов и ⭐\n\nБот сделан на заказ для лудки.",
    ),
}

TEXT_HINT = (
    "Можно использовать: {name} {balance} {amount} {prize} {price} {left} {min} {bot} {tiers} {gift} {time} {holder}.\n"
    "Фото или гифка с подписью: текст отправится вместе с ними. Анимированные эмодзи работают, если у тебя Premium."
)


def get_text(k):
    r = db.one("SELECT body,photo FROM texts WHERE k=?", k)
    body = r["body"] if r and r["body"] else TEXTS[k][1]
    photo = r["photo"] if r else None
    return body, photo


def fmt(t: str, **kw) -> str:
    for a, b in kw.items():
        t = t.replace("{" + a + "}", str(b))
    return t


def body_of(k, **kw) -> str:
    return fmt(get_text(k)[0], **kw)


# ----------------------------------------------------------------------------
# Бот и отправка сообщений
# ----------------------------------------------------------------------------
bot = Bot(
    BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
)
dp = Dispatcher()
r = Router()
dp.include_router(r)

PENDING = {}  # админ: что сейчас ждём от него
DRAFT = {}  # черновик рассылки
BAR_BUSY = {"flag": False}
WARNED = {"delete": False}


def bump():
    """Считает каждое сообщение группы (включая сообщения бота) для бесплатного мишки."""
    n = S.int("bear_count") + 1
    S.set("bear_count", n)
    th = S.int("bear_threshold")
    if th <= 0:
        th = new_threshold()
        S.set("bear_threshold", th)
    if S.get("bear_on") == "1" and n >= th:
        S.set("bear_count", 0)
        S.set("bear_threshold", new_threshold())
        asyncio.create_task(give_free_bear())


def new_threshold() -> int:
    lo, hi = S.int("bear_min", 60), S.int("bear_max", 70)
    if hi < lo:
        lo, hi = hi, lo
    return RNG.randint(max(lo, 1), max(hi, 1))


def media_of(msg):
    if getattr(msg, "photo", None):
        return "p:" + msg.photo[-1].file_id
    if getattr(msg, "animation", None):
        return "a:" + msg.animation.file_id
    if getattr(msg, "video", None):
        return "v:" + msg.video.file_id
    return None


def split_media(m):
    if not m:
        return None, None
    if len(m) > 2 and m[1] == ":" and m[0] in "pav":
        return m[0], m[2:]
    return "p", m


def strip_tg_emoji(t):
    return re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", t, flags=re.S)


async def send_rich(chat_id, body, media=None, markup=None, reply_to=None):
    rp = ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None
    kind, fid = split_media(media)

    async def go(text):
        if kind == "p":
            return await bot.send_photo(chat_id, fid, caption=text[:1024], reply_markup=markup, reply_parameters=rp)
        if kind == "a":
            return await bot.send_animation(chat_id, fid, caption=text[:1024], reply_markup=markup, reply_parameters=rp)
        if kind == "v":
            return await bot.send_video(chat_id, fid, caption=text[:1024], reply_markup=markup, reply_parameters=rp)
        return await bot.send_message(chat_id, text, reply_markup=markup, reply_parameters=rp)

    try:
        return await go(body)
    except Exception as e:
        if "<tg-emoji" in body:
            try:
                return await go(strip_tg_emoji(body))
            except Exception as e2:
                e = e2
        log.warning("send_rich -> %s: %s", chat_id, e)
        return None


async def send_text(chat_id, key, reply_to=None, markup=None, **kw):
    body, media = get_text(key)
    return await send_rich(chat_id, fmt(body, **kw), media, markup, reply_to)


async def edit_msg(m, text, kb=None):
    try:
        if m.photo or getattr(m, "animation", None) or getattr(m, "video", None):
            await m.edit_caption(caption=text[:1024], reply_markup=kb)
        else:
            await m.edit_text(text, reply_markup=kb)
    except Exception as e:
        log.warning("edit_msg: %s", e)


# ----------------------------------------------------------------------------
# Обязательная подписка
# ----------------------------------------------------------------------------
async def sub_ok(uid) -> bool:
    chat = S.get("sub_chat")
    if not chat or uid == ADMIN_ID:
        return True
    t = SUB_CACHE.get(uid)
    if t and time.time() - t < 60:
        return True
    try:
        target = int(chat) if chat.lstrip("-").isdigit() else chat
        m = await bot.get_chat_member(target, uid)
        ok = m.status in ("member", "administrator", "creator", "restricted")
    except Exception as e:
        log.warning("sub_ok: %s", e)  # проверить не можем (бот не админ там), не блокируем
        return True
    if ok:
        SUB_CACHE[uid] = time.time()
    return ok


def sub_kb():
    rows = []
    link = S.get("sub_link")
    if link:
        rows.append([InlineKeyboardButton(text="📢 Подписаться", url=link)])
    rows.append([InlineKeyboardButton(text="✅ Проверить", callback_data="sub:chk")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def warn_sub(chat_id, u, reply_to=None, force=False):
    if not force and time.time() - WARN_TS.get(("sub", u.id), 0) < 60:
        return
    WARN_TS[("sub", u.id)] = time.time()
    await send_text(chat_id, "need_sub", reply_to=reply_to, markup=sub_kb(), name=mention(u.id, u.full_name))


@r.callback_query(F.data == "sub:chk")
async def cb_sub_check(cb: CallbackQuery):
    SUB_CACHE.pop(cb.from_user.id, None)
    if await sub_ok(cb.from_user.id):
        return await cb.answer("Подписка есть ✅ Повтори действие.", show_alert=True)
    await cb.answer("Подписки пока нет. Подпишись и нажми «Проверить».", show_alert=True)


def ensure_user(u):
    db.q(
        "INSERT OR IGNORE INTO users(id,name,username,created) VALUES(?,?,?,?)",
        u.id, u.full_name, u.username or "", int(time.time()),
    )
    db.q("UPDATE users SET name=?, username=? WHERE id=?", u.full_name, u.username or "", u.id)


def balance_of(uid) -> int:
    row = db.one("SELECT balance FROM users WHERE id=?", uid)
    return row["balance"] if row else 0


def is_banned(uid) -> bool:
    row = db.one("SELECT banned FROM users WHERE id=?", uid)
    return bool(row and row["banned"])


async def is_member(uid) -> bool:
    g = gid()
    if not g:
        return False
    try:
        m = await bot.get_chat_member(g, uid)
        return m.status in ("member", "administrator", "creator", "restricted")
    except Exception:
        return False


_admins = {"ts": 0, "ids": set()}


async def chat_admin_ids():
    if time.time() - _admins["ts"] > 300:
        try:
            lst = await bot.get_chat_administrators(gid())
            _admins["ids"] = {m.user.id for m in lst}
        except Exception as e:
            log.warning("admins: %s", e)
        _admins["ts"] = time.time()
    return _admins["ids"]


# ----------------------------------------------------------------------------
# Подарки от бота
# ----------------------------------------------------------------------------
_gifts = {"ts": 0, "items": []}


async def find_gift(kind):
    manual = S.get("gift_" + kind)
    if manual:
        return manual
    if time.time() - _gifts["ts"] > 600 or not _gifts["items"]:
        res = await bot.get_available_gifts()
        _gifts["items"] = list(res.gifts)
        _gifts["ts"] = time.time()
    cands = [g for g in _gifts["items"] if g.sticker and g.sticker.emoji in GIFT_EMOJI[kind]]
    if not cands:
        raise RuntimeError(f"gift '{kind}' not found in available gifts")
    return min(cands, key=lambda g: g.star_count).id


async def send_prize_gift(uid, kind, caption):
    if kind not in GIFT_EMOJI:
        raise RuntimeError("этот приз бот отправить не может, отправь вручную")
    gift_id = await find_gift(kind)
    await bot.send_gift(gift_id=gift_id, user_id=uid, text=caption[:128])


async def stars_enough(kind) -> bool:
    try:
        b = await bot.get_my_star_balance()
        return b.amount >= GIFT_COST.get(kind, 15) + S.int("bear_floor")
    except Exception:
        return True  # не смогли узнать — пробуем отправить


# ----------------------------------------------------------------------------
# Заявки
# ----------------------------------------------------------------------------
def new_request(uid, name, username, kind, item, amount=0, urgent=0, note=""):
    cur = db.q(
        "INSERT INTO requests(user_id,name,username,kind,item,amount,urgent,status,note,created)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        uid, name, username or "", kind, item, amount, urgent, "new", note, int(time.time()),
    )
    return cur.lastrowid


def get_req(rid):
    return db.one("SELECT * FROM requests WHERE id=?", rid)


STATUS = {
    "new": "🆕 Новая",
    "approved": "👍 Одобрена — выбери, как выдать",
    "self": "🖐 Выдаёшь сам — нажми «Выдано», когда отправишь",
    "done": "✅ Выдано",
    "rejected": "❌ Отклонена (приз сгорел)",
}


PUB_STATUS = {
    "new": "⏳ ожидает",
    "approved": "👍 одобрено, готовим выдачу",
    "self": "👍 одобрено, готовим выдачу",
    "done": "✅ выдано",
    "rejected": "❌ отклонено",
}


def req_what(rq):
    if rq["kind"] == "stars":
        return f"⭐ {rq['amount']} звёзд"
    what = prize_label(rq["item"])
    if rq["kind"] == "wd" and rq["amount"]:
        what += f" ({rq['amount']} ⭐)"
    if rq["kind"] == "free_bear":
        what += " (бесплатный мишка)"
    if rq["kind"] == "event":
        what += " (приз ивента)"
    return what


def pub_text(rq):
    return (
        f"💸 Вывод #{rq['id']}\n"
        f"👤 {rq['name']}\n"
        f"🎁 {req_what(rq)}\n"
        f"Статус: {PUB_STATUS.get(rq['status'], rq['status'])}"
    )


async def post_public(rid):
    g = S.int("wd_group")
    if not g:
        return
    rq = get_req(rid)
    try:
        m = await bot.send_message(g, pub_text(rq))
        db.q("UPDATE requests SET pub_chat=?, pub_msg=? WHERE id=?", g, m.message_id, rid)
    except Exception as e:
        log.warning("post_public: %s", e)


async def update_public(rid):
    rq = get_req(rid)
    if not rq or not rq["pub_msg"]:
        return
    try:
        await bot.edit_message_text(pub_text(rq), chat_id=rq["pub_chat"], message_id=rq["pub_msg"])
    except Exception as e:
        log.info("update_public: %s", e)


def req_text(rq):
    head = "🔴 <b>СРОЧНАЯ заявка</b>" if rq["urgent"] else "🎰 <b>Заявка на вывод</b>"
    uname = f" @{esc(rq['username'])}" if rq["username"] else ""
    note = f"\nℹ️ {esc(rq['note'])}" if rq["note"] else ""
    when = time.strftime("%d.%m %H:%M", time.localtime(rq["created"]))
    return (
        f"{head} #{rq['id']}\n"
        f"Игрок: {mention(rq['user_id'], rq['name'])}{uname} (id {rq['user_id']})\n"
        f"Приз: {req_what(rq)}\nВремя: {when}{note}\nСтатус: {STATUS.get(rq['status'], rq['status'])}"
    )


def req_kb(rq):
    rid, st = rq["id"], rq["status"]
    B = InlineKeyboardButton
    if st == "new":
        return InlineKeyboardMarkup(inline_keyboard=[[
            B(text="✅ Одобрить", callback_data=f"r:ok:{rid}"),
            B(text="❌ Отклонить", callback_data=f"r:rej:{rid}"),
        ]])
    if st == "approved":
        row = []
        if rq["kind"] in GIFT_KINDS and rq["item"] in GIFT_EMOJI:
            row.append(B(text="🤖 Бот отправит", callback_data=f"r:bot:{rid}"))
        row.append(B(text="🖐 Отправлю сам", callback_data=f"r:self:{rid}"))
        return InlineKeyboardMarkup(inline_keyboard=[row, [B(text="❌ Отклонить", callback_data=f"r:rej:{rid}")]])
    if st == "self":
        return InlineKeyboardMarkup(inline_keyboard=[[
            B(text="✅ Выдано", callback_data=f"r:done:{rid}"),
            B(text="❌ Отклонить", callback_data=f"r:rej:{rid}"),
        ]])
    return None


async def send_card(rid, with_kb=True):
    rq = get_req(rid)
    try:
        await bot.send_message(ADMIN_ID, req_text(rq), reply_markup=req_kb(rq) if with_kb else None)
    except Exception as e:
        log.error("send_card: %s", e)


async def notify_user(uid, key, **kw):
    """Пишем игроку в личку; если не вышло, отвечаем в группе."""
    m = await send_text(uid, key, **kw)
    if m is None and gid():
        await send_text(gid(), key, **kw)


async def finish(rid, auto=False):
    rq = get_req(rid)
    db.q("UPDATE requests SET status='done' WHERE id=?", rid)
    name = mention(rq["user_id"], rq["name"])
    if rq["kind"] == "free_bear":
        if gid():
            await send_text(gid(), "bear_win", name=name)
    elif rq["kind"] != "event":
        await notify_user(rq["user_id"], "paid_done", name=name)
    await update_public(rid)
    if auto:
        await send_card(rid, with_kb=False)


@r.callback_query(F.data.startswith("r:"))
async def cb_request(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer("Только для админа", show_alert=True)
    _, act, rid = cb.data.split(":")
    rid = int(rid)
    rq = get_req(rid)
    if not rq:
        return await cb.answer("Заявка не найдена", show_alert=True)
    if rq["status"] in ("done", "rejected"):
        return await cb.answer("Уже обработана")
    st = rq["status"]
    if act == "ok" and st == "new":
        db.q("UPDATE requests SET status='approved' WHERE id=?", rid)
    elif act == "self" and st in ("new", "approved"):
        db.q("UPDATE requests SET status='self' WHERE id=?", rid)
    elif act == "bot" and rq["kind"] in GIFT_KINDS and st in ("new", "approved"):
        cap = S.get("bear_caption") if rq["kind"] == "free_bear" else S.get("gift_caption")
        try:
            await send_prize_gift(rq["user_id"], rq["item"], cap)
        except Exception as e:
            await cb.answer(f"Не отправилось: {str(e)[:150]}", show_alert=True)
            return
        await cb.answer("Подарок отправлен ✅")
        await finish(rid)
        rq = get_req(rid)
        await cb.message.edit_text(req_text(rq), reply_markup=None)
        return
    elif act == "done" and st == "self":
        await finish(rid)
        rq = get_req(rid)
        await cb.message.edit_text(req_text(rq), reply_markup=None)
        return await cb.answer("Готово")
    elif act == "rej":
        db.q("UPDATE requests SET status='rejected' WHERE id=?", rid)
        if S.get("notify_reject") == "1" and rq["kind"] not in ("free_bear", "event"):
            await notify_user(rq["user_id"], "rejected", name=mention(rq["user_id"], rq["name"]))
    await update_public(rid)
    rq = get_req(rid)
    await cb.message.edit_text(req_text(rq), reply_markup=req_kb(rq))
    await cb.answer()


# ----------------------------------------------------------------------------
# Бесплатный мишка
# ----------------------------------------------------------------------------
async def give_free_bear():
    try:
        pool = db.all("SELECT * FROM recent ORDER BY ts DESC LIMIT 50")
        if not pool:
            return
        w = RNG.choice(pool)
        uid, name = w["user_id"], w["name"]
        urow = db.one("SELECT username FROM users WHERE id=?", uid)
        uname = urow["username"] if urow else ""
        if not await stars_enough("bear"):
            rid = new_request(uid, name, uname, "free_bear", "bear", urgent=1,
                              note="Не хватает Stars у бота. Пополни баланс и нажми «Бот отправит».")
            await send_card(rid)
            return
        rid = new_request(uid, name, uname, "free_bear", "bear", urgent=1)
        try:
            await send_prize_gift(uid, "bear", S.get("bear_caption"))
        except Exception as e:
            err = str(e)
            db.q("UPDATE requests SET note=? WHERE id=?", f"Ошибка отправки: {err[:200]}", rid)
            await send_card(rid)
            if "BALANCE" not in err.upper() and "STAR" not in err.upper() and gid():
                await send_text(gid(), "need_start", name=mention(uid, name), bot="@" + BOT_USERNAME)
            return
        await finish(rid, auto=True)
    except Exception as e:
        log.error("give_free_bear: %s", e)


# ----------------------------------------------------------------------------
# Игра: прокрут 🎰
# ----------------------------------------------------------------------------
async def handle_spin(msg: Message):
    u = msg.from_user
    ensure_user(u)
    if is_banned(u.id):
        return
    v = msg.dice.value
    cost = S.int("spin_cost", 1)
    paid = db.q(
        "UPDATE users SET balance=balance-?, spins=spins+1 WHERE id=? AND balance>=?", cost, u.id, cost
    ).rowcount
    await asyncio.sleep(3.2)  # ждём конца анимации
    name = mention(u.id, u.full_name)
    if not paid:
        return await send_text(msg.chat.id, "nobalance", reply_to=msg.message_id, name=name, balance=balance_of(u.id))
    combo = classify(v)
    if combo in ("777", "bar", "lemon"):
        cells = make_board(combo)
        cur = db.q(
            "INSERT INTO games(user_id,combo,cells,state,created) VALUES(?,?,?,?,?)",
            u.id, combo, json.dumps(cells), "new", int(time.time()),
        )
        db.q("UPDATE users SET wins=wins+1 WHERE id=?", u.id)
        key = {"777": "win777", "bar": "winbar", "lemon": "winlemon"}[combo]
        await send_text(msg.chat.id, key, reply_to=msg.message_id, markup=board_kb(cur.lastrowid, cells), name=name)
        if S.get("win_extra_on") == "1":
            await send_text(msg.chat.id, "win_extra", name=name)
    else:
        # на «почти» и «не попал» отвечаем раз в N прокрутов каждого игрока
        SPIN_N[u.id] = SPIN_N.get(u.id, 0) + 1
        if SPIN_N[u.id] % max(S.int("reply_every", 5), 1):
            return
        await send_text(msg.chat.id, combo, reply_to=msg.message_id, name=name)


@r.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()


@r.callback_query(F.data.startswith("c:"))
async def cb_cell(cb: CallbackQuery):
    _, g_id, idx = cb.data.split(":")
    g_id, idx = int(g_id), int(idx)
    g = db.one("SELECT * FROM games WHERE id=?", g_id)
    if not g:
        return await cb.answer("Игра не найдена", show_alert=True)
    if cb.from_user.id != g["user_id"]:
        return await cb.answer("Это не твоя игра 🙂", show_alert=True)
    cells = json.loads(g["cells"])
    if not 0 <= idx < len(cells):
        return await cb.answer()
    if not await sub_ok(cb.from_user.id):
        await cb.answer("Сначала подпишись на канал и открой ячейку снова.", show_alert=True)
        return await warn_sub(cb.message.chat.id, cb.from_user)
    prize = cells[idx]
    n = db.q(
        "UPDATE games SET state='opened', picked=?, prize=? WHERE id=? AND state='new'", idx, prize, g_id
    ).rowcount
    if not n:
        return await cb.answer("Ячейка уже открыта", show_alert=True)
    await cb.answer()
    uid = cb.from_user.id
    name = mention(uid, cb.from_user.full_name)
    if prize == "empty":
        db.q("UPDATE games SET state='done' WHERE id=?", g_id)
        await edit_msg(cb.message, body_of("cell_empty", name=name), board_kb(g_id, cells, idx))
    elif prize == "stars":
        amt = S.int("stars_prize", 15)
        db.q("UPDATE users SET balance=balance+? WHERE id=?", amt, uid)
        db.q("UPDATE games SET state='done' WHERE id=?", g_id)
        await edit_msg(
            cb.message, body_of("cell_stars", name=name, amount=amt, balance=balance_of(uid)),
            board_kb(g_id, cells, idx),
        )
    else:
        price = S.json("prices").get(prize, GIFT_COST.get(prize, 15))
        B = InlineKeyboardButton
        extra = [
            B(text=f"💰 Продать +{price} ⭐", callback_data=f"s:{g_id}"),
            B(text="📤 Вывести", callback_data=f"w:{g_id}"),
        ]
        await edit_msg(
            cb.message, body_of("cell_gift", name=name, prize=prize_label(prize), price=price),
            board_kb(g_id, cells, idx, extra),
        )


@r.callback_query(F.data.startswith("s:"))
async def cb_sell(cb: CallbackQuery):
    g_id = int(cb.data.split(":")[1])
    g = db.one("SELECT * FROM games WHERE id=?", g_id)
    if not g or cb.from_user.id != g["user_id"]:
        return await cb.answer("Это не твой приз", show_alert=True)
    n = db.q("UPDATE games SET state='sold' WHERE id=? AND state='opened'", g_id).rowcount
    if not n:
        return await cb.answer("Решение уже принято", show_alert=True)
    price = S.json("prices").get(g["prize"], GIFT_COST.get(g["prize"], 15))
    db.q("UPDATE users SET balance=balance+? WHERE id=?", price, g["user_id"])
    cells = json.loads(g["cells"])
    await cb.answer()
    await edit_msg(
        cb.message,
        body_of("sold", name=mention(cb.from_user.id, cb.from_user.full_name), price=price,
                balance=balance_of(g["user_id"])),
        board_kb(g_id, cells, g["picked"]),
    )


@r.callback_query(F.data.startswith("w:"))
async def cb_gift_withdraw(cb: CallbackQuery):
    g_id = int(cb.data.split(":")[1])
    g = db.one("SELECT * FROM games WHERE id=?", g_id)
    if not g or cb.from_user.id != g["user_id"]:
        return await cb.answer("Это не твой приз", show_alert=True)
    n = db.q("UPDATE games SET state='withdraw' WHERE id=? AND state='opened'", g_id).rowcount
    if not n:
        return await cb.answer("Решение уже принято", show_alert=True)
    u = cb.from_user
    price = S.json("prices").get(g["prize"], GIFT_COST.get(g["prize"], 15))
    rid = new_request(u.id, u.full_name, u.username, "gift", g["prize"], amount=price)
    await post_public(rid)
    await send_card(rid)
    cells = json.loads(g["cells"])
    await cb.answer()
    pname = prize_label(g["prize"])
    await edit_msg(
        cb.message, body_of("gift_req_sent", name=mention(u.id, u.full_name), prize=pname),
        board_kb(g_id, cells, g["picked"]),
    )


# ----------------------------------------------------------------------------
# Кейс, баланс, вывод
# ----------------------------------------------------------------------------
def fmt_left(sec):
    sec = max(int(sec), 0)
    h, m = sec // 3600, (sec % 3600) // 60
    return f"{h} ч {m} мин" if h else f"{m} мин"


async def cmd_case(msg: Message):
    u = msg.from_user
    ensure_user(u)
    name = mention(u.id, u.full_name)
    if not await sub_ok(u.id):
        return await warn_sub(msg.chat.id, u, msg.message_id, force=True)
    now = int(time.time())
    cd = S.int("case_hours", 24) * 3600
    lo, hi = S.int("case_min", 2), S.int("case_max", 5)
    if hi < lo:
        lo, hi = hi, lo
    amt = RNG.randint(lo, hi)
    n = db.q(
        "UPDATE users SET balance=balance+?, last_case=? WHERE id=? AND last_case<=?",
        amt, now, u.id, now - cd,
    ).rowcount
    if n:
        await send_text(msg.chat.id, "case_ok", reply_to=msg.message_id, name=name, amount=amt,
                        balance=balance_of(u.id))
    else:
        row = db.one("SELECT last_case FROM users WHERE id=?", u.id)
        left = row["last_case"] + cd - now
        await send_text(msg.chat.id, "case_wait", reply_to=msg.message_id, name=name, left=fmt_left(left))


async def cmd_balance(msg: Message):
    u = msg.from_user
    ensure_user(u)
    await send_text(msg.chat.id, "balance", reply_to=msg.message_id,
                    name=mention(u.id, u.full_name), balance=balance_of(u.id))


def wd_tiers():
    out = {}
    for part in S.get("wd_tiers").split(";"):
        if "=" not in part:
            continue
        a, k = part.split("=", 1)
        kinds = [x.strip() for x in k.split(",") if x.strip() in GIFT_EMOJI or x.strip() == "nft"]
        if a.strip().isdigit() and kinds:
            out[int(a.strip())] = kinds
    return dict(sorted(out.items()))


async def cmd_withdraw(msg: Message):
    u = msg.from_user
    ensure_user(u)
    name = mention(u.id, u.full_name)
    if not await sub_ok(u.id):
        return await warn_sub(msg.chat.id, u, msg.message_id, force=True)
    tiers = wd_tiers()
    if not tiers:
        return
    bal = balance_of(u.id)
    amounts = list(tiers)
    if bal < amounts[0]:
        return await send_text(msg.chat.id, "withdraw_low", reply_to=msg.message_id, name=name,
                               min=amounts[0], balance=bal)
    rows = [[InlineKeyboardButton(
        text=f"{a} ⭐ → " + " / ".join(PRIZE_EMOJI[k] for k in tiers[a]), callback_data=f"wd:{u.id}:{a}")]
        for a in amounts]
    await send_text(msg.chat.id, "withdraw_pick", reply_to=msg.message_id,
                    markup=InlineKeyboardMarkup(inline_keyboard=rows), name=name, balance=bal)


@r.callback_query(F.data.startswith("wd:") | F.data.startswith("wg:"))
async def cb_withdraw(cb: CallbackQuery):
    parts = cb.data.split(":")
    uid, amt = int(parts[1]), int(parts[2])
    kind = parts[3] if len(parts) > 3 else None
    if cb.from_user.id != uid:
        return await cb.answer("Это не твоя кнопка", show_alert=True)
    if is_banned(uid):
        return await cb.answer("Недоступно", show_alert=True)
    kinds = wd_tiers().get(amt)
    if not kinds:
        return await cb.answer("Эта сумма недоступна", show_alert=True)
    name = mention(uid, cb.from_user.full_name)
    if kind is None:
        if len(kinds) > 1:
            rows = [[InlineKeyboardButton(text=prize_label(k), callback_data=f"wg:{uid}:{amt}:{k}") for k in kinds]]
            await cb.answer()
            return await edit_msg(cb.message, body_of("withdraw_gift_pick", name=name, amount=amt),
                                  InlineKeyboardMarkup(inline_keyboard=rows))
        kind = kinds[0]
    if kind not in kinds:
        return await cb.answer("Этот подарок недоступен", show_alert=True)
    if not await sub_ok(uid):
        await cb.answer("Сначала подпишись на канал.", show_alert=True)
        return await warn_sub(cb.message.chat.id, cb.from_user)
    n = db.q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", amt, uid, amt).rowcount
    if not n:
        return await cb.answer("Недостаточно ⭐ на балансе", show_alert=True)
    u = cb.from_user
    rid = new_request(u.id, u.full_name, u.username, "wd", kind, amount=amt)
    await post_public(rid)
    await send_card(rid)
    await cb.answer()
    await edit_msg(cb.message, body_of("request_sent", name=name, amount=amt, gift=prize_label(kind)))


COMMANDS = {
    "кейс": "case", "/case": "case", "case": "case",
    "баланс": "balance", "/balance": "balance", "balance": "balance",
    "вывести": "withdraw", "/withdraw": "withdraw", "вывод": "withdraw",
}


def command_of(text):
    if not text:
        return None
    t = text.strip().lower().split("@")[0] if text.strip().startswith("/") else text.strip().lower()
    t = re.sub(r"[!.\s]+$", "", t)
    return COMMANDS.get(t)


async def run_command(cmd, msg):
    if is_banned(msg.from_user.id):
        return
    await {"case": cmd_case, "balance": cmd_balance, "withdraw": cmd_withdraw}[cmd](msg)


# ----------------------------------------------------------------------------
# Группа: слоты, команды, чистка, счётчик
# ----------------------------------------------------------------------------
SERVICE_ATTRS = (
    "new_chat_members", "left_chat_member", "new_chat_title", "new_chat_photo",
    "delete_chat_photo", "pinned_message", "group_chat_created", "video_chat_started",
    "video_chat_ended", "forum_topic_created",
)


@r.message(F.successful_payment)
async def on_paid(msg: Message):
    sp = msg.successful_payment
    m = re.match(r"don:(\d+)", sp.invoice_payload or "")
    if not m:
        return
    amount = sp.total_amount
    u = msg.from_user
    ensure_user(u)
    db.q("INSERT INTO donations(user_id,name,amount,ts) VALUES(?,?,?,?)", u.id, u.full_name, amount, int(time.time()))
    note = ""
    kind = parse_donate_gifts().get(amount)
    if kind:
        try:
            await send_prize_gift(u.id, kind, "Спасибо за поддержку! 💛")
            note = f"\nПодарок отправлен: {PRIZE_EMOJI[kind]} {PRIZE_NAME[kind]}"
        except Exception as e:
            note = f"\n⚠️ Подарок {kind} не отправился: {esc(str(e)[:150])}"
    try:
        await bot.send_message(ADMIN_ID, f"💛 Донат {amount} ⭐ от {mention(u.id, u.full_name)}{note}")
    except Exception:
        pass
    if gid():
        await send_text(gid(), "thanks", name=mention(u.id, u.full_name))


@r.pre_checkout_query()
async def on_precheckout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@r.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def on_group(msg: Message):
    if not gid() or msg.chat.id != gid():
        return
    if not msg.from_user or msg.from_user.is_bot:
        return
    if any(getattr(msg, a, None) for a in SERVICE_ATTRS):
        return
    u = msg.from_user
    db.q(
        "INSERT INTO recent(user_id,name,ts) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, ts=excluded.ts",
        u.id, u.full_name, int(time.time()),
    )
    bump()  # считаем только сообщения людей
    ev_touch(u)

    if msg.dice and msg.dice.emoji == "🎰":
        if msg.forward_origin:  # пересланный слот не считается
            return await try_delete(msg)
        IDLE["last"] = time.time()
        IDLE["sent"] = False
        return await handle_spin(msg)

    cmd = command_of(msg.text)
    if cmd:
        return await run_command(cmd, msg)

    if ev_active():  # во время ивента ничего не удаляем
        return
    if S.get("cleanup_on") == "1" and u.id != ADMIN_ID and u.id not in await chat_admin_ids():
        await try_delete(msg)


async def try_delete(msg):
    try:
        await msg.delete()
    except Exception as e:
        if not WARNED["delete"]:
            WARNED["delete"] = True
            try:
                await bot.send_message(ADMIN_ID, f"⚠️ Не могу удалять сообщения в группе: {esc(str(e)[:150])}\n"
                                                  "Дай боту право «Удаление сообщений».")
            except Exception:
                pass


@r.my_chat_member()
async def on_added(ev: ChatMemberUpdated):
    if ev.chat.type not in ("group", "supergroup", "channel"):
        return
    if ev.new_chat_member.status not in ("member", "administrator"):
        return
    g = gid()
    sub = S.get("sub_chat")
    known = {g, S.int("wd_group"), int(sub) if sub.lstrip("-").isdigit() and sub else 0}
    if ev.chat.id in known:
        return
    who = ev.from_user
    if who and who.id == ADMIN_ID:  # админ сам добавил: оставляем, привяжи чат в админке
        try:
            await bot.send_message(ADMIN_ID, f"✅ Бот добавлен в «{esc(ev.chat.title)}» ({ev.chat.id}). "
                                              "Привяжи этот чат в админке, иначе он ничего не делает.")
        except Exception:
            pass
        return
    try:
        await bot.leave_chat(ev.chat.id)
    except Exception as e:
        log.warning("leave_chat: %s", e)
    try:
        await bot.send_message(
            ADMIN_ID,
            f"🚪 Бота добавили в чужой чат «{esc(ev.chat.title)}» ({ev.chat.id}), он вышел.\n"
            f"Добавил: {mention(who.id, who.full_name)}" + (f" @{esc(who.username)}" if who.username else ""),
        )
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Поддержка (донаты) и автопост
# ----------------------------------------------------------------------------
_invoice_links = {}


def parse_donate_gifts():
    out = {}
    for part in S.get("donate_gifts").split(","):
        if "=" in part:
            a, k = part.split("=", 1)
            a, k = a.strip(), k.strip()
            if a.isdigit() and k in GIFT_EMOJI:
                out[int(a)] = k
    return out


def donate_tiers():
    out = []
    for x in S.get("donate_tiers").split(","):
        x = x.strip()
        if x.isdigit() and int(x) > 0:
            out.append(int(x))
    return sorted(set(out))


async def invoice_link(amount):
    if amount not in _invoice_links:
        _invoice_links[amount] = await bot.create_invoice_link(
            title="Поддержка бота",
            description="Добровольная поддержка бота. В игре ничего не даёт.",
            payload=f"don:{amount}",
            currency="XTR",
            prices=[LabeledPrice(label="Поддержка", amount=amount)],
        )
    return _invoice_links[amount]


async def send_donate():
    tiers = donate_tiers()
    if not tiers:
        return
    gifts = parse_donate_gifts()
    rows, lines = [], []
    for a in tiers:
        label = f"{a} ⭐"
        if a in gifts:
            label += f" → {PRIZE_EMOJI[gifts[a]]}"
            lines.append(f"{a} ⭐ → подарок {PRIZE_EMOJI[gifts[a]]} {PRIZE_NAME[gifts[a]]}")
        rows.append(InlineKeyboardButton(text=label, url=await invoice_link(a)))
    kb = InlineKeyboardMarkup(inline_keyboard=[rows[i:i + 2] for i in range(0, len(rows), 2)])
    await send_text(gid(), "donate", markup=kb, tiers="\n".join(lines))


async def send_autopost():
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 Забрать приз", url=f"https://t.me/{BOT_USERNAME}?start=prize")
    ]])
    await send_text(gid(), "autopost", markup=kb)


async def scheduler():
    while True:
        await asyncio.sleep(5)
        try:
            if not gid():
                continue
            now = time.time()
            if (S.get("idle_on") == "1" and not IDLE["sent"] and IDLE["last"] and not ev_active()
                    and now - IDLE["last"] >= S.int("idle_min", 2) * 60):
                IDLE["sent"] = True
                await send_text(gid(), "idle")
            if S.get("autopost_on") == "1" and now - float(S.get("autopost_last") or 0) >= S.int("autopost_min", 20) * 60:
                S.set("autopost_last", now)
                await send_autopost()
            if S.get("donate_on") == "1" and now - float(S.get("donate_last") or 0) >= S.int("donate_hours", 6) * 3600:
                S.set("donate_last", now)
                await send_donate()
        except Exception as e:
            log.error("scheduler: %s", e)


# ----------------------------------------------------------------------------
# Личка: игроки
# ----------------------------------------------------------------------------
async def player_private(msg: Message):
    u = msg.from_user
    ensure_user(u)
    if msg.text and msg.text.startswith("/start"):
        return await send_text(msg.chat.id, "start", name=mention(u.id, u.full_name))
    cmd = command_of(msg.text)
    if not cmd:
        return
    if not await is_member(u.id):
        return await send_text(msg.chat.id, "no_member", name=mention(u.id, u.full_name))
    await run_command(cmd, msg)


# ----------------------------------------------------------------------------
# Админ-панель
# ----------------------------------------------------------------------------
B = InlineKeyboardButton


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


BACK = [B(text="⬅️ В меню", callback_data="m:main")]

META = {
    "spin_cost": ("Цена прокрута, ⭐", "int"),
    "case_min": ("Кейс от, ⭐", "int"),
    "case_max": ("Кейс до, ⭐", "int"),
    "case_hours": ("Кейс раз в, часов", "int"),
    "withdraw": ("Суммы вывода (через запятую)", "ints"),
    "bear_on": ("Автовыдача мишки", "bool"),
    "bear_min": ("Мишка: порог от, сообщений", "int"),
    "bear_max": ("Мишка: порог до, сообщений", "int"),
    "bear_floor": ("Мин. остаток Stars у бота", "int"),
    "bear_caption": ("Подпись к мишке", "str"),
    "autopost_on": ("Автопост", "bool"),
    "autopost_min": ("Автопост каждые, минут", "int"),
    "donate_on": ("Рассылка поддержки", "bool"),
    "donate_hours": ("Поддержка каждые, часов", "int"),
    "donate_tiers": ("Суммы доната (через запятую)", "ints"),
    "donate_gifts": ("Подарок за сумму (напр. 100=bear,250=rocket)", "str"),
    "cleanup_on": ("Удалять сообщения не по теме", "bool"),
    "reply_every": ("Отвечать на «почти/не попал» раз в N прокрутов игрока", "int"),
    "idle_on": ("Сообщение при тишине", "bool"),
    "idle_min": ("Тишина, минут без прокрутов", "int"),
    "cell_colors": ("Цветные ячейки", "bool"),
    "win_extra_on": ("Второе сообщение при выигрыше", "bool"),
    "event_secs": ("Время удержания, секунд", "int"),
    "event_remind": ("Напоминание, раз в секунд", "int"),
    "event_marks": ("Отметки отсчёта, секунд (через запятую)", "ints"),
    "wd_tiers": ("Выводы: сумма=подарки (напр. 15=bear;50=rocket,cake)", "str"),
    "notify_reject": ("Сообщать игроку об отказе", "bool"),
    "gift_caption": ("Подпись к подаркам-призам", "str"),
}
SECTIONS = {
    "case": ("🎁 Кейс и прокрут", ["spin_cost", "case_min", "case_max", "case_hours", "withdraw"], None),
    "bear": ("🧸 Бесплатный мишка", ["bear_on", "bear_min", "bear_max", "bear_floor", "bear_caption"], "bear_win"),
    "auto": ("📣 Автопост", ["autopost_on", "autopost_min"], "autopost"),
    "donate": ("💛 Поддержка", ["donate_on", "donate_hours", "donate_tiers", "donate_gifts"], "donate"),
    "clean": ("🗑 Чистка и прочее", ["cleanup_on", "reply_every", "notify_reject", "gift_caption"], None),
    "idle": ("😴 Тишина в чате", ["idle_on", "idle_min"], "idle"),
    "cells": ("🎨 Ячейки и выигрыш", ["cell_colors", "win_extra_on"], "win777"),
    "wd": ("💸 Выводы и подписка", ["wd_tiers"], "request_sent"),
}


def section_view(sec):
    title, keys, text_key = SECTIONS[sec]
    lines = [f"<b>{title}</b>\n"]
    rows = []
    for k in keys:
        label, t = META[k]
        val = S.get(k)
        if t == "bool":
            val = "✅ вкл" if val == "1" else "⛔ выкл"
        lines.append(f"• {label}: <b>{esc(val)}</b>")
        rows.append([B(text=("🔁 " if t == "bool" else "✏️ ") + label, callback_data=("t:" if t == "bool" else "e:") + k)])
    if sec == "bear":
        lines.append(f"\nСчётчик: {S.int('bear_count')} / порог {S.int('bear_threshold')}")
    if sec == "wd":
        lines.append(f"\nГруппа выводов: {S.int('wd_group') or 'не задана'}")
        lines.append(f"Обязательная подписка: {S.get('sub_chat') or 'выключена'}")
        rows.append([B(text="👥 Группа выводов", callback_data="wdg:set"), B(text="📢 Подписка", callback_data="sb:set")])
        rows.append([B(text="❌ Убрать подписку", callback_data="sb:off")])
    if sec == "cells":
        icons = S.json("cell_icons")
        lines.append("\nАнимированные иконки: " + (", ".join(PRIZE_EMOJI[k] for k in icons if k in PRIZE_EMOJI) or "нет"))
        rows.append([B(text="🎨 " + PRIZE_EMOJI[k], callback_data=f"ic:{k}") for k in ("bear", "heart", "rose", "rocket")])
        rows.append([B(text="🎨 " + PRIZE_EMOJI[k], callback_data=f"ic:{k}") for k in ("cake", "ring", "trophy", "stars", "empty")])
        rows.append([B(text="🧹 Сбросить иконки", callback_data="ic:clear")])
    if text_key:
        rows.append([B(text="📝 Изменить текст", callback_data=f"tx:{text_key}")])
    rows.append(BACK)
    return "\n".join(lines), kb(rows)


def main_menu():
    return kb([
        [B(text="📝 Тексты", callback_data="m:texts"), B(text="🏆 Награды", callback_data="m:rewards")],
        [B(text="🎁 Кейс и прокрут", callback_data="m:case"), B(text="🧸 Бесплатный мишка", callback_data="m:bear")],
        [B(text="🏁 Ивент", callback_data="m:ev"), B(text="💸 Выводы и подписка", callback_data="m:wd")],
        [B(text="🎨 Ячейки и выигрыш", callback_data="m:cells"), B(text="😴 Тишина в чате", callback_data="m:idle")],
        [B(text="📣 Автопост", callback_data="m:auto"), B(text="💛 Поддержка", callback_data="m:donate")],
        [B(text="📋 Заявки", callback_data="m:reqs"), B(text="👤 Игроки", callback_data="m:players")],
        [B(text="📨 Рассылка", callback_data="m:bc"), B(text="👥 Группа", callback_data="m:group")],
        [B(text="🗑 Чистка и прочее", callback_data="m:clean"), B(text="📊 Статистика", callback_data="m:stats")],
        [B(text="💾 Бэкап базы", callback_data="m:backup")],
    ])


async def show_menu(chat_id):
    g = gid()
    gtxt = f"привязана ({g})" if g else "НЕ привязана"
    await bot.send_message(chat_id, f"⚫ <b>{fancy('ADMIN')}</b> · {VERSION}\nГруппа: {gtxt}", reply_markup=main_menu())


def rewards_view():
    prices = S.json("prices")
    lines = ["<b>🏆 Награды</b>\n"]
    for key, label in (("777", "777"), ("bar", "BAR BAR BAR"), ("lemon", "Три лимона")):
        comp = S.json("board_" + key)
        total = sum(int(v) for v in comp.values())
        parts = ", ".join(f"{PRIZE_EMOJI[k]}×{v}" for k, v in comp.items() if k in PRIZE_EMOJI)
        lines.append(f"• {label}: {total} ячеек — {parts}")
    lines.append("\nЦены продажи: " + ", ".join(f"{PRIZE_EMOJI[k]} {v} ⭐" for k, v in prices.items()))
    lines.append(f"⭐ в ячейке со звёздами: {S.int('stars_prize', 15)}")
    rows = [
        [B(text="✏️ 777", callback_data="bd:777"), B(text="✏️ BAR", callback_data="bd:bar"), B(text="✏️ Лимоны", callback_data="bd:lemon")],
        [B(text="✏️ Цены продажи", callback_data="bd:prices"), B(text="✏️ ⭐ в ячейке", callback_data="bd:stars")],
        BACK,
    ]
    return "\n".join(lines), kb(rows)


def stats_text():
    n_users = db.one("SELECT COUNT(*) c FROM users")["c"]
    spins = db.one("SELECT COALESCE(SUM(spins),0) c FROM users")["c"]
    wins = db.one("SELECT COALESCE(SUM(wins),0) c FROM users")["c"]
    bal = db.one("SELECT COALESCE(SUM(balance),0) c FROM users")["c"]
    pend_u = db.one("SELECT COUNT(*) c FROM requests WHERE urgent=1 AND status IN ('new','approved','self')")["c"]
    pend_w = db.one("SELECT COUNT(*) c FROM requests WHERE urgent=0 AND status IN ('new','approved','self')")["c"]
    done = db.one("SELECT COUNT(*) c FROM requests WHERE status='done'")["c"]
    don = db.one("SELECT COALESCE(SUM(amount),0) c FROM donations")["c"]
    return (
        "<b>📊 Статистика</b>\n"
        f"Игроков: {n_users}\nПрокрутов: {spins}\nВыигрышей: {wins}\n"
        f"Сумма балансов игроков: {bal} ⭐\n"
        f"Заявок в очереди: 🔴 {pend_u} / 🎰 {pend_w}\nВыдано заявок: {done}\n"
        f"Донатов всего: {don} ⭐"
    )


@r.callback_query(F.data.startswith("m:"))
async def cb_menu(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer("Только для админа", show_alert=True)
    PENDING.pop(ADMIN_ID, None)
    sec = cb.data.split(":")[1]
    await cb.answer()
    m = cb.message
    if sec == "main":
        g = gid()
        return await m.edit_text(
            f"⚫ <b>{fancy('ADMIN')}</b>\nГруппа: {'привязана (' + str(g) + ')' if g else 'НЕ привязана'}",
            reply_markup=main_menu(),
        )
    if sec == "ev":
        t, k = ev_view()
        return await m.edit_text(t, reply_markup=k)
    if sec in SECTIONS:
        t, k = section_view(sec)
        return await m.edit_text(t, reply_markup=k)
    if sec == "rewards":
        t, k = rewards_view()
        return await m.edit_text(t, reply_markup=k)
    if sec == "texts":
        keys = list(TEXTS)
        rows = [[B(text=TEXTS[k][0], callback_data=f"tx:{k}")] for k in keys]
        rows.append(BACK)
        return await m.edit_text("<b>📝 Тексты</b>\nВыбери, какой изменить:", reply_markup=kb(rows))
    if sec == "reqs":
        u = db.one("SELECT COUNT(*) c FROM requests WHERE urgent=1 AND status IN ('new','approved','self')")["c"]
        w = db.one("SELECT COUNT(*) c FROM requests WHERE urgent=0 AND status IN ('new','approved','self')")["c"]
        return await m.edit_text("<b>📋 Заявки в очереди</b>", reply_markup=kb([
            [B(text=f"🔴 Срочные ({u})", callback_data="q:1")],
            [B(text=f"🎰 Выводы за лудку ({w})", callback_data="q:0")],
            BACK,
        ]))
    if sec == "players":
        PENDING[ADMIN_ID] = ("player",)
        return await m.edit_text("<b>👤 Игроки</b>\nПришли id или @username игрока.", reply_markup=kb([BACK]))
    if sec == "bc":
        PENDING[ADMIN_ID] = ("broadcast",)
        return await m.edit_text(
            "<b>📨 Рассылка в группу</b>\nПришли текст (или фото с подписью). Покажу предпросмотр.",
            reply_markup=kb([BACK]),
        )
    if sec == "group":
        g = gid()
        PENDING[ADMIN_ID] = ("group",)
        return await m.edit_text(
            f"<b>👥 Привязанная группа</b>\nСейчас: {g or 'не привязана'}\n\n"
            "Пришли @юз группы или её числовой ID. Работать будет только эта группа.",
            reply_markup=kb([BACK]),
        )
    if sec == "stats":
        text = stats_text()
        try:
            b = await bot.get_my_star_balance()
            text += f"\nStars на балансе бота: {b.amount} ⭐"
        except Exception:
            pass
        return await m.edit_text(text, reply_markup=kb([BACK]))
    if sec == "backup":
        try:
            await bot.send_document(ADMIN_ID, FSInputFile(DB_PATH), caption="💾 Бэкап базы")
        except Exception as e:
            await bot.send_message(ADMIN_ID, f"Не удалось: {esc(str(e)[:200])}")


@r.callback_query(F.data.startswith("q:"))
async def cb_queue(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    urgent = int(cb.data.split(":")[1])
    rows = db.all(
        "SELECT id FROM requests WHERE urgent=? AND status IN ('new','approved','self') ORDER BY id LIMIT 10", urgent
    )
    await cb.answer("Пусто" if not rows else None)
    for row in rows:
        await send_card(row["id"])


@r.callback_query(F.data.startswith("t:"))
async def cb_toggle(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    k = cb.data[2:]
    S.set(k, "0" if S.get(k) == "1" else "1")
    await cb.answer()
    for sec, (_, keys, _) in SECTIONS.items():
        if k in keys:
            t, kk = section_view(sec)
            return await cb.message.edit_text(t, reply_markup=kk)


@r.callback_query(F.data.startswith("e:"))
async def cb_edit_setting(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    k = cb.data[2:]
    PENDING[ADMIN_ID] = ("set", k)
    label, t = META[k]
    hint = {"int": "число", "ints": "числа через запятую", "str": "текст"}[t]
    await cb.answer()
    await cb.message.answer(f"✏️ {label}\nСейчас: <b>{esc(S.get(k))}</b>\nПришли новое значение ({hint}).")


@r.callback_query(F.data.startswith("tx:"))
async def cb_text(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    k = cb.data[3:]
    PENDING[ADMIN_ID] = ("text", k)
    body, photo = get_text(k)
    await cb.answer()
    await cb.message.answer(
        f"✏️ <b>{TEXTS[k][0]}</b>\n{TEXT_HINT}\nФото сейчас: {'есть' if photo else 'нет'}\n\n"
        "Текущий текст ниже. Пришли новый (текстом или фото с подписью).",
        reply_markup=kb([[B(text="🗑 Убрать фото", callback_data=f"txp:{k}"), B(text="↩️ Сбросить", callback_data=f"txr:{k}")]]),
    )
    await cb.message.answer(body)


@r.callback_query(F.data.startswith("txp:") | F.data.startswith("txr:"))
async def cb_text_reset(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    act, k = cb.data.split(":", 1)
    if act == "txp":
        db.q("UPDATE texts SET photo=NULL WHERE k=?", k)
        await cb.answer("Фото убрано")
    else:
        db.q("DELETE FROM texts WHERE k=?", k)
        await cb.answer("Сброшено на стандартный текст")


@r.callback_query(F.data.startswith("bd:"))
async def cb_board_edit(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    what = cb.data[3:]
    PENDING[ADMIN_ID] = ("board", what)
    hints = {
        "777": "Состав 777, например:\nempty=10 bear=10 heart=5 rose=2 rocket=1 stars=2",
        "bar": "Состав BAR, например:\nempty=5 bear=5",
        "lemon": "Состав лимонов, например:\nempty=10 bear=5",
        "prices": "Цены продажи, например:\nbear=15 heart=15 rose=25 rocket=50",
        "stars": "Сколько ⭐ в ячейке со звёздами (число).",
    }
    await cb.answer()
    await cb.message.answer("✏️ " + hints[what] + "\n\nTypes: empty bear heart rose rocket stars")


@r.callback_query(F.data.startswith("g:ok:"))
async def cb_group_ok(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    S.set("group_id", int(cb.data.split(":")[2]))
    _admins["ts"] = 0
    await cb.answer("Группа привязана ✅")
    await cb.message.edit_text("✅ Группа привязана. Бот работает только в ней, из других чатов выходит.", reply_markup=kb([BACK]))


@r.callback_query(F.data.startswith("bc:"))
async def cb_broadcast(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    act = cb.data.split(":")[1]
    d = DRAFT.pop(ADMIN_ID, None)
    if act == "cancel" or not d:
        await cb.answer("Отменено")
        return await cb.message.edit_reply_markup(reply_markup=None)
    body, photo = d
    try:
        m = await send_rich(gid(), body, photo)
        if m is None:
            raise RuntimeError("не отправилось")
        if act == "pin":
            await bot.pin_chat_message(gid(), m.message_id)
        await cb.answer("Отправлено ✅")
    except Exception as e:
        await cb.answer(f"Ошибка: {str(e)[:150]}", show_alert=True)
    await cb.message.edit_reply_markup(reply_markup=None)


@r.callback_query(F.data.startswith("pl:"))
async def cb_player(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    _, act, uid = cb.data.split(":")
    uid = int(uid)
    if act == "bal":
        PENDING[ADMIN_ID] = ("balance", uid)
        await cb.answer()
        return await cb.message.answer("Пришли число: например 10 (начислить) или -5 (списать).")
    if act == "ban":
        db.q("UPDATE users SET banned=1-banned WHERE id=?", uid)
        await cb.answer("Готово")
    await cb.message.edit_text(player_card(uid), reply_markup=player_kb(uid))


def player_card(uid):
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    if not u:
        return "Игрок не найден."
    return (
        f"👤 {mention(u['id'], u['name'])} @{esc(u['username'])} (id {u['id']})\n"
        f"Баланс: {u['balance']} ⭐\nПрокрутов: {u['spins']}, выигрышей: {u['wins']}\n"
        f"Бан: {'да' if u['banned'] else 'нет'}"
    )


def player_kb(uid):
    return kb([[
        B(text="💰 Изменить баланс", callback_data=f"pl:bal:{uid}"),
        B(text="🚫 Бан/разбан", callback_data=f"pl:ban:{uid}"),
    ]])


async def admin_input(msg: Message):
    p = PENDING.get(ADMIN_ID)
    text = (msg.text or "").strip()
    body = msg.html_text if (msg.text or msg.caption) else ""
    photo = media_of(msg)
    kind = p[0]

    if kind == "text":
        k = p[1]
        if photo:
            db.q("INSERT INTO texts(k,body,photo) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET body=excluded.body, photo=excluded.photo",
                 k, body or None, photo)
        elif body:
            db.q("INSERT INTO texts(k,body,photo) VALUES(?,?,NULL) ON CONFLICT(k) DO UPDATE SET body=excluded.body", k, body)
        else:
            return await msg.answer("Пришли текст или фото с подписью.")
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer("✅ Текст сохранён.", reply_markup=kb([BACK]))

    if kind == "set":
        k = p[1]
        t = META[k][1]
        old = S.get(k)
        if t == "int":
            if not text.lstrip("-").isdigit():
                return await msg.answer("Нужно число.")
            S.set(k, int(text))
        elif t == "ints":
            nums = [x.strip() for x in text.split(",") if x.strip()]
            if not nums or not all(x.isdigit() and int(x) > 0 for x in nums):
                return await msg.answer("Нужны положительные числа через запятую.")
            S.set(k, ",".join(nums))
        else:
            S.set(k, text)
        if (S.int("case_min") > S.int("case_max") or S.int("bear_min") > S.int("bear_max")
                or (k == "wd_tiers" and not wd_tiers())):
            S.set(k, old)
            return await msg.answer("Неверное значение (минимум больше максимума или неправильный формат). Не сохранено.")
        if k in ("bear_min", "bear_max"):
            S.set("bear_threshold", 0)
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer("✅ Сохранено.", reply_markup=kb([BACK]))

    if kind == "board":
        what = p[1]
        if what == "stars":
            if not text.isdigit() or int(text) < 1:
                return await msg.answer("Нужно число.")
            S.set("stars_prize", int(text))
        else:
            pairs = re.findall(r"([a-z]+)\s*=\s*(\d+)", text.lower())
            data = {k: int(v) for k, v in pairs}
            if not data or any(k not in PRIZE_EMOJI for k in data):
                return await msg.answer("Формат: empty=10 bear=5 ... Доступно: empty bear heart rose rocket stars")
            if what == "prices":
                data = {k: v for k, v in data.items() if k in GIFT_EMOJI}
                if not data:
                    return await msg.answer("Нужны bear heart rose rocket.")
                merged = S.json("prices")
                merged.update(data)
                S.set("prices", json.dumps(merged))
            else:
                total = sum(data.values())
                if total < 1 or total > 90:
                    return await msg.answer("Ячеек должно быть от 1 до 90.")
                S.set("board_" + what, json.dumps(data))
        PENDING.pop(ADMIN_ID, None)
        t, k = rewards_view()
        return await msg.answer("✅ Сохранено.\n\n" + t, reply_markup=k)

    if kind == "group":
        target = text.replace("https://t.me/", "@").replace("t.me/", "@")
        try:
            chat = await bot.get_chat(int(target) if target.lstrip("-").isdigit() else target)
        except Exception as e:
            return await msg.answer(f"Не нашёл группу: {esc(str(e)[:150])}\nБот должен быть в группе.")
        if chat.type not in ("group", "supergroup"):
            return await msg.answer("Это не группа.")
        try:
            cnt = await bot.get_chat_member_count(chat.id)
            me = await bot.get_chat_member(chat.id, bot.id)
            can_del = getattr(me, "can_delete_messages", False)
            warn = "" if can_del else "\n⚠️ У бота нет права удалять сообщения."
        except Exception as e:
            return await msg.answer(f"Бот не состоит в этой группе: {esc(str(e)[:150])}")
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer(
            f"Группа: <b>{esc(chat.title)}</b>\nУчастников: {cnt}\nID: {chat.id}{warn}\n\nПривязать?",
            reply_markup=kb([[B(text="✅ Подтвердить", callback_data=f"g:ok:{chat.id}"), *BACK]]),
        )

    if kind == "player":
        q = text.lstrip("@")
        row = db.one("SELECT id FROM users WHERE id=?", int(q)) if q.isdigit() else db.one(
            "SELECT id FROM users WHERE lower(username)=?", q.lower())
        if not row:
            return await msg.answer("Не нашёл такого игрока (он должен был хоть раз играть).")
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer(player_card(row["id"]), reply_markup=player_kb(row["id"]))

    if kind == "balance":
        uid = p[1]
        try:
            delta = int(text)
        except ValueError:
            return await msg.answer("Нужно число, например 10 или -5.")
        db.q("UPDATE users SET balance=MAX(balance+?,0) WHERE id=?", delta, uid)
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer("✅ Готово.\n" + player_card(uid), reply_markup=player_kb(uid))

    if kind == "icon":
        ids = [e.custom_emoji_id for e in (msg.entities or []) if e.type == "custom_emoji"]
        if not ids:
            return await msg.answer("Не нашёл анимированного эмодзи. Пришли сообщение с ним (нужен Premium).")
        icons = S.json("cell_icons")
        icons[p[1]] = ids[0]
        S.set("cell_icons", json.dumps(icons))
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer("✅ Иконка сохранена.", reply_markup=kb([BACK]))

    if kind == "wdgroup":
        chat = await resolve_chat(text)
        if isinstance(chat, str):
            return await msg.answer(chat)
        S.set("wd_group", chat.id)
        PENDING.pop(ADMIN_ID, None)
        return await msg.answer(f"✅ Группа выводов: «{esc(chat.title)}» ({chat.id}). Дай боту там право писать.", reply_markup=kb([BACK]))

    if kind == "sub":
        chat = await resolve_chat(text)
        if isinstance(chat, str):
            return await msg.answer(chat)
        link = f"https://t.me/{chat.username}" if chat.username else ""
        if not link:
            try:
                link = await bot.export_chat_invite_link(chat.id)
            except Exception:
                link = ""
        S.set("sub_chat", chat.id)
        S.set("sub_link", link)
        SUB_CACHE.clear()
        PENDING.pop(ADMIN_ID, None)
        warn = "" if link else "\n⚠️ Ссылки нет: сделай бота админом с правом приглашать, иначе кнопки «Подписаться» не будет."
        return await msg.answer(f"✅ Обязательная подписка: «{esc(chat.title)}» ({chat.id}).{warn}", reply_markup=kb([BACK]))

    if kind == "broadcast":
        if not body and not photo:
            return await msg.answer("Пришли текст или фото с подписью.")
        DRAFT[ADMIN_ID] = (body, photo)
        PENDING.pop(ADMIN_ID, None)
        if not gid():
            return await msg.answer("Сначала привяжи группу.")
        await send_rich(msg.chat.id, body, photo)
        return await msg.answer("Так увидит группа. Отправить?", reply_markup=kb([
            [B(text="📤 Отправить", callback_data="bc:send"), B(text="📌 Отправить и закрепить", callback_data="bc:pin")],
            [B(text="✖ Отмена", callback_data="bc:cancel")],
        ]))


@r.message(F.chat.type == ChatType.PRIVATE)
async def on_private(msg: Message):
    u = msg.from_user
    if not u:
        return
    if u.id == ADMIN_ID:
        if msg.text and msg.text.startswith("/") and msg.text.split()[0].split("@")[0] in ("/start", "/admin"):
            PENDING.pop(ADMIN_ID, None)
            return await show_menu(msg.chat.id)
        if ADMIN_ID in PENDING:
            return await admin_input(msg)
        cmd = command_of(msg.text)
        if cmd:
            return await run_command(cmd, msg)
        return
    await player_private(msg)


# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# Ивент: кто продержится без перебива
# ----------------------------------------------------------------------------
_ev_running = {"on": False}


def ev_active():
    return bool(EV.get("active"))


def ev_save():
    S.set("event_state", json.dumps(EV))


def ev_load():
    EV.clear()
    try:
        EV.update(json.loads(S.get("event_state") or "{}"))
    except ValueError:
        EV.clear()


def ev_marks():
    out = []
    for x in S.get("event_marks").split(","):
        x = x.strip()
        if x.isdigit() and int(x) > 10:
            out.append(int(x))
    return sorted(out, reverse=True)


def ev_touch(u):
    """Любое сообщение человека в группе во время ивента (свои сообщения держателя таймер не сбрасывают)."""
    if not ev_active() or u.id == ADMIN_ID:
        return
    now = time.time()
    if EV["phase"] == "wait" or u.id != EV["holder_id"]:
        EV.update(phase="run", holder_id=u.id, holder_name=u.full_name, deadline=now + EV["secs"],
                  need_edit=True, marks=[])
        ev_save()


def ev_status_text(left):
    return body_of("event_status", holder=esc(EV["holder_name"]), left=fmt_secs(left), prize=prize_label(EV["prize"]))


async def ev_status(left):
    text = ev_status_text(left)
    try:
        if EV.get("status_msg"):
            await bot.edit_message_text(text, chat_id=gid(), message_id=EV["status_msg"])
        else:
            m = await bot.send_message(gid(), text)
            EV["status_msg"] = m.message_id
    except Exception as e:
        log.info("ev_status: %s", e)
    EV["last_edit"] = time.time()


async def ev_cleanup_msgs():
    for key in ("remind_msg",):
        if EV.get(key):
            try:
                await bot.delete_message(gid(), EV[key])
            except Exception:
                pass
    if EV.get("ann_msg"):
        try:
            await bot.unpin_chat_message(gid(), EV["ann_msg"])
        except Exception:
            pass


async def ev_start(prize):
    if ev_active() or not gid():
        return False
    secs = max(S.int("event_secs", 180), 15)
    EV.clear()
    EV.update(active=True, prize=prize, secs=secs, phase="wait", holder_id=0, holder_name="", deadline=0,
              ann_msg=0, remind_msg=0, status_msg=0, last_edit=0, last_remind=time.time(), marks=[])
    m = await send_text(gid(), "event_start", prize=prize_label(prize), time=fmt_secs(secs))
    if m:
        EV["ann_msg"] = m.message_id
        try:
            await bot.pin_chat_message(gid(), m.message_id)
        except Exception as e:
            log.warning("pin: %s", e)
    ev_save()
    asyncio.create_task(ev_loop())
    return True


async def ev_stop():
    if not ev_active():
        return
    EV["active"] = False
    ev_save()
    await ev_cleanup_msgs()


async def ev_finish():
    EV["active"] = False
    ev_save()
    uid, name, prize = EV["holder_id"], EV["holder_name"], EV["prize"]
    await ev_cleanup_msgs()
    urow = db.one("SELECT username FROM users WHERE id=?", uid)
    rid = new_request(uid, name, urow["username"] if urow else "", "event", prize, urgent=1)
    await send_text(gid(), "event_win", name=mention(uid, name), prize=prize_label(prize))
    if prize in GIFT_EMOJI:
        if await stars_enough(prize):
            try:
                await send_prize_gift(uid, prize, "Приз ивента 🏆")
                return await finish(rid, auto=True)
            except Exception as e:
                db.q("UPDATE requests SET note=? WHERE id=?", f"Ошибка отправки: {str(e)[:200]}", rid)
        else:
            db.q("UPDATE requests SET note=? WHERE id=?", "Не хватает Stars у бота. Пополни и нажми «Бот отправит».", rid)
    else:
        db.q("UPDATE requests SET note=? WHERE id=?", "Этот приз отправь вручную.", rid)
    await send_card(rid)


async def ev_tick():
    now = time.time()
    if EV["phase"] == "wait":
        if now - EV.get("last_remind", 0) >= max(S.int("event_remind", 60), 20):
            EV["last_remind"] = now
            old = EV.get("remind_msg")
            m = await send_text(gid(), "event_remind", prize=prize_label(EV["prize"]), time=fmt_secs(EV["secs"]))
            if old:
                try:
                    await bot.delete_message(gid(), old)
                except Exception:
                    pass
            EV["remind_msg"] = m.message_id if m else 0
            ev_save()
        return
    left = int(EV["deadline"] - now + 0.999)
    if left <= 0:
        return await ev_finish()
    if left <= 10:
        if now - EV.get("last_edit", 0) >= 2:
            await ev_status(left)
    elif EV.get("need_edit") and now - EV.get("last_edit", 0) >= 3:
        EV["need_edit"] = False
        await ev_status(left)
    for mk in ev_marks():
        if mk < EV["secs"] and left <= mk and mk not in EV["marks"]:
            EV["marks"].append(mk)
            await send_text(gid(), "event_mark", holder=esc(EV["holder_name"]), left=fmt_secs(left),
                            prize=prize_label(EV["prize"]))
            break


async def ev_loop():
    if _ev_running["on"]:
        return
    _ev_running["on"] = True
    try:
        while ev_active():
            await asyncio.sleep(1)
            try:
                if ev_active():
                    await ev_tick()
            except Exception as e:
                log.error("ev_tick: %s", e)
    finally:
        _ev_running["on"] = False


def ev_view():
    if ev_active():
        left = max(int(EV.get("deadline", 0) - time.time()), 0)
        if EV["phase"] == "wait":
            state = "ждём первого участника"
        else:
            state = f"держит {esc(EV['holder_name'])}, осталось {fmt_secs(left)}"
        return (
            f"<b>🏁 Ивент идёт</b>\\nПриз: {prize_label(EV['prize'])}\\nСейчас: {state}",
            kb([[B(text="⏹ Остановить", callback_data="ev:stop")], BACK]),
        )
    prizes = ["bear", "heart", "rose", "rocket", "cake", "ring", "trophy", "nft"]
    rows = [[B(text=prize_label(p), callback_data=f"ev:go:{p}") for p in prizes[i:i + 3]] for i in range(0, len(prizes), 3)]
    rows += [
        [B(text="✏️ Время, сек", callback_data="e:event_secs"), B(text="✏️ Напоминание", callback_data="e:event_remind")],
        [B(text="✏️ Отметки отсчёта", callback_data="e:event_marks")],
        [B(text="📝 Объявление", callback_data="tx:event_start"), B(text="📝 Напоминание", callback_data="tx:event_remind")],
        [B(text="📝 Статус", callback_data="tx:event_status"), B(text="📝 Победитель", callback_data="tx:event_win")],
        BACK,
    ]
    return (
        f"<b>🏁 Ивент</b>\\nВремя удержания: <b>{S.get('event_secs')}</b> сек\\n"
        "Выбери приз, чтобы запустить. Бот объявит ивент, закрепит сообщение и поведёт отсчёт.\\n"
        "Во время ивента бот ничего не удаляет.",
        kb(rows),
    )


@r.callback_query(F.data.startswith("ev:"))
async def cb_event(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    parts = cb.data.split(":")
    if parts[1] == "go":
        if not gid():
            return await cb.answer("Сначала привяжи группу", show_alert=True)
        ok = await ev_start(parts[2])
        await cb.answer("Ивент запущен ✅" if ok else "Ивент уже идёт", show_alert=True)
    elif parts[1] == "stop":
        await ev_stop()
        await cb.answer("Остановлен")
    t, k = ev_view()
    await cb.message.edit_text(t, reply_markup=k)


async def resolve_chat(text):
    target = text.replace("https://t.me/", "@").replace("t.me/", "@").strip()
    try:
        return await bot.get_chat(int(target) if target.lstrip("-").isdigit() else target)
    except Exception as e:
        return f"Не нашёл чат: {esc(str(e)[:150])}\\nБот должен быть в нём."


@r.callback_query(F.data.startswith("wdg:") | F.data.startswith("sb:") | F.data.startswith("ic:"))
async def cb_admin_misc(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return await cb.answer()
    d = cb.data
    await cb.answer()
    if d == "wdg:set":
        PENDING[ADMIN_ID] = ("wdgroup",)
        return await cb.message.answer("Пришли @юз группы выводов (бот должен быть в ней админом).")
    if d == "sb:set":
        PENDING[ADMIN_ID] = ("sub",)
        return await cb.message.answer("Пришли @юз канала или группы для обязательной подписки. Бот должен быть там админом, иначе проверить подписку он не сможет.")
    if d == "sb:off":
        S.set("sub_chat", "")
        S.set("sub_link", "")
        return await cb.message.answer("✅ Обязательная подписка выключена.", reply_markup=kb([BACK]))
    if d == "ic:clear":
        S.set("cell_icons", "{}")
        return await cb.message.answer("✅ Иконки сброшены.", reply_markup=kb([BACK]))
    p = d[3:]
    PENDING[ADMIN_ID] = ("icon", p)
    await cb.message.answer(f"Пришли сообщение с анимированным эмодзи для {PRIZE_EMOJI.get(p, p)} (нужен Premium).")


async def main():
    global BOT_USERNAME
    me = await bot.get_me()
    BOT_USERNAME = me.username
    if S.int("bear_threshold") <= 0:
        S.set("bear_threshold", new_threshold())
    asyncio.create_task(scheduler())
    ev_load()
    if ev_active():
        asyncio.create_task(ev_loop())
    try:
        await bot.send_message(ADMIN_ID, f"⚫ Бот запущен ({VERSION}). Админ-панель: /admin")
    except Exception:
        pass
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
