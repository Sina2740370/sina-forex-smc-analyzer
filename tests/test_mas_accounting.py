import pytest

from engine.mas.accounting import (
    apply_realized_pnl,
    loss_percentages,
    new_accounting_state,
    roll_accounting,
)


def test_realized_loss_uses_actual_net_pnl_not_initial_trade_risk():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -125.50, "2026-12-01T11:00:00+00:00")
    day, week = loss_percentages(state)
    assert equity == pytest.approx(9_874.50)
    assert day == pytest.approx(1.255)
    assert week == pytest.approx(1.255)


def test_realized_profit_offsets_losses_within_the_same_period():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -200, "2026-12-01T11:00:00+00:00")
    equity = apply_realized_pnl(state, equity, 75, "2026-12-01T12:00:00+00:00")
    day, week = loss_percentages(state)
    assert equity == pytest.approx(9_875)
    assert day == pytest.approx(1.25)
    assert week == pytest.approx(1.25)


def test_daily_roll_resets_day_but_preserves_week_realized_loss():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -100, "2026-12-01T11:00:00+00:00")
    roll_accounting(state, equity, "2026-12-02T00:00:00+00:00")
    day, week = loss_percentages(state)
    assert day == 0
    assert week == pytest.approx(1.0)
    assert state["day_start_equity"] == pytest.approx(9_900)


def test_iso_week_roll_resets_week_and_day():
    state = new_accounting_state(10_000, "2026-12-06T22:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -300, "2026-12-06T23:00:00+00:00")
    roll_accounting(state, equity, "2026-12-07T00:00:00+00:00")
    day, week = loss_percentages(state)
    assert day == 0
    assert week == 0
    assert state["week_key"] == "2026-W50"


def test_delayed_prior_day_event_adjusts_current_day_opening_equity():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    roll_accounting(state, 10_000, "2026-12-02T00:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -100, "2026-12-01T23:00:00+00:00")
    day, week = loss_percentages(state)
    assert equity == pytest.approx(9_900)
    assert day == 0
    assert week == pytest.approx(1.0)
    assert state["day_start_equity"] == pytest.approx(9_900)


def test_legacy_daily_loss_is_carried_conservatively_once():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00", 2.5)
    day, week = loss_percentages(state)
    assert day == pytest.approx(2.5)
    assert week == pytest.approx(2.5)


def test_out_of_order_close_events_are_accounted_without_reordering_the_snapshot():
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -10, "2026-12-01T11:00:00+00:00")
    equity = apply_realized_pnl(state, equity, -5, "2026-12-01T10:30:00+00:00")
    assert equity == pytest.approx(9_985)
    assert loss_percentages(state)[0] == pytest.approx(0.15)
    assert state["last_event_ts"] == "2026-12-01T11:00:00+00:00"
    with pytest.raises(ValueError, match="monotonic"):
        roll_accounting(state, equity, "2026-11-30T23:59:00+00:00")


def test_rejects_naive_timestamp_and_non_positive_resulting_equity():
    with pytest.raises(ValueError, match="timezone"):
        new_accounting_state(10_000, "2026-12-01T10:00:00")
    state = new_accounting_state(100, "2026-12-01T10:00:00+00:00")
    with pytest.raises(ValueError, match="non-positive equity"):
        apply_realized_pnl(state, 100, -100, "2026-12-01T11:00:00+00:00")


def test_realized_event_id_is_idempotent():
    from engine.mas.accounting import trade_event_id

    trade = {
        "symbol": "EURUSD", "direction": "BUY",
        "entry_time": "2026-12-01T10:00:00+00:00",
        "exit_time": "2026-12-01T11:00:00+00:00",
        "entry": 1.1, "exit": 1.099, "lots": 1.0, "pnl_usd": -100.0,
    }
    event_id = trade_event_id(trade)
    state = new_accounting_state(10_000, "2026-12-01T10:00:00+00:00")
    equity = apply_realized_pnl(state, 10_000, -100, trade["exit_time"], event_id=event_id)
    replayed = apply_realized_pnl(state, equity, -100, trade["exit_time"], event_id=event_id)
    assert equity == pytest.approx(9_900)
    assert replayed == pytest.approx(9_900)
    assert loss_percentages(state)[0] == pytest.approx(1.0)


def test_paper_journal_deduplicates_trade_events_and_preserves_cycle_ids(tmp_path):
    from engine.mas.accounting import trade_event_id
    from engine.mas.paper import (
        _append_journal_record, _journal_cycle_ids, _journal_event_ids, _load_all_trades,
    )

    trade = {
        "symbol": "EURUSD", "direction": "BUY",
        "entry_time": "2026-12-01T10:00:00+00:00",
        "exit_time": "2026-12-01T11:00:00+00:00",
        "entry": 1.1, "exit": 1.099, "lots": 1.0, "pnl_usd": -100.0,
    }
    trade["event_id"] = trade_event_id(trade)
    journal = str(tmp_path / "journal.jsonl")
    _append_journal_record(journal, {"cycle": 7, "closed": [trade]})
    _append_journal_record(journal, {"cycle": 8, "closed": [trade]})

    assert _journal_cycle_ids(journal) == {7, 8}
    assert trade["event_id"] in _journal_event_ids(journal)
    assert len(_load_all_trades(journal)) == 1


def test_risk_agent_blocks_realized_daily_and_weekly_limits():
    from engine.mas.risk_agent import AccountState, evaluate_risk

    daily = evaluate_risk(
        "EURUSD", "BUY", 1.1, 1.099, 1.102, 1.1,
        acct=AccountState(daily_loss_pct=3.0),
    )
    weekly = evaluate_risk(
        "EURUSD", "BUY", 1.1, 1.099, 1.102, 1.1,
        acct=AccountState(weekly_loss_pct=6.0),
    )
    assert not daily.approved and any(g.gate == "R-DAY" and not g.passed for g in daily.gates)
    assert not weekly.approved and any(g.gate == "R-WK" and not g.passed for g in weekly.gates)


def test_pending_paper_journal_cycle_recovers_exactly_once(tmp_path):
    from engine.mas.accounting import trade_event_id
    from engine.mas.paper import (
        _journal_cycle_ids, _load_all_trades, _recover_pending_journal, _write_state_atomic,
    )

    trade = {
        "symbol": "EURUSD", "direction": "BUY",
        "entry_time": "2026-12-01T10:00:00+00:00",
        "exit_time": "2026-12-01T11:00:00+00:00",
        "entry": 1.1, "exit": 1.099, "lots": 1.0, "pnl_usd": -100.0,
    }
    trade["event_id"] = trade_event_id(trade)
    record = {"cycle": 12, "closed": [trade], "opened": [], "equity": 9_900.0}
    state = {
        "runs": 12, "equity": 9_900.0, "last_run_ts": "2026-12-01T12:00:00+00:00",
        "open_positions": [], "pending_journal_record": record,
        "pending_journal_events": [trade],
        "accounting": {"applied_event_ids": [trade["event_id"]]},
    }
    state_path = str(tmp_path / "state.json")
    journal_path = str(tmp_path / "journal.jsonl")
    _write_state_atomic(state_path, state)

    _recover_pending_journal(state_path, journal_path, state)
    _recover_pending_journal(state_path, journal_path, state)

    assert state["pending_journal_record"] is None
    assert state["pending_journal_events"] == []
    assert state["accounting"]["applied_event_ids"] == []
    assert _journal_cycle_ids(journal_path) == {12}
    assert len(_load_all_trades(journal_path)) == 1
