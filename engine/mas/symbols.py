"""Legacy symbol facade backed by the explicit MAS contract engine.

The public SymbolSpec shape is retained for compatibility. Contract assumptions
and currency conversion are centralized in contract_engine.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, localcontext
from typing import Mapping

from .contract_engine import (
    CONTRACT_PROFILES,
    get_contract_profile,
    pip_value_usd as _contract_pip_value_usd,
    resolve_conversion_rate,
)


@dataclass(frozen=True)
class SymbolSpec:
    pip: float
    pip_value_quote_per_lot: float
    quote_is_usd: bool
    typical_spread_pips: float
    digits: int

    def spread_price(self) -> float:
        return self.typical_spread_pips * self.pip

    def fmt(self, x: float) -> str:
        return f"{x:.{self.digits}f}"


SYM_SPECS: dict[str, SymbolSpec] = {
    symbol: SymbolSpec(
        float(profile.pip_size),
        float(profile.pip_value_quote_per_lot),
        profile.quote_currency == "USD",
        float(profile.typical_spread_pips),
        profile.digits,
    )
    for symbol, profile in CONTRACT_PROFILES.items()
}


def get_spec(symbol: str) -> SymbolSpec:
    try:
        return SYM_SPECS[symbol.upper()]
    except (KeyError, AttributeError) as exc:
        raise KeyError(
            f"نماد {symbol} در SYM_SPECS تعریف نشده؛ پروفایل قرارداد را اضافه کنید"
        ) from exc


def pip_value_usd(
    symbol: str,
    price: float,
    conversion_rates: Mapping[str, object] | None = None,
) -> float:
    """USD pip value; non-USD quote currencies require an explicit FX path.

    For legacy USD-base pairs, price is the pair's quote-per-base conversion
    rate (e.g. USDJPY). Crosses must supply the required conversion graph.
    """
    profile = get_contract_profile(symbol)
    rates = dict(conversion_rates or {})
    if profile.quote_currency != "USD" and not rates:
        rates[symbol.upper()] = price
    return float(_contract_pip_value_usd(symbol, rates))


def size_lots_for_risk(
    symbol: str,
    entry: float,
    sl: float,
    risk_usd: float,
    lot_step: float = 0.01,
    min_lot: float = 0.01,
    max_lots: float = 50.0,
    conversion_rates: Mapping[str, object] | None = None,
) -> tuple[float, float]:
    """Return (lots, modeled USD risk), conservatively floored using Decimal.

    Conversion rates are quote-per-base. If the quote currency is not USD and
    no valid conversion path is supplied, sizing fails closed. For existing
    USD-base symbols, entry is the explicit pair conversion rate.
    """
    try:
        entry_d, sl_d, risk_d = (Decimal(str(v)) for v in (entry, sl, risk_usd))
        step_d, min_d, max_d = (
            Decimal(str(v)) for v in (lot_step, min_lot, max_lots)
        )
    except Exception as exc:
        raise ValueError("position sizing inputs must be decimal-compatible") from exc

    values = (entry_d, sl_d, risk_d, step_d, min_d, max_d)
    if not all(v.is_finite() for v in values):
        raise ValueError("position sizing inputs must be finite")
    if entry_d <= 0 or sl_d <= 0 or risk_d <= 0:
        raise ValueError("entry, SL and risk_usd must be positive")
    if step_d <= 0 or min_d <= 0 or max_d < min_d:
        raise ValueError("invalid lot constraints")

    profile = get_contract_profile(symbol)
    rates = dict(conversion_rates or {})
    if profile.quote_currency != "USD" and not rates:
        if profile.base_currency == "USD":
            rates[symbol.upper()] = entry_d
        else:
            raise ValueError(
                f"USD conversion rates required for {profile.quote_currency}"
            )

    with localcontext() as ctx:
        ctx.prec = 40
        pip_d = profile.pip_size
        quote_value_d = profile.pip_value_quote_per_lot
        distance_pips = abs(entry_d - sl_d) / pip_d
        if distance_pips <= 0:
            raise ValueError("entry and SL must differ")
        conversion = resolve_conversion_rate(profile.quote_currency, "USD", rates)
        per_lot_risk = quote_value_d * conversion * distance_pips
        if not per_lot_risk.is_finite() or per_lot_risk <= 0:
            raise ValueError("per-lot USD risk must be finite and positive")

        if min_d % step_d != 0:
            raise ValueError("min_lot must be an exact multiple of lot_step")

        raw_steps = (risk_d / per_lot_risk / step_d).to_integral_value(
            rounding=ROUND_DOWN
        )
        max_steps = (max_d / step_d).to_integral_value(rounding=ROUND_DOWN)
        lots_d = min(raw_steps, max_steps) * step_d
        if lots_d < min_d:
            return 0.0, 0.0

        while lots_d >= min_d:
            actual_d = lots_d * per_lot_risk
            actual_f = float(actual_d)
            if Decimal(str(actual_f)) <= risk_d:
                return float(lots_d), actual_f
            lots_d -= step_d
        return 0.0, 0.0


def supported_symbols(
    csv_dir: str | None = None,
    suffixes: tuple = ("_M15.csv", "_i_M15.csv"),
) -> list:
    """Configured symbols; optionally intersect with symbols having local CSVs."""
    have = set(SYM_SPECS)
    if csv_dir:
        import os
        files = {f for f in os.listdir(csv_dir) if f.endswith(suffixes)}
        have &= {
            f.split("_M15.csv")[0].removesuffix("_i") for f in files
        }
    return sorted(have)
