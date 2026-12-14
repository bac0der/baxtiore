import asyncio
import html
import logging
import os
from datetime import datetime, timedelta
from dotenv import load_dotenv
from aiohttp import web

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

from database import (
    TZ,
    BOOKING_STATUSES,
    get_settings,
    get_home_service_settings,
    get_service_home_extra_price,
    format_price,
    normalize_phone,
    get_user_profile,
    save_user_profile,
    is_user_banned,
    get_available_slots,
    book_slot_atomic,
    get_user_bookings,
    get_booking_info,
    update_booking_status,
    cancel_booking,
    get_due_reminders,
    mark_reminded,
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("barbershop_bot")
router = Router()


def parse_admin_ids() -> list[int]:
    """ADMIN_CHAT_ID (yoki ADMIN_IDS) muhit o'zgaruvchisidan bitta yoki bir nechta admin ID oladi."""
    raw = os.getenv("ADMIN_CHAT_ID") or os.getenv("ADMIN_IDS") or ""
    ids: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            uid = int(part)
            if uid not in ids:
                ids.append(uid)
        except ValueError:
            logger.warning(f"Noto'g'ri ADMIN_CHAT_ID qiymati e'tiborsiz qoldirildi: {part}")
    return ids


ADMIN_CHAT_IDS = parse_admin_ids()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_CHAT_IDS


def esc(val) -> str:
    return html.escape(str(val or ""))


def build_admin_status_kb(date_str: str, barber_id: str, booking_id: str, current_status: str) -> InlineKeyboardMarkup | None:
    if current_status == "cancelled":
        return None
    row1 = []
    if current_status != "contacted":
        row1.append(
            InlineKeyboardButton(
                text="📞 Bog'lanildi",
                callback_data=f"admst:contacted:{date_str}:{barber_id}:{booking_id}",
            )
        )
    if current_status != "accepted":
        row1.append(
            InlineKeyboardButton(
                text="✅ Qabul qilindi",
                callback_data=f"admst:accepted:{date_str}:{barber_id}:{booking_id}",
            )
        )
    row2 = [
        InlineKeyboardButton(
            text="🏁 Yakunlandi",
            callback_data=f"admst:completed:{date_str}:{barber_id}:{booking_id}",
        ),
        InlineKeyboardButton(
            text="❌ Bekor qilindi",
            callback_data=f"admst:cancelled:{date_str}:{barber_id}:{booking_id}",
        ),
    ]
    rows = []
    if row1:
        rows.append(row1)
    rows.append(row2)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def format_admin_booking_text(booking: dict) -> str:
    status_code = booking.get("status", "confirmed")
    status_label = BOOKING_STATUSES.get(status_code, status_code)
    uname = f"@{esc(booking['username'])}" if booking.get("username") else "—"
    loc_type = booking.get("location_type", "salon")
    is_home = loc_type == "home"

    lines = [
        "🔔 <b>YANGI NAVBAT / BUYURTMA!</b>",
        f"📊 <b>Holat:</b> {esc(status_label)}",
        f"🎫 <b>Chek:</b> <code>{esc(booking.get('booking_id'))}</code>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"👤 <b>Mijoz:</b> {esc(booking.get('user_name'))}",
        f"🆔 <b>Telegram ID:</b> <code>{esc(booking.get('user_id'))}</code> ({uname})",
        f"📞 <b>Telefon:</b> <code>{esc(booking.get('phone'))}</code>",
        f"✂️ <b>Barber:</b> {esc(booking.get('barber_name'))}",
        f"💈 <b>Xizmat:</b> {esc(booking.get('service'))}",
        f"📅 <b>Sana va vaqt:</b> {esc(booking.get('date'))} | <b>{esc(booking.get('time'))}</b>",
    ]

    if is_home:
        extra = int(booking.get("extra_price", 0) or 0)
        lines.append("🏠 <b>Xizmat joyi:</b> Uyga chaqirish")
        if booking.get("address"):
            lines.append(f"📍 <b>Manzil:</b> {esc(booking.get('address'))}")
        lat = booking.get("latitude")
        lon = booking.get("longitude")
        if lat is not None and lon is not None:
            map_url = f"https://maps.google.com/?q={lat},{lon}"
            lines.append(f'🗺 <b>Xarita:</b> <a href="{map_url}">Google Maps da ochish</a> ({lat:.5f}, {lon:.5f})')
        if extra > 0:
            lines.append(f"➕ <b>Uyga chaqirish haqi:</b> +{format_price(extra)}")
    else:
        lines.append("🏢 <b>Xizmat joyi:</b> Salonda")

    lines.append(f"💰 <b>Jami summa:</b> <b>{format_price(booking.get('price', 0))}</b>")
    lines.append(f"🕒 <b>Yuborilgan vaqt:</b> {esc(booking.get('created_at', ''))}")
    return "\n".join(lines)


async def notify_admins_new_user(bot: Bot, profile: dict):
    if not ADMIN_CHAT_IDS:
        logger.warning("ADMIN_CHAT_ID sozlanmagan — yangi mijoz haqida xabar yuborilmadi.")
        return
    uname = f"@{esc(profile['username'])}" if profile.get("username") else "—"
    text = (
        "🆕 <b>YANGI MIJOZ RO'YXATDAN O'TDI / KONTAKT YANGILANDI</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Ism:</b> {esc(profile.get('full_name'))}\n"
        f"🆔 <b>Telegram ID:</b> <code>{esc(profile.get('user_id'))}</code> ({uname})\n"
        f"📞 <b>Telefon:</b> <code>{esc(profile.get('phone'))}</code>\n"
        f"🕒 <b>Vaqt:</b> {esc(profile.get('updated_at'))}"
    )
    for admin_id in ADMIN_CHAT_IDS:
        try:
            await bot.send_message(chat_id=admin_id, text=text, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Admin ({admin_id}) ga yangi mijoz xabarini yuborishda xato: {e}")


async def notify_admins_new_booking(bot: Bot, booking: dict):
    if not ADMIN_CHAT_IDS:
        logger.warning("ADMIN_CHAT_ID sozlanmagan — buyurtma haqida adminga xabar yuborilmadi.")
        return
    text = format_admin_booking_text(booking)
    kb = build_admin_status_kb(
        booking["date"],
        booking["barber_id"],
        booking["booking_id"],
        booking.get("status", "confirmed"),
    )
    for admin_id in ADMIN_CHAT_IDS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=text,
                reply_markup=kb,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            lat = booking.get("latitude")
            lon = booking.get("longitude")
            if booking.get("location_type") == "home" and lat is not None and lon is not None:
                await bot.send_location(chat_id=admin_id, latitude=float(lat), longitude=float(lon))
        except Exception as e:
            logger.error(f"Admin ({admin_id}) ga buyurtma xabarini yuborishda xato: {e}")


class BookingState(StatesGroup):
    choosing_service = State()
    choosing_barber = State()
    choosing_date = State()
    choosing_time = State()
    choosing_location_type = State()
    entering_home_address = State()
    entering_phone = State()


def client_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💈 Navbatga yozilish")],
            [KeyboardButton(text="✂️ Barberlar"), KeyboardButton(text="💰 Xizmatlar va Narxlar")],
            [KeyboardButton(text="📋 Mening navbatlarim"), KeyboardButton(text="📍 Manzil va Aloqa")],
        ],
        resize_keyboard=True,
    )


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    cfg = get_settings()
    shop_name = cfg.get("shop_info", {}).get("name", "Barbershop")
    await message.answer(
        f"Assalomu alaykum, <b>{esc(message.from_user.first_name)}</b>! 👋\n\n"
        f"<b>{esc(shop_name)}</b> rasmiy mijozlar botiga xush kelibsiz.\n"
        "Uydan turib o'zingizga ma'qul usta va bo'sh vaqtni tanlab navbat olishingiz mumkin:",
        reply_markup=client_menu_kb(),
        parse_mode="HTML",
    )


@router.message(Command("myid"))
async def cmd_my_id(message: Message):
    role = "Admin ✅" if is_admin(message.from_user.id) else "Mijoz"
    await message.answer(
        f"🆔 Sizning Telegram ID: <code>{message.from_user.id}</code>\n"
        f"👤 Rol: <b>{role}</b>",
        parse_mode="HTML",
    )


# ==================== 1. NAVBATGA YOZILISH OQIMI ====================

@router.message(F.text == "💈 Navbatga yozilish")
async def start_booking(message: Message, state: FSMContext):
    if is_user_banned(message.from_user.id):
        await message.answer("🚫 Sizning hisobingiz cheklangan. Ma'muriyat bilan bog'laning.")
        return

    await state.clear()
    cfg = get_settings()
    services = {
        s_id: s
        for s_id, s in cfg.get("services", {}).items()
        if isinstance(s, dict) and s.get("active", True) is not False
    }
    if not services:
        await message.answer("Hozircha xizmatlar mavjud emas.")
        return

    kb = [
        [
            InlineKeyboardButton(
                text=f"{s['name']} — {format_price(s['price'])} ({s['duration']} daq)",
                callback_data=f"srv:{s_id}",
            )
        ]
        for s_id, s in services.items()
    ]
    await state.set_state(BookingState.choosing_service)
    await message.answer(
        "1️⃣ <b>Xizmat turini tanlang:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("srv:"))
async def select_service(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    srv_id = callback.data.split(":", 1)[1]
    cfg = get_settings()
    service = cfg.get("services", {}).get(srv_id)
    if not service:
        await callback.message.answer("❗️ Bu xizmat yangilangan. Qaytadan «💈 Navbatga yozilish» ni bosing.")
        return

    active_barbers = {
        b_id: b for b_id, b in cfg.get("barbers", {}).items() if b.get("active", True)
    }
    if not active_barbers:
        await callback.message.edit_text("😔 Hozircha faol barberlar mavjud emas.")
        return

    await state.update_data(service=service)
    kb = [
        [InlineKeyboardButton(text=f"✂️ {b['name']}", callback_data=f"brb:{b_id}")]
        for b_id, b in active_barbers.items()
    ]

    await state.set_state(BookingState.choosing_barber)
    await callback.message.edit_text(
        f"💈 Xizmat: <b>{esc(service['name'])}</b> ({format_price(service['price'])})\n\n"
        "2️⃣ <b>Barberni tanlang:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("brb:"))
async def select_barber(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    brb_id = callback.data.split(":", 1)[1]
    cfg = get_settings()
    barber = cfg.get("barbers", {}).get(brb_id)
    data = await state.get_data()

    if not barber or not data.get("service"):
        await callback.message.answer("❗️ Sessiya eskirgan. Qaytadan «💈 Navbatga yozilish» ni bosing.")
        return

    await state.update_data(barber=barber)

    closed_days = cfg.get("work_hours", {}).get("closed_weekdays", []) or []
    now = datetime.now(TZ)
    weekdays = ["Du", "Se", "Ch", "Pa", "Ju", "Sh", "Ya"]
    kb = []
    row = []
    for i in range(10):
        day = now + timedelta(days=i)
        if day.weekday() in closed_days:
            continue
        d_str = day.strftime("%Y-%m-%d")
        label = "Bugun" if i == 0 else ("Ertaga" if i == 1 else f"{day.strftime('%d.%m')} ({weekdays[day.weekday()]})")
        row.append(InlineKeyboardButton(text=f"📅 {label}", callback_data=f"dt:{d_str}"))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)

    await state.set_state(BookingState.choosing_date)
    await callback.message.edit_text(
        f"✂️ Barber: <b>{esc(barber['name'])}</b>\n"
        f"<i>{esc(barber.get('specialty', ''))}</i>\n\n"
        "3️⃣ <b>Kunningizni tanlang:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("dt:"))
async def select_date(callback: CallbackQuery, state: FSMContext):
    date_str = callback.data.split(":", 1)[1]
    data = await state.get_data()
    service = data.get("service")
    barber = data.get("barber")

    if not service or not barber:
        await callback.answer("Sessiya eskirgan, qaytadan boshlang.", show_alert=True)
        return

    slots = get_available_slots(barber["id"], date_str, int(service["duration"]))
    if not slots:
        await callback.answer("😔 Bu kunda bo'sh vaqt qolmadi! Boshqa kunni tanlang.", show_alert=True)
        return

    await callback.answer()
    await state.update_data(date=date_str)
    kb = []
    row = []
    for t in slots:
        row.append(InlineKeyboardButton(text=f"🟢 {t}", callback_data=f"tm:{t}"))
        if len(row) == 3:
            kb.append(row)
            row = []
    if row:
        kb.append(row)

    await state.set_state(BookingState.choosing_time)
    await callback.message.edit_text(
        f"📅 Sana: <b>{date_str}</b> | ✂️ Barber: <b>{esc(barber['name'])}</b>\n"
        f"💈 Xizmat: <b>{esc(service['name'])}</b>\n\n"
        "4️⃣ <b>Quyidagi BO'SH vaqtlardan birini tanlang:</b>\n"
        "<i>(Band, tushlik va o'tib ketgan vaqtlar yashirilgan)</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


async def ask_phone_step(target_message: Message, user_id: int, state: FSMContext, time_str: str):
    await state.set_state(BookingState.entering_phone)
    prof = get_user_profile(user_id)
    saved_phone = prof.get("phone")

    buttons = [[KeyboardButton(text="📱 Telefon raqamni yuborish", request_contact=True)]]
    if saved_phone:
        buttons.insert(0, [KeyboardButton(text=f"📞 Saqlangan raqam: {saved_phone}")])
    buttons.append([KeyboardButton(text="❌ Bekor qilish")])

    phone_kb = ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True, one_time_keyboard=True)
    await target_message.answer(
        f"⏰ Tanlangan vaqt: <b>{time_str}</b>\n\n"
        "Navbatni tasdiqlash uchun telefon raqamingizni tasdiqlang yoki yuboring:",
        reply_markup=phone_kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("tm:"))
async def select_time(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    time_str = callback.data.split(":", 1)[1]
    data = await state.get_data()
    if not data.get("service") or not data.get("barber") or not data.get("date"):
        await callback.message.answer("❗️ Sessiya eskirgan. Qaytadan «💈 Navbatga yozilish» ni bosing.")
        return

    await state.update_data(time=time_str, location_type="salon", address="", latitude=None, longitude=None, extra_price=0)

    home_cfg = get_home_service_settings()
    if home_cfg.get("enabled"):
        extra = get_service_home_extra_price(data.get("service"))
        extra_label = f" (+{format_price(extra)})" if extra > 0 else ""
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🏢 Salonga boraman", callback_data="loc:salon")],
                [InlineKeyboardButton(text=f"🏠 Uyga chaqiraman{extra_label}", callback_data="loc:home")],
            ]
        )
        await state.set_state(BookingState.choosing_location_type)
        await callback.message.edit_text(
            f"⏰ Tanlangan vaqt: <b>{time_str}</b>\n\n"
            "5️⃣ <b>Xizmat ko'rsatish joyini tanlang:</b>",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    await callback.message.delete()
    await ask_phone_step(callback.message, callback.from_user.id, state, time_str)


@router.callback_query(F.data.startswith("loc:"))
async def select_location_type(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    loc_type = callback.data.split(":", 1)[1]
    data = await state.get_data()
    time_str = data.get("time")
    if not time_str:
        await callback.message.answer("❗️ Sessiya eskirgan. Qaytadan «💈 Navbatga yozilish» ni bosing.")
        return

    extra = get_service_home_extra_price(data.get("service"))
    await state.update_data(location_type="home", extra_price=extra)
    await state.set_state(BookingState.entering_home_address)

    home_cfg = get_home_service_settings()
    extra = int(home_cfg.get("extra_price", 0) or 0)
    await state.update_data(location_type="home", extra_price=extra)
    await state.set_state(BookingState.entering_home_address)

    loc_kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📍 Lokatsiyani yuborish", request_location=True)],
            [KeyboardButton(text="❌ Bekor qilish")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await callback.message.delete()
    extra_text = f"\n➕ Uyga chaqirish qo'shimcha haqi: <b>+{format_price(extra)}</b>" if extra > 0 else ""
    await callback.message.answer(
        "🏠 <b>Uyga chaqirish uchun manzilingizni yuboring:</b>\n"
        "Pastdagi <b>«📍 Lokatsiyani yuborish»</b> tugmasini bosing yoki ko'cha/uy manzilini matn ko'rinishida yozing."
        f"{extra_text}",
        reply_markup=loc_kb,
        parse_mode="HTML",
    )


@router.message(BookingState.entering_home_address)
async def receive_home_address(message: Message, state: FSMContext):
    if message.text == "❌ Bekor qilish":
        await state.clear()
        await message.answer("Buyurtma bekor qilindi.", reply_markup=client_menu_kb())
        return

    data = await state.get_data()
    time_str = data.get("time")
    if not time_str:
        await state.clear()
        await message.answer("❗️ Sessiya eskirgan. Qaytadan boshlang.", reply_markup=client_menu_kb())
        return

    if message.location:
        lat = message.location.latitude
        lon = message.location.longitude
        addr_str = f"Lokatsiya: {lat:.5f}, {lon:.5f}"
        await state.update_data(latitude=lat, longitude=lon, address=addr_str)
    else:
        addr_text = (message.text or "").strip()
        if len(addr_text) < 5:
            await message.answer("❗️ Iltimos, aniqroq manzil yozing (kamida 5 ta belgi) yoki lokatsiya tugmasini bosing.")
            return
        await state.update_data(latitude=None, longitude=None, address=addr_text[:300])

    await ask_phone_step(message, message.from_user.id, state, time_str)


@router.message(BookingState.entering_phone)
async def confirm_booking(message: Message, state: FSMContext):
    if message.text == "❌ Bekor qilish":
        await state.clear()
        await message.answer("Buyurtma bekor qilindi.", reply_markup=client_menu_kb())
        return

    if message.contact:
        raw_phone = message.contact.phone_number
    elif message.text and message.text.startswith("📞 Saqlangan raqam:"):
        raw_phone = message.text.replace("📞 Saqlangan raqam:", "").strip()
    else:
        raw_phone = (message.text or "").strip()

    phone = normalize_phone(raw_phone)
    if not phone:
        await message.answer("❗️ Iltimos, to'g'ri telefon raqam kiriting (masalan: +998901234567) yoki pastdagi tugmani bosing.")
        return

    data = await state.get_data()
    service = data.get("service")
    barber = data.get("barber")
    date_str = data.get("date")
    time_str = data.get("time")
    if not service or not barber or not date_str or not time_str:
        await state.clear()
        await message.answer("❗️ Sessiya eskirgan. Qaytadan «💈 Navbatga yozilish» ni bosing.", reply_markup=client_menu_kb())
        return

    profile, is_new_or_updated = save_user_profile(
        user_id=message.from_user.id,
        full_name=message.from_user.full_name,
        username=message.from_user.username,
        phone=phone,
    )
    if is_new_or_updated:
        asyncio.create_task(notify_admins_new_user(message.bot, profile))

    location_type = data.get("location_type", "salon")
    address = data.get("address", "")
    latitude = data.get("latitude")
    longitude = data.get("longitude")
    extra_price = int(data.get("extra_price", 0) or 0)

    success, result = book_slot_atomic(
        date_str=date_str,
        barber_id=barber["id"],
        barber_name=barber["name"],
        time_str=time_str,
        duration_minutes=int(service["duration"]),
        service_name=service["name"],
        service_price=int(service["price"]),
        user_id=message.from_user.id,
        user_name=message.from_user.full_name,
        username=message.from_user.username or "",
        phone=phone,
        location_type=location_type,
        address=address,
        latitude=latitude,
        longitude=longitude,
        extra_price=extra_price,
    )
    await state.clear()

    if not success:
        await message.answer(result, reply_markup=client_menu_kb())
        return

    booking_record = result
    booking_id = booking_record["booking_id"]
    total_price = booking_record["price"]

    asyncio.create_task(notify_admins_new_booking(message.bot, booking_record))

    home_lines = ""
    if location_type == "home":
        home_lines = f"\n🏠 <b>Xizmat joyi:</b> Uyga chaqirish"
        if address:
            home_lines += f"\n📍 <b>Manzil:</b> {esc(address)}"
        if extra_price > 0:
            home_lines += f"\n➕ <b>Qo'shimcha haq:</b> +{format_price(extra_price)}"

    await message.answer(
        "✅ <b>NAVBATINGIZ TASDIQLANDI!</b>\n\n"
        f"🎫 Chek raqami: <code>{esc(booking_id)}</code>\n"
        f"📅 Sana: <b>{esc(date_str)}</b>\n"
        f"⏰ Vaqt: <b>{esc(time_str)}</b>\n"
        f"✂️ Barber: <b>{esc(barber['name'])}</b>\n"
        f"💈 Xizmat: <b>{esc(service['name'])}</b>\n"
        f"💰 Jami narx: <b>{format_price(total_price)}</b>"
        f"{home_lines}\n"
        f"📞 Telefon: <b>{esc(phone)}</b>\n\n"
        "<i>Navbatdan 1 soat oldin sizga eslatma yuboramiz!</i>",
        reply_markup=client_menu_kb(),
        parse_mode="HTML",
    )


# ==================== ADMIN CALLBACK HANDLERS ====================

@router.callback_query(F.data.startswith("admst:"))
async def handle_admin_status_change(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔️ Faqat adminlar holatni o'zgartira oladi.", show_alert=True)
        return

    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Noto'g'ri buyruq.", show_alert=True)
        return

    _, new_status, date_str, barber_id, booking_id = parts
    ok, updated_info = update_booking_status(date_str, barber_id, booking_id, new_status)
    if not ok or not updated_info:
        await callback.answer("Buyurtma topilmadi yoki allaqachon o'chirilgan.", show_alert=True)
        return

    cfg = get_settings()
    barber_name = cfg.get("barbers", {}).get(barber_id, {}).get("name", barber_id)
    updated_info["barber_name"] = barber_name

    new_text = format_admin_booking_text(updated_info)
    new_kb = build_admin_status_kb(date_str, barber_id, booking_id, new_status)
    try:
        await callback.message.edit_text(
            text=new_text,
            reply_markup=new_kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning(f"Admin xabarini tahrirlashda xato: {e}")

    status_label = BOOKING_STATUSES.get(new_status, new_status)
    await callback.answer(f"Holat yangilandi: {status_label}")

    client_uid = updated_info.get("user_id")
    if client_uid and int(client_uid) > 0:
        client_messages = {
            "contacted": f"📞 <b>{esc(booking_id)}</b> raqamli buyurtmangiz bo'yicha administrator siz bilan bog'landi.",
            "accepted": f"✅ <b>{esc(booking_id)}</b> raqamli buyurtmangiz ({esc(date_str)} {esc(updated_info.get('time'))}) ma'muriyat tomonidan tasdiqlandi!",
            "completed": f"🏁 Tashrifingiz uchun rahmat! <b>{esc(booking_id)}</b> raqamli xizmat yakunlandi.",
            "cancelled": f"❌ Kechirasiz, <b>{esc(booking_id)}</b> raqamli navbatingiz ({esc(date_str)} {esc(updated_info.get('time'))}) ma'muriyat tomonidan bekor qilindi.",
        }
        msg_to_client = client_messages.get(new_status)
        if msg_to_client:
            try:
                await callback.bot.send_message(chat_id=int(client_uid), text=msg_to_client, parse_mode="HTML")
            except Exception as e:
                logger.warning(f"Mijozga ({client_uid}) holat xabarini yuborishda xato: {e}")


# ==================== 2. MA'LUMOTLAR VA MIJOZ KABINETI ====================

@router.message(F.text == "✂️ Barberlar")
async def show_barbers_info(message: Message):
    cfg = get_settings()
    barbers = [b for b in cfg.get("barbers", {}).values() if b.get("active", True)]
    if not barbers:
        await message.answer("Hozircha barberlar haqida ma'lumot yo'q.")
        return

    lines = ["✂️ <b>BIZNING BARBERLAR JAMOASI:</b>\n"]
    for b in barbers:
        lines.append(
            f"👤 <b>{esc(b['name'])}</b>\n"
            f"   🏅 Tajriba: {esc(b.get('experience', '—'))}\n"
            f"   💈 Yo'nalish: {esc(b.get('specialty', '—'))}\n"
        )
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(F.text == "💰 Xizmatlar va Narxlar")
async def show_services_info(message: Message):
    cfg = get_settings()
    services = [
        s for s in cfg.get("services", {}).values()
        if isinstance(s, dict) and s.get("active", True) is not False
    ]
    if not services:
        await message.answer("Hozircha xizmatlar ro'yxati bo'sh.")
        return

    lines = ["💈 <b>XIZMATLAR VA NARXLAR:</b>\n"]
    for s in services:
        lines.append(f"• <b>{esc(s['name'])}</b> — {format_price(s['price'])} <i>({s['duration']} daqiqa)</i>")

    home_cfg = get_home_service_settings()
    if home_cfg.get("enabled"):
        extra = int(home_cfg.get("extra_price", 0) or 0)
        lines.append(f"\n🏠 <b>Uyga chaqirish xizmati mavjud:</b> +{format_price(extra)}")

    lines.append("\n<i>Navbat olish uchun «💈 Navbatga yozilish» tugmasini bosing.</i>")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(F.text == "📋 Mening navbatlarim")
async def my_bookings(message: Message):
    bookings = get_user_bookings(message.from_user.id)
    active = [b for b in bookings if b.get("status") not in ("cancelled", "completed")]
    if not active:
        await message.answer("Sizda hozircha faol navbatlar yo'q.")
        return

    for b in active[:5]:
        status_label = BOOKING_STATUSES.get(b.get("status", "confirmed"), "Tasdiqlangan")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="❌ Navbatni bekor qilish",
                        callback_data=f"cancel:{b['date']}:{b['barber_id']}:{b['booking_id']}",
                    )
                ]
            ]
        )
        loc_line = "\n🏠 Uyga chaqirish" if b.get("location_type") == "home" else ""
        await message.answer(
            f"🎫 <b>{esc(b['booking_id'])}</b> ({esc(status_label)})\n"
            f"📅 {esc(b['date'])} | ⏰ <b>{esc(b['time'])}</b>\n"
            f"✂️ {esc(b['barber_name'])} — {esc(b['service'])} ({format_price(b['price'])}){loc_line}",
            reply_markup=kb,
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("cancel:"))
async def handle_cancel(callback: CallbackQuery):
    _, date_str, barber_id, booking_id = callback.data.split(":")
    info = get_booking_info(date_str, barber_id, booking_id)
    ok = cancel_booking(date_str, barber_id, booking_id, callback.from_user.id)
    if ok:
        await callback.message.edit_text(
            f"❌ <b>{esc(booking_id)}</b> raqamli navbat bekor qilindi va vaqt boshqalar uchun bo'shatildi.",
            parse_mode="HTML",
        )
        if ADMIN_CHAT_IDS and info:
            for admin_id in ADMIN_CHAT_IDS:
                try:
                    await callback.bot.send_message(
                        chat_id=admin_id,
                        text=(
                            "⚠️ <b>MIJOZ NAVBATNI BEKOR QILDI</b>\n"
                            f"🎫 Chek: <code>{esc(booking_id)}</code>\n"
                            f"👤 Mijoz: {esc(info.get('user_name'))} ({esc(info.get('phone'))})\n"
                            f"📅 Sana/Vaqt: {esc(date_str)} | {esc(info.get('time'))}"
                        ),
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.error(f"Admin ({admin_id}) ga bekor qilish xabarini yuborishda xato: {e}")
    else:
        await callback.answer("Navbat allaqachon bekor qilingan.", show_alert=True)


@router.callback_query(F.data.startswith("confirm_visit:"))
async def handle_confirm_visit(callback: CallbackQuery):
    await callback.answer("Rahmat! Sizni kutamiz.")
    await callback.message.edit_text(
        callback.message.text + "\n\n✅ <b>Tashrif tasdiqlandi!</b>",
        parse_mode="HTML",
    )


@router.message(F.text == "📍 Manzil va Aloqa")
async def contact_info(message: Message):
    cfg = get_settings()
    info = cfg.get("shop_info", {})
    wh = cfg.get("work_hours", {})
    await message.answer(
        f"🏢 <b>{esc(info.get('name', 'Barbershop'))}</b>\n\n"
        f"📍 <b>Manzil:</b> {esc(info.get('address', 'Toshkent sh.'))}\n"
        f"🕘 <b>Ish vaqti:</b> {esc(wh.get('start', '09:00'))} — {esc(wh.get('end', '21:00'))}\n"
        f"📞 <b>Telefon:</b> {esc(info.get('phone', '+998 90 123 45 67'))}",
        parse_mode="HTML",
    )


# ==================== 3. AVTOMATIK ESLATMA (BACKGROUND TASK) ====================

async def reminder_worker(bot: Bot):
    while True:
        try:
            due_list = get_due_reminders()
            for item in due_list:
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="✅ Ha, boraman", callback_data=f"confirm_visit:{item['booking_id']}"),
                            InlineKeyboardButton(
                                text="❌ Bekor qilish",
                                callback_data=f"cancel:{item['date']}:{item['barber_id']}:{item['booking_id']}",
                            ),
                        ]
                    ]
                )
                await bot.send_message(
                    chat_id=item["user_id"],
                    text=(
                        "⏰ <b>NAVBAT ESLATMASI!</b>\n\n"
                        f"Bugun soat <b>{esc(item['time'])}</b> da <b>{esc(item['barber_name'])}</b> qabuliga yozilgansiz.\n"
                        f"💈 Xizmat: <b>{esc(item['service'])}</b>\n\n"
                        "Belgilangan vaqtda kela olasizmi?"
                    ),
                    reply_markup=kb,
                    parse_mode="HTML",
                )
                mark_reminded(item["date"], item["barber_id"], item["time"])
        except Exception as e:
            logger.error(f"Reminder worker error: {e}")
        await asyncio.sleep(60)


async def handle_ping(request):
    return web.Response(text="Bot is alive 24/7!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    app.router.add_get("/health", handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 7860))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Healthcheck server running on port {port}")


async def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN topilmadi!")
    if not ADMIN_CHAT_IDS:
        logger.warning("DIQQAT: ADMIN_CHAT_ID o'rnatilmagan. Admin bildirishnomalari yuborilmaydi.")
    else:
        logger.info(f"Admin chat ID lar yuklandi: {ADMIN_CHAT_IDS}")

    await start_web_server()

    proxy_url = (
        os.getenv("HTTPS_PROXY")
        or os.getenv("https_proxy")
        or os.getenv("HTTP_PROXY")
        or os.getenv("http_proxy")
    )
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None

    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)
    asyncio.create_task(reminder_worker(bot))
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
