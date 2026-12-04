"""EXPIRED باید با R واقعی (mark-to-market) در آمار بیاید، نه R=0 (هم‌راستا با بک‌تست)."""
import pytest

from backend import database as db


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    return db


def _closed(db_, direction, entry, sl, tp, exit_px, pnl, status):
    sid = db_.insert_signal("EURUSD=X", "EUR/USD", direction, entry, sl, tp, 0.8, ["x"])
    db_.close_signal(sid, exit_px, pnl, status)


def test_expired_counts_with_real_r_in_summary(tmp_db):
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.1040, 40.0, "WIN")      # +2R
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.0980, -20.0, "LOSS")    # -1R
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.1010, 10.0, "EXPIRED")  # +0.5R
    s = tmp_db.get_stats_summary()
    assert s["total"] == 3 and s["expired_signals"] == 1
    assert s["expired_r"] == 0.5
    assert s["total_r"] == 1.5                     # 2 - 1 + 0.5 (قبلاً 1.0)
    assert s["profit_factor"] == 2.5               # (2+0.5)/1
    assert s["total_pips"] == 30.0


def test_expired_loss_hits_drawdown(tmp_db):
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.1040, 40.0, "WIN")      # +2R
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.0990, -10.0, "EXPIRED") # -0.5R
    s = tmp_db.get_stats_summary()
    assert s["max_drawdown_r"] == 0.5


def test_by_symbol_includes_expired_r_but_winrate_only_closed(tmp_db):
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.1040, 40.0, "WIN")
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.0980, -20.0, "LOSS")
    _closed(tmp_db, "BUY", 1.1000, 1.0980, 1.1040, 1.1010, 10.0, "EXPIRED")
    row = tmp_db.get_stats_by_symbol()[0]
    assert row["trades"] == 3 and row["win_rate"] == 0.5     # فقط WIN/LOSS
    assert row["net_r"] == 1.5 and row["avg_r"] == 0.5       # 1.5 / 3
