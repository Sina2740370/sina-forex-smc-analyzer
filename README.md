# 📊 Sina Quant — موتور سیگنال‌دهی SMC فارکس

ابزار **کمکی معامله دستی**: تحلیل چندتایم‌فریم (SMC/ICT) → سیگنال → هشدار تلگرام → ثبت و آمار.
اجرای سفارش دستی است (MT5 روی گوشی)؛ هیچ معامله‌ی خودکاری انجام نمی‌شود.

> ⚠️ **وضعیت صادقانه:** هیچ ادعای سودآوری وجود ندارد. نتایج بک‌تست و MAS روی نمونه‌ی کوچک
> (دهها معامله) از صفر قابل تفکیک نیستند. جزئیات: `docs/MAS_RESULTS.md`.

---

## ✨ قابلیت‌ها

- Order Block، FVG، BOS/CHOCH (شکست فقط با **کلوز** کندل)، Liquidity Sweep، Displacement
- ناحیه Premium/Discount و تحلیل Top-Down (W1 / D1 / H4 / H1 / M15)
- فیلتر خبر (fail-closed) و فیلتر ساعت بسته بودن بازار
- اسکن خودکار هر ۱۵ دقیقه، ردیاب سیگنال (TP/SL/انقضا)
- هشدار تلگرام + PWA / Telegram Mini App
- محاسبه ریسک و حجم، ژورنال معاملات و آمار
- بک‌تستر بدون lookahead، تست حساسیت پارامتر (OAT)، walk-forward

---

## 🧱 ساختار

| مسیر | نقش |
|---|---|
| `engine/core/` | هسته خالص SMC (بدون وابستگی به شبکه/دیتابیس) |
| `engine/strategy/smc_topdown.py` | استراتژی اصلی؛ **لایو و بک‌تست از همین یک کد استفاده می‌کنند** |
| `engine/backtest/` | بک‌تستر و گزارش تشخیصی |
| `engine/data/` | دریافت و خواندن دیتا (CSV، yfinance، Dukascopy) |
| `engine/tools/` | ریسک، ژورنال، گیت سیگنال، سوییپ پارامتر |
| `engine/mas/` | سیستم چندایجنتی (۷ گیت) — **تحقیقاتی، هنوز به backend وصل نیست** |
| `backend/` | FastAPI، اسکجولر، تلگرام، دیتابیس |
| `frontend/` | PWA |
| `tests/` | تست‌ها (CI روی هر push و PR به main) |

---

## 🌍 نمادها

- **اعتبارسنجی‌شده (بک‌تست ۴ ساله M15):** EURUSD، GBPUSD، USDJPY، XAUUSD
- **XAUUSD در لایو غیرفعال است** (E[r] منفی و پایدار در سوییپ؛ تا بازطراحی سیگنال طلا)
- نمادهای دیگر در `backend/config.py` تعریف شده‌اند ولی **بک‌تست نشده‌اند**؛ با احتیاط استفاده شوند.

---

## ✅ معیار ارزیابی (پیش از هر سرمایه واقعی)

ستاپ‌ها RR ≥ 2 دارند، پس win rate ≈ ۳۵–۴۵٪ طبیعی است (سربه‌سر ≈ ۳۳٪). معیار قضاوت:

- امید ریاضی (E[R]) **مثبت** و پایدار نسبت به تغییر ±۲۰٪ پارامترها
- Profit Factor ≥ 1.3
- Max Drawdown ≤ 15٪
- تعداد معامله به اندازه کافی (هدف: ۱۰۰+ برای هر ادعای آماری)
- انحراف paper trading از بک‌تست کوچک و توضیح‌پذیر

دمو ۲۰ روزه فقط **تست عملیاتی** (تطابق لایو با بک‌تست، سالم بودن هشدارها) است، نه اثبات سودآوری.

---

## 🚀 اجرا

```bash
pip install -r requirements.txt
python -m pytest -q                      # ۲۰۹ تست
uvicorn backend.main:app --reload        # سرویس
python -m engine.cli backtest --source csv --csv-dir engine/data --symbols EURUSD
```

مستندات بیشتر: `engine/ENGINE_README.md`، `docs/MAS.md`، `docs/MAS_RESULTS.md`.

## 🔐 محیط (Render → Environment)

`DATABASE_URL`، `TELEGRAM_BOT_TOKEN`، `TELEGRAM_CHAT_ID`، `FRED_API_KEY`، `ADMIN_KEY`.
هرگز کلید واقعی در مخزن کامیت نشود (نمونه: `.env.example`).
