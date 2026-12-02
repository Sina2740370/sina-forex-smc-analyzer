"""Deterministic instrument contract profiles and FX currency conversion.

Profiles are explicit simulation assumptions, not broker-certified specifications.
All monetary conversion and sizing arithmetic uses Decimal. Missing conversion paths
fail closed rather than silently assuming parity or guessing a rate.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

D = Decimal


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = D(str(value))
    except Exception as exc:
        raise ValueError(f"{field} must be decimal-compatible") from exc
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


@dataclass(frozen=True)
class ContractProfile:
    symbol: str
    base_currency: str
    quote_currency: str
    contract_size: Decimal
    tick_size: Decimal
    tick_value_quote_per_lot: Decimal
    pip_size: Decimal
    pip_value_quote_per_lot: Decimal
    min_lot: Decimal
    lot_step: Decimal
    max_lots: Decimal
    typical_spread_pips: Decimal
    digits: int

    def __post_init__(self) -> None:
        if (
            len(self.symbol) != 6
            or not self.base_currency.isalpha()
            or not self.quote_currency.isalpha()
            or self.symbol != self.base_currency + self.quote_currency
            or self.base_currency != self.base_currency.upper()
            or self.quote_currency != self.quote_currency.upper()
        ):
            raise ValueError("symbol must match uppercase three-letter base and quote currencies")
        decimal_fields = (
            "contract_size", "tick_size", "tick_value_quote_per_lot", "pip_size",
            "pip_value_quote_per_lot", "min_lot", "lot_step", "max_lots",
            "typical_spread_pips",
        )
        for field in decimal_fields:
            object.__setattr__(self, field, _decimal(getattr(self, field), field))
        positive = decimal_fields[:-1]
        for field in positive:
            if getattr(self, field) <= 0:
                raise ValueError(f"{field} must be positive")
        if self.typical_spread_pips < 0:
            raise ValueError("typical_spread_pips cannot be negative")
        if not isinstance(self.digits, int) or isinstance(self.digits, bool) or self.digits < 0:
            raise ValueError("digits must be a non-negative integer")
        if self.min_lot % self.lot_step != 0:
            raise ValueError("min_lot must be an exact multiple of lot_step")
        if self.max_lots < self.min_lot:
            raise ValueError("max_lots must be >= min_lot")
        if self.contract_size * self.tick_size != self.tick_value_quote_per_lot:
            raise ValueError("tick value must equal contract_size * tick_size")
        if self.contract_size * self.pip_size != self.pip_value_quote_per_lot:
            raise ValueError("pip value must equal contract_size * pip_size")


# Explicit illustrative profiles. XAUUSD is deliberately 10 oz/lot here;
# real broker gold contract sizes vary and must be configured by the operator.
CONTRACT_PROFILES: dict[str, ContractProfile] = {
    "EURUSD": ContractProfile("EURUSD", "EUR", "USD", D("100000"), D("0.00001"), D("1"), D("0.0001"), D("10"), D("0.01"), D("0.01"), D("50"), D("0.8"), 5),
    "GBPUSD": ContractProfile("GBPUSD", "GBP", "USD", D("100000"), D("0.00001"), D("1"), D("0.0001"), D("10"), D("0.01"), D("0.01"), D("50"), D("1.1"), 5),
    "AUDUSD": ContractProfile("AUDUSD", "AUD", "USD", D("100000"), D("0.00001"), D("1"), D("0.0001"), D("10"), D("0.01"), D("0.01"), D("50"), D("1.0"), 5),
    "USDCAD": ContractProfile("USDCAD", "USD", "CAD", D("100000"), D("0.00001"), D("1"), D("0.0001"), D("10"), D("0.01"), D("0.01"), D("50"), D("1.4"), 5),
    "USDCHF": ContractProfile("USDCHF", "USD", "CHF", D("100000"), D("0.00001"), D("1"), D("0.0001"), D("10"), D("0.01"), D("0.01"), D("50"), D("1.4"), 5),
    "USDJPY": ContractProfile("USDJPY", "USD", "JPY", D("100000"), D("0.001"), D("100"), D("0.01"), D("1000"), D("0.01"), D("0.01"), D("50"), D("1.0"), 3),
    "XAUUSD": ContractProfile("XAUUSD", "XAU", "USD", D("10"), D("0.01"), D("0.1"), D("0.1"), D("1"), D("0.01"), D("0.01"), D("50"), D("2.5"), 2),
}


def get_contract_profile(symbol: str) -> ContractProfile:
    try:
        return CONTRACT_PROFILES[symbol.upper()]
    except (KeyError, AttributeError) as exc:
        raise KeyError(f"no contract profile configured for {symbol!r}") from exc


def resolve_conversion_rate(
    from_currency: str,
    to_currency: str = "USD",
    rates: Mapping[str, object] | None = None,
) -> Decimal:
    """Return units of to_currency per one unit of from_currency.

    rates maps six-letter FX symbols to quote-per-base prices. Both direct and
    inverse edges are supported; shortest deterministic path wins.
    """
    source, target = from_currency.upper(), to_currency.upper()
    if len(source) != 3 or len(target) != 3:
        raise ValueError("currencies must be three-letter codes")
    if source == target:
        return D("1")
    graph: dict[str, list[tuple[str, Decimal]]] = {}
    for pair, raw_rate in (rates or {}).items():
        pair = pair.upper()
        if len(pair) != 6 or not pair.isalpha():
            raise ValueError(f"invalid FX pair key: {pair!r}")
        rate = _decimal(raw_rate, f"rate[{pair}]")
        if rate <= 0:
            raise ValueError(f"rate[{pair}] must be positive")
        base, quote = pair[:3], pair[3:]
        graph.setdefault(base, []).append((quote, rate))
        graph.setdefault(quote, []).append((base, D("1") / rate))
    for edges in graph.values():
        edges.sort(key=lambda item: item[0])

    queue = deque([(source, D("1"))])
    visited = {source}
    while queue:
        currency, factor = queue.popleft()
        for neighbor, edge_rate in graph.get(currency, []):
            if neighbor in visited:
                continue
            next_factor = factor * edge_rate
            if neighbor == target:
                return next_factor
            visited.add(neighbor)
            queue.append((neighbor, next_factor))
    raise ValueError(f"no conversion path from {source} to {target}; sizing must fail closed")


def pip_value_in_currency(profile: ContractProfile) -> Decimal:
    return profile.pip_value_quote_per_lot


def pip_value_usd(
    symbol: str,
    rates: Mapping[str, object] | None = None,
) -> Decimal:
    profile = get_contract_profile(symbol)
    conversion = resolve_conversion_rate(profile.quote_currency, "USD", rates)
    return pip_value_in_currency(profile) * conversion


def modeled_stop_risk_usd(
    symbol: str,
    entry: object,
    stop: object,
    lots: object,
    rates: Mapping[str, object] | None = None,
) -> Decimal:
    profile = get_contract_profile(symbol)
    entry_d = _decimal(entry, "entry")
    stop_d = _decimal(stop, "stop")
    lots_d = _decimal(lots, "lots")
    if entry_d <= 0 or stop_d <= 0 or lots_d < 0:
        raise ValueError("entry and stop must be positive; lots cannot be negative")
    quote_risk = abs(entry_d - stop_d) / profile.pip_size * profile.pip_value_quote_per_lot * lots_d
    conversion = resolve_conversion_rate(profile.quote_currency, "USD", rates)
    return quote_risk * conversion
