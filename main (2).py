import asyncio
import logging
import os
import sqlite3
import time

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import BaseFilter, Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           LabeledPrice, Message, PreCheckoutQuery)
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID") if os.getenv("OWNER_ID", "").isdigit() else 0)

# ---------- MA'LUMOTLAR BAZASI ----------
# DATABASE_URL bo'lsa Postgres (Render uchun), bo'lmasa kompyuterdagi kino.db (SQLite)
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL:
    import psycopg


def connect():
    if DATABASE_URL:
        return psycopg.connect(DATABASE_URL, autocommit=True)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kino.db")
    return sqlite3.connect(path, isolation_level=None)


db = connect()


def run(sql, *args):
    global db
    if not DATABASE_URL:
        return db.execute(sql, args)
    sql = sql.replace("?", "%s")
    try:
        return db.execute(sql, args)
    except psycopg.OperationalError:  # aloqa uzilsa, qayta ulanadi
        db = connect()
        return db.execute(sql, args)


def rows(sql, *args):
    return run(sql, *args).fetchall()


for statement in (
    "CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, premium_until BIGINT DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS films(code TEXT PRIMARY KEY, title TEXT, file_id TEXT, kind TEXT, premium INTEGER)",
    "CREATE TABLE IF NOT EXISTS channels(chat_id TEXT PRIMARY KEY, link TEXT)",
    "CREATE TABLE IF NOT EXISTS admins(id BIGINT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value INTEGER)",
    "INSERT INTO settings VALUES('price', 50) ON CONFLICT DO NOTHING",
    "INSERT INTO settings VALUES('days', 30) ON CONFLICT DO NOTHING",
):
    run(statement)


def setting(key):
    return rows("SELECT value FROM settings WHERE key=?", key)[0][0]


def add_user(uid):
    run("INSERT INTO users(id) VALUES(?) ON CONFLICT DO NOTHING", uid)


def is_premium(uid):
    r = rows("SELECT premium_until FROM users WHERE id=?", uid)
    return bool(r) and r[0][0] > time.time()


def give_premium(uid, days):
    add_user(uid)
    old = rows("SELECT premium_until FROM users WHERE id=?", uid)[0][0]
    until = int(max(old, time.time())) + days * 86400
    run("UPDATE users SET premium_until=? WHERE id=?", until, uid)


def is_admin(uid):
    return uid == OWNER_ID or bool(rows("SELECT 1 FROM admins WHERE id=?", uid))


class IsAdmin(BaseFilter):
    async def __call__(self, event):
        return is_admin(event.from_user.id)


# ---------- TUGMALAR ----------
def kb(*items):
    """Har bir element: (matn, buyruq) yoki (matn, https://havola)"""
    buttons = []
    for text, data in items:
        if data.startswith("https://"):
            buttons.append([InlineKeyboardButton(text=text, url=data)])
        else:
            buttons.append([InlineKeyboardButton(text=text, callback_data=data)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


ADMIN_MENU = kb(("🎬 Kino qo'shish", "a:add"), ("🗑 Kino o'chirish", "a:del"),
                ("📊 Statistika", "a:stat"), ("📨 Xabar yuborish", "a:send"),
                ("📢 Kanallar", "a:ch"), ("⭐ Premium obuna sozlamalari", "a:prem"),
                ("👤 Admin sozlamalari", "a:adm"))
BACK = ("⬅️ Orqaga", "a:home")
PREMIUM_MENU = kb(("Narxni belgilash", "a:price"), ("Muddatni belgilash", "a:days"),
                  ("Premium berish", "a:give"), ("Premiumni bekor qilish", "a:take"),
                  ("Premium a'zolar", "a:plist"), BACK)
ADMINS_MENU = kb(("Admin qo'shish", "a:addadm"), ("Adminni o'chirish", "a:deladm"),
                 ("Adminlar ro'yxati", "a:admlist"), BACK)
CHANNEL_MENU = kb(("Kanal qo'shish", "a:addch"), ("Kanalni o'chirish", "a:delch"),
                  ("Kanallar ro'yxati", "a:chlist"), BACK)


class S(StatesGroup):
    video = State()
    title = State()
    code = State()
    access = State()
    delete = State()
    send = State()
    add_channel = State()
    del_channel = State()
    price = State()
    days = State()
    give = State()
    take = State()
    add_admin = State()
    del_admin = State()


user = Router()
admin = Router()
admin.message.filter(IsAdmin())
admin.callback_query.filter(IsAdmin())


# ---------- MAJBURIY OBUNA ----------
async def not_joined(bot, uid):
    if is_premium(uid) or is_admin(uid):
        return []
    result = []
    for chat_id, link in rows("SELECT chat_id, link FROM channels"):
        try:
            m = await bot.get_chat_member(chat_id, uid)
            if m.status in ("left", "kicked") or (m.status == "restricted" and not m.is_member):
                result.append(link)
        except TelegramAPIError as e:
            logging.warning("Kanalni tekshirib bo'lmadi %s: %s", chat_id, e)
            result.append(link)
    return result


def join_kb(links):
    items = [(f"Kanal {i}", link) for i, link in enumerate(links, 1)]
    return kb(*items, ("✅ Tekshirish", "check"))


# ---------- FOYDALANUVCHI ----------
@user.message(CommandStart())
async def start(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    add_user(m.from_user.id)
    links = await not_joined(bot, m.from_user.id)
    if links:
        await m.answer("Botdan foydalanish uchun kanallarga a'zo bo'ling.", reply_markup=join_kb(links))
    else:
        await m.answer("Assalomu alaykum! Kino kodini yuboring.")


@user.callback_query(F.data == "check")
async def check(c: CallbackQuery, bot: Bot):
    if await not_joined(bot, c.from_user.id):
        await c.answer("Hali hamma kanalga a'zo bo'lmadingiz.", show_alert=True)
    else:
        await c.message.answer("Rahmat! Endi kino kodini yuboring.")
        await c.answer()


@user.callback_query(F.data == "premium")
async def buy(c: CallbackQuery):
    add_user(c.from_user.id)
    price, days = setting("price"), setting("days")
    await c.message.answer_invoice(
        title="Premium obuna",
        description=f"{days} kun: majburiy obunasiz va premium kinolar.",
        payload=f"premium:{days}",
        currency="XTR",  # Telegram Stars
        prices=[LabeledPrice(label="Premium", amount=price)],
        provider_token="",
    )
    await c.answer()


@user.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@user.message(F.successful_payment)
async def paid(m: Message):
    days = int(m.successful_payment.invoice_payload.split(":")[1])
    give_premium(m.from_user.id, days)
    logging.info("To'lov: user=%s id=%s", m.from_user.id,
                 m.successful_payment.telegram_payment_charge_id)
    await m.answer(f"⭐ Premium {days} kunga yoqildi!")


@user.message(Command("premium"))
async def premium_info(m: Message):
    await m.answer("Premium obuna olish uchun tugmani bosing.",
                   reply_markup=kb(("⭐ Premium olish", "premium")))


@user.message(Command("paysupport"))
async def pay_support(m: Message):
    await m.answer(f"To'lov bo'yicha savollar uchun admin: tg://user?id={OWNER_ID}")


@user.message(Command("id"))
async def my_id(m: Message):
    await m.answer(f"Sizning ID raqamingiz: {m.from_user.id}")


# ---------- ADMIN PANEL ----------
@admin.message(Command("admin"))
async def panel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Admin panel", reply_markup=ADMIN_MENU)


ASK = {
    "add": (S.video, "Kino videosini yuboring."),
    "del": (S.delete, "O'chiriladigan kino kodini yozing."),
    "send": (S.send, "Hammaga yuboriladigan xabarni yuboring."),
    "addch": (S.add_channel, "Avval botni kanalga admin qiling.\nOchiq kanal: @kanal_nomi\n"
                             "Yopiq kanal: -100... https://t.me/+havola"),
    "delch": (S.del_channel, "O'chiriladigan kanalni yozing (@nom yoki -100...)."),
    "price": (S.price, "Yangi narxni yozing (Stars soni)."),
    "days": (S.days, "Premium necha kun bo'lsin?"),
    "give": (S.give, "Foydalanuvchi ID raqamini yozing."),
    "take": (S.take, "Foydalanuvchi ID raqamini yozing."),
    "addadm": (S.add_admin, "Yangi admin ID raqamini yozing."),
    "deladm": (S.del_admin, "O'chiriladigan admin ID raqamini yozing."),
}


@admin.callback_query(F.data.startswith("a:"))
async def menu(c: CallbackQuery, state: FSMContext):
    action = c.data[2:]
    await state.clear()
    await c.answer()
    out = c.message.answer
    if action in ("adm", "addadm", "deladm", "admlist") and c.from_user.id != OWNER_ID:
        await out("Bu bo'lim faqat bosh admin uchun.")
    elif action in ASK:
        new_state, text = ASK[action]
        await state.set_state(new_state)
        await out(text + "\n\nBekor qilish: /admin")
    elif action == "home":
        await out("Admin panel", reply_markup=ADMIN_MENU)
    elif action == "prem":
        await out(f"Narx: {setting('price')} Stars, muddat: {setting('days')} kun",
                  reply_markup=PREMIUM_MENU)
    elif action == "adm":
        await out("Admin sozlamalari", reply_markup=ADMINS_MENU)
    elif action == "ch":
        await out("Kanallar", reply_markup=CHANNEL_MENU)
    elif action == "stat":
        users = rows("SELECT COUNT(*) FROM users")[0][0]
        films = rows("SELECT COUNT(*) FROM films")[0][0]
        prem = rows("SELECT COUNT(*) FROM users WHERE premium_until>?", time.time())[0][0]
        await out(f"Foydalanuvchilar: {users}\nPremium: {prem}\nKinolar: {films}")
    elif action == "plist":
        data = rows("SELECT id, premium_until FROM users WHERE premium_until>? LIMIT 50", time.time())
        text = "\n".join(f"{i} — {time.strftime('%d.%m.%Y', time.localtime(t))} gacha" for i, t in data)
        await out(text or "Premium a'zolar yo'q.")
    elif action == "admlist":
        ids = [OWNER_ID] + [r[0] for r in rows("SELECT id FROM admins")]
        await out("\n".join(map(str, ids)))
    elif action == "chlist":
        await out("\n".join(f"{a} — {b}" for a, b in rows("SELECT * FROM channels")) or "Kanal yo'q.")


@admin.message(S.video, F.video | F.document)
async def got_video(m: Message, state: FSMContext):
    file_id = m.video.file_id if m.video else m.document.file_id
    await state.update_data(file_id=file_id, kind="video" if m.video else "document")
    await state.set_state(S.title)
    await m.answer("Kino nomini yozing.")


@admin.message(S.title, F.text)
async def got_title(m: Message, state: FSMContext):
    await state.update_data(title=m.text[:200])
    await state.set_state(S.code)
    await m.answer("Kino kodini yozing (masalan 125).")


@admin.message(S.code, F.text)
async def got_code(m: Message, state: FSMContext):
    code = m.text.strip()
    if rows("SELECT 1 FROM films WHERE code=?", code):
        await m.answer("Bu kod band, boshqasini yozing.")
        return
    await state.update_data(code=code)
    await state.set_state(S.access)
    await m.answer("Faqat premium uchunmi? ha yoki yo'q deb yozing.")


@admin.message(S.access, F.text)
async def got_access(m: Message, state: FSMContext):
    answer = m.text.strip().lower()
    if answer not in ("ha", "yo'q", "yoq", "yo‘q", "yo’q"):
        await m.answer("ha yoki yo'q deb yozing.")
        return
    d = await state.get_data()
    run("INSERT INTO films VALUES(?,?,?,?,?)",
        d["code"], d["title"], d["file_id"], d["kind"], int(answer == "ha"))
    await state.clear()
    await m.answer(f"Saqlandi. Kodi: {d['code']}", reply_markup=ADMIN_MENU)


@admin.message(S.send)
async def broadcast(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Yuborilmoqda...")
    sent = 0
    for (uid,) in rows("SELECT id FROM users"):
        try:
            try:
                await m.copy_to(uid)
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                await m.copy_to(uid)
            sent += 1
        except TelegramAPIError:
            pass  # botni bloklagan foydalanuvchilar
        await asyncio.sleep(0.05)
    await m.answer(f"Yuborildi: {sent} ta.", reply_markup=ADMIN_MENU)


@admin.message(S.delete, F.text)
async def delete_film(m: Message, state: FSMContext):
    n = run("DELETE FROM films WHERE code=?", m.text.strip()).rowcount
    await state.clear()
    await m.answer("O'chirildi." if n else "Bunday kod yo'q.", reply_markup=ADMIN_MENU)


@admin.message(S.add_channel, F.text)
async def add_channel(m: Message, state: FSMContext, bot: Bot):
    parts = m.text.split()
    if len(parts) == 1 and parts[0].startswith("@"):
        chat_id, link = parts[0], "https://t.me/" + parts[0][1:]
    elif len(parts) == 2 and parts[1].startswith("https://"):
        chat_id, link = parts
    else:
        await m.answer("Format noto'g'ri. Masalan: @kanal_nomi")
        return
    try:
        me = await bot.get_chat_member(chat_id, bot.id)
        if me.status != "administrator":
            raise ValueError
    except (TelegramAPIError, ValueError):
        await m.answer("Bot bu kanalda admin emas. Admin qilib, qayta yuboring.")
        return
    run("INSERT INTO channels VALUES(?,?) ON CONFLICT(chat_id) DO UPDATE SET link=excluded.link", chat_id, link)
    await state.clear()
    await m.answer("Kanal qo'shildi.", reply_markup=ADMIN_MENU)


@admin.message(S.del_channel, F.text)
async def del_channel(m: Message, state: FSMContext):
    n = run("DELETE FROM channels WHERE chat_id=?", m.text.strip()).rowcount
    await state.clear()
    await m.answer("O'chirildi." if n else "Bunday kanal yo'q.", reply_markup=ADMIN_MENU)


@admin.message(StateFilter(S.price, S.days, S.give, S.take, S.add_admin, S.del_admin), F.text)
async def number_input(m: Message, state: FSMContext):
    text = m.text.strip()
    if not (text.isdecimal() and 0 < int(text) < 10**15):
        await m.answer("Faqat musbat son yozing.")
        return
    n, current = int(text), await state.get_state()
    if current in (S.add_admin.state, S.del_admin.state) and m.from_user.id != OWNER_ID:
        return
    if (current == S.price.state and n > 10000) or (current == S.days.state and n > 3650):
        await m.answer("Juda katta son. Narx 10000 gacha, muddat 3650 kungacha.")
        return
    if current == S.price.state:
        run("UPDATE settings SET value=? WHERE key='price'", n)
    elif current == S.days.state:
        run("UPDATE settings SET value=? WHERE key='days'", n)
    elif current == S.give.state:
        give_premium(n, setting("days"))
    elif current == S.take.state:
        run("UPDATE users SET premium_until=0 WHERE id=?", n)
    elif current == S.add_admin.state:
        run("INSERT INTO admins VALUES(?) ON CONFLICT DO NOTHING", n)
    else:
        run("DELETE FROM admins WHERE id=?", n)
    await state.clear()
    await m.answer("Bajarildi.", reply_markup=ADMIN_MENU)


# ---------- KINO QIDIRISH (eng oxirida turishi kerak) ----------
search = Router()


@search.message(StateFilter(None), F.text)
async def find_film(m: Message, bot: Bot):
    add_user(m.from_user.id)
    links = await not_joined(bot, m.from_user.id)
    if links:
        await m.answer("Avval kanallarga a'zo bo'ling.", reply_markup=join_kb(links))
        return
    found = rows("SELECT title, file_id, kind, premium FROM films WHERE code=?", m.text.strip())
    if not found:
        await m.answer("Bunday kodli kino topilmadi.")
        return
    title, file_id, kind, premium = found[0]
    if premium and not (is_premium(m.from_user.id) or is_admin(m.from_user.id)):
        await m.answer("Bu kino faqat premium a'zolar uchun.",
                       reply_markup=kb(("⭐ Premium olish", "premium")))
        return
    send = m.answer_video if kind == "video" else m.answer_document
    await send(file_id, caption=f"🎬 {title}\nKodi: {m.text.strip()}")


dp = Dispatcher()
for router in (user, admin, search):
    router.message.filter(F.chat.type == "private")
    dp.include_router(router)


# ---------- WEB-SERVER (UptimeRobot uchun) ----------
async def health(request):
    return web.Response(text="Bot ishlayapti")


async def start_web():
    app = web.Application()
    app.router.add_get("/", health)  # HEAD so'roviga ham javob beradi
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logging.info("Web-server %s portida ishga tushdi", port)
    return runner


async def main():
    if ":" not in TOKEN or not OWNER_ID:
        raise SystemExit("BOT_TOKEN va OWNER_ID ni kiriting!")
    logging.basicConfig(level=logging.INFO)
    runner = await start_web()
    bot = Bot(TOKEN)
    try:
        await bot.delete_webhook()
        await dp.start_polling(bot)  # server ham shu vaqtda ishlab turadi
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
