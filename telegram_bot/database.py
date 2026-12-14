import os
import json
import re
import logging
from datetime import datetime, timedelta
import pytz
import firebase_admin
from firebase_admin import credentials, db
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

TZ = pytz.timezone(os.getenv("TIMEZONE", "Asia/Tashkent"))
CRED_PATH = os.getenv("FIREBASE_CRED_PATH", "serviceAccountKey.json")
DB_URL = os.getenv("FIREBASE_DB_URL", "").strip()

possible_paths = [
    CRED_PATH,
    os.path.join("/etc/secrets", os.path.basename(CRED_PATH)),
]

cred_file = next((p for p in possible_paths if p and os.path.exists(p)), None)

if not firebase_admin._apps:
    if not DB_URL:
        raise ValueError("FIREBASE_DB_URL muhit o'zgaruvchisi kiritilmagan!")
    if cred_file:
        cred = credentials.Certificate(cred_file)
    elif os.getenv("FIREBASE_CREDENTIALS_JSON"):
        raw_json = os.getenv("FIREBASE_CREDENTIALS_JSON", "").strip()
        cred_dict = json.loads(raw_json)
        if "private_key" in cred_dict and isinstance(cred_dict["private_key"], str):
            cred_dict["private_key"] = cred_dict["private_key"].replace("\\n", "\n")
        cred = credentials.Certificate(cred_dict)
    else:
        raise FileNotFoundError(f"Firebase kalit fayli topilmadi: {CRED_PATH}")
    firebase_admin.initialize_app(cred, {"databaseURL": DB_URL})

DEFAULT_SETTINGS = {
    "home_service_enabled": False,
    "home_service_extra_price": 0,
    "shop_info": {
        "name": "Elite Barbershop",
        "address": "Toshkent sh., Amir Temur ko'chasi, 15-uy",
        "phone": "+998 90 123 45 67",
        "map_url": "https://maps.google.com",
    },
    "work_hours": {
        "start": "09:00",
        "end": "21:00",
        "lunch_start": "13:00",
        "lunch_end": "14:00",
        "slot_step_minutes": 30,
        "closed_weekdays": [6],  # 0=Du ... 6=Ya
    },
    "barbers": {
        "b1": {
            "id": "b1",
            "name": "Jasur (Top Master)",
            "specialty": "Fade, Klassik soch turmaklari va Soqol dizayni",
            "experience": "6 yillik tajriba",
            "active": True,
        },
        "b2": {
            "id": "b2",
            "name": "Sardor (Barber)",
            "specialty": "Zamonaviy uslublar va Qirollik soqol olish",
            "experience": "4 yillik tajriba",
            "active": True,
        },
    },
    "services": {
        "s1": {"id": "s1", "name": "✂️ Soch olish", "price": 60000, "duration": 30, "active": True},
        "s2": {"id": "s2", "name": "🧔 Soqol tekislash", "price": 40000, "duration": 30, "active": True},
        "s3": {"id": "s3", "name": "🔥 Kompleks (Soch + Soqol)", "price": 90000, "duration": 60, "active": True},
        "s4": {"id": "s4", "name": "👦 Bolalar soch olishi", "price": 50000, "duration": 30, "active": True},
    },
}

BOOKING_STATUSES = {
    "confirmed": "🆕 Yangi / Tasdiqlangan",
    "contacted": "📞 Bog'lanildi",
    "accepted": "✅ Qabul qilindi",
    "completed": "🏁 Yakunlandi",
    "cancelled": "❌ Bekor qilindi",
}


def normalize_phone(raw_phone: str) -> str | None:
    """Telefon raqamni tozalaydi va +998XXXXXXXXX yoki xalqaro formatda tekshiradi."""
    if not raw_phone:
        return None
    digits = re.sub(r"\D", "", str(raw_phone))
    if len(digits) == 9:
        digits = "998" + digits
    if len(digits) < 9 or len(digits) > 15:
        return None
    return f"+{digits}"


def get_settings() -> dict:
    ref = db.reference("settings")
    data = ref.get()
    if not data:
        ref.set(DEFAULT_SETTINGS)
        return DEFAULT_SETTINGS

    for key in ["services", "barbers"]:
        raw = data.get(key, {})
        if isinstance(raw, list):
            norm = {}
            for idx, item in enumerate(raw):
                if isinstance(item, dict):
                    item_id = item.get("id") or f"{key[0]}{idx + 1}"
                    item["id"] = item_id
                    norm[item_id] = item
            data[key] = norm
            ref.child(key).set(norm)
    return data


def get_home_service_settings() -> dict:
    cfg = get_settings()
    return {
        "enabled": bool(cfg.get("home_service_enabled", False)),
        "extra_price": max(0, int(cfg.get("home_service_extra_price", 0) or 0)),
    }

def get_service_home_extra_price(service: dict | None) -> int:
    """
    Agar xizmatning o'zida alohida uyga chaqirish narxi ko'rsatilgan bo'lsa
    (masalan: home_extra_price yoki home_service_extra_price), o'shani qaytaradi.
    Aks holda settings dagi umumiy home_service_extra_price ni qaytaradi.
    """
    if isinstance(service, dict):
        for key in ("home_extra_price", "home_service_extra_price"):
            if key in service and service[key] is not None and str(service[key]).strip() != "":
                try:
                    return max(0, int(service[key]))
                except (ValueError, TypeError):
                    pass

    home_cfg = get_home_service_settings()
    return max(0, int(home_cfg.get("extra_price", 0) or 0))

def save_home_service_settings(enabled: bool, extra_price: int | None = None) -> dict:
    ref = db.reference("settings")
    updates = {"home_service_enabled": bool(enabled)}
    if extra_price is not None:
        updates["home_service_extra_price"] = max(0, int(extra_price))
    ref.update(updates)
    return get_home_service_settings()


def format_price(price_val) -> str:
    try:
        num = int(str(price_val).replace(" ", "").replace("so'm", ""))
        return f"{num:,}".replace(",", " ") + " so'm"
    except Exception:
        return str(price_val)


def get_user_profile(user_id: int) -> dict:
    return db.reference(f"users/{user_id}").get() or {}


def save_user_profile(user_id: int, full_name: str, username: str, phone: str) -> tuple[dict, bool]:
    """
    Foydalanuvchi profilini saqlaydi.
    Qaytaradi: (saqlangan_profil, yangi_yoki_ozgarganmi)
    """
    ref = db.reference(f"users/{user_id}")
    existing = ref.get() or {}
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    clean_name = (full_name or "Mijoz").strip()[:100]
    clean_username = (username or "").strip().lstrip("@")[:64]

    is_new = not bool(existing)
    phone_changed = bool(existing) and existing.get("phone") != phone

    payload = {
        "user_id": user_id,
        "full_name": clean_name,
        "username": clean_username,
        "phone": phone,
        "banned": existing.get("banned", False),
        "created_at": existing.get("created_at", now_str),
        "updated_at": now_str,
    }
    ref.update(payload)
    return payload, (is_new or phone_changed)


def is_user_banned(user_id: int) -> bool:
    prof = get_user_profile(user_id)
    return bool(prof.get("banned", False))


def get_available_slots(barber_id: str, date_str: str, duration_minutes: int = 30) -> list[str]:
    cfg = get_settings()
    wh = cfg.get("work_hours", {})
    start_str = wh.get("start", "09:00")
    end_str = wh.get("end", "21:00")
    lunch_start = wh.get("lunch_start", "")
    lunch_end = wh.get("lunch_end", "")
    step = int(wh.get("slot_step_minutes", 30))
    closed_days = wh.get("closed_weekdays", []) or []

    now = datetime.now(TZ)
    target_date = datetime.strptime(date_str, "%Y-%m-%d").date()

    if target_date.weekday() in closed_days:
        return []

    start_dt = TZ.localize(datetime.strptime(f"{date_str} {start_str}", "%Y-%m-%d %H:%M"))
    end_dt = TZ.localize(datetime.strptime(f"{date_str} {end_str}", "%Y-%m-%d %H:%M"))

    lunch_s_dt = TZ.localize(datetime.strptime(f"{date_str} {lunch_start}", "%Y-%m-%d %H:%M")) if lunch_start else None
    lunch_e_dt = TZ.localize(datetime.strptime(f"{date_str} {lunch_end}", "%Y-%m-%d %H:%M")) if lunch_end else None

    booked_data = db.reference(f"slots/{date_str}/{barber_id}").get() or {}

    all_slots = []
    curr = start_dt
    while curr < end_dt:
        all_slots.append(curr)
        curr += timedelta(minutes=step)

    needed_blocks = max(1, duration_minutes // step)
    available = []

    for i in range(len(all_slots)):
        slot_dt = all_slots[i]

        if target_date == now.date() and slot_dt <= now + timedelta(minutes=15):
            continue

        if i + needed_blocks > len(all_slots):
            continue

        is_free = True
        for b in range(needed_blocks):
            blk_dt = all_slots[i + b]
            if lunch_s_dt and lunch_e_dt and (lunch_s_dt <= blk_dt < lunch_e_dt):
                is_free = False
                break

            check_time = blk_dt.strftime("%H:%M")
            if check_time in booked_data and booked_data[check_time].get("status") != "cancelled":
                is_free = False
                break

        if is_free:
            available.append(slot_dt.strftime("%H:%M"))

    return available


def count_user_day_bookings(user_id: int, date_str: str) -> int:
    bookings = get_user_bookings(user_id)
    return sum(1 for b in bookings if b.get("date") == date_str and b.get("status") not in ("cancelled",))


def has_recent_duplicate_booking(
    user_id: int, date_str: str, barber_id: str, time_str: str, cooldown_seconds: int = 20
) -> bool:
    """Bir xil foydalanuvchining juda qisqa vaqtda dublikat so'rov yuborishini oldini oladi."""
    now = datetime.now(TZ)
    bookings = get_user_bookings(user_id)
    for b in bookings:
        if b.get("status") == "cancelled":
            continue
        if (
            b.get("date") == date_str
            and b.get("barber_id") == barber_id
            and b.get("time") == time_str
        ):
            return True
        created_raw = b.get("created_at")
        if created_raw:
            try:
                created_dt = TZ.localize(datetime.strptime(created_raw, "%Y-%m-%d %H:%M:%S"))
                if (now - created_dt).total_seconds() < cooldown_seconds:
                    return True
            except Exception:
                pass
    return False


def book_slot_atomic(
    date_str: str,
    barber_id: str,
    barber_name: str,
    time_str: str,
    duration_minutes: int,
    service_name: str,
    service_price: int,
    user_id: int,
    user_name: str,
    username: str,
    phone: str,
    location_type: str = "salon",
    address: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    extra_price: int = 0,
) -> tuple[bool, dict | str]:
    if is_user_banned(user_id):
        return False, "🚫 Sizning hisobingiz ma'muriyat tomonidan cheklangan."

    if has_recent_duplicate_booking(user_id, date_str, barber_id, time_str):
        return False, "⚠️ Siz bu vaqtga allaqachon navbat olgansiz yoki so'rov juda tez qayta yuborildi."

    if count_user_day_bookings(user_id, date_str) >= 2:
        return False, "⚠️ Bir kunda maksimal 2 ta navbat olishingiz mumkin."

    cfg = get_settings()
    step = int(cfg.get("work_hours", {}).get("slot_step_minutes", 30))
    needed_blocks = max(1, duration_minutes // step)
    start_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")

    block_times = [
        (start_dt + timedelta(minutes=step * b)).strftime("%H:%M")
        for b in range(needed_blocks)
    ]

    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    barber_slots_ref = db.reference(f"slots/{date_str}/{barber_id}")
    booking_id = f"BK-{int(datetime.now(TZ).timestamp())}-{abs(user_id) % 1000}"

    is_home = location_type == "home"
    clean_address = (address or "").strip()[:300] if is_home else ""
    applied_extra = max(0, int(extra_price or 0)) if is_home else 0
    total_price = int(service_price) + applied_extra

    def transaction_update(current_data):
        if current_data is None:
            current_data = {}

        for bt in block_times:
            if bt in current_data and current_data[bt].get("status") != "cancelled":
                raise ValueError("SLOT_TAKEN")

        for idx, bt in enumerate(block_times):
            current_data[bt] = {
                "booking_id": booking_id,
                "status": "confirmed",
                "is_main_slot": idx == 0,
                "duration": duration_minutes,
                "service": service_name,
                "base_price": int(service_price),
                "extra_price": applied_extra,
                "price": total_price,
                "user_id": user_id,
                "user_name": user_name,
                "username": username or "",
                "phone": phone,
                "location_type": "home" if is_home else "salon",
                "address": clean_address,
                "latitude": latitude if is_home else None,
                "longitude": longitude if is_home else None,
                "reminded": False,
                "source": "telegram",
                "created_at": now_str,
            }
        return current_data

    try:
        barber_slots_ref.transaction(transaction_update)
    except ValueError as e:
        if str(e) == "SLOT_TAKEN":
            return False, "⚠️ Kechirasiz, bu vaqt hozirgina band qilindi! Iltimos, boshqa bo'sh vaqt tanlang."
        return False, "Xatolik yuz berdi."
    except Exception as e:
        logger.exception("Firebase transaction xatosi")
        return False, f"Tizim xatoligi: {e}"

    booking_record = {
        "booking_id": booking_id,
        "date": date_str,
        "time": time_str,
        "duration": duration_minutes,
        "barber_id": barber_id,
        "barber_name": barber_name,
        "service": service_name,
        "base_price": int(service_price),
        "extra_price": applied_extra,
        "price": total_price,
        "user_id": user_id,
        "user_name": user_name,
        "username": username or "",
        "phone": phone,
        "location_type": "home" if is_home else "salon",
        "address": clean_address,
        "latitude": latitude if is_home else None,
        "longitude": longitude if is_home else None,
        "status": "confirmed",
        "created_at": now_str,
    }

    db.reference(f"user_bookings/{user_id}/{booking_id}").set(booking_record)
    return True, booking_record


def get_user_bookings(user_id: int) -> list[dict]:
    data = db.reference(f"user_bookings/{user_id}").get() or {}
    bookings = list(data.values())
    bookings.sort(key=lambda x: (x.get("date", ""), x.get("time", "")), reverse=True)
    return bookings


def get_booking_info(date_str: str, barber_id: str, booking_id: str) -> dict | None:
    slots = db.reference(f"slots/{date_str}/{barber_id}").get() or {}
    for time_key, info in slots.items():
        if isinstance(info, dict) and info.get("booking_id") == booking_id and info.get("is_main_slot"):
            res = dict(info)
            res["date"] = date_str
            res["barber_id"] = barber_id
            res["time"] = time_key
            return res
    return None


def update_booking_status(
    date_str: str,
    barber_id: str,
    booking_id: str,
    new_status: str,
    user_id: int | None = None,
) -> tuple[bool, dict | None]:
    """
    Buyurtma holatini yangilaydi (contacted, accepted, completed, cancelled).
    Cancelled bo'lsa slotlarni bo'shatadi; boshqa holatlarda status ni yangilaydi.
    """
    if new_status not in BOOKING_STATUSES:
        return False, None

    ref = db.reference(f"slots/{date_str}/{barber_id}")
    slots = ref.get() or {}
    found_info = None

    for time_key, info in slots.items():
        if isinstance(info, dict) and info.get("booking_id") == booking_id:
            if info.get("is_main_slot") or not found_info:
                found_info = dict(info)
                found_info["date"] = date_str
                found_info["barber_id"] = barber_id
                found_info["time"] = time_key
            if not user_id:
                user_id = info.get("user_id")

            if new_status == "cancelled":
                ref.child(time_key).delete()
            else:
                ref.child(time_key).update({
                    "status": new_status,
                    "updated_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                })

    if not found_info:
        return False, None

    found_info["status"] = new_status
    if user_id and int(user_id) > 0:
        db.reference(f"user_bookings/{user_id}/{booking_id}").update({
            "status": new_status,
            "updated_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        })

    return True, found_info


def cancel_booking(date_str: str, barber_id: str, booking_id: str, user_id: int = None) -> bool:
    ok, _ = update_booking_status(date_str, barber_id, booking_id, "cancelled", user_id=user_id)
    return ok


def get_due_reminders() -> list[dict]:
    """Navbatiga 30-65 daqiqa qolgan va hali eslatma yuborilmagan mijozlarni topadi."""
    now = datetime.now(TZ)
    today_str = now.strftime("%Y-%m-%d")
    day_data = db.reference(f"slots/{today_str}").get() or {}
    cfg = get_settings()
    barbers = cfg.get("barbers", {})

    due = []
    for b_id, slots in day_data.items():
        if not isinstance(slots, dict):
            continue
        barber_name = barbers.get(b_id, {}).get("name", "Barber")
        for time_str, info in slots.items():
            if not info.get("is_main_slot") or info.get("reminded"):
                continue
            if info.get("status") not in ("confirmed", "contacted", "accepted"):
                continue
            uid = info.get("user_id", 0)
            if not uid or uid <= 0:
                continue
            try:
                appt_dt = TZ.localize(datetime.strptime(f"{today_str} {time_str}", "%Y-%m-%d %H:%M"))
                diff_min = (appt_dt - now).total_seconds() / 60.0
                if 30 <= diff_min <= 65:
                    due.append({
                        "date": today_str,
                        "time": time_str,
                        "barber_id": b_id,
                        "barber_name": barber_name,
                        "booking_id": info.get("booking_id"),
                        "user_id": uid,
                        "service": info.get("service"),
                    })
            except Exception:
                continue
    return due


def mark_reminded(date_str: str, barber_id: str, time_str: str):
    db.reference(f"slots/{date_str}/{barber_id}/{time_str}").update({"reminded": True})
