"""
A8 — ایجنت ریسک: حق وتوی مطلق. هر قاعده یک گیت باینری است؛ رد = نهایی و غیرقابل برگشت.
حجم لات از pip value واقعی جفت‌ارز محاسبه می‌شود (بدون حدس).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

from .contracts import GateResult

RISK_RULES = {
    "risk_per_trade_pct": 1.0,
    "max_concurrent_risk_pct": 3.0,
    "max_daily_loss_pct": 3.0,
    "max_weekly_loss_pct": 6.0,
    "max_open_trades": 3,
    "max_per_symbol": 1,
    "consecutive_losses_half": 2,
    "consecutive_losses_stop": 3,
    "news_buffer_minutes": 15,
    "min_sl_atr_mult": 1.5,
    "min_rr": 2.0,
    "equity_default": 10_000.0,
}



@dataclass
class AccountState:
    equity: float = RISK_RULES["equity_default"]
    open_trades: int = 0
    open_risk_pct: float = 0.0
    daily_loss_pct: float = 0.0
    weekly_loss_pct: float = 0.0
    consecutive_losses: int = 0
    per_symbol_open: dict = field(default_factory=dict)
    imminent_news_minutes: float = -1.0     # -1 = داده تقویم موجود نیست


@dataclass
class RiskVerdict:
    approved: bool
    lots: float = 0.0
    risk_amount: float = 0.0
    gates: list = field(default_factory=list)
    rejection_reasons: list = field(default_factory=list)


# مشخصات نمادها به engine/mas/symbols.py منتقل شد (تک منبع حقیقت برای چندارزی).
# SYM_SPEC اینجا برای سازگاری قبلی به شکل دیکشنری ساده نگه داشته می‌شود.
from .symbols import SYM_SPECS as _SYM_SPECS, size_lots_for_risk

SYM_SPEC = {sym: {"pip": s.pip, "pip_value_quote_per_lot": s.pip_value_quote_per_lot,
                  "quote_is_usd": s.quote_is_usd} for sym, s in _SYM_SPECS.items()}


def risk_budget_usd(equity: float, consecutive_losses: int,
                    size_factor: float = 1.0) -> float:
    """Return the shared per-trade USD budget for an account state.

    After two consecutive losses, new trades are capped at half size. Paper,
    Backtest, and the risk gate all use this function so execution adapters
    cannot silently restore the full risk budget after approval.
    """
    if (isinstance(consecutive_losses, bool)
            or not isinstance(consecutive_losses, int)
            or consecutive_losses < 0):
        raise ValueError("consecutive_losses must be a non-negative integer")
    if isinstance(equity, bool) or isinstance(size_factor, bool):
        raise ValueError("equity and size_factor must be numeric, not boolean")

    try:
        equity_n, size_factor_n = float(equity), float(size_factor)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("equity and size_factor must be finite numbers") from exc
    if not math.isfinite(equity_n) or equity_n <= 0:
        raise ValueError("equity must be finite and positive")
    if not math.isfinite(size_factor_n) or not 0.1 <= size_factor_n <= 1.0:
        raise ValueError("size_factor must be finite and between 0.1 and 1.0")

    effective_factor = min(size_factor_n, 0.5) if (
        consecutive_losses >= RISK_RULES["consecutive_losses_half"]
    ) else size_factor_n
    return equity_n * RISK_RULES["risk_per_trade_pct"] / 100.0 * effective_factor


def _pip_value_usd(symbol: str, price: float) -> float:
    spec = SYM_SPEC[symbol]
    v = spec["pip_value_quote_per_lot"]
    return v if spec["quote_is_usd"] else v / price


def evaluate_risk(symbol: str, direction: str, entry: float, sl: float, tp2: float,
                  price: float, acct: AccountState | None = None,
                  size_factor: float = 1.0) -> RiskVerdict:
    """سیگنال کاندید را مستقل می‌سنجد؛ خروجی تأیید/رد + حجم لات."""
    acct = acct or AccountState()
    gates, rej = [], []

    def g(name: str, ok: bool, detail: str = ""):
        gates.append(GateResult(name, ok, detail))
        if not ok:
            rej.append(f"{name}: {detail}")
        return ok

    account_numbers = (
        acct.equity, acct.open_risk_pct, acct.daily_loss_pct,
        acct.weekly_loss_pct, acct.imminent_news_minutes,
    )
    try:
        account_values = tuple(float(v) for v in account_numbers)
        account_numbers_finite = all(math.isfinite(v) for v in account_values)
    except (TypeError, ValueError, OverflowError):
        account_values = (0.0, float("inf"), float("inf"), float("inf"), -1.0)
        account_numbers_finite = False

    try:
        input_values = tuple(float(v) for v in (entry, sl, tp2, price, size_factor))
        finite_inputs = all(math.isfinite(v) for v in input_values) and account_numbers_finite
    except (TypeError, ValueError, OverflowError):
        input_values = (0.0, 0.0, 0.0, 0.0, 1.0)
        finite_inputs = False

    entry_n, sl_n, tp2_n, price_n, size_factor_n = input_values
    equity_n, open_risk_n, daily_loss_n, weekly_loss_n, news_minutes_n = account_values

    counters_valid = (
        isinstance(acct.open_trades, int) and not isinstance(acct.open_trades, bool)
        and acct.open_trades >= 0
        and isinstance(acct.consecutive_losses, int)
        and not isinstance(acct.consecutive_losses, bool)
        and acct.consecutive_losses >= 0
    )
    per_symbol_valid = (
        isinstance(acct.per_symbol_open, dict)
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0
                for v in acct.per_symbol_open.values())
    )
    account_valid = (
        account_numbers_finite and counters_valid and per_symbol_valid
        and equity_n > 0 and open_risk_n >= 0
        and daily_loss_n >= 0 and weekly_loss_n >= 0
        and news_minutes_n >= -1.0
    )
    inputs_valid = (
        finite_inputs and account_valid
        and entry_n > 0 and sl_n > 0 and tp2_n > 0 and price_n > 0
        and equity_n > 0 and 0.1 <= size_factor_n <= 1.0
    )

    # Keep gate evaluation total even when a caller supplies malformed state.
    # R-ACCOUNT will veto the candidate; safe sentinels prevent TypeError from
    # masking that deterministic rejection.
    safe_open_trades = acct.open_trades if counters_valid else RISK_RULES["max_open_trades"]
    safe_consecutive_losses = (
        acct.consecutive_losses if counters_valid else RISK_RULES["consecutive_losses_stop"]
    )
    safe_open_risk_pct = open_risk_n
    safe_daily_loss_pct = daily_loss_n
    safe_weekly_loss_pct = weekly_loss_n
    safe_news_minutes = news_minutes_n
    safe_per_symbol_open = acct.per_symbol_open if isinstance(acct.per_symbol_open, dict) else {}

    direction_valid = direction in ("BUY", "SELL")
    risk_dist = abs(entry_n - sl_n) if inputs_valid else 0.0
    stop_valid = inputs_valid and direction_valid and (
        (sl_n < entry_n) if direction == "BUY" else (sl_n > entry_n)
    )
    target_valid = inputs_valid and direction_valid and (
        (tp2_n > entry_n) if direction == "BUY" else (tp2_n < entry_n)
    )
    rr = abs(tp2_n - entry_n) / risk_dist if risk_dist > 0 else 0.0
    lots, risk_amount = 0.0, 0.0
    pips = risk_dist / SYM_SPEC[symbol]["pip"] if symbol in SYM_SPEC else 0.0
    sizing_error = ""
    if inputs_valid and direction_valid and stop_valid and target_valid and symbol in SYM_SPEC:
        try:
            requested_risk = risk_budget_usd(
                equity_n, safe_consecutive_losses, size_factor_n
            )
            lots, risk_amount = size_lots_for_risk(symbol, entry_n, sl_n, requested_risk)
        except (KeyError, ValueError, ArithmeticError) as exc:
            sizing_error = str(exc)
    else:
        sizing_error = "ورودی، نماد، جهت، SL، TP یا ضریب حجم نامعتبر است (0.1 تا 1.0)"

    g("R-ACCOUNT", account_valid,
      "وضعیت حساب دارای مقدار نامعتبر، غیرمتناهی یا شمارنده منفی است")
    g("R-RR", rr >= RISK_RULES["min_rr"] - 1e-9, f"RR={rr:.2f} < {RISK_RULES['min_rr']}")
    g("R-OPEN", safe_open_trades < RISK_RULES["max_open_trades"],
      f"معاملات باز {safe_open_trades} ≥ {RISK_RULES['max_open_trades']}")
    g("R-CONC", safe_open_risk_pct + RISK_RULES["risk_per_trade_pct"] <= RISK_RULES["max_concurrent_risk_pct"],
      f"ریسک همزمان {safe_open_risk_pct:.1f}% > {RISK_RULES['max_concurrent_risk_pct']}%")
    g("R-DAY", safe_daily_loss_pct < RISK_RULES["max_daily_loss_pct"],
      f"ضرر روزانه {safe_daily_loss_pct:.1f}% ≥ سقف")
    g("R-WK", safe_weekly_loss_pct < RISK_RULES["max_weekly_loss_pct"],
      f"ضرر هفتگی {safe_weekly_loss_pct:.1f}% ≥ سقف")
    g("R-SYM", safe_per_symbol_open.get(symbol, 0) < RISK_RULES["max_per_symbol"],
      "یک معامله باز در همین جفت‌ارز وجود دارد")
    g("R-ADDTOLOSS", safe_consecutive_losses < RISK_RULES["consecutive_losses_stop"],
      "سه ضرر متوالی → توقف تا بازبینی")
    g("R-DIR", direction_valid and stop_valid and target_valid,
      "جهت معامله یا سمت SL/TP با BUY/SELL سازگار نیست")
    g("R-SL", inputs_valid and risk_dist > 0 and pips > 0,
      f"فاصله SL یا ورودی نامعتبر ({risk_dist:.6f})")
    g("R-SIZE", lots > 0 and risk_amount > 0,
      sizing_error or "حجم پس از گرد کردن محافظه‌کارانه کمتر از حداقل لات است")

    if safe_news_minutes >= 0:
        g("R-NEWS", safe_news_minutes > RISK_RULES["news_buffer_minutes"],
          f"خبر پرتأثیر در {safe_news_minutes:.0f} دقیقه‌ای (پنجره ±{RISK_RULES['news_buffer_minutes']} دقیقه)")
    # اگر تقویم نبود R-NEWS با «نامعلوم» ثبت می‌شود؛ در گیت G6 کل سیستم با هشدار مدیریت می‌کند
    else:
        gates.append(GateResult("R-NEWS", True, "تقویم خبری در دسترس نیست — کنترل در G6 با هشدار"))

    approved = not rej
    return RiskVerdict(approved, lots if approved else 0.0, risk_amount if approved else 0.0,
                       gates, rej)
