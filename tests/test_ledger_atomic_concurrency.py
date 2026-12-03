"""Real concurrent-writer tests for atomic V2 position-risk reservation."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from engine.mas.ledger import LedgerError, SQLiteLedger


def _open_event(symbol: str, suffix: str) -> dict:
    sizing = {
        "sizing_id": f"concurrent-size-{suffix}",
        "approved": True,
        "symbol": symbol,
        "direction": "BUY",
        "entry_price": "1.10000",
        "stop_loss": "1.09900",
        "lots": "0.50",
        "requested_risk": "50.00",
        "actual_risk": "50.00",
        "per_lot_risk": "100.00",
        "lot_step": "0.01",
        "min_lot": "0.01",
        "max_lot": "50.00",
        "spec_version": "spec-v1",
        "fx_rate": "",
        "fx_timestamp": "",
        "rounding_mode": "ROUND_DOWN",
        "risk_config_hash": "risk-hash-v1",
        "reason": "",
    }
    return {
        "account_id": "paper-account",
        "trade_id": f"concurrent-trade-{suffix}",
        "event_type": "PositionOpened",
        "idempotency_key": f"concurrent-open-{suffix}",
        "schema_version": 2,
        "payload": {
            "symbol": symbol,
            "direction": "BUY",
            "lots": "0.50",
            "entry_price": "1.10000",
            "sl": "1.09900",
            "tp2": "1.10200",
            "risk_usd": "50.00",
            "risk_pct": "0.50",
            "equity_at_entry": "10000.00",
            "sizing_result": sizing,
        },
    }


def test_concurrent_v2_reservations_cannot_both_cross_open_risk_cap(tmp_path):
    """Two simultaneous writers compete for 0.75%; each requests 0.50%."""
    ledger = SQLiteLedger(tmp_path / "concurrent-atomic-reservation.db")
    barrier = Barrier(2)
    requests = (
        _open_event("EURUSD", "eur"),
        _open_event("GBPUSD", "gbp"),
    )

    def attempt(event):
        barrier.wait(timeout=10)
        try:
            stored, inserted = ledger.append_event(
                event, max_open_risk_pct="0.75"
            )
            return ("committed", stored.trade_id, inserted)
        except LedgerError as exc:
            return ("rejected", str(exc), False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, requests))

    assert sum(result[0] == "committed" for result in results) == 1
    assert sum(result[0] == "rejected" for result in results) == 1
    assert all(result[2] is True for result in results if result[0] == "committed")
    events = ledger.read_events("paper-account")
    opened = [event for event in events if event.event_type == "PositionOpened"]
    assert len(opened) == 1
    assert opened[0].trade_id in {"concurrent-trade-eur", "concurrent-trade-gbp"}
    assert opened[0].sequence == 1
    assert len({event.idempotency_key for event in events}) == len(events)
