from datetime import datetime, timezone

from backend.paper_report import (build_report, compare_to_baseline,
                                  required_trades, rows_to_trades)

PIPS = {"EURUSD=X": 0.0001, "GC=F": 0.1}


def _row(status, pnl, sym="EURUSD=X", entry=1.1000, sl=1.0980, day=1):
    return {"symbol": sym, "status": status, "entry": entry, "sl": sl,
            "pnl_pips": pnl, "created_at": f"2026-11-{day:02d}T08:00:00+00:00",
            "closed_at": f"2026-11-{day:02d}T12:00:00+00:00"}


def test_r_conversion_win_loss_and_expired_mtm():
    rows = [_row("WIN", 40.0), _row("LOSS", -20.0), _row("EXPIRED", -10.0), _row("OPEN", None)]
    trades, skipped = rows_to_trades(rows, PIPS)
    assert skipped == 0
    assert [t["r"] for t in trades] == [2.0, -1.0, -0.5]   # SL=20 پیپ؛ OPEN نادیده


def test_bad_rows_are_skipped_not_crashing():
    rows = [_row("WIN", None), _row("WIN", 10.0, sl=1.1000), {"status": "WIN"}]
    trades, skipped = rows_to_trades(rows, PIPS)
    assert trades == [] and skipped == 3


def test_empty_report():
    rep = build_report([], PIPS, baseline_er=0.25)
    assert rep["n"] == 0 and rep["comparison"]["status"] == "insufficient_data"
    assert rep["required_trades_for_ci"] > 50


def test_small_sample_never_claims_edge():
    rows = [_row("WIN", 40.0, day=d) for d in range(1, 11)]
    rep = build_report(rows, PIPS, baseline_er=0.25,
                       now=datetime(2026, 11, 12, tzinfo=timezone.utc))
    assert rep["n"] == 10
    assert rep["comparison"]["status"] == "insufficient_data"
    assert rep["verdict_vs_zero"] == "داده کافی نیست"
    assert rep["days_running"] == 10.7
    assert rep["by_symbol"][0]["reliable"] is False


def test_below_and_above_baseline_with_enough_trades():
    base = {"n": 40, "expectancy_ci95": (-0.4, -0.1)}
    assert compare_to_baseline(base, 0.25)["status"] == "below_backtest"
    assert compare_to_baseline({"n": 40, "expectancy_ci95": (0.3, 0.6)}, 0.25)["status"] == "above_backtest"
    assert compare_to_baseline({"n": 40, "expectancy_ci95": (-0.1, 0.5)}, 0.25)["status"] == "consistent"


def test_report_with_mixed_symbols_and_enough_trades():
    rows = []
    for i in range(36):
        rows.append(_row("WIN" if i % 3 == 0 else "LOSS", 40.0 if i % 3 == 0 else -20.0,
                         day=1 + i % 28))
    for i in range(6):
        rows.append(_row("LOSS", -5.0, sym="GC=F", entry=2000.0, sl=1995.0, day=1 + i))
    rep = build_report(rows, PIPS, baseline_er=0.25)
    assert rep["n"] == 42
    syms = {r["symbol"]: r for r in rep["by_symbol"]}
    assert syms["EURUSD=X"]["reliable"] is True and syms["GC=F"]["reliable"] is False
    assert rep["comparison"]["status"] in {"below_backtest", "consistent", "above_backtest"}


def test_required_trades_scales_with_variance():
    assert required_trades(1.0) < required_trades(1.5)
    assert required_trades(0) == required_trades(1.2)


def test_equity_curve_and_monte_carlo():
    import json
    from backend.paper_report import equity_curve, monte_carlo_drawdown
    rows = [_row("WIN" if i % 3 == 0 else "LOSS", 40.0 if i % 3 == 0 else -20.0, day=1 + i % 28)
            for i in range(45)]
    rep = build_report(rows, PIPS, baseline_er=0.25)
    json.dumps(rep, allow_nan=False)
    eq = rep["equity"]
    assert len(eq) == 45 and eq[-1]["cum"] == round(sum(e["r"] for e in eq), 3)
    assert [e["t"] for e in eq] == sorted(e["t"] for e in eq)
    mc = rep["monte_carlo"]
    assert mc["p95_dd_r"] >= mc["p50_dd_r"] >= 0
    assert monte_carlo_drawdown([1.0, -1.0]) is None            # نمونه‌ی کم
    assert monte_carlo_drawdown([0.5] * 40)["p95_dd_r"] == 0    # بدون ضرر، افت صفر
    assert monte_carlo_drawdown([1, -1] * 20) == monte_carlo_drawdown([1, -1] * 20)  # قطعی
    assert equity_curve([]) == []
