"""Deterministic realized-PnL accounting for UTC daily and ISO-week risk limits."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json


def _decimal(value, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite decimal value") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def _utc(value) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("accounting timestamp must be ISO-8601") from exc
    if dt.tzinfo is None:
        raise ValueError("accounting timestamp must include a timezone")
    return dt.astimezone(timezone.utc)


def _keys(value):
    dt = _utc(value)
    iso = dt.isocalendar()
    return dt.date().isoformat(), f"{iso.year}-W{iso.week:02d}", dt



def trade_event_id(trade: dict) -> str:
    """Stable idempotency key for one realized trade event."""
    fields = {
        key: trade.get(key)
        for key in ("symbol", "direction", "entry_time", "exit_time",
                    "entry", "exit", "lots", "pnl_usd")
    }
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def new_accounting_state(equity: float, at, legacy_daily_loss_pct: float = 0.0) -> dict:
    """Initialize a UTC period ledger; legacy losses are carried conservatively once."""
    equity_d = _decimal(equity, "equity")
    legacy_pct = _decimal(legacy_daily_loss_pct, "legacy_daily_loss_pct")
    if equity_d <= 0 or legacy_pct < 0:
        raise ValueError("equity must be positive and legacy loss percentage non-negative")
    day_key, week_key, dt = _keys(at)
    carried_loss = -(equity_d * legacy_pct / Decimal("100"))
    return {
        "version": 1,
        "day_key": day_key,
        "week_key": week_key,
        "day_start_equity": float(equity_d),
        "week_start_equity": float(equity_d),
        "day_realized_pnl_usd": float(carried_loss),
        "week_realized_pnl_usd": float(carried_loss),
        "last_snapshot_ts": dt.isoformat(),
        "last_event_ts": None,
        "applied_event_ids": [],
    }


def roll_accounting(state: dict, equity: float, at) -> dict:
    """Advance the ledger to a UTC snapshot; reset only the periods that changed."""
    equity_d = _decimal(equity, "equity")
    if equity_d <= 0:
        raise ValueError("equity must be positive")
    day_key, week_key, dt = _keys(at)
    previous_snapshot = state.get("last_snapshot_ts")
    if previous_snapshot and dt < _utc(previous_snapshot):
        raise ValueError("accounting snapshots must be monotonic")

    if day_key != state.get("day_key"):
        state["day_key"] = day_key
        state["day_start_equity"] = float(equity_d)
        state["day_realized_pnl_usd"] = 0.0
    if week_key != state.get("week_key"):
        state["week_key"] = week_key
        state["week_start_equity"] = float(equity_d)
        state["week_realized_pnl_usd"] = 0.0
    state["last_snapshot_ts"] = dt.isoformat()
    return state


def apply_realized_pnl(
    state: dict, equity: float, pnl_usd: float, event_at, event_id: str | None = None
) -> float:
    """Apply one closed-trade event exactly once, preserving current-period baselines.

    Events must be supplied in nondecreasing event-time order. A delayed event from a
    previous day/week adjusts the current period's opening equity, not its PnL.
    """
    equity_d = _decimal(equity, "equity")
    pnl_d = _decimal(pnl_usd, "pnl_usd")
    event_day, event_week, event_dt = _keys(event_at)
    applied = state.setdefault("applied_event_ids", [])
    if event_id is not None and event_id in applied:
        return float(equity_d)
    if equity_d <= 0 or equity_d + pnl_d <= 0:
        raise ValueError("realized event would leave non-positive equity")

    previous_event = state.get("last_event_ts")
    if previous_event and event_dt < _utc(previous_event):
        raise ValueError("realized events must be applied in chronological order")

    snapshot = _utc(state["last_snapshot_ts"])
    if event_dt > snapshot:
        roll_accounting(state, float(equity_d), event_dt)

    if event_day == state["day_key"]:
        state["day_realized_pnl_usd"] = float(
            _decimal(state["day_realized_pnl_usd"], "day_realized_pnl_usd") + pnl_d
        )
    else:
        state["day_start_equity"] = float(
            _decimal(state["day_start_equity"], "day_start_equity") + pnl_d
        )

    if event_week == state["week_key"]:
        state["week_realized_pnl_usd"] = float(
            _decimal(state["week_realized_pnl_usd"], "week_realized_pnl_usd") + pnl_d
        )
    else:
        state["week_start_equity"] = float(
            _decimal(state["week_start_equity"], "week_start_equity") + pnl_d
        )

    state["last_event_ts"] = event_dt.isoformat()
    if event_id is not None:
        applied.append(event_id)
    return float(equity_d + pnl_d)


def loss_percentages(state: dict) -> tuple[float, float]:
    """Return non-negative net realized daily and weekly loss percentages."""
    day_start = _decimal(state["day_start_equity"], "day_start_equity")
    week_start = _decimal(state["week_start_equity"], "week_start_equity")
    day_pnl = _decimal(state["day_realized_pnl_usd"], "day_realized_pnl_usd")
    week_pnl = _decimal(state["week_realized_pnl_usd"], "week_realized_pnl_usd")
    if day_start <= 0 or week_start <= 0:
        raise ValueError("period opening equity must be positive")
    day_loss = max(Decimal("0"), -day_pnl) / day_start * Decimal("100")
    week_loss = max(Decimal("0"), -week_pnl) / week_start * Decimal("100")
    return float(day_loss), float(week_loss)


def accounting_snapshot(state: dict) -> dict:
    """Compact audit snapshot; excludes transient idempotency keys."""
    fields = (
        "version", "day_key", "week_key", "day_start_equity",
        "week_start_equity", "day_realized_pnl_usd", "week_realized_pnl_usd",
        "last_snapshot_ts", "last_event_ts",
    )
    return {key: state.get(key) for key in fields}
