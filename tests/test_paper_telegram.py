from backend.paper_report import build_report
from backend.telegram_bot import HELP, dispatch, paper_text
from engine.tools.tgparse import parse

PIPS = {"EURUSD=X": 0.0001, "GC=F": 0.1}


def _row(status, pnl, sym="EURUSD=X", entry=1.1, sl=1.098, day=1):
    return {"symbol": sym, "status": status, "entry": entry, "sl": sl, "pnl_pips": pnl,
            "created_at": f"2026-11-{day:02d}T08:00:00+00:00",
            "closed_at": f"2026-11-{day:02d}T12:00:00+00:00"}


def test_parse_paper_command():
    assert parse("/paper").cmd == "paper"
    assert parse("/paper@MyBot").cmd == "paper"
    assert "/paper" in HELP


def test_single_trade_report_is_json_safe():
    import json
    rep = build_report([_row("WIN", 40.0)], PIPS, baseline_er=0.25)
    json.dumps(rep, allow_nan=False)            # قبلاً با inf خطا می‌داد
    assert rep["overall"]["expectancy_ci95"] == [None, None]


def test_paper_text_empty_and_small_sample():
    empty = paper_text(build_report([], PIPS, baseline_er=0.25))
    assert "هنوز سیگنالی بسته نشده" in empty
    rows = [_row("WIN", 40.0, day=1), _row("LOSS", -20.0, sym="GC=F", entry=2000.0, sl=1995.0, day=2)]
    txt = paper_text(build_report(rows, PIPS, baseline_er=0.25))
    assert "XAUUSD" in txt and "EURUSD" in txt and "نمونه کم" in txt
    assert "داده کافی نیست" in txt


def test_dispatch_paper_uses_report(monkeypatch):
    import backend.paper_report as pr
    monkeypatch.setattr(pr, "get_paper_report",
                        lambda: build_report([_row("WIN", 40.0)], PIPS, baseline_er=0.25))
    out = dispatch("/paper")
    assert "دمو سیگنال‌ها" in out and "EURUSD" in out
