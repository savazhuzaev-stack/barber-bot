from datetime import datetime, date, timedelta
import os
import sqlite3
import threading
import time as pytime
import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Response

DB_PATH = "booking.db"

BOT_TOKEN = os.getenv("BOT_TOKEN", "9283460950:AAG3SZA9NdouploSMPHh5MMj62PGcFxSyLM")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "6254164431,7363866811")
PROVIDER_SLUG = "Bekzodbek-barber"
PROVIDER_NAME = "Bekzodbek Barber"
PROVIDER_PHONE = os.getenv("PROVIDER_PHONE", "+998940207676")

USER_STATE: dict[str, dict] = {}
app = FastAPI(title="Barber Bot Healthcheck")


def get_admin_chat_ids() -> set[str]:
    return {x.strip() for x in str(ADMIN_CHAT_ID).split(",") if x.strip()}


def is_admin_chat(chat_id: str | int) -> bool:
    return str(chat_id) in get_admin_chat_ids()


@app.get("/")
def root():
    return {"status": "ok", "bot": "Barberbek007_bot"}


@app.head("/")
def root_head():
    return Response(status_code=200)


@app.get("/health")
def health():
    return {"status": "healthy"}


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS providers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                service_name TEXT NOT NULL,
                duration_min INTEGER NOT NULL DEFAULT 30,
                work_start TEXT NOT NULL DEFAULT '09:00',
                work_end TEXT NOT NULL DEFAULT '22:00'
            );

            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
                client_name TEXT NOT NULL,
                client_phone TEXT NOT NULL,
                client_chat_id TEXT,
                booking_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                reminded INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS blocked_slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
                block_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                UNIQUE(provider_id, block_date, start_time)
            );
            """
        )

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(providers);").fetchall()}
        if "phone" not in cols:
            conn.execute("ALTER TABLE providers ADD COLUMN phone TEXT NOT NULL DEFAULT '';")

        exists = conn.execute(
            "SELECT 1 FROM providers WHERE slug = ?", (PROVIDER_SLUG,)
        ).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO providers (slug, name, phone, service_name, duration_min, work_start, work_end)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (PROVIDER_SLUG, PROVIDER_NAME, PROVIDER_PHONE, "Soch olish", 30, "09:00", "22:00"),
            )

        conn.execute(
            """
            UPDATE providers
            SET name = ?, phone = ?, work_start = ?, work_end = ?
            WHERE slug IN (?, 'alisher-barber', 'Bekzodbek-barber')
            """,
            (PROVIDER_NAME, PROVIDER_PHONE, "09:00", "22:00", PROVIDER_SLUG),
        )


def tg_api(method: str, payload: dict) -> dict:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    try:
        r = requests.post(url, json=payload, timeout=15)
        return r.json()
    except Exception as e:
        print("Telegram API xato:", e)
        return {}


def send_msg(chat_id: str | int, text: str, reply_markup: dict | None = None) -> None:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    tg_api("sendMessage", payload)


def main_menu_keyboard(is_admin: bool = False) -> dict:
    rows = [
        [{"text": "✂️ Navbatga yozilish"}, {"text": "🕒 Bo‘sh vaqtlar"}],
        [{"text": "📋 Navbatlarim"}],
    ]
    if is_admin:
        rows.append([{"text": "📊 Bugungi navbatlar (Usta)"}, {"text": "🚫 Vaqtni yopish / ochish"}])
    return {"keyboard": rows, "resize_keyboard": True}


def get_all_day_slots(provider: sqlite3.Row, target_date: date) -> list[str]:
    start_dt = datetime.strptime(f"{target_date.isoformat()} {provider['work_start']}", "%Y-%m-%d %H:%M")
    end_dt = datetime.strptime(f"{target_date.isoformat()} {provider['work_end']}", "%Y-%m-%d %H:%M")
    step = timedelta(minutes=provider["duration_min"])
    slots: list[str] = []
    cur = start_dt
    while cur + step <= end_dt:
        slots.append(cur.strftime("%H:%M"))
        cur += step
    return slots


def get_booked_slots(provider_id: int, target_date: date) -> set[str]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT start_time FROM bookings
            WHERE provider_id = ? AND booking_date = ? AND status != 'cancelled'
            """,
            (provider_id, target_date.isoformat()),
        ).fetchall()
    return {r["start_time"] for r in rows}


def get_blocked_slots(provider_id: int, target_date: date) -> set[str]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT start_time FROM blocked_slots
            WHERE provider_id = ? AND block_date = ?
            """,
            (provider_id, target_date.isoformat()),
        ).fetchall()
    return {r["start_time"] for r in rows}


def get_free_slots(provider: sqlite3.Row, target_date: date) -> list[str]:
    booked = get_booked_slots(provider["id"], target_date)
    blocked = get_blocked_slots(provider["id"], target_date)
    now = datetime.now()

    slots: list[str] = []
    for hm in get_all_day_slots(provider, target_date):
        slot_dt = datetime.strptime(f"{target_date.isoformat()} {hm}", "%Y-%m-%d %H:%M")
        if target_date == date.today() and slot_dt <= now:
            continue
        if hm not in booked and hm not in blocked:
            slots.append(hm)
    return slots


def date_buttons(prefix: str = "date") -> dict:
    today = date.today()
    buttons, row = [], []
    for i in range(7):
        d = today + timedelta(days=i)
        label = "Bugun" if i == 0 else ("Ertaga" if i == 1 else d.strftime("%d.%m"))
        row.append({"text": f"{label} ({d.strftime('%d.%m')})", "callback_data": f"{prefix}:{d.isoformat()}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return {"inline_keyboard": buttons}


def slot_buttons(slots: list[str]) -> dict:
    buttons, row = [], []
    for s in slots:
        row.append({"text": s, "callback_data": f"slot:{s}"})
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "⬅️ Sanani o‘zgartirish", "callback_data": "back_date"}])
    return {"inline_keyboard": buttons}


def admin_slot_manage_keyboard(provider: sqlite3.Row, target_date: date) -> dict:
    booked = get_booked_slots(provider["id"], target_date)
    blocked = get_blocked_slots(provider["id"], target_date)
    d_str = target_date.isoformat()

    buttons, row = [], []
    for hm in get_all_day_slots(provider, target_date):
        if hm in booked:
            label = f"👤 {hm}"
            cb = f"noop_booked:{hm}"
        elif hm in blocked:
            label = f"🚫 {hm}"
            cb = f"unblock:{d_str}:{hm}"
        else:
            label = f"✅ {hm}"
            cb = f"block:{d_str}:{hm}"
        row.append({"text": label, "callback_data": cb})
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "⬅️ Boshqa sana", "callback_data": "blk_dates"}])
    return {"inline_keyboard": buttons}


def notify_admin_booking(booking_id: int, name: str, phone: str, b_date: str, time_range: str) -> None:
    text = (
        f"🆕 <b>Yangi navbat #{booking_id}</b>\n\n"
        f"👤 Mijoz: <b>{name}</b>\n"
        f"📞 Tel: <code>{phone}</code>\n"
        f"📅 Sana: <b>{b_date}</b>\n"
        f"⏰ Vaqt: <b>{time_range}</b>\n"
        f"⏳ Holat: Kutilmoqda"
    )
    markup = {
        "inline_keyboard": [[
            {"text": "✅ Tasdiqlash", "callback_data": f"confirm:{booking_id}"},
            {"text": "❌ Bekor qilish", "callback_data": f"cancel:{booking_id}"},
        ]]
    }
    for admin_id in get_admin_chat_ids():
        send_msg(admin_id, text, markup)


def send_client_bookings(chat_id: str) -> None:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.id, b.booking_date, b.start_time, b.end_time, b.status,
                   p.name AS provider_name, p.phone AS provider_phone
            FROM bookings b
            JOIN providers p ON p.id = b.provider_id
            WHERE b.client_chat_id = ?
            ORDER BY b.booking_date DESC, b.start_time DESC
            LIMIT 10
            """,
            (chat_id,),
        ).fetchall()

    if not rows:
        send_msg(chat_id, "Sizda hali navbatlar yo‘q. <b>✂️ Navbatga yozilish</b> tugmasini bosing.")
        return

    st_map = {"pending": "⏳ Kutilmoqda", "confirmed": "✅ Tasdiqlangan", "cancelled": "❌ Bekor qilingan"}
    lines = ["📋 <b>Sizning oxirgi navbatlaringiz:</b>\n"]
    for r in rows:
        phone_line = f"\n  📞 Usta tel: <code>{r['provider_phone']}</code>" if r["provider_phone"] else ""
        lines.append(
            f"• <b>#{r['id']}</b> — {r['provider_name']}{phone_line}\n"
            f"  📅 {r['booking_date']} | ⏰ {r['start_time']}-{r['end_time']} | {st_map.get(r['status'], r['status'])}"
        )
    send_msg(chat_id, "\n".join(lines))


def send_admin_today_bookings(chat_id: str) -> None:
    today_str = date.today().isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, client_name, client_phone, start_time, end_time, status
            FROM bookings
            WHERE booking_date = ?
            ORDER BY start_time ASC
            """,
            (today_str,),
        ).fetchall()

    if not rows:
        send_msg(chat_id, f"📅 Bugun ({today_str}) uchun navbatlar yo‘q.")
        return

    st_map = {"pending": "⏳", "confirmed": "✅", "cancelled": "❌"}
    lines = [f"📊 <b>Bugungi navbatlar ({today_str}):</b>\n"]
    for r in rows:
        lines.append(
            f"{st_map.get(r['status'], '')} <b>#{r['id']}</b> {r['start_time']}-{r['end_time']} — "
            f"<b>{r['client_name']}</b> (<code>{r['client_phone']}</code>)"
        )
    send_msg(chat_id, "\n".join(lines))


def check_reminders() -> None:
    now = datetime.now()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.id, b.client_name, b.client_chat_id, b.booking_date, b.start_time,
                   p.name AS provider_name, p.phone AS provider_phone
            FROM bookings b
            JOIN providers p ON p.id = b.provider_id
            WHERE b.status IN ('confirmed', 'pending') AND b.reminded = 0 AND b.client_chat_id IS NOT NULL
            """
        ).fetchall()

        for r in rows:
            visit_dt = datetime.strptime(f"{r['booking_date']} {r['start_time']}", "%Y-%m-%d %H:%M")
            diff_min = (visit_dt - now).total_seconds() / 60
            if 0 < diff_min <= 60:
                phone_part = f"\n📞 Tel: <code>{r['provider_phone']}</code>" if r["provider_phone"] else ""
                send_msg(
                    r["client_chat_id"],
                    f"⏰ <b>Eslatma!</b>\n\n"
                    f"Hurmatli <b>{r['client_name']}</b>, <b>{r['provider_name']}</b> ga "
                    f"navbatingizga 1 soatdan kam vaqt qoldi!\n"
                    f"📅 {r['booking_date']} soat <b>{r['start_time']}</b>{phone_part}",
                )
                conn.execute("UPDATE bookings SET reminded = 1 WHERE id = ?", (r["id"],))


def handle_message(msg: dict) -> None:
    if "text" not in msg:
        return
    chat_id = str(msg["chat"]["id"])
    text = msg["text"].strip()
    is_admin = is_admin_chat(chat_id)

    with get_conn() as conn:
        provider = conn.execute("SELECT * FROM providers WHERE slug = ?", (PROVIDER_SLUG,)).fetchone()

    if text.startswith("/start") or text == "Bosh menyu":
        USER_STATE.pop(chat_id, None)
        phone_line = f"\n📞 Tel: <code>{provider['phone']}</code>" if provider["phone"] else ""
        send_msg(
            chat_id,
            f"Assalomu alaykum! <b>{provider['name']}</b> ({provider['service_name']}, {provider['duration_min']} daq) "
            f"rasmiy navbat botiga xush kelibsiz.{phone_line}\n\nQuyidagi tugma orqali o‘zingizga qulay vaqtni tanlang:",
            main_menu_keyboard(is_admin),
        )
        return

    if text == "✂️ Navbatga yozilish":
        USER_STATE[chat_id] = {"step": "choosing_date"}
        send_msg(chat_id, "📅 <b>Sanani tanlang:</b>", date_buttons("date"))
        return

    if text == "🕒 Bo‘sh vaqtlar":
        send_msg(
            chat_id,
            "🕒 <b>Bo‘sh vaqtlarni ko‘rish uchun sanani tanlang:</b>",
            date_buttons("view_date"),
        )
        return

    if text == "📋 Navbatlarim":
        send_client_bookings(chat_id)
        return

    if text in ("📊 Bugungi navbatlar (Usta)", "/bookings") and is_admin:
        send_admin_today_bookings(chat_id)
        return

    if text == "🚫 Vaqtni yopish / ochish" and is_admin:
        send_msg(
            chat_id,
            "🚫 <b>Soatlarni boshqarish uchun sanani tanlang:</b>\n"
            "<code>✅</code> — ochiq | <code>🚫</code> — yopiq | <code>👤</code> — navbat bor",
            date_buttons("blk_date"),
        )
        return

    state = USER_STATE.get(chat_id)
    if not state:
        send_msg(chat_id, "Navbatga yozilish uchun <b>✂️ Navbatga yozilish</b> tugmasini bosing.", main_menu_keyboard(is_admin))
        return

    if state.get("step") == "waiting_name":
        if len(text) < 2:
            send_msg(chat_id, "Ismingizni kamida 2 ta harf bilan kiriting:")
            return
        state["name"] = text
        state["step"] = "waiting_phone"
        send_msg(chat_id, "📞 Telefon raqamingizni kiriting (masalan: <code>+998 90 123 45 67</code>):")
        return

    if state.get("step") == "waiting_phone":
        if len(text) < 7:
            send_msg(chat_id, "Telefon raqamni to‘g‘ri kiriting:")
            return

        b_date_str = state["date"]
        start_hm = state["slot"]
        client_name = state["name"]
        client_phone = text

        free_slots = get_free_slots(provider, date.fromisoformat(b_date_str))
        if start_hm not in free_slots:
            USER_STATE.pop(chat_id, None)
            send_msg(chat_id, "😔 Afsuski, bu vaqt band bo‘lib qoldi yoki yopilgan. Qaytadan tanlang.", main_menu_keyboard(is_admin))
            return

        end_hm = (
            datetime.strptime(f"{b_date_str} {start_hm}", "%Y-%m-%d %H:%M")
            + timedelta(minutes=provider["duration_min"])
        ).strftime("%H:%M")

        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO bookings (
                    provider_id, client_name, client_phone, client_chat_id,
                    booking_date, start_time, end_time, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    provider["id"],
                    client_name,
                    client_phone,
                    chat_id,
                    b_date_str,
                    start_hm,
                    end_hm,
                    datetime.utcnow().isoformat(),
                ),
            )
            booking_id = cur.lastrowid

        USER_STATE.pop(chat_id, None)
        send_msg(
            chat_id,
            f"✅ <b>Arizangiz qabul qilindi (#{booking_id})!</b>\n\n"
            f"👤 Ism: <b>{client_name}</b>\n"
            f"📅 Sana: <b>{b_date_str}</b>\n"
            f"⏰ Vaqt: <b>{start_hm}-{end_hm}</b>\n"
            f"⏳ Holat: Usta tasdiqlashi kutilmoqda.",
            main_menu_keyboard(is_admin),
        )
        notify_admin_booking(booking_id, client_name, client_phone, b_date_str, f"{start_hm}-{end_hm}")


def handle_callback(cb: dict) -> None:
    chat_id = str(cb["message"]["chat"]["id"])
    data = cb.get("data", "")
    cb_id = cb["id"]

    with get_conn() as conn:
        provider = conn.execute("SELECT * FROM providers WHERE slug = ?", (PROVIDER_SLUG,)).fetchone()

    if data == "back_date":
        USER_STATE[chat_id] = {"step": "choosing_date"}
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": "📅 <b>Sanani tanlang:</b>",
                "parse_mode": "HTML",
                "reply_markup": date_buttons("date"),
            },
        )
        return

    if data.startswith("view_date:"):
        chosen_date = data.split(":", 1)[1]
        d_obj = date.fromisoformat(chosen_date)
        free = get_free_slots(provider, d_obj)
        booked = sorted(get_booked_slots(provider["id"], d_obj))
        blocked = sorted(get_blocked_slots(provider["id"], d_obj))
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})

        free_txt = ", ".join(free) if free else "Bo‘sh vaqt yo‘q"
        booked_txt = ", ".join(booked) if booked else "Yo‘q"
        blocked_txt = ", ".join(blocked) if blocked else "Yo‘q"

        markup = {
            "inline_keyboard": [
                [{"text": "✂️ Shu kunga yozilish", "callback_data": f"date:{chosen_date}"}],
                [{"text": "⬅️ Boshqa sana", "callback_data": "view_dates"}],
            ]
        }
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": (
                    f"🕒 <b>{chosen_date} holati:</b>\n\n"
                    f"✅ <b>Bo‘sh:</b> {free_txt}\n"
                    f"👤 <b>Band:</b> {booked_txt}\n"
                    f"🚫 <b>Yopiq:</b> {blocked_txt}"
                ),
                "parse_mode": "HTML",
                "reply_markup": markup,
            },
        )
        return

    if data == "view_dates":
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": "🕒 <b>Bo‘sh vaqtlarni ko‘rish uchun sanani tanlang:</b>",
                "parse_mode": "HTML",
                "reply_markup": date_buttons("view_date"),
            },
        )
        return

    if data.startswith("date:"):
        chosen_date = data.split(":", 1)[1]
        slots = get_free_slots(provider, date.fromisoformat(chosen_date))
        USER_STATE[chat_id] = {"step": "choosing_slot", "date": chosen_date}
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})
        if not slots:
            tg_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": cb["message"]["message_id"],
                    "text": f"😔 <b>{chosen_date}</b> sanasida bo‘sh vaqt qolmagan. Boshqa sana tanlang:",
                    "parse_mode": "HTML",
                    "reply_markup": date_buttons("date"),
                },
            )
            return

        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": f"📅 Sana: <b>{chosen_date}</b>\n⏰ <b>Bo‘sh vaqtni tanlang:</b>",
                "parse_mode": "HTML",
                "reply_markup": slot_buttons(slots),
            },
        )
        return

    if data.startswith("slot:"):
        chosen_slot = data.split(":", 1)[1]
        state = USER_STATE.get(chat_id)
        if not state or "date" not in state:
            state = {"date": date.today().isoformat()}
            USER_STATE[chat_id] = state
        state["slot"] = chosen_slot
        state["step"] = "waiting_name"
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id, "text": f"Vaqt: {chosen_slot}"})
        send_msg(chat_id, f"Tanlandi: <b>{state['date']}</b> soat <b>{chosen_slot}</b>.\n\n👤 Ismingizni kiriting:")
        return

    if is_admin_chat(chat_id) and data == "blk_dates":
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": "🚫 <b>Soatlarni boshqarish uchun sanani tanlang:</b>",
                "parse_mode": "HTML",
                "reply_markup": date_buttons("blk_date"),
            },
        )
        return

    if is_admin_chat(chat_id) and data.startswith("blk_date:"):
        d_str = data.split(":", 1)[1]
        d_obj = date.fromisoformat(d_str)
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id})
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": (
                    f"🚫 <b>{d_str}</b> soatlarini boshqarish:\n"
                    "<code>✅</code> — ochiq (bosilsa yopiladi)\n"
                    "<code>🚫</code> — yopiq (bosilsa ochiladi)\n"
                    "<code>👤</code> — navbat bor"
                ),
                "parse_mode": "HTML",
                "reply_markup": admin_slot_manage_keyboard(provider, d_obj),
            },
        )
        return

    if is_admin_chat(chat_id) and data.startswith(("block:", "unblock:")):
        action, d_str, hm = data.split(":", 2)
        d_obj = date.fromisoformat(d_str)
        with get_conn() as conn:
            if action == "block":
                conn.execute(
                    "INSERT OR IGNORE INTO blocked_slots (provider_id, block_date, start_time) VALUES (?, ?, ?)",
                    (provider["id"], d_str, hm),
                )
                ans = f"🚫 {hm} yopildi"
            else:
                conn.execute(
                    "DELETE FROM blocked_slots WHERE provider_id = ? AND block_date = ? AND start_time = ?",
                    (provider["id"], d_str, hm),
                )
                ans = f"✅ {hm} ochildi"
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id, "text": ans})
        tg_api(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "reply_markup": admin_slot_manage_keyboard(provider, d_obj),
            },
        )
        return

    if data.startswith("noop_booked:"):
        hm = data.split(":", 1)[1]
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id, "text": f"{hm} da navbat bor"})
        return

    if data.startswith(("confirm:", "cancel:")) and is_admin_chat(chat_id):
        action, booking_id_str = data.split(":", 1)
        booking_id = int(booking_id_str)
        new_status = "confirmed" if action == "confirm" else "cancelled"

        with get_conn() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            provider_row = conn.execute("SELECT name, phone FROM providers WHERE slug = ?", (PROVIDER_SLUG,)).fetchone()
            conn.execute("UPDATE bookings SET status = ? WHERE id = ?", (new_status, booking_id))

        status_text = "✅ Tasdiqlandi" if action == "confirm" else "❌ Bekor qilindi"
        tg_api("answerCallbackQuery", {"callback_query_id": cb_id, "text": status_text})
        tg_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": cb["message"]["message_id"],
                "text": f"{cb['message']['text']}\n\n<b>Holat: {status_text}</b>",
                "parse_mode": "HTML",
            },
        )

        if row and row["client_chat_id"]:
            p_phone = provider_row["phone"] if provider_row and provider_row["phone"] else PROVIDER_PHONE
            phone_line = f"\n📞 Usta tel: <code>{p_phone}</code>" if p_phone else ""
            if action == "confirm":
                send_msg(
                    row["client_chat_id"],
                    f"🎉 <b>Navbatingiz tasdiqlandi!</b>\n\n"
                    f"💈 Usta: <b>{PROVIDER_NAME}</b>{phone_line}\n"
                    f"📅 Sana: <b>{row['booking_date']}</b>\n"
                    f"⏰ Vaqt: <b>{row['start_time']}-{row['end_time']}</b>\n\nSizni kutib qolamiz!",
                )
            else:
                send_msg(
                    row["client_chat_id"],
                    f"😔 <b>Afsuski, navbatingiz bekor qilindi.</b>\n\n"
                    f"📅 Sana: {row['booking_date']} ({row['start_time']}-{row['end_time']}){phone_line}\n"
                    f"<b>✂️ Navbatga yozilish</b> tugmasi orqali boshqa vaqt tanlang.",
                )


def polling_loop() -> None:
    init_db()
    scheduler = BackgroundScheduler()
    scheduler.add_job(check_reminders, "interval", minutes=1)
    scheduler.start()

    tg_api("deleteWebhook", {"drop_pending_updates": False})

    offset = 0
    while True:
        try:
            res = requests.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
                params={"offset": offset, "timeout": 25},
                timeout=30,
            ).json()
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    handle_message(upd["message"])
                elif "callback_query" in upd:
                    handle_callback(upd["callback_query"])
        except Exception as e:
            print("Polling xato:", e)
            pytime.sleep(3)


@app.on_event("startup")
def on_startup():
    threading.Thread(target=polling_loop, daemon=True).start()
