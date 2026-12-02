"""Acceptance tests for the immutable Risk Agent sizing authority."""
from dataclasses import FrozenInstanceError, asdict
from decimal import Decimal

import pytest

from engine.mas.risk_agent import (
    AccountState, RISK_RULES, evaluate_risk, validate_ledger_open_event,
)
from engine.mas.ledger import LedgerError, SQLiteLedger


def test_risk_agent_returns_immutable_auditable_sizing_result():
    verdict = evaluate_risk("EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000,
                            acct=AccountState(equity=10_000),
                            fx_timestamp="2026-11-18T16:00:00+00:00")

    assert verdict.approved
    sizing = verdict.sizing_result
    assert sizing is not None and sizing.approved
    assert sizing.symbol == "EURUSD" and sizing.direction == "BUY"
    assert Decimal(sizing.actual_risk) <= Decimal(sizing.requested_risk)
    assert Decimal(sizing.lots) == Decimal("0.5")
    assert Decimal(sizing.requested_risk) == Decimal("50.0")
    assert RISK_RULES["risk_per_trade_pct"] == 0.5
    assert RISK_RULES["max_daily_loss_pct"] == 2.0
    assert sizing.spec_version and sizing.risk_config_hash
    assert sizing.fx_rate == "" and sizing.fx_timestamp == ""
    with pytest.raises(FrozenInstanceError):
        sizing.lots = "99"


def test_non_usd_quote_sizing_records_conversion_price_and_timestamp():
    verdict = evaluate_risk("USDJPY", "SELL", 155.0, 155.2, 154.6, 155.0,
                            acct=AccountState(equity=10_000),
                            fx_timestamp="2026-11-18T16:00:00+00:00")

    assert verdict.approved and verdict.sizing_result is not None
    assert verdict.sizing_result.fx_rate == "155.0"
    assert verdict.sizing_result.fx_timestamp == "2026-11-18T16:00:00+00:00"
    assert Decimal(verdict.sizing_result.actual_risk) <= Decimal(verdict.sizing_result.requested_risk)


def test_execution_price_reauthorization_produces_fill_specific_sizing():
    account = AccountState(equity=10_000)
    at_signal = evaluate_risk("USDJPY", "SELL", 155.0, 155.2, 154.6, 155.0, acct=account)
    at_fill = evaluate_risk("USDJPY", "SELL", 156.0, 156.2, 155.4, 156.0, acct=account)

    assert at_signal.approved and at_fill.approved
    assert at_signal.sizing_result is not None and at_fill.sizing_result is not None
    assert at_signal.sizing_result.sizing_id != at_fill.sizing_result.sizing_id
    assert at_signal.sizing_result.entry_price == "155.0"
    assert at_fill.sizing_result.entry_price == "156.0"
    assert Decimal(at_fill.sizing_result.actual_risk) <= Decimal(at_fill.sizing_result.requested_risk)


def test_invalid_size_factor_is_rejected_by_risk_authority():
    for factor in (0.0, -0.1, 1.01, float("nan"), float("inf")):
        verdict = evaluate_risk("EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000,
                                size_factor=factor)
        assert not verdict.approved
        assert verdict.sizing_result is None
        assert any(g.gate == "R-SIZE" and not g.passed for g in verdict.gates)


def test_hard_risk_lock_remains_independent_of_size_factor():
    account = AccountState(equity=10_000, consecutive_losses=3, risk_lock_active=True)
    verdict = evaluate_risk("EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000,
                            acct=account, size_factor=0.1)
    assert not verdict.approved
    assert verdict.sizing_result is None
    assert any(g.gate == "R-ADDTOLOSS" and not g.passed for g in verdict.gates)

@pytest.mark.parametrize(
    "account_kwargs,failed_gate",
    [
        ({"open_risk_pct": 2.6}, "R-CONC"),
        ({"daily_loss_pct": 1.6}, "R-DAY"),
        ({"daily_loss_pct": 2.1}, "R-DAY"),
        ({"weekly_loss_pct": 5.6}, "R-WK"),
    ],
)
def test_risk_authority_includes_new_trade_risk_in_exposure_budgets(account_kwargs, failed_gate):
    account = AccountState(equity=10_000, **account_kwargs)
    verdict = evaluate_risk(
        "EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000, acct=account
    )
    assert not verdict.approved
    assert any(g.gate == failed_gate and not g.passed for g in verdict.gates)

@pytest.mark.parametrize(
    "account_kwargs,passed_gate",
    [
        ({"open_risk_pct": 2.5}, "R-CONC"),
        ({"daily_loss_pct": 1.5}, "R-DAY"),
        ({"weekly_loss_pct": 5.5}, "R-WK"),
    ],
)
def test_risk_authority_accepts_exact_exposure_budget_boundaries(account_kwargs, passed_gate):
    """The inclusive <= policy permits a new 0.5% risk exactly at each configured cap."""
    account = AccountState(equity=10_000, **account_kwargs)
    verdict = evaluate_risk(
        "EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000, acct=account
    )
    assert verdict.approved
    assert verdict.sizing_result is not None
    gate = next(g for g in verdict.gates if g.gate == passed_gate)
    assert gate.passed


def _authorized_open_event(
    account_id="paper-account", equity_at_entry="10000.0", sizing_equity=10_000
):
    verdict = evaluate_risk(
        "EURUSD", "BUY", 1.1000, 1.0990, 1.1020, 1.1000,
        acct=AccountState(equity=float(sizing_equity)),
    )
    assert verdict.approved and verdict.sizing_result is not None
    risk_pct = verdict.risk_amount / float(equity_at_entry) * 100.0
    return {
        "account_id": account_id,
        "trade_id": "atomic-risk-trade",
        "event_type": "PositionOpened",
        "schema_version": 2,
        "idempotency_key": "atomic-risk-trade-open",
        "occurred_at": "2026-12-02T10:00:00+00:00",
        "payload": {
            "symbol": "EURUSD",
            "direction": "BUY",
            "lots": str(verdict.lots),
            "entry_price": "1.1",
            "sl": "1.099",
            "tp2": "1.102",
            "risk_usd": str(verdict.risk_amount),
            "risk_pct": str(risk_pct),
            "equity_at_entry": str(equity_at_entry),
            "sizing_result": asdict(verdict.sizing_result),
            "risk_context": {"imminent_news_minutes": -1.0, "size_factor": 1.0},
        },
    }


def test_ledger_open_is_reauthorized_against_transaction_snapshot(tmp_path):
    ledger = SQLiteLedger(tmp_path / "risk-authority-transaction.db")
    event = _authorized_open_event()
    ledger.append_event(
        event,
        max_open_risk_pct=RISK_RULES["max_concurrent_risk_pct"],
        open_event_validator=lambda prior, opening: validate_ledger_open_event(
            ledger, "10000.0", prior, opening
        ),
    )
    projection = ledger.replay_account("paper-account", "10000.0")
    assert len(projection["open_positions"]) == 1
    assert projection["open_positions"]["atomic-risk-trade"]["risk_pct"] == "0.5"


def test_ledger_open_rejects_stale_equity_snapshot_inside_transaction(tmp_path):
    ledger = SQLiteLedger(tmp_path / "risk-authority-stale-equity.db")
    event = _authorized_open_event(equity_at_entry="9999.0")
    with pytest.raises(LedgerError, match="equity_at_entry is stale"):
        ledger.append_event(
            event,
            max_open_risk_pct=RISK_RULES["max_concurrent_risk_pct"],
            open_event_validator=lambda prior, opening: validate_ledger_open_event(
                ledger, "10000.0", prior, opening
            ),
        )
    assert ledger.read_events("paper-account") == []


def test_ledger_open_rechecks_daily_loss_gate_from_committed_events(tmp_path):
    ledger = SQLiteLedger(tmp_path / "risk-authority-daily-loss.db")
    baseline = _authorized_open_event()
    ledger.append_event(baseline)
    ledger.append_event({
        "account_id": "paper-account",
        "event_type": "DailyRiskReset",
        "idempotency_key": "daily-reset-2026-12-02",
        "occurred_at": "2026-12-02T09:00:00+00:00",
        "payload": {"daily_risk_date": "2026-12-02"},
    })
    ledger.append_event({
        "account_id": "paper-account",
        "event_type": "WeeklyRiskReset",
        "idempotency_key": "weekly-reset-2026-11-30",
        "occurred_at": "2026-12-02T09:00:00+00:00",
        "payload": {"weekly_risk_week": "2026-11-30"},
    })
    ledger.append_event({
        "account_id": "paper-account",
        "trade_id": "atomic-risk-trade",
        "event_type": "PositionClosed",
        "idempotency_key": "atomic-risk-trade-close",
        "occurred_at": "2026-12-02T11:00:00+00:00",
        "payload": {
            "lots_closed": baseline["payload"]["lots"],
            "pnl_gross": "-200.0",
            "commission": "0", "slippage": "0", "swap": "0",
            "consecutive_loss_stop": 3,
        },
    })
    projection = ledger.replay_account("paper-account", "10000.0")
    assert projection["daily_loss_pct"] == "2"

    candidate = _authorized_open_event(
        equity_at_entry=projection["equity"],
        sizing_equity=float(projection["equity"]),
    )
    candidate["trade_id"] = "next-trade"
    candidate["idempotency_key"] = "next-trade-open"
    with pytest.raises(LedgerError, match="atomic Risk Agent rejected PositionOpened: R-DAY"):
        ledger.append_event(
            candidate,
            max_open_risk_pct=RISK_RULES["max_concurrent_risk_pct"],
            open_event_validator=lambda prior, opening: validate_ledger_open_event(
                ledger, "10000.0", prior, opening
            ),
        )
    assert all(event.trade_id != "next-trade" for event in ledger.read_events("paper-account"))

@pytest.mark.parametrize(
    "field,value",
    [
        ("lot_step", "0.001"),
        ("min_lot", "0.02"),
        ("max_lot", "100"),
        ("rounding_mode", "ROUND_UP"),
    ],
)
def test_ledger_open_rejects_forged_sizing_constraints_and_rounding(
    tmp_path, field, value
):
    ledger = SQLiteLedger(tmp_path / f"risk-authority-forged-{field}.db")
    event = _authorized_open_event()
    event["payload"]["sizing_result"][field] = value

    with pytest.raises(LedgerError, match=f"atomic Risk Agent (sizing|snapshot) mismatch: {field}"):
        ledger.append_event(
            event,
            max_open_risk_pct=RISK_RULES["max_concurrent_risk_pct"],
            open_event_validator=lambda prior, opening: validate_ledger_open_event(
                ledger, "10000.0", prior, opening
            ),
        )
    assert ledger.read_events("paper-account") == []
