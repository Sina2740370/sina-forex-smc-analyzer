"""فاز ۵ — موتور اجرای کاغذی (Paper Trading) با ژورنال و attribution.

چرخه هر اجرا (قابل زمان‌بندی خارجی؛ مثلاً cron هر ۴ ساعت):
1. بارگذاری وضعیت (حقوق، معاملات باز، دنباله ضرر) از out_mas/paper/state.json
2. تسویه معاملات باز روی داده جدید (SL/TP با قاعده بدبینانهٔ بک‌تست)
3. تحلیل چندجفتی با AccountState واقعی (ریسک مشترک، قواعد A8)
4. سیگنال‌های تأییدشده → معامله کاغذی جدید (ورود = کلوز سیگنال + اسپرد؛ همسان بک‌تست)
5. ژورنال JSONL (append-only) + attribution تجمعی (نماد/سشن/رژیم) + منحنی حقوق

صادقانه: اجرا «کاغذی» است؛ اسپرد لحظه‌ای/سلیپیج/سواپ ندارد و ورود با کلوز کندل
سیگنال مدل شده است. داده M15 Dukascopy باید دستی تازه شود (اسکریپت آپدیت داده موجود).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict

import pandas as pd

from .aggregator import analyze_mas
from .accounting import (accounting_snapshot, apply_realized_pnl, loss_percentages, new_accounting_state, roll_accounting, trade_event_id)
from .backtest import _advance_position
from .contracts import BUY
from .portfolio import _csv_path
from .risk_agent import AccountState, RISK_RULES
from .symbols import get_spec, pip_value_usd, size_lots_for_risk


def run_paper(csv_dir: str, symbols: list, out_dir: str = "out_mas/paper",
              equity: float | None = None, feeds=None, now: pd.Timestamp | None = None,
              min_gap_hours: float = 1.0) -> dict:
    """یک چرخه اجرای کاغذی. خروجی: خلاصه چرخه (برای ژورنال و گزارش CLI)."""
    os.makedirs(out_dir, exist_ok=True)
    state_p = os.path.join(out_dir, "state.json")
    journal_p = os.path.join(out_dir, "journal.jsonl")
    state = {"equity": equity or RISK_RULES["equity_default"], "consecutive_losses": 0,
             "daily_loss_pct": 0.0, "weekly_loss_pct": 0.0,
             "open_positions": [], "runs": 0, "pending_journal_events": [], "pending_journal_record": None}
    if os.path.exists(state_p):
        state.update(json.load(open(state_p)))

    _recover_pending_journal(state_p, journal_p, state)

    spec_of = {s: get_spec(s) for s in symbols}
    dfs, t_now = {}, {}
    from ..data.providers import load_mt5_csv
    requested_at = pd.to_datetime(now, utc=True) if now is not None else None
    for sym in symbols:
        p = _csv_path(csv_dir, sym)
        if not p:
            continue
        df = load_mt5_csv(p).dropna().drop_duplicates("time").copy()
        if df.empty or "time" not in df.columns:
            continue
        df["time"] = pd.to_datetime(df["time"], utc=True, errors="coerce")
        df = df.dropna(subset=["time"]).sort_values("time").reset_index(drop=True)
        if not df.empty:
            dfs[sym] = df

    # All symbols in one Paper cycle share a single UTC market snapshot.
    # Without an explicit as-of time, use the earliest latest timestamp so
    # no symbol contributes candles from a later market time.
    analysis_at = requested_at
    if analysis_at is None and dfs:
        analysis_at = min(frame["time"].max() for frame in dfs.values())
    if analysis_at is None:
        analysis_at = pd.Timestamp.now(tz="UTC")
    for sym, frame in dfs.items():
        if (frame["time"] <= analysis_at).any():
            t_now[sym] = analysis_at

    analysis_point = analysis_at.isoformat()

    # Migrate legacy Paper state once. The old daily counter accumulated planned
    # risk rather than realized PnL, so retain it conservatively for this period.
    accounting = state.get("accounting")
    if not accounting:
        accounting = new_accounting_state(
            state["equity"], analysis_at,
            legacy_daily_loss_pct=state.get("daily_loss_pct", 0.0),
        )
        state["accounting"] = accounting

    # --- ۱) تسویه معاملات باز ---
    closed, still_open = [], []
    for pos in state["open_positions"]:
        sym = pos["symbol"]
        if sym not in t_now:
            still_open.append(pos)
            continue
        df, spec = dfs[sym], spec_of[sym]
        pos = {**pos, "last_idx": int(df["time"].searchsorted(pd.Timestamp(pos["entry_time"])))}
        outcome = _advance_position(pos, df, df["time"].to_numpy(), t_now[sym], spec)
        if outcome is None:
            still_open.append(pos)
            continue
        exit_px, exit_time, _idx, was_loss = outcome
        d = 1 if pos["direction"] == BUY else -1
        pnl = (exit_px - pos["entry"]) / spec.pip * d * \
            pip_value_usd(sym, pos["entry"]) * pos["lots"]
        closed.append({**pos, "exit": exit_px, "exit_time": str(exit_time),
                       "pnl_usd": round(pnl, 2), "outcome": "SL" if was_loss else "TP"})

    # Apply close events in timestamp order. A non-chronological event is a hard
    # accounting error; never silently corrupt period baselines.
    closed.sort(key=lambda trade: pd.Timestamp(trade["exit_time"]))
    for trade in closed:
        trade["event_id"] = trade_event_id(trade)
        state["equity"] = apply_realized_pnl(
            accounting, state["equity"], trade["pnl_usd"], trade["exit_time"],
            event_id=trade["event_id"],
        )
        if trade["pnl_usd"] < 0:
            state["consecutive_losses"] += 1
        else:
            state["consecutive_losses"] = 0

    roll_accounting(accounting, state["equity"], analysis_at)
    state["daily_loss_pct"], state["weekly_loss_pct"] = loss_percentages(accounting)

    # --- ۲) تحلیل با وضعیت واقعی حساب ---
    acct = AccountState(equity=state["equity"],
                        open_trades=len(still_open),
                        open_risk_pct=sum(p.get("risk_pct", 0.0) for p in still_open),
                        daily_loss_pct=state["daily_loss_pct"],
                        weekly_loss_pct=state["weekly_loss_pct"],
                        consecutive_losses=state["consecutive_losses"],
                        per_symbol_open={p["symbol"]: 1 for p in still_open})
    new_signals, results = [], {}
    last_run = state.get("last_run_ts")
    for sym in symbols:
        if sym not in t_now:
            results[sym] = {"error": "داده‌ای در نقطه زمانی مشترک پرتفوی موجود نیست"}
            continue
        if last_run and (t_now[sym] - pd.Timestamp(last_run)) < pd.Timedelta(hours=min_gap_hours):
            results[sym] = {"skipped": "فاصله کم از اجرای قبلی"}
            continue
        sig = analyze_mas(dfs[sym], sym, t_now[sym], acct=acct, feeds=feeds)
        results[sym] = sig.to_json(include_reports=False)
        if sig.signal in ("BUY", "SELL") and sig.cand and sym not in acct.per_symbol_open:
            j = int(dfs[sym]["time"].searchsorted(t_now[sym], side="right")) - 1
            row = dfs[sym].iloc[j]
            spec = spec_of[sym]
            d = 1 if sig.signal == BUY else -1
            entry = float(row["close"]) + d * spec.spread_price()
            requested_risk_usd = state["equity"] * RISK_RULES["risk_per_trade_pct"] / 100.0
            try:
                lots, risk_usd = size_lots_for_risk(
                    sym, entry, float(sig.cand["sl"]), requested_risk_usd
                )
            except (KeyError, ValueError, ArithmeticError):
                lots, risk_usd = 0.0, 0.0
            if lots <= 0 or risk_usd <= 0:
                results[sym]["wait_reason"] = "حجم معتبر با محدودیت لات/ریسک قابل محاسبه نیست"
                continue
            new_signals.append({
                "symbol": sym, "direction": sig.signal, "entry_time": str(t_now[sym]),
                "entry": entry, "sl": float(sig.cand["sl"]), "tp1": float(sig.cand["tp1"]),
                "tp2": float(sig.cand["tp2"]), "rr": float(sig.cand["rr"]),
                "lots": lots, "risk_usd": round(risk_usd, 2),
                "risk_pct": round(risk_usd / state["equity"] * 100, 3),
                "final_score": round(float(sig.final_score), 1),
                "regime": sig.market_regime, "session": sig.session})
            acct.open_trades += 1
            acct.open_risk_pct = round(acct.open_risk_pct
                                       + risk_usd / state["equity"] * 100, 2)
            acct.per_symbol_open[sym] = 1

    # --- ۳) ژورنال + وضعیت ---
    state["open_positions"] = still_open + [
        {"symbol": s["symbol"], "direction": s["direction"], "entry_time": s["entry_time"],
         "entry": s["entry"], "sl": s["sl"], "tp2": s["tp2"], "lots": s["lots"],
         "risk_usd": s["risk_usd"], "risk_pct": s["risk_pct"],
         "final_score": s["final_score"], "regime": s["regime"], "session": s["session"]}
        for s in new_signals]
    state["runs"] = state.get("runs", 0) + 1
    state["last_run_ts"] = analysis_point if t_now else None
    state.pop("open_positions_hist", None)
    # Persist a complete pending journal record before appending it. On restart,
    # cycle IDs and trade event IDs make recovery idempotent.
    record = {
        "cycle": state["runs"], "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "analysis_point": state["last_run_ts"],
        "equity": round(state["equity"], 2),
        "daily_loss_pct": state["daily_loss_pct"],
        "weekly_loss_pct": state["weekly_loss_pct"],
        "accounting": accounting_snapshot(accounting),
        "closed": closed, "opened": new_signals,
        "open_count": len(still_open) + len(new_signals),
        "summary": {s: {k: r.get(k) for k in ("signal", "wait_reason")}
                    for s, r in results.items()},
    }
    state["pending_journal_record"] = record
    state["pending_journal_events"] = closed
    _write_state_atomic(state_p, state)
    _append_journal_record(journal_p, record)
    state["pending_journal_record"] = None
    state["pending_journal_events"] = []
    accounting["applied_event_ids"] = []
    _write_state_atomic(state_p, state)

    trades = _load_all_trades(journal_p)
    return {"cycle": state["runs"], "equity": round(state["equity"], 2),
            "closed_this_cycle": closed, "opened_this_cycle": new_signals,
            "open_positions": state["open_positions"], "results": results,
            "attribution": attribution(trades, state["equity"])}


def _write_state_atomic(state_p: str, state: dict) -> None:
    temp_path = state_p + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, default=str)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, state_p)


def _append_journal_record(journal_p: str, record: dict) -> None:
    with open(journal_p, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _recover_pending_journal(state_p: str, journal_p: str, state: dict) -> None:
    """Flush a state-committed pending journal cycle exactly once after a crash."""
    pending_record = state.get("pending_journal_record")
    if pending_record:
        known_cycles = _journal_cycle_ids(journal_p)
        if pending_record.get("cycle") not in known_cycles:
            known_ids = _journal_event_ids(journal_p)
            pending_record["closed"] = [
                trade for trade in pending_record.get("closed", [])
                if trade.get("event_id") not in known_ids
            ]
            pending_record["recovered_pending_record"] = True
            _append_journal_record(journal_p, pending_record)
        state["pending_journal_record"] = None
        state["pending_journal_events"] = []
        if state.get("accounting"):
            state["accounting"]["applied_event_ids"] = []
        _write_state_atomic(state_p, state)
    elif state.get("pending_journal_events"):
        # Compatibility recovery for an intermediate ledger build.
        pending = state["pending_journal_events"]
        known_ids = _journal_event_ids(journal_p)
        missing = [trade for trade in pending if trade.get("event_id") not in known_ids]
        if missing:
            _append_journal_record(journal_p, {
                "cycle": state.get("runs", 0),
                "ts": pd.Timestamp.now(tz="UTC").isoformat(),
                "analysis_point": state.get("last_run_ts"),
                "equity": round(state["equity"], 2),
                "closed": missing, "opened": [],
                "open_count": len(state.get("open_positions", [])),
                "recovered_pending_events": True,
            })
        state["pending_journal_events"] = []
        if state.get("accounting"):
            state["accounting"]["applied_event_ids"] = []
        _write_state_atomic(state_p, state)


def _journal_event_ids(journal_p: str) -> set:
    ids = set()
    if not os.path.exists(journal_p):
        return ids
    with open(journal_p, encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            for trade in record.get("closed", []):
                ids.add(trade.get("event_id") or trade_event_id(trade))
    return ids


def _journal_cycle_ids(journal_p: str) -> set:
    cycles = set()
    if not os.path.exists(journal_p):
        return cycles
    with open(journal_p, encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("cycle") is not None:
                cycles.add(record["cycle"])
    return cycles


def _load_all_trades(journal_p: str) -> list:
    out, seen = [], set()
    if not os.path.exists(journal_p):
        return out
    with open(journal_p, encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            for trade in record.get("closed", []):
                event_id = trade.get("event_id") or trade_event_id(trade)
                if event_id in seen:
                    continue
                seen.add(event_id)
                out.append(trade)
    return out


def attribution(trades: list, equity: float) -> dict:
    """تفکیک تجمعی عملکرد کاغذی بر اساس نماد/سشن/رژیم + نسبت به حقوق اولیه."""
    out = {"n_trades": len(trades), "by_symbol": {}, "by_session": {}, "by_regime": {}}
    if not trades:
        return out
    for key, name in (("symbol", "by_symbol"), ("session", "by_session"),
                      ("regime", "by_regime")):
        g = {}
        for t in trades:
            d = g.setdefault(t.get(key) or "-", {"n": 0, "wins": 0, "pnl": 0.0})
            d["n"] += 1
            d["wins"] += t["pnl_usd"] > 0
            d["pnl"] = round(d["pnl"] + t["pnl_usd"], 2)
        out[name] = g
    pnl = sum(t["pnl_usd"] for t in trades)
    out["total_pnl_usd"] = round(pnl, 2)
    out["return_pct"] = round(pnl / equity * 100, 2) if equity > 0 else 0.0
    out["win_rate_pct"] = round(sum(t["pnl_usd"] > 0 for t in trades) / len(trades) * 100, 1)
    return out
