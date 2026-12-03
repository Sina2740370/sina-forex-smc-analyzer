"""فاز ۲ — بک‌تست سیگنال MAS: هر سیگنال عبوری از ۷ گیت = یک معامله.

قواعد شبیه‌سازی (بدون lookahead و بدون خوش‌بینی):
- نقاط تصمیم: هر `step_hours` ساعت (پیش‌فرض ۸ = دو بار در روز کاری) روی کلوز M15.
- ورود: کلوز نقطه تصمیم + اسپرد جهت‌دار (اسپرد معمول نماد از symbols.py).
- خروج: برخورد SL یا TP2 در کندل‌های M15 بعدی؛ اگر هر دو در یک کندل → بدبینانه SL.
- ریسک ثابت ۰٫۵٪ از حقوق متغیر (compounding)؛ حجم از pip value واقعی نماد.
- اگر معامله باز باشد، در همان نماد ورود جدید انجام نمی‌شود (قانون R-SYM).
- آمار تفکیکی بر اساس رژیم بازار و سشن (برای attribution).

تسویه و Equity از SQLite Ledger مشترک با Paper بازسازی می‌شوند؛ خروج اجباری TIME_EXIT است.
هشدار صادقانه: داده M15 Dukascopy است؛ سلیپیج/سواپ/کمیسیون هنوز شبیه‌سازی نشده‌اند.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
from datetime import timedelta
from decimal import Decimal

import pandas as pd

from .aggregator import analyze_mas
from .contracts import BUY
from .execution_costs import ExecutionCostModel
from .ledger import SQLiteLedger
from .risk_agent import AccountState, RISK_RULES, evaluate_risk, validate_ledger_open_event
from .symbols import get_spec, realized_pnl_usd


@dataclass
class BTTrade:
    symbol: str
    direction: str
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry: float
    sl: float
    tp2: float
    lots: float
    pnl_usd: float
    r_multiple: float          # سود/زیان بر حسب R (۱R = ریسک اولیه معامله)
    bars_held: int
    regime: str
    session: str
    final_score: float = 50.0    # امتیاز تجمیعی هنگام صدور سیگنال (برای کالیبراسیون Brier)
    confidence: float = 0.0
    exit_reason: str = "UNKNOWN"


@dataclass
class BTResult:
    symbol: str
    n_points: int = 0            # تعداد نقاط تحلیل‌شده
    n_signals: int = 0           # سیگنال‌های عبوری از همه گیت‌ها
    wait_reasons: dict = field(default_factory=dict)   # گیت ردکننده → تعداد
    trades: list = field(default_factory=list)
    equity_start: float = RISK_RULES["equity_default"]
    equity_end: float = RISK_RULES["equity_default"]
    execution_cost_model_version: str | None = None
    execution_cost_status: str = "LEGACY_GROSS_ONLY_UNCERTIFIED"

    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.pnl_usd > 0)

    @property
    def profit_factor(self) -> float:
        gp = sum(t.pnl_usd for t in self.trades if t.pnl_usd > 0)
        gl = -sum(t.pnl_usd for t in self.trades if t.pnl_usd <= 0)
        return gp / gl if gl > 0 else (float("inf") if gp > 0 else 0.0)

    @property
    def expectancy_r(self) -> float:
        return (sum(t.r_multiple for t in self.trades) / len(self.trades)) if self.trades else 0.0

    @property
    def max_drawdown_pct(self) -> float:
        eq, peak, mdd = self.equity_start, self.equity_start, 0.0
        for t in self.trades:
            eq += t.pnl_usd
            peak = max(peak, eq)
            mdd = min(mdd, (eq - peak) / peak)
        return abs(mdd) * 100

    def by(self, key: str) -> dict:
        """تفکیک آمار بر اساس رژیم یا سشن."""
        out = {}
        for t in self.trades:
            k = getattr(t, key) or "-"
            d = out.setdefault(k, {"n": 0, "wins": 0, "pnl": 0.0, "r_sum": 0.0})
            d["n"] += 1
            d["wins"] += t.pnl_usd > 0
            d["pnl"] = round(d["pnl"] + t.pnl_usd, 2)
            d["r_sum"] = round(d["r_sum"] + t.r_multiple, 2)
        return out

    def summary(self) -> dict:
        return {
            "symbol": self.symbol, "points": self.n_points, "signals": self.n_signals,
            "trades": len(self.trades),
            "wins": self.wins, "losses": len(self.trades) - self.wins,
            "win_rate_pct": round(self.wins / len(self.trades) * 100, 1) if self.trades else 0.0,
            "profit_factor": round(self.profit_factor, 2),
            "expectancy_R": round(self.expectancy_r, 3),
            "total_pnl_usd": round(sum(t.pnl_usd for t in self.trades), 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "equity_end": round(self.equity_end, 2),
            "execution_cost_model_version": self.execution_cost_model_version,
            "execution_cost_status": self.execution_cost_status,
            "by_regime": self.by("regime"), "by_session": self.by("session"),
            "top_wait_reasons": dict(sorted(self.wait_reasons.items(), key=lambda kv: -kv[1])[:6]),
        }


def backtest_mas(df15: pd.DataFrame, symbol: str,
                 start: str | None = None, end: str | None = None,
                 step_hours: int = 8, spread_price: float | None = None,
                 progress: bool = False, feeds=None, cfg: dict | None = None,
                 execution_cost_model: dict | None = None) -> BTResult:
    """بک‌تست walk-forward: در هر نقطه تصمیم فقط گذشته دیده می‌شود؛ خروج با M15 آینده."""
    spec = get_spec(symbol)
    cost_model = (
        ExecutionCostModel.from_mapping(execution_cost_model)
        if execution_cost_model is not None else None
    )
    if cost_model is not None:
        cost_model.validate_symbol(symbol)
    sp = float(cost_model.spread_price(symbol)) if cost_model else (
        spec.spread_price() if spread_price is None else spread_price
    )
    # Initialize result metadata before any early return so configured cost
    # contracts remain visible even for empty data or an empty test window.
    res = BTResult(
        symbol=symbol,
        execution_cost_model_version=cost_model.version if cost_model else None,
        execution_cost_status=(
            "CONFIGURED_UNCERTIFIED_PROVIDER" if cost_model
            else "LEGACY_GROSS_ONLY_UNCERTIFIED"
        ),
    )
    df = df15.dropna().drop_duplicates("time").sort_values("time").reset_index(drop=True)
    if df.empty:
        return res
    t0 = pd.to_datetime(start, utc=True) if start else df["time"].iloc[0] + pd.Timedelta(days=250)
    t1 = pd.to_datetime(end, utc=True) if end else df["time"].iloc[-1]
    if t0 >= t1:      # بازه خالی (مثلاً تاریخچه کوتاه‌تر از دوره گرم‌شدن)
        return res

    # The explicit end is a hard information boundary for every downstream
    # operation, including forced TIME_EXIT settlement and top-down caches.
    # Keep pre-start history for indicator warm-up, but never retain a candle
    # whose timestamp is later than the requested end.
    df = df.loc[df["time"] <= t1].reset_index(drop=True)
    if df.empty or df["time"].iloc[-1] < t0:
        return res

    step = pd.Timedelta(hours=step_hours)

    equity = res.equity_start
    acct = AccountState(equity=equity, consecutive_losses=0)
    ledger = SQLiteLedger(":memory:")
    ledger_account_id = f"backtest:{symbol}"
    ledger_initial_balance = str(res.equity_start)
    times = pd.date_range(t0, t1, freq=step, tz="UTC")
    res.n_points = len(times)

    pos = None
    # ایندکس‌های عددی برای پیمایش سریع M15 (بدون lookup رشته‌ای)
    t_arr = df["time"].to_numpy()

    # بهینه‌سازی: topdown کل تاریخچه یک‌بار پیش‌محاسبه می‌شود؛ در هر نقطه فقط slice ≤ now.
    # پاک‌سازی داده سطر-به-سطر و resample داخل سبدی است → نتیجه دقیقاً برابر محاسبه از صفر است.
    from ..data.providers import BASE_TFS, resample_ohlc
    top_cache = {tf: resample_ohlc(df, tf) for tf in BASE_TFS}

    for i, now in enumerate(times):
        # ۱) مدیریت معامله باز روی کندل‌های M15 از آخرین ایندکس تا now
        if pos is not None:
            position_cost_model = (
                ExecutionCostModel.from_mapping(pos["execution_cost_model"])
                if pos.get("execution_cost_model") else None
            )
            exit_frame = (
                position_cost_model.exit_side_frame(df, symbol, pos["direction"])
                if position_cost_model is not None else df
            )
            outcome = _advance_position(pos, exit_frame, t_arr, now, spec)
            if outcome is not None:
                exit_px, exit_time, last_idx, was_loss = outcome
                gross_pnl = realized_pnl_usd(
                    symbol, pos["entry"], exit_px, pos["direction"], pos["lots"]
                )
                exit_ts = pd.Timestamp(exit_time).isoformat()
                exit_day = pd.Timestamp(exit_time).date().isoformat()
                current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
                if current_projection["daily_risk_date"] != exit_day:
                    ledger.append_event({
                        "account_id": ledger_account_id, "event_type": "DailyRiskReset",
                        "idempotency_key": f"bt-daily-reset:{exit_day}",
                        "occurred_at": exit_ts, "payload": {"daily_risk_date": exit_day},
                    })
                    current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
                exit_date = pd.Timestamp(exit_time).date()
                exit_week = (exit_date - timedelta(days=exit_date.weekday())).isoformat()
                if current_projection["weekly_risk_week"] != exit_week:
                    ledger.append_event({
                        "account_id": ledger_account_id, "event_type": "WeeklyRiskReset",
                        "idempotency_key": f"bt-weekly-reset:{exit_week}",
                        "occurred_at": exit_ts, "payload": {"weekly_risk_week": exit_week},
                    })
                    current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
                costs = (
                    position_cost_model.close_costs(
                        symbol, pos["direction"], pos["lots"], pos["entry_time"], exit_ts
                    )
                    if position_cost_model is not None else {
                        "commission": "0", "slippage": "0", "swap": "0",
                        "execution_cost_status": "LEGACY_GROSS_ONLY_UNCERTIFIED",
                    }
                )
                net_pnl = (
                    Decimal(str(gross_pnl)) - Decimal(costs["commission"])
                    - Decimal(costs["slippage"]) - Decimal(costs["swap"])
                )
                loss_delta = max(0.0, -float(net_pnl)) / max(float(current_projection["equity"]), 1e-9) * 100.0
                ledger.append_event({
                    "account_id": ledger_account_id, "trade_id": pos["trade_id"],
                    "event_type": "PositionClosed",
                    "idempotency_key": f"bt-close:{pos['trade_id']}:{exit_ts}",
                    "occurred_at": exit_ts,
                    "payload": {
                        "lots_closed": str(pos["lots"]), "pnl_gross": str(gross_pnl),
                        **costs,
                        "daily_loss_pct_delta": str(loss_delta),
                        "weekly_loss_pct_delta": str(loss_delta),
                        "consecutive_loss_stop": RISK_RULES["consecutive_losses_stop"],
                        "exit_price": str(exit_px), "exit_time": exit_ts,
                        "outcome": "SL" if was_loss else "TP",
                    },
                })
                projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
                pnl = float(projection["closed_trades"][-1]["pnl_usd"])
                r = pnl / pos["risk_usd"] if pos["risk_usd"] > 0 else 0.0
                entry_idx = int(df["time"].searchsorted(pos["entry_time"]))
                res.trades.append(BTTrade(symbol, pos["direction"], pos["entry_time"],
                                          exit_time, pos["entry"], pos["sl"], pos["tp2"],
                                          pos["lots"], pnl, r, last_idx - entry_idx,
                                          pos["regime"], pos["session"],
                                          pos.get("final_score", 50.0),
                                          pos.get("confidence", 0.0),
                                          "SL" if was_loss else "TP"))
                equity = float(projection["equity"])
                acct.equity = equity
                acct.consecutive_losses = int(projection["consecutive_losses"])
                acct.risk_lock_active = bool(projection["risk_lock_active"])
                acct.daily_loss_pct = float(projection["daily_loss_pct"])
                acct.weekly_loss_pct = float(projection["weekly_loss_pct"])
                pos = None
            else:
                continue     # معامله باز است؛ قانون R-SYM ورود جدید را بسته نگه می‌دارد

        # The final decision timestamp is an information boundary, not an
        # entry opportunity: a new position opened here has no future bar on
        # which it can be managed and would be force-closed immediately.
        if now >= t1:
            continue

        # ۲) تحلیل در نقطه تصمیم (فقط داده ≤ now — داخل analyze_mas)
        sig = analyze_mas(df, symbol, now, spread_price=sp, acct=acct, feeds=feeds,
                          top_cache=top_cache, cfg=cfg)
        if sig.signal == "WAIT" or not sig.cand:
            key = (sig.wait_reason or "WAIT").split(":")[0].strip() or "WAIT"
            res.wait_reasons[key] = res.wait_reasons.get(key, 0) + 1
            continue

        # ۳) ورود: کلوز نقطه تصمیم + اسپرد جهت‌دار
        j = int(df["time"].searchsorted(now, side="right")) - 1
        if j < 0 or t_arr[j] != now:      # فقط وقتی نقطه دقیقاً روی یک کندل M15 است
            continue
        row = df.iloc[j]
        d = 1 if sig.signal == BUY else -1
        if cost_model is not None:
            entry_reference = str(row["close"])
            entry = float(cost_model.executable_price(symbol, sig.signal, "ENTRY", entry_reference))
            sl = float(cost_model.executable_price(symbol, sig.signal, "EXIT", sig.cand["sl"]))
            tp2 = float(cost_model.executable_price(symbol, sig.signal, "EXIT", sig.cand["tp2"]))
        else:
            entry_reference = str(row["close"])
            entry = float(row["close"]) + d * sp
            sl, tp2 = float(sig.cand["sl"]), float(sig.cand["tp2"])
        if not (0 < abs(entry - sl) and abs(tp2 - entry) > 0):
            continue
        execution_verdict = evaluate_risk(
            symbol, sig.signal, entry, sl, tp2, entry, acct=acct,
            fx_timestamp=pd.Timestamp(now).isoformat(),
        )
        if not execution_verdict.approved or execution_verdict.sizing_result is None:
            key = "FILL_RISK_REJECTED"
            res.wait_reasons[key] = res.wait_reasons.get(key, 0) + 1
            continue
        lots = execution_verdict.lots
        risk_usd = execution_verdict.risk_amount
        trade_id = hashlib.sha256(
            f"{symbol}|{sig.signal}|{pd.Timestamp(now).isoformat()}|{sig.fingerprint()}".encode()
        ).hexdigest()[:32]
        sizing_snapshot = asdict(execution_verdict.sizing_result)
        ledger.append_event({
            "account_id": ledger_account_id, "trade_id": trade_id,
            "event_type": "PositionOpened", "schema_version": 2,
            "idempotency_key": f"bt-open:{trade_id}",
            "occurred_at": pd.Timestamp(now).isoformat(),
            "payload": {
                "symbol": symbol, "direction": sig.signal, "lots": str(lots),
                "entry_price": str(entry), "sl": str(sl), "tp2": str(tp2),
                "entry_time": pd.Timestamp(now).isoformat(), "risk_usd": str(risk_usd),
                "risk_pct": str(risk_usd / equity * 100.0),
                "equity_at_entry": str(equity),
                "final_score": float(sig.final_score), "regime": sig.market_regime,
                "session": sig.session, "sizing_result": sizing_snapshot,
                "entry_reference_price": entry_reference,
                "execution_cost_model": cost_model.to_dict() if cost_model else None,
                "risk_context": {
                    "imminent_news_minutes": float(acct.imminent_news_minutes),
                    "size_factor": 1.0,
                },
            },
        },
            max_open_risk_pct=RISK_RULES["max_concurrent_risk_pct"],
            max_open_trades=RISK_RULES["max_open_trades"],
            max_per_symbol=RISK_RULES["max_per_symbol"],
            open_event_validator=lambda prior, opening: validate_ledger_open_event(
                ledger, ledger_initial_balance, prior, opening
            ),
        )
        pos = {"trade_id": trade_id, "direction": sig.signal, "entry_time": now, "entry": entry,
               "sl": sl, "tp2": tp2, "lots": lots, "risk_usd": risk_usd,
               "sizing_result": execution_verdict.sizing_result,
               "execution_cost_model": cost_model.to_dict() if cost_model else None,
               "last_idx": j, "regime": sig.market_regime, "session": sig.session,
               "final_score": float(sig.final_score), "confidence": float(sig.confidence)}
        res.n_signals += 1
        if progress and (i + 1) % 500 == 0:
            print(f"  [{symbol}] {i + 1}/{res.n_points} نقطه، {res.n_signals} سیگنال، "
                  f"{len(res.trades)} معامله بسته", flush=True)

    if pos is not None:      # بستن معامله بازِ باقیمانده با آخرین کلوز (نشانه‌گذاری‌شده)
        position_cost_model = (
            ExecutionCostModel.from_mapping(pos["execution_cost_model"])
            if pos.get("execution_cost_model") else None
        )
        exit_frame = (
            position_cost_model.exit_side_frame(df, symbol, pos["direction"])
            if position_cost_model is not None else df
        )
        outcome = _advance_position(pos, exit_frame, t_arr, df["time"].iloc[-1], spec,
                                    force_exit=True)
        if outcome is not None:
            exit_px, exit_time, last_idx, _ = outcome
            gross_pnl = realized_pnl_usd(
                symbol, pos["entry"], exit_px, pos["direction"], pos["lots"]
            )
            exit_ts = pd.Timestamp(exit_time).isoformat()
            exit_day = pd.Timestamp(exit_time).date().isoformat()
            current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
            if current_projection["daily_risk_date"] != exit_day:
                ledger.append_event({
                    "account_id": ledger_account_id, "event_type": "DailyRiskReset",
                    "idempotency_key": f"bt-daily-reset:{exit_day}",
                    "occurred_at": exit_ts, "payload": {"daily_risk_date": exit_day},
                })
                current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
            exit_date = pd.Timestamp(exit_time).date()
            exit_week = (exit_date - timedelta(days=exit_date.weekday())).isoformat()
            if current_projection["weekly_risk_week"] != exit_week:
                ledger.append_event({
                    "account_id": ledger_account_id, "event_type": "WeeklyRiskReset",
                    "idempotency_key": f"bt-weekly-reset:{exit_week}",
                    "occurred_at": exit_ts, "payload": {"weekly_risk_week": exit_week},
                })
                current_projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
            costs = (
                position_cost_model.close_costs(
                    symbol, pos["direction"], pos["lots"], pos["entry_time"], exit_ts
                )
                if position_cost_model is not None else {
                    "commission": "0", "slippage": "0", "swap": "0",
                    "execution_cost_status": "LEGACY_GROSS_ONLY_UNCERTIFIED",
                }
            )
            net_pnl = (
                Decimal(str(gross_pnl)) - Decimal(costs["commission"])
                - Decimal(costs["slippage"]) - Decimal(costs["swap"])
            )
            loss_delta = max(0.0, -float(net_pnl)) / max(float(current_projection["equity"]), 1e-9) * 100.0
            ledger.append_event({
                "account_id": ledger_account_id, "trade_id": pos["trade_id"],
                "event_type": "PositionClosed",
                "idempotency_key": f"bt-close:{pos['trade_id']}:{exit_ts}",
                "occurred_at": exit_ts,
                "payload": {
                    "lots_closed": str(pos["lots"]), "pnl_gross": str(gross_pnl),
                    **costs,
                    "daily_loss_pct_delta": str(loss_delta),
                    "weekly_loss_pct_delta": str(loss_delta),
                    "consecutive_loss_stop": RISK_RULES["consecutive_losses_stop"],
                    "exit_price": str(exit_px), "exit_time": exit_ts,
                    "outcome": "TIME_EXIT",
                },
            })
            projection = ledger.replay_account(ledger_account_id, ledger_initial_balance)
            pnl = float(projection["closed_trades"][-1]["pnl_usd"])
            r = pnl / pos["risk_usd"] if pos["risk_usd"] > 0 else 0.0
            entry_idx = int(df["time"].searchsorted(pos["entry_time"]))
            res.trades.append(BTTrade(symbol, pos["direction"], pos["entry_time"],
                                      exit_time, pos["entry"], pos["sl"], pos["tp2"],
                                      pos["lots"], pnl, r, last_idx - entry_idx,
                                      pos["regime"], pos["session"],
                                      pos.get("final_score", 50.0),
                                      pos.get("confidence", 0.0), "TIME_EXIT"))
            equity = float(projection["equity"])

    res.equity_end = equity
    ledger.close()
    return res


def _advance_position(pos: dict, df: pd.DataFrame, t_arr, now: pd.Timestamp,
                      spec, force_exit: bool = False):
    """معامله باز را روی کندل‌های M15 جلو می‌برد.

    خروجی None = هنوز باز است؛ در غیر این صورت (exit_px, exit_time, last_idx, was_loss)، که was_loss=None یعنی TIME_EXIT.
    برخورد هر دو سطح در یک کندل = SL (بدبینانه). force_exit = کلوز با آخرین کندل موجود.
    """
    d = 1 if pos["direction"] == BUY else -1
    last_idx = pos["last_idx"]
    limit = len(df) - 1 if force_exit else int(df["time"].searchsorted(now, side="right")) - 1
    while last_idx < limit:
        last_idx += 1
        hi, lo = float(df["high"].iloc[last_idx]), float(df["low"].iloc[last_idx])
        hit_sl = (lo <= pos["sl"]) if d > 0 else (hi >= pos["sl"])
        hit_tp = (hi >= pos["tp2"]) if d > 0 else (lo <= pos["tp2"])
        if hit_sl:
            # A stop crossed by the candle open is filled at the worse opening
            # price; otherwise the modeled stop price is used. This is a
            # conservative OHLC gap model and deliberately keeps SL priority
            # when both stop and target are touched in the same candle.
            exit_price = pos["sl"]
            if "open" in df.columns:
                bar_open = float(df["open"].iloc[last_idx])
                if (d > 0 and bar_open < pos["sl"]) or (d < 0 and bar_open > pos["sl"]):
                    exit_price = bar_open
            return exit_price, df["time"].iloc[last_idx], last_idx, True
        if hit_tp:
            return pos["tp2"], df["time"].iloc[last_idx], last_idx, False
    if force_exit and last_idx >= len(df) - 1:
        return float(df["close"].iloc[-1]), df["time"].iloc[-1], last_idx, None
    if not force_exit:
        pos["last_idx"] = limit
    return None
