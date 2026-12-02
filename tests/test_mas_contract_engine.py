from decimal import Decimal

import pytest

from engine.mas.contract_engine import (
    CONTRACT_PROFILES,
    get_contract_profile,
    modeled_stop_risk_usd,
    pip_value_usd,
    resolve_conversion_rate,
)
from engine.mas.symbols import size_lots_for_risk


def test_all_contract_profiles_are_internally_consistent():
    assert set(CONTRACT_PROFILES) == {
        "EURUSD", "GBPUSD", "AUDUSD", "USDCAD", "USDCHF", "USDJPY", "XAUUSD"
    }
    for symbol, profile in CONTRACT_PROFILES.items():
        assert profile.contract_size * profile.tick_size == profile.tick_value_quote_per_lot
        assert profile.contract_size * profile.pip_size == profile.pip_value_quote_per_lot
        assert profile.min_lot % profile.lot_step == 0
        assert profile.max_lots >= profile.min_lot


def test_xau_contract_assumption_is_explicit_not_universal():
    gold = get_contract_profile("XAUUSD")
    assert gold.contract_size == Decimal("10")
    assert gold.quote_currency == "USD"
    assert gold.contract_size != Decimal("100")  # this profile is an explicit 10 oz simulation assumption


def test_conversion_graph_supports_direct_inverse_and_cross_paths():
    rates = {"EURJPY": "160", "USDJPY": "155"}
    assert resolve_conversion_rate("USD", "JPY", rates) == Decimal("155")
    assert resolve_conversion_rate("JPY", "USD", rates) == Decimal(1) / Decimal("155")
    assert resolve_conversion_rate("EUR", "USD", rates) == Decimal("160") / Decimal("155")


def test_conversion_graph_is_deterministic_and_rejects_bad_rates():
    rates = {"EURGBP": "0.85", "GBPUSD": "1.25", "EURUSD": "1.05"}
    assert resolve_conversion_rate("EUR", "USD", rates) == Decimal("1.05")
    for bad in ("0", "-1", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            resolve_conversion_rate("EUR", "USD", {"EURUSD": bad})


def test_missing_conversion_path_fails_closed():
    with pytest.raises(ValueError, match="no conversion path"):
        resolve_conversion_rate("JPY", "USD", {"EURGBP": "0.85"})


def test_contract_pip_value_uses_inverse_quote_conversion():
    value = pip_value_usd("USDJPY", {"USDJPY": "155"})
    assert value == Decimal("1000") / Decimal("155")


def test_usdjpy_sizing_uses_conversion_graph_and_respects_budget():
    lots, risk = size_lots_for_risk("USDJPY", 155.0, 154.8, 100.0)
    assert lots > 0
    assert risk <= 100.0
    assert risk == pytest.approx(lots * 1000.0 / 155.0 * 20.0)


def test_stop_risk_calculation_uses_quote_currency_conversion():
    risk = modeled_stop_risk_usd(
        "USDJPY", "155.00", "154.80", "0.10", {"USDJPY": "155"}
    )
    assert risk == Decimal("1000") / Decimal("155") * Decimal("20") * Decimal("0.10")


def test_contract_profile_rejects_inconsistent_contract_math():
    from engine.mas.contract_engine import ContractProfile

    with pytest.raises(ValueError, match="tick value"):
        ContractProfile(
            "ABCUSD", "ABC", "USD", Decimal("100000"), Decimal("0.00001"),
            Decimal("2"), Decimal("0.0001"), Decimal("10"), Decimal("0.01"),
            Decimal("0.01"), Decimal("10"), Decimal("1"), 5,
        )


def test_contract_profile_normalizes_decimal_inputs_and_rejects_non_finite_spread():
    from engine.mas.contract_engine import ContractProfile

    profile = ContractProfile(
        "ABCUSD", "ABC", "USD", "100000", "0.00001", "1",
        "0.0001", "10", "0.01", "0.01", "10", "0.5", 5,
    )
    assert profile.contract_size == Decimal("100000")
    assert profile.typical_spread_pips == Decimal("0.5")

    with pytest.raises(ValueError, match="finite"):
        ContractProfile(
            "ABCUSD", "ABC", "USD", "100000", "0.00001", "1",
            "0.0001", "10", "0.01", "0.01", "10", "NaN", 5,
        )
