"""Versioned, explicit execution-cost contract for OHLC simulations.

No broker defaults are inferred. A model is usable only when every required
cost input and the source OHLC price basis are explicitly supplied.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from .symbols import get_spec


class ExecutionCostError(ValueError):
    """Invalid or incomplete execution-cost configuration."""


def _decimal(value: Any, field: str, *, allow_negative: bool = False) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ExecutionCostError(f"{field} must be a decimal value") from None
    if not result.is_finite():
        raise ExecutionCostError(f"{field} must be finite")
    if not allow_negative and result < 0:
        raise ExecutionCostError(f"{field} cannot be negative")
    return result


def _utc(value: Any, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ExecutionCostError(f"{field} must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ExecutionCostError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class ExecutionCostModel:
    """Immutable USD cost schedule and quote-basis declaration.

    spread_pips is the full Bid/Ask spread. Slippage is charged in USD per
    adverse pip per side and kept separate from executable prices to avoid
    double counting. Swap values are signed USD costs per lot per supplied
    rollover timestamp; negative values represent credits.
    """

    version: str
    price_basis: str
    spread_pips: str
    commission_per_lot_per_side_usd: str
    slippage_pips_per_side: str
    swap_buy_per_lot_per_rollover_usd: str
    swap_sell_per_lot_per_rollover_usd: str
    rollover_timestamps_utc: tuple[str, ...]
    account_currency: str = "USD"

    @classmethod
    def from_mapping(cls, raw: dict) -> "ExecutionCostModel":
        if not isinstance(raw, dict):
            raise ExecutionCostError("execution_cost_model must be an object")
        required = (
            "version", "price_basis", "spread_pips",
            "commission_per_lot_per_side_usd", "slippage_pips_per_side",
            "swap_buy_per_lot_per_rollover_usd", "swap_sell_per_lot_per_rollover_usd",
            "rollover_timestamps_utc",
        )
        missing = [key for key in required if key not in raw or raw[key] is None]
        if missing:
            raise ExecutionCostError("missing explicit cost inputs: " + ", ".join(missing))
        version = str(raw["version"]).strip()
        basis = str(raw["price_basis"]).strip().upper()
        currency = str(raw.get("account_currency", "USD")).strip().upper()
        if not version:
            raise ExecutionCostError("version must be non-empty")
        if basis not in {"BID", "ASK", "MID"}:
            raise ExecutionCostError("price_basis must be BID, ASK, or MID; LAST/unknown cannot be reconstructed")
        if currency != "USD":
            raise ExecutionCostError("only USD account-currency conversion is implemented")
        spread = _decimal(raw["spread_pips"], "spread_pips")
        commission = _decimal(raw["commission_per_lot_per_side_usd"], "commission_per_lot_per_side_usd")
        slippage = _decimal(raw["slippage_pips_per_side"], "slippage_pips_per_side")
        swap_buy = _decimal(
            raw["swap_buy_per_lot_per_rollover_usd"],
            "swap_buy_per_lot_per_rollover_usd", allow_negative=True,
        )
        swap_sell = _decimal(
            raw["swap_sell_per_lot_per_rollover_usd"],
            "swap_sell_per_lot_per_rollover_usd", allow_negative=True,
        )
        schedule = raw["rollover_timestamps_utc"]
        if not isinstance(schedule, (list, tuple)):
            raise ExecutionCostError("rollover_timestamps_utc must be a list of explicit timestamps")
        normalized = tuple(sorted(_utc(item, "rollover timestamp").isoformat() for item in schedule))
        if len(set(normalized)) != len(normalized):
            raise ExecutionCostError("rollover timestamps must be unique")
        return cls(
            version=version, price_basis=basis, spread_pips=str(spread),
            commission_per_lot_per_side_usd=str(commission),
            slippage_pips_per_side=str(slippage),
            swap_buy_per_lot_per_rollover_usd=str(swap_buy),
            swap_sell_per_lot_per_rollover_usd=str(swap_sell),
            rollover_timestamps_utc=normalized, account_currency=currency,
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def validate_symbol(self, symbol: str) -> None:
        spec = get_spec(symbol)
        if not spec.quote_is_usd:
            raise ExecutionCostError(
                f"{symbol} requires an independent quote-to-USD conversion feed; this model supports USD quote currencies only"
            )

    def spread_price(self, symbol: str) -> Decimal:
        return Decimal(str(get_spec(symbol).pip)) * Decimal(self.spread_pips)

    def executable_price(self, symbol: str, direction: str, action: str, reference: Any) -> Decimal:
        """Convert source OHLC price to the correct OTC FX execution side."""
        direction = direction.upper()
        action = action.upper()
        if direction not in {"BUY", "SELL"} or action not in {"ENTRY", "EXIT"}:
            raise ExecutionCostError("direction/action must be BUY|SELL and ENTRY|EXIT")
        target = ("ASK" if direction == "BUY" else "BID") if action == "ENTRY" else (
            "BID" if direction == "BUY" else "ASK"
        )
        value = _decimal(reference, "reference_price")
        if value <= 0:
            raise ExecutionCostError("reference_price must be positive")
        spread = self.spread_price(symbol)
        if self.price_basis == target:
            adjustment = Decimal("0")
        elif self.price_basis == "MID":
            adjustment = spread / 2 if target == "ASK" else -spread / 2
        elif self.price_basis == "BID" and target == "ASK":
            adjustment = spread
        elif self.price_basis == "ASK" and target == "BID":
            adjustment = -spread
        else:
            adjustment = Decimal("0")
        result = value + adjustment
        if result <= 0:
            raise ExecutionCostError("spread adjustment produced a non-positive executable price")
        return result

    def exit_side_frame(self, frame, symbol: str, direction: str):
        """Return OHLC bars transformed to the position's executable exit side."""
        target = "BID" if direction.upper() == "BUY" else "ASK"
        spread = self.spread_price(symbol)
        if self.price_basis == target:
            adjustment = Decimal("0")
        elif self.price_basis == "MID":
            adjustment = -spread / 2 if target == "BID" else spread / 2
        elif self.price_basis == "BID" and target == "ASK":
            adjustment = spread
        elif self.price_basis == "ASK" and target == "BID":
            adjustment = -spread
        else:
            adjustment = Decimal("0")
        adjusted = frame.copy()
        for column in ("open", "high", "low", "close"):
            if column in adjusted.columns:
                adjusted[column] = adjusted[column].map(
                    lambda item: float(_decimal(item, column) + adjustment)
                )
        return adjusted

    def close_costs(self, symbol: str, direction: str, lots: Any,
                    entry_time: Any, exit_time: Any) -> dict:
        """Return auditable round-turn costs. All monetary outputs are USD."""
        spec = get_spec(symbol)
        if not spec.quote_is_usd:
            raise ExecutionCostError(
                f"{symbol} requires an independent quote-to-USD conversion feed; exit-price proxy is not certified"
            )
        if direction.upper() not in {"BUY", "SELL"}:
            raise ExecutionCostError("direction must be BUY or SELL")
        quantity = _decimal(lots, "lots")
        if quantity <= 0:
            raise ExecutionCostError("lots must be positive")
        opened, closed = _utc(entry_time, "entry_time"), _utc(exit_time, "exit_time")
        if closed < opened:
            raise ExecutionCostError("exit_time precedes entry_time")
        commission = Decimal(self.commission_per_lot_per_side_usd) * quantity * 2
        slippage = (
            Decimal(self.slippage_pips_per_side)
            * Decimal(str(spec.pip_value_quote_per_lot))
            * quantity * 2
        )
        rollovers = sum(opened < _utc(ts, "rollover timestamp") <= closed
                        for ts in self.rollover_timestamps_utc)
        swap_rate = (
            Decimal(self.swap_buy_per_lot_per_rollover_usd)
            if direction.upper() == "BUY"
            else Decimal(self.swap_sell_per_lot_per_rollover_usd)
        )
        swap = swap_rate * quantity * rollovers
        return {
            "commission": str(commission),
            "slippage": str(slippage),
            "swap": str(swap),
            "rollover_count": rollovers,
            "execution_cost_model_version": self.version,
            "execution_cost_status": "CONFIGURED_UNCERTIFIED_PROVIDER",
            "price_basis": self.price_basis,
            "spread_pips": self.spread_pips,
            "spread_price": str(self.spread_price(symbol)),
            "cost_currency": self.account_currency,
            "cost_conversion": "not_required_quote_currency_USD",
        }
