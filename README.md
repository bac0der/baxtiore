# 💈 Barbershop Full System (Telegram Client Bot + Web Admin PWA)

## 1. Muhit o'zgaruvchilari (`.env` / Render Environment)
`.env.example` faylidan nusxa olib `.env` yarating (yoki Render **Environment** bo'limiga kiriting):

| O'zgaruvchi | Tavsif | Misol |
|---|---|---|
| `BOT_TOKEN` | `@BotFather` dan olingan Telegram bot tokeni | `1234567890:AAF...` |
| `ADMIN_CHAT_ID` | Admin Telegram ID (bir nechta bo'lsa vergul bilan) | `123456789` yoki `123456789,987654321` |
| `FIREBASE_DB_URL` | Firebase Realtime Database havolasi | `https://loyiha-default-rtdb.firebaseio.com` |
| `FIREBASE_CRED_PATH` | Firebase kalit fayli yo'li | `serviceAccountKey.json` (Render'da `/etc/secrets/serviceAccountKey.json`) |
| `FIREBASE_CREDENTIALS_JSON` | Kalit fayl o'rniga bir qatorli JSON (ixtiyoriy) | `{"type":"service_account",...}` |
| `TIMEZONE` | Vaqt zonasi | `Asia/Tashkent` |
| `PORT` | Healthcheck HTTP server porti | `7860` |

> **Eslatma (Render'da `Invalid JWT Signature` chiqmasligi uchun):** Firebase Console'dan yangi Service Account JSON yuklab oling va Render **Secret Files** ga `/etc/secrets/serviceAccountKey.json` sifatida joylang (yoki `FIREBASE_CREDENTIALS_JSON` ga bir qatorli toza JSON kiriting).

## 2. Telegram Botni ishga tushirish (`telegram_bot/`)
```bash
cd telegram_bot
pip install -r requirements.txt
python main.py
```
- O'z Telegram ID'ingizni bilish uchun botga `/myid` buyrug'ini yuboring.
- Yangi mijoz ro'yxatdan o'tganda va buyurtma berganda `ADMIN_CHAT_ID` ga tezkor status tugmalari (**Bog'lanildi**, **Qabul qilindi**, **Yakunlandi**, **Bekor qilindi**) bilan xabar boradi.

## 3. Web Admin PWA (`admin_web/`)
- `admin_web/` papkasini **Vercel** yoki **Firebase Hosting** ga deploy qiling.
- Telefonda yoki kompyuterda brauzer orqali ochib **"PWA O'rnatish" / "Add to Home Screen"** orqali ilova sifatida o'rnating.
