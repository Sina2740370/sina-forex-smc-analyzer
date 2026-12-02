from decimal import Decimal

import pandas as pd
import pytest

from engine.mas.execution_costs import ExecutionCostError, ExecutionCostModel


def model(**overrides):
    values = {
        "version": "test-cost-v1",
        "price_basis": "MID",
        "spread_pips": "1.0",
        "commission_per_lot_per_side_usd": "3.5",
        "slippage_pips_per_side": "0.2",
        "swap_buy_per_lot_per_rollover_usd": "4.0",
        "swap_sell_per_lot_per_rollover_usd": "2.0",
        "rollover_timestamps_utc": ["2026-01-02T22:00:00Z"],
    }
    values.update(overrides)
    return ExecutionCostModel.from_mapping(values)


@pytest.mark.parametrize(
    "direction,action,expected",
    [
        ("BUY", "ENTRY", 1.10005),
        ("BUY", "EXIT", 1.09995),
        ("SELL", "ENTRY", 1.09995),
        ("SELL", "EXIT", 1.10005),
    ],
)
def test_mid_price_basis_converts_to_correct_execution_side(direction, action, expected):
    result = model().executable_price("EURUSD", direction, action, "1.10000")
    assert float(result) == pytest.approx(expected)


def test_bid_and_ask_basis_only_add_full_spread_when_crossing():
    bid_model = model(price_basis="BID")
    ask_model = model(price_basis="ASK")
    assert float(bid_model.executable_price("EURUSD", "BUY", "ENTRY", "1.10000")) == pytest.approx(1.10010)
    assert float(bid_model.executable_price("EURUSD", "BUY", "EXIT", "1.10000")) == pytest.approx(1.10000)
    assert float(ask_model.executable_price("EURUSD", "SELL", "ENTRY", "1.10000")) == pytest.approx(1.09990)
    assert float(ask_model.executable_price("EURUSD", "SELL", "EXIT", "1.10000")) == pytest.approx(1.10000)


def test_exit_ohlc_is_shifted_to_executable_side_once():
    frame = pd.DataFrame({"open": [1.1], "high": [1.2], "low": [1.0], "close": [1.15]})
    result = model().exit_side_frame(frame, "EURUSD", "BUY")
    assert result.loc[0, "open"] == pytest.approx(1.09995)
    assert result.loc[0, "high"] == pytest.approx(1.19995)
    assert result.loc[0, "low"] == pytest.approx(0.99995)
    assert frame.loc[0, "open"] == pytest.approx(1.1)


def test_round_turn_costs_include_explicit_rollovers_and_signed_swap():
    configured = model(swap_buy_per_lot_per_rollover_usd="-1.25")
    costs = configured.close_costs(
        "EURUSD", "BUY", "0.5",
        "2026-01-02T21:59:00Z", "2026-01-02T22:01:00Z",
    )
    assert costs["commission"] == "3.50"
    assert Decimal(costs["slippage"]) == Decimal("2.0")
    assert costs["swap"] == "-0.625"
    sell_costs = configured.close_costs(
        "EURUSD", "SELL", "0.5",
        "2026-01-02T21:59:00Z", "2026-01-02T22:01:00Z",
    )
    assert sell_costs["swap"] == "1.00"
    assert costs["rollover_count"] == 1
    assert costs["execution_cost_status"] == "CONFIGURED_UNCERTIFIED_PROVIDER"


def test_non_usd_quote_cost_conversion_fails_closed():
    with pytest.raises(ExecutionCostError, match="independent quote-to-USD"):
        model().close_costs(
            "USDJPY", "BUY", "0.1",
            "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z",
        )


@pytest.mark.parametrize("basis", ["LAST", "UNKNOWN", ""])
def test_unknown_or_last_price_basis_is_rejected(basis):
    with pytest.raises(ExecutionCostError, match="price_basis"):
        model(price_basis=basis)


def test_missing_cost_fields_are_not_defaulted_to_zero():
    with pytest.raises(ExecutionCostError, match="missing explicit cost inputs"):
        ExecutionCostModel.from_mapping({"version": "incomplete"})


def test_rollover_schedule_requires_timezone_and_unique_instants():
    with pytest.raises(ExecutionCostError, match="include a timezone"):
        model(rollover_timestamps_utc=["2026-01-01T22:00:00"])
    with pytest.raises(ExecutionCostError, match="unique"):
        model(rollover_timestamps_utc=["2026-01-01T22:00:00Z", "2026-01-01T22:00:00+00:00"])

def test_model_rejects_non_usd_quote_symbol_before_opening():
    with pytest.raises(ExecutionCostError, match="USD quote currencies only"):
        model().validate_symbol("USDJPY")
