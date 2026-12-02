"""
A8 — ایجنت ریسک: حق وتوی مطلق. هر قاعده یک گیت باینری است؛ رد = نهایی و غیرقابل برگشت.
حجم لات از pip value واقعی جفت‌ارز محاسبه می‌شود (بدون حدس).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import uuid

from .contracts import GateResult, SizingResult

RISK_RULES = {
    "risk_per_trade_pct": 0.5,
    "max_concurrent_risk_pct": 3.0,
    "max_daily_loss_pct": 2.0,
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
    # قفل سخت ریسک؛ فقط با بازبینی/ریست صریح قابل آزادسازی است.
    # consecutive_losses نیز برای سازگاری با stateهای قدیمی همچنان قفل را فعال می‌کند.
    risk_lock_active: bool = False
    per_symbol_open: dict = field(default_factory=dict)
    imminent_news_minutes: float = -1.0     # -1 = داده تقویم موجود نیست


@dataclass
class RiskVerdict:
    approved: bool
    lots: float = 0.0
    risk_amount: float = 0.0
    gates: list = field(default_factory=list)
    rejection_reasons: list = field(default_factory=list)
    sizing_result: SizingResult | None = None


# مشخصات نمادها به engine/mas/symbols.py منتقل شد (تک منبع حقیقت برای چندارزی).
# SYM_SPEC اینجا برای سازگاری قبلی به شکل دیکشنری ساده نگه داشته می‌شود.
from .symbols import SYM_SPECS as _SYM_SPECS, size_lots_for_risk

SYM_SPEC = {sym: {"pip": s.pip, "pip_value_quote_per_lot": s.pip_value_quote_per_lot,
                  "quote_is_usd": s.quote_is_usd} for sym, s in _SYM_SPECS.items()}


def _pip_value_usd(symbol: str, price: float) -> float:
    spec = SYM_SPEC[symbol]
    v = spec["pip_value_quote_per_lot"]
    return v if spec["quote_is_usd"] else v / price


def _validate_account_state(acct: AccountState) -> list[str]:
    """Validate untrusted account projections before they can influence risk gates."""
    import math

    errors: list[str] = []

    def finite_number(name: str, value, *, positive: bool = False,
                      non_negative: bool = False) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{name} must be a numeric value")
            return
        if not math.isfinite(float(value)):
            errors.append(f"{name} must be finite")
            return
        if positive and value <= 0:
            errors.append(f"{name} must be positive")
        if non_negative and value < 0:
            errors.append(f"{name} cannot be negative")

    if not isinstance(acct, AccountState):
        return ["account state must be an AccountState instance"]

    finite_number("equity", acct.equity, positive=True)
    finite_number("open_risk_pct", acct.open_risk_pct, non_negative=True)
    # Ledger projections store loss magnitudes as non-negative percentages.
    finite_number("daily_loss_pct", acct.daily_loss_pct, non_negative=True)
    finite_number("weekly_loss_pct", acct.weekly_loss_pct, non_negative=True)

    for name in ("open_trades", "consecutive_losses"):
        value = getattr(acct, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append(f"{name} must be a non-negative integer")

    if not isinstance(acct.risk_lock_active, bool):
        errors.append("risk_lock_active must be boolean")

    if not isinstance(acct.per_symbol_open, dict):
        errors.append("per_symbol_open must be a mapping")
    else:
        total_symbol_positions = 0
        for symbol, count in acct.per_symbol_open.items():
            if not isinstance(symbol, str) or not symbol.strip():
                errors.append("per_symbol_open keys must be non-empty symbols")
                continue
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                errors.append(f"per_symbol_open[{symbol!r}] must be a non-negative integer")
                continue
            total_symbol_positions += count
        if (isinstance(acct.open_trades, int) and not isinstance(acct.open_trades, bool)
                and total_symbol_positions > acct.open_trades):
            errors.append("per_symbol_open total cannot exceed open_trades")

    news = acct.imminent_news_minutes
    if isinstance(news, bool) or not isinstance(news, (int, float)) or not math.isfinite(float(news)):
        errors.append("imminent_news_minutes must be finite numeric data")
    elif news != -1 and news < 0:
        errors.append("imminent_news_minutes must be -1 (unavailable) or non-negative")

    return errors


def evaluate_risk(symbol: str, direction: str, entry: float, sl: float, tp2: float,
                  price: float, acct: AccountState | None = None,
                  size_factor: float = 1.0, fx_timestamp: str | None = None) -> RiskVerdict:
    """سیگنال کاندید را مستقل می‌سنجد؛ خروجی تأیید/رد + حجم لات."""
    acct = AccountState() if acct is None else acct
    gates, rej = [], []

    state_errors = _validate_account_state(acct)
    if state_errors:
        detail = "; ".join(state_errors)
        return RiskVerdict(
            False, 0.0, 0.0,
            [GateResult("R-STATE", False, detail)],
            [f"R-STATE: {detail}"],
            None,
        )

    def g(name: str, ok: bool, detail: str = ""):
        gates.append(GateResult(name, ok, detail))
        if not ok:
            rej.append(f"{name}: {detail}")
        return ok

    import math
    valid_numbers = all(math.isfinite(float(v)) for v in (entry, sl, tp2, price, acct.equity, size_factor))
    inputs_valid = valid_numbers and entry > 0 and sl > 0 and tp2 > 0 and price > 0 and acct.equity > 0
    direction_valid = direction in ("BUY", "SELL")
    risk_dist = abs(entry - sl) if inputs_valid else 0.0
    stop_valid = direction_valid and ((sl < entry) if direction == "BUY" else (sl > entry))
    target_valid = direction_valid and ((tp2 > entry) if direction == "BUY" else (tp2 < entry))
    rr = abs(tp2 - entry) / risk_dist if risk_dist > 0 else 0.0
    # Apply the configured half-size throttle after two consecutive losses.
    # Three losses remain a hard stop through R-ADDTOLOSS below.
    loss_size_factor = (
        0.5 if acct.consecutive_losses >= RISK_RULES["consecutive_losses_half"] else 1.0
    )
    effective_size_factor = size_factor * loss_size_factor
    risk_usd_full = acct.equity * RISK_RULES["risk_per_trade_pct"] / 100.0 if inputs_valid else 0.0
    requested_risk = risk_usd_full * effective_size_factor if inputs_valid else 0.0
    pips = risk_dist / SYM_SPEC[symbol]["pip"] if symbol in SYM_SPEC else 0.0
    lots, risk_amount = 0.0, 0.0
    sizing_error = ""
    if (inputs_valid and direction_valid and stop_valid and target_valid
            and symbol in SYM_SPEC and 0.1 <= effective_size_factor <= 1.0):
        try:
            lots, risk_amount = size_lots_for_risk(symbol, entry, sl, requested_risk)
        except (KeyError, ValueError, ArithmeticError) as exc:
            sizing_error = str(exc)
    else:
        sizing_error = "ورودی، نماد، جهت، SL، TP یا ضریب حجم مؤثر نامعتبر است"

    g("R-RR", rr >= RISK_RULES["min_rr"] - 1e-9, f"RR={rr:.2f} < {RISK_RULES['min_rr']}")
    g("R-OPEN", acct.open_trades < RISK_RULES["max_open_trades"],
      f"معاملات باز {acct.open_trades} ≥ {RISK_RULES['max_open_trades']}")
    new_risk_pct = (risk_amount / acct.equity * 100.0) if acct.equity > 0 else 0.0
    g("R-CONC", acct.open_risk_pct + new_risk_pct <= RISK_RULES["max_concurrent_risk_pct"],
      f"ریسک همزمان {acct.open_risk_pct:.2f}% + ریسک جدید {new_risk_pct:.2f}% از سقف عبور می‌کند")
    # Realized daily/weekly loss budgets are distinct from concurrent open exposure.
    # Existing open risk is governed independently by R-CONC above.
    g("R-DAY", acct.daily_loss_pct + new_risk_pct <= RISK_RULES["max_daily_loss_pct"],
      f"ضرر روزانه {acct.daily_loss_pct:.2f}% + ریسک جدید {new_risk_pct:.2f}% از سقف عبور می‌کند")
    g("R-WK", acct.weekly_loss_pct + new_risk_pct <= RISK_RULES["max_weekly_loss_pct"],
      f"ضرر هفتگی {acct.weekly_loss_pct:.2f}% + ریسک جدید {new_risk_pct:.2f}% از سقف عبور می‌کند")
    g("R-SYM", acct.per_symbol_open.get(symbol, 0) < RISK_RULES["max_per_symbol"],
      "یک معامله باز در همین جفت‌ارز وجود دارد")
    loss_streak_locked = acct.risk_lock_active or acct.consecutive_losses >= RISK_RULES["consecutive_losses_stop"]
    g("R-ADDTOLOSS", not loss_streak_locked,
      "قفل سخت پس از سه ضرر متوالی فعال است؛ فقط بازبینی و ریست صریح مجاز است")
    g("R-DIR", direction_valid and stop_valid and target_valid,
      "جهت معامله یا سمت SL/TP با BUY/SELL سازگار نیست")
    g("R-SL", inputs_valid and risk_dist > 0 and pips > 0, f"فاصله SL نامعتبر ({risk_dist:.6f})")
    g("R-SIZE", lots > 0 and risk_amount > 0,
      sizing_error or "حجم پس از گرد کردن محافظه‌کارانه کمتر از حداقل لات است")

    if acct.imminent_news_minutes >= 0:
        g("R-NEWS", acct.imminent_news_minutes > RISK_RULES["news_buffer_minutes"],
          f"خبر پرتأثیر در {acct.imminent_news_minutes:.0f} دقیقه‌ای (پنجره ±{RISK_RULES['news_buffer_minutes']} دقیقه)")
    # اگر تقویم نبود R-NEWS با «نامعلوم» ثبت می‌شود؛ در گیت G6 کل سیستم با هشدار مدیریت می‌کند
    else:
        gates.append(GateResult("R-NEWS", True, "تقویم خبری در دسترس نیست — کنترل در G6 با هشدار"))

    approved = not rej
    sizing_result = None
    if approved:
        from decimal import Decimal
        from .symbols import get_spec
        spec = get_spec(symbol)
        spec_payload = {"pip": str(spec.pip), "pip_value_quote_per_lot": str(spec.pip_value_quote_per_lot),
                        "quote_is_usd": spec.quote_is_usd, "spread": str(spec.typical_spread_pips),
                        "digits": spec.digits}
        spec_version = hashlib.sha256(json.dumps(spec_payload, sort_keys=True).encode()).hexdigest()[:16]
        per_lot_risk = Decimal(str(risk_amount)) / Decimal(str(lots))
        fx_rate = "" if spec.quote_is_usd else str(price)
        sizing_result = SizingResult(
            sizing_id=str(uuid.uuid4()), approved=True, symbol=symbol, direction=direction,
            entry_price=str(Decimal(str(entry))), stop_loss=str(Decimal(str(sl))),
            lots=str(Decimal(str(lots))), requested_risk=str(Decimal(str(requested_risk))),
            actual_risk=str(Decimal(str(risk_amount))), per_lot_risk=str(per_lot_risk),
            lot_step="0.01", min_lot="0.01", max_lot="50", spec_version=spec_version,
            fx_rate=fx_rate, fx_timestamp=(fx_timestamp or "") if fx_rate else "",
            risk_config_hash=hashlib.sha256(json.dumps(RISK_RULES, sort_keys=True).encode()).hexdigest()[:16],
        )
    return RiskVerdict(approved, lots if approved else 0.0, risk_amount if approved else 0.0,
                       gates, rej, sizing_result)



def validate_ledger_open_event(ledger, initial_balance: str, prior_events, opening_event) -> None:
    """Re-run every Risk Agent gate against the transaction's authoritative Ledger prefix.

    This callback is invoked by SQLiteLedger while BEGIN IMMEDIATE is held. It
    deliberately fails closed if historical open exposure cannot be reconstructed.
    """
    import math
    from decimal import Decimal, InvalidOperation
    from .ledger import LedgerError

    payload = opening_event.payload
    sizing = payload.get("sizing_result")
    context = payload.get("risk_context")
    if not isinstance(sizing, dict) and not hasattr(sizing, "get"):
        raise LedgerError("atomic Risk Agent authorization requires sizing_result")
    if not isinstance(context, dict):
        raise LedgerError("atomic Risk Agent authorization requires risk_context")
    try:
        news_minutes = float(context["imminent_news_minutes"])
        size_factor = float(context.get("size_factor", 1.0))
    except (KeyError, TypeError, ValueError):
        raise LedgerError("risk_context is incomplete or invalid") from None
    if not math.isfinite(news_minutes) or (news_minutes < 0 and news_minutes != -1):
        raise LedgerError("risk_context imminent_news_minutes is invalid")
    if not math.isfinite(size_factor) or not 0.1 <= size_factor <= 1.0:
        raise LedgerError("risk_context size_factor is invalid")

    projection = ledger.replay_account(
        opening_event.account_id, str(initial_balance), events=prior_events
    )
    open_positions = projection["open_positions"]
    open_risk_pct = 0.0
    per_symbol_open: dict[str, int] = {}
    for position in open_positions.values():
        try:
            risk_pct = Decimal(str(position.get("risk_pct", "0")))
        except (InvalidOperation, TypeError, ValueError):
            raise LedgerError("existing open position has invalid risk_pct") from None
        if not risk_pct.is_finite() or risk_pct <= 0:
            raise LedgerError("existing open position has no auditable risk reservation")
        open_risk_pct += float(risk_pct)
        symbol = position.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            raise LedgerError("existing open position has no valid symbol")
        per_symbol_open[symbol] = per_symbol_open.get(symbol, 0) + 1

    try:
        equity_decimal = Decimal(str(projection["equity"]))
        daily_loss_decimal = Decimal(str(projection["daily_loss_pct"]))
        weekly_loss_decimal = Decimal(str(projection["weekly_loss_pct"]))
        consecutive_losses = projection["consecutive_losses"]
        risk_lock_active = projection["risk_lock_active"]
    except (KeyError, InvalidOperation, TypeError, ValueError):
        raise LedgerError("Ledger risk projection is incomplete or invalid") from None
    if (not equity_decimal.is_finite() or equity_decimal <= 0
            or not daily_loss_decimal.is_finite() or daily_loss_decimal < 0
            or not weekly_loss_decimal.is_finite() or weekly_loss_decimal < 0):
        raise LedgerError("Ledger equity and realized-loss projections must be finite and non-negative")
    if (isinstance(consecutive_losses, bool) or not isinstance(consecutive_losses, int)
            or consecutive_losses < 0 or not isinstance(risk_lock_active, bool)):
        raise LedgerError("Ledger lock/loss-streak projection is invalid")

    equity = float(equity_decimal)
    account = AccountState(
        equity=equity,
        open_trades=len(open_positions),
        open_risk_pct=open_risk_pct,
        daily_loss_pct=float(daily_loss_decimal),
        weekly_loss_pct=float(weekly_loss_decimal),
        consecutive_losses=consecutive_losses,
        risk_lock_active=risk_lock_active,
        per_symbol_open=per_symbol_open,
        imminent_news_minutes=news_minutes,
    )
    try:
        entry = float(payload["entry_price"])
        stop = float(payload["sl"])
        target = float(payload["tp2"])
        symbol = str(payload["symbol"])
        direction = str(payload["direction"])
        equity_at_entry = Decimal(str(payload["equity_at_entry"]))
    except (KeyError, TypeError, ValueError, InvalidOperation):
        raise LedgerError("PositionOpened is missing atomic risk inputs") from None
    if abs(equity_at_entry - Decimal(str(equity))) > Decimal("0.000001"):
        raise LedgerError("equity_at_entry is stale relative to the transaction Ledger snapshot")

    verdict = evaluate_risk(
        symbol, direction, entry, stop, target, entry,
        acct=account, size_factor=size_factor,
        fx_timestamp=sizing.get("fx_timestamp") or None,
    )
    if not verdict.approved or verdict.sizing_result is None:
        raise LedgerError("atomic Risk Agent rejected PositionOpened: " + "; ".join(verdict.rejection_reasons))

    authoritative = verdict.sizing_result
    # Compare every deterministic sizing output, not merely lots and total risk.
    # Otherwise a persisted snapshot could carry forged lot constraints or
    # rounding metadata while still passing the Ledger's arithmetic checks.
    for field in (
        "lots", "requested_risk", "actual_risk", "entry_price", "stop_loss",
        "per_lot_risk", "lot_step", "min_lot", "max_lot",
    ):
        try:
            recorded = Decimal(str(sizing[field]))
            recalculated = Decimal(str(getattr(authoritative, field)))
        except (KeyError, InvalidOperation, TypeError, ValueError):
            raise LedgerError(f"sizing_result.{field} is not auditable") from None
        if not recorded.is_finite() or recorded != recalculated:
            raise LedgerError(f"atomic Risk Agent sizing mismatch: {field}")
    for field in ("symbol", "direction"):
        if sizing.get(field) != getattr(authoritative, field):
            raise LedgerError(f"atomic Risk Agent identity mismatch: {field}")
    for field in (
        "spec_version", "risk_config_hash", "fx_rate", "fx_timestamp", "rounding_mode",
    ):
        if str(sizing.get(field, "")) != str(getattr(authoritative, field, "")):
            raise LedgerError(f"atomic Risk Agent snapshot mismatch: {field}")
    try:
        recorded_risk = Decimal(str(payload.get("risk_usd", "0")))
        authorized_risk = Decimal(str(authoritative.actual_risk))
    except (InvalidOperation, TypeError, ValueError):
        raise LedgerError("risk_usd is not auditable") from None
    if not recorded_risk.is_finite() or recorded_risk != authorized_risk:
        raise LedgerError("risk_usd does not match atomic Risk Agent authorization")
