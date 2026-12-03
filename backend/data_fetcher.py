"""
دریافت داده OHLCV با کش هوشمند + فایل‌بک دیسک
Top-Down: 1wk → 1d → 4h → 1h → 15m
+ قیمت‌های زنده
"""
import warnings
import logging
import time
import json
import os
import threading
from datetime import datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

import pandas as pd
import yfinance as yf

from .config import CANDLE_LIMIT, MIN_CANDLES, CACHE_TTL, SYMBOLS

warnings.filterwarnings("ignore")
logger = logging.getLogger(__name__)

# مسیر کش دیسک
CACHE_FILE = os.getenv("CACHE_FILE", "data_cache.json")
MAX_STORE = 500
_YF_LOCK = threading.Lock()  # حداکثر کندل ذخیره‌شده در کش

# ============================================================
#  کش هوشمند (in-memory)
# ============================================================
_cache = {}


def _cache_key(symbol: str, tf: str) -> str:
    return f"{symbol}:{tf}"


def _is_cache_valid(key: str, ttl_minutes: float) -> bool:
    if key not in _cache:
        return False
    elapsed = (time.time() - _cache[key]["ts"]) / 60
    return elapsed < ttl_minutes


def _get_cached(key: str) -> Optional[list]:
    if key in _cache:
        return _cache[key]["data"]
    return None


def _set_cache(key: str, data: list):
    _cache[key] = {"data": data, "ts": time.time()}


# ============================================================
#  کش دیسک (مقاوم به ری‌استارت)
# ============================================================

def _save_cache_to_disk():
    """ذخیره کش توی فایل"""
    try:
        serializable = {}
        for k, v in _cache.items():
            serializable[k] = v
        with open(CACHE_FILE, "w") as f:
            json.dump(serializable, f)
    except Exception as e:
        logger.debug(f"خطا در ذخیره کش دیسک: {e}")


def _load_cache_from_disk():
    """بارگذاری کش از فایل"""
    global _cache
    if not os.path.exists(CACHE_FILE):
        return
    try:
        with open(CACHE_FILE, "r") as f:
            _cache = json.load(f)
        # پاک کردن کش‌های خیلی قدیمی (بیشتر از 24 ساعت)
        now = time.time()
        _cache = {
            k: v for k, v in _cache.items()
            if (now - v.get("ts", 0)) < 86400
        }
        logger.info(f"📦 کش از دیسک بارگذاری شد ({len(_cache)} آیتم)")
    except Exception as e:
        logger.warning(f"خطا در بارگذاری کش دیسک: {e}")
        _cache = {}


# بارگذاری در import
_load_cache_from_disk()


# ============================================================
#  تمیزکاری DataFrame
# ============================================================

def _clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    df = df.rename(columns={
        "Open": "open", "High": "high", "Low": "low",
        "Close": "close", "Volume": "volume",
    })

    df = df.reset_index()
    for col in ("Datetime", "Date", "index"):
        if col in df.columns:
            df = df.rename(columns={col: "time"})
            break

    cols = ["time", "open", "high", "low", "close"]
    if "volume" in df.columns:
        cols.append("volume")
    else:
        df["volume"] = 0
        cols.append("volume")

    return df[cols].dropna()


YF_INTERVAL_MAP = {
    "15m": ("15m", "5d"),
    "30m": ("30m", "1mo"),
    "1h":  ("60m", "1mo"),
    "4h":  ("1h", "3mo"),
    "1d":  ("1d", "1y"),
    "1wk": ("1wk", "5y"),
}


# ============================================================
#  دریافت داده OHLCV
# ============================================================

def fetch_ohlcv(symbol: str, timeframe: str = "15m",
                limit: int = CANDLE_LIMIT,
                use_cache: bool = True) -> list:
    key = _cache_key(symbol, timeframe)
    ttl = CACHE_TTL.get(timeframe, 15)

    if use_cache and _is_cache_valid(key, ttl):
        cached = _get_cached(key)
        if cached:
            return cached[-limit:]

    if timeframe not in YF_INTERVAL_MAP:
        logger.warning(f"تایم‌فریم نامعتبر: {timeframe}")
        return []

    yf_interval, period = YF_INTERVAL_MAP[timeframe]

    try:
        with _YF_LOCK:
            df = yf.download(
                symbol, interval=yf_interval, period=period,
                progress=False, auto_adjust=False, threads=False,
            )

        if df is None or df.empty:
            return []

        df = _clean_dataframe(df)

        if timeframe == "4h" and yf_interval == "1h":
            df = _resample_to_4h(df)

        df = df.tail(MAX_STORE)

        records = [{
            "time": row["time"].isoformat() if hasattr(row["time"], "isoformat")
                    else str(row["time"]),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row.get("volume", 0)),
        } for _, row in df.iterrows()]

        _set_cache(key, records)
        _save_cache_to_disk()
        return records[-limit:]

    except Exception as e:
        logger.error(f"❌ خطا fetch {symbol} {timeframe}: {e}")
        old = _get_cached(key)
        if old:
            return old[-limit:]
        return []


def _resample_to_4h(df: pd.DataFrame) -> pd.DataFrame:
    df = df.set_index("time")
    out = pd.DataFrame({
        "open":   df["open"].resample("4h").first(),
        "high":   df["high"].resample("4h").max(),
        "low":    df["low"].resample("4h").min(),
        "close":  df["close"].resample("4h").last(),
        "volume": df["volume"].resample("4h").sum(),
    }).dropna()
    return out.reset_index()


# ============================================================
#  زمان فعال بازار FX برای سنجش تازگی داده
# ============================================================

_FX_TZ = ZoneInfo("America/New_York")


def _as_utc_datetime(value) -> datetime:
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError("timestamp is NaT")
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize("UTC")
    else:
        timestamp = timestamp.tz_convert("UTC")
    return timestamp.to_pydatetime()


def fx_market_elapsed_minutes(start, end) -> float:
    """Elapsed FX trading minutes, excluding the weekly New York close.

    Spot FX is treated as open Sunday 17:00 New York through Friday
    17:00 New York. The IANA zone handles New York DST transitions.
    Exchange/broker-specific holidays and intraday maintenance breaks are
    intentionally not guessed; providers must supply those separately.
    """
    start_utc = _as_utc_datetime(start)
    end_utc = _as_utc_datetime(end)
    if end_utc < start_utc:
        raise ValueError("end precedes start")
    if end_utc == start_utc:
        return 0.0

    first_day = start_utc.astimezone(_FX_TZ).date()
    last_day = end_utc.astimezone(_FX_TZ).date()
    elapsed_seconds = 0.0
    day = first_day
    while day <= last_day:
        weekday = day.weekday()
        if weekday == 6:  # Sunday: opens at 17:00 New York
            session_start = datetime.combine(day, dt_time(17, 0), tzinfo=_FX_TZ)
            session_end = datetime.combine(day + timedelta(days=1), dt_time.min, tzinfo=_FX_TZ)
        elif weekday <= 3:  # Monday through Thursday: continuous
            session_start = datetime.combine(day, dt_time.min, tzinfo=_FX_TZ)
            session_end = datetime.combine(day + timedelta(days=1), dt_time.min, tzinfo=_FX_TZ)
        elif weekday == 4:  # Friday: closes at 17:00 New York
            session_start = datetime.combine(day, dt_time.min, tzinfo=_FX_TZ)
            session_end = datetime.combine(day, dt_time(17, 0), tzinfo=_FX_TZ)
        else:  # Saturday: closed
            session_start = session_end = None

        if session_start is not None:
            left = max(start_utc, session_start.astimezone(timezone.utc))
            right = min(end_utc, session_end.astimezone(timezone.utc))
            if right > left:
                elapsed_seconds += (right - left).total_seconds()
        day += timedelta(days=1)

    return elapsed_seconds / 60.0


# ============================================================
#  دریافت 5 تایم‌فریم
# ============================================================

def fetch_topdown(symbol: str, now=None) -> dict:
    """داده‌های Top-Down را می‌گیرد و تازگی M15 را پیش از تحلیل اعتبارسنجی می‌کند."""
    result = {}
    snapshot = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if snapshot.tzinfo is None:
        snapshot = snapshot.tz_localize("UTC")
    else:
        snapshot = snapshot.tz_convert("UTC")
    timeframes = ["1wk", "1d", "4h", "1h", "15m"]

    for tf in timeframes:
        data = fetch_ohlcv(symbol, tf)
        min_required = 20 if tf in ("1wk", "1d") else MIN_CANDLES

        if len(data) < min_required:
            if tf in ("1wk", "1d") and len(data) > 0:
                result[tf] = data
                continue
            return {"error": f"{tf} داده کافی نیست"}

        result[tf] = data

    # در مسیر CLI همین سقف ۴۵ دقیقه برای کندل M15 استفاده می‌شود.
    # کش قدیمی در صورت خطای منبع نباید به سیگنال زنده تبدیل شود.
    try:
        last_open = pd.Timestamp(result["15m"][-1]["time"])
        if pd.isna(last_open):
            raise ValueError("آخرین زمان کندل 15m تهی است")
        if last_open.tzinfo is None:
            last_open = last_open.tz_localize("UTC")
        else:
            last_open = last_open.tz_convert("UTC")
        last_close = last_open + pd.Timedelta(minutes=15)
        if last_close > snapshot:
            return {"error": "آخرین کندل 15m هنوز بسته نشده است"}
        age_minutes = fx_market_elapsed_minutes(last_close, snapshot)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"error": f"زمان آخرین کندل 15m نامعتبر است: {exc}"}

    if age_minutes > 45:
        return {"error": f"داده 15m کهنه است ({age_minutes:.0f} دقیقه زمان فعال بازار FX از بسته‌شدن آخرین کندل گذشته)"}

    return result


# ============================================================
#  قیمت‌های زنده
# ============================================================

_prices_cache = {"data": {}, "ts": 0}
PRICES_TTL_SECONDS = 30

# آخرین باری که حداقل یک قیمت زنده با موفقیت دریافت شد (برای health check)
_last_price_success_ts = 0.0


def fetch_live_prices(use_cache: bool = True) -> dict:
    global _prices_cache

    if use_cache and _prices_cache["data"]:
        elapsed = time.time() - _prices_cache["ts"]
        if elapsed < PRICES_TTL_SECONDS:
            return _prices_cache["data"]

    result = {}

    for symbol, name in SYMBOLS.items():
        try:
            with _YF_LOCK:
                df = yf.download(
                    symbol, period="1d", interval="5m",
                    progress=False, auto_adjust=False, threads=False,
                )

            if df is None or df.empty:
                continue

            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

            df = df.rename(columns={
                "Open": "open", "High": "high", "Low": "low",
                "Close": "close", "Volume": "volume",
            })

            current = float(df["close"].iloc[-1])
            open_price = float(df["open"].iloc[0])

            change = current - open_price
            change_pct = (change / open_price * 100) if open_price else 0

            is_gold = symbol == "GC=F"
            decimals = 2 if is_gold else 5

            result[symbol] = {
                "symbol": symbol,
                "name": name,
                "price": round(current, decimals),
                "change": round(change, decimals),
                "change_pct": round(change_pct, 2),
                "direction": "up" if change >= 0 else "down",
            }

        except Exception as e:
            logger.warning(f"خطا در قیمت زنده {symbol}: {e}")
            continue

    if result:
        _prices_cache["data"] = result
        _prices_cache["ts"] = time.time()
        global _last_price_success_ts
        _last_price_success_ts = time.time()
        logger.info(f"💰 {len(result)} قیمت زنده دریافت شد")

    return result


# ============================================================
#  وضعیت سلامت Data Feed (برای /api/health)
# ============================================================

def data_feed_health(max_age_seconds: int = 900) -> dict:
    """آیا اخیراً قیمت زنده با موفقیت دریافت شده؟
    max_age_seconds: بعد از این مدت بدون دریافت موفق، Feed 'down' حساب می‌شه
    (پیش‌فرض ۱۵ دقیقه = یک دور اسکن کامل)."""
    if _last_price_success_ts == 0:
        return {"healthy": False, "seconds_since_success": None, "reason": "هنوز هیچ دریافت موفقی ثبت نشده"}

    age = time.time() - _last_price_success_ts
    healthy = age < max_age_seconds
    return {
        "healthy": healthy,
        "seconds_since_success": round(age),
        "reason": None if healthy else f"{round(age)} ثانیه از آخرین دریافت موفق گذشته",
    }


# ============================================================
#  سازگاری
# ============================================================

def get_cache_stats() -> dict:
    return {
        "size": len(_cache),
        "prices_cached": len(_prices_cache["data"]) > 0,
        "disk_cache": os.path.exists(CACHE_FILE),
    }
