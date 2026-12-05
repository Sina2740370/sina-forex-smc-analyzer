"""
گزارش دمو/پیپر: نتایج واقعی لایو در برابر مرجع بک‌تست.

سیگنال‌های لایو از قبل در دیتابیس ثبت و توسط signal_tracker با همان قواعد بک‌تست
(اسپرد، SL اول، گپ، EXPIRED با mark-to-market) بسته می‌شوند؛ پس همین‌ها «پیپر»اند.
این ماژول فقط آن‌ها را به R تبدیل می‌کند و صادقانه می‌گوید آیا با مرجع بک‌تست
سازگارند یا نه — بدون ادعای سودآوری با نمونه‌ی کوچک.

نکته: EXPIRED اینجا با R واقعی (mark-to-market) حساب می‌شود، مثل بک‌تست؛
در /api/stats فعلی R آن صفر فرض می‌شود.
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timezone
from typing import Iterable, Optional

import numpy as np
import pandas as pd

from engine.backtest.runner import summarize

MIN_TRADES_RELIABLE = 30
TARGET_CI_HALF_WIDTH_R = 0.25
FALLBACK_SD_R = 1.2          # انحراف معیار R وقتی داده کم است (ستاپ‌های RR≈2)
CLOSED_STATUSES = ("WIN", "LOSS", "EXPIRED")

# مرجع: E[R] بک‌تست ۴ ساله‌ی EURUSD با پیکربندی 0.72/0.24 (روی همان داده تنظیم‌شده؛
# خوش‌بینانه است). با PAPER_BASELINE_E_R در Render قابل تغییر است.
DEFAULT_BASELINE_E_R = 0.25
EQUITY_MAX_POINTS = 300
MC_SIMS = 500
MC_SEED = 42


def _baseline_from_env() -> float:
    try:
        return float(os.getenv("PAPER_BASELINE_E_R", DEFAULT_BASELINE_E_R))
    except ValueError:
        return DEFAULT_BASELINE_E_R


def _parse_dt(value) -> Optional[pd.Timestamp]:
    if value is None:
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def rows_to_trades(rows: Iterable[dict], pip_sizes: dict) -> tuple:
    """ردیف‌های دیتابیس → (معاملات با R، تعداد ردیف‌های ردشده)."""
    trades, skipped = [], 0
    for row in rows:
        status = row.get("status")
        if status not in CLOSED_STATUSES:
            continue
        try:
            entry, sl, pnl = float(row["entry"]), float(row["sl"]), row.get("pnl_pips")
            pip = float(pip_sizes.get(row["symbol"], 0.0001))
            risk_pips = abs(entry - sl) / pip
            if pnl is None or risk_pips <= 0 or not math.isfinite(float(pnl)):
                raise ValueError("incomplete")
            r = float(pnl) / risk_pips
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            skipped += 1
            continue
        ct = _parse_dt(row.get("closed_at")) or _parse_dt(row.get("created_at"))
        if ct is None:
            skipped += 1
            continue
        trades.append({"symbol": row["symbol"], "r": round(r, 4), "status": status,
                       "close_time": ct})
    return trades, skipped


def _finite_pair(pair) -> list:
    """بازه‌ی اطمینان نامحدود (مثلاً n=1) در JSON خطا می‌دهد؛ به [None, None] تبدیل می‌شود."""
    try:
        lo, hi = pair
        if math.isfinite(lo) and math.isfinite(hi):
            return [lo, hi]
    except (TypeError, ValueError):
        pass
    return [None, None]


def _json_safe_summary(s: dict) -> dict:
    out = dict(s)
    for key in ("expectancy_ci95", "win_rate_ci95"):
        if key in out:
            out[key] = _finite_pair(out[key])
    return out


def equity_curve(trades: list, max_points: int = EQUITY_MAX_POINTS) -> list:
    """منحنی سرمایه به R (تجمعی) به ترتیب زمان بسته‌شدن."""
    ordered = sorted(trades, key=lambda t: t["close_time"])
    cum, out = 0.0, []
    for t in ordered:
        cum += t["r"]
        out.append({"t": t["close_time"].isoformat(), "r": round(t["r"], 3),
                    "cum": round(cum, 3), "symbol": t["symbol"], "status": t["status"]})
    return out[-max_points:] if len(out) > max_points else out


def monte_carlo_drawdown(rs: list, sims: int = MC_SIMS, seed: int = MC_SEED) -> Optional[dict]:
    """بوت‌استرپ: بدترین افت (R) در بازنمونه‌گیری معاملات واقعی؛ فقط با نمونه‌ی کافی."""
    if len(rs) < MIN_TRADES_RELIABLE:
        return None
    arr = np.asarray(rs, dtype=float)
    rng = np.random.default_rng(seed)
    draws = rng.choice(arr, size=(sims, len(arr)), replace=True)
    cum = np.cumsum(draws, axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.zeros((sims, 1)), cum], axis=1), axis=1)[:, 1:]
    dd = (peak - cum).max(axis=1)
    return {"n_sims": sims, "horizon": int(len(arr)),
            "p50_dd_r": round(float(np.percentile(dd, 50)), 2),
            "p95_dd_r": round(float(np.percentile(dd, 95)), 2)}


def required_trades(sd_r: float, half_width: float = TARGET_CI_HALF_WIDTH_R) -> int:
    """حداقل n تا نیم‌پهنای بازه‌ی اطمینان ۹۵٪ امید ریاضی ≤ half_width شود."""
    sd = sd_r if sd_r and math.isfinite(sd_r) and sd_r > 0 else FALLBACK_SD_R
    return int(math.ceil((1.96 * sd / half_width) ** 2))


def compare_to_baseline(s: dict, baseline_er: float) -> dict:
    """سنجش E[R] لایو (با بازه‌ی اطمینان) در برابر مرجع بک‌تست."""
    n = s.get("n", 0)
    if n < MIN_TRADES_RELIABLE:
        return {"status": "insufficient_data",
                "text": f"داده کافی نیست ({n} معامله؛ حداقل {MIN_TRADES_RELIABLE})"}
    lo, hi = s["expectancy_ci95"]
    if hi < baseline_er:
        return {"status": "below_backtest",
                "text": "عملکرد لایو به‌طور معنادار پایین‌تر از مرجع بک‌تست است؛ "
                        "علت را بررسی کن (اسپرد/اجرا/تغییر بازار/بیش‌برازش بک‌تست)"}
    if lo > baseline_er:
        return {"status": "above_backtest",
                "text": "لایو بالاتر از مرجع بک‌تست است؛ با نمونه‌ی بیشتر تأیید کن"}
    return {"status": "consistent",
            "text": "با مرجع بک‌تست سازگار است (تفاوت از نویز قابل تشخیص نیست)"}


def _verdict_vs_zero(s: dict) -> str:
    n = s.get("n", 0)
    if n < MIN_TRADES_RELIABLE:
        return "داده کافی نیست"
    lo, hi = s["expectancy_ci95"]
    if lo > 0:
        return "شواهد لبه‌ی مثبت (هنوز باید تأیید شود)"
    if hi < 0:
        return "شواهد زیان‌ده بودن"
    return "نامشخص: بازه‌ی اطمینان صفر را شامل می‌شود"


def build_report(rows: Iterable[dict], pip_sizes: dict,
                 baseline_er: Optional[float] = None,
                 test_days: int = 20,
                 now: Optional[datetime] = None) -> dict:
    baseline = _baseline_from_env() if baseline_er is None else float(baseline_er)
    rows = list(rows)
    trades, skipped = rows_to_trades(rows, pip_sizes)

    now_ts = _parse_dt(now or datetime.now(timezone.utc))
    created = [t for t in (_parse_dt(r.get("created_at")) for r in rows) if t is not None]
    days_running = None
    if created:
        days_running = round((now_ts - min(created)).total_seconds() / 86400.0, 1)

    report = {
        "baseline_e_r": baseline,
        "baseline_note": "E[R] بک‌تست ۴ ساله EURUSD (تنظیم‌شده روی همان داده؛ خوش‌بینانه)",
        "r_basis": "WIN/LOSS/EXPIRED با R واقعی (EXPIRED = mark-to-market مثل بک‌تست)",
        "days_running": days_running,
        "test_duration_days": test_days,
        "skipped_rows": skipped,
        "min_trades_reliable": MIN_TRADES_RELIABLE,
    }
    if not trades:
        report.update({
            "n": 0, "overall": {"n": 0},
            "comparison": compare_to_baseline({"n": 0}, baseline),
            "verdict_vs_zero": _verdict_vs_zero({"n": 0}),
            "by_symbol": [],
            "equity": [], "monte_carlo": None,
            "required_trades_for_ci": required_trades(FALLBACK_SD_R),
        })
        return report

    s = summarize(trades)
    rs = [t["r"] for t in trades]
    sd = float(pd.Series(rs).std(ddof=1)) if len(rs) > 1 else FALLBACK_SD_R
    report.update({
        "n": s["n"],
        "overall": _json_safe_summary(s),
        "comparison": compare_to_baseline(s, baseline),
        "verdict_vs_zero": _verdict_vs_zero(s),
        "required_trades_for_ci": required_trades(sd if len(rs) >= 10 else FALLBACK_SD_R),
        "equity": equity_curve(trades),
        "monte_carlo": monte_carlo_drawdown(rs),
    })

    per = []
    for sym in sorted({t["symbol"] for t in trades}):
        sub = summarize([t for t in trades if t["symbol"] == sym])
        per.append({
            "symbol": sym,
            "n": sub["n"],
            "expectancy_r": sub["expectancy_r"],
            "expectancy_ci95": _finite_pair(sub["expectancy_ci95"]),
            "win_rate": sub["win_rate"],
            "profit_factor": sub["profit_factor"],
            "total_r": sub["total_r"],
            "reliable": sub["n"] >= MIN_TRADES_RELIABLE,
        })
    report["by_symbol"] = per
    return report


def get_paper_report() -> dict:
    """گزارش از دیتابیس زنده (import تنبل تا ماژول بدون DB هم قابل تست باشد)."""
    from .config import PIP_SIZE, TEST_DURATION_DAYS
    from .database import get_all_signals

    rows = get_all_signals(limit=5000)
    return build_report(rows, PIP_SIZE, test_days=TEST_DURATION_DAYS)
