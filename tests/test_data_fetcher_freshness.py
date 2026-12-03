import pandas as pd

from backend import data_fetcher


def _bars(last_open: str, count: int = 200):
    end = pd.Timestamp(last_open)
    times = pd.date_range(end=end, periods=count, freq="15min")
    return [
        {"time": t.isoformat(), "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1005, "volume": 100.0}
        for t in times
    ]


def test_fetch_topdown_rejects_stale_m15_cache(monkeypatch):
    now = pd.Timestamp("2026-11-16T12:00:00Z")

    def fake_fetch(_symbol, timeframe):
        if timeframe == "15m":
            return _bars("2026-11-16T10:30:00Z")
        return _bars("2026-11-16T11:45:00Z")

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" in result
    assert "کهنه" in result["error"]


def test_fetch_topdown_accepts_fresh_m15_cache(monkeypatch):
    now = pd.Timestamp("2026-11-16T12:00:00Z")

    def fake_fetch(_symbol, timeframe):
        if timeframe == "15m":
            return _bars("2026-11-16T11:45:00Z")
        return _bars("2026-11-16T11:45:00Z")

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" not in result
    assert set(result) == {"1wk", "1d", "4h", "1h", "15m"}

def test_fetch_topdown_rejects_invalid_m15_timestamp(monkeypatch):
    now = pd.Timestamp("2026-11-16T12:00:00Z")

    def fake_fetch(_symbol, timeframe):
        bars = _bars("2026-11-16T11:45:00Z")
        if timeframe == "15m":
            bars[-1]["time"] = "not-a-timestamp"
        return bars

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" in result
    assert "نامعتبر" in result["error"]

def test_fetch_topdown_rejects_nat_m15_timestamp(monkeypatch):
    now = pd.Timestamp("2026-11-16T12:00:00Z")

    def fake_fetch(_symbol, timeframe):
        bars = _bars("2026-11-16T11:45:00Z")
        if timeframe == "15m":
            bars[-1]["time"] = "NaT"
        return bars

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" in result
    assert "نامعتبر" in result["error"]

def test_fx_market_elapsed_minutes_excludes_weekend_and_reopens_sunday():
    start = pd.Timestamp("2026-11-20T21:45:00Z")  # Friday 16:45 New York
    before_open = pd.Timestamp("2026-11-22T21:50:00Z")  # Sunday 16:50 New York
    after_open = pd.Timestamp("2026-11-22T22:30:00Z")  # Sunday 17:30 New York

    assert data_fetcher.fx_market_elapsed_minutes(start, before_open) == 15
    assert data_fetcher.fx_market_elapsed_minutes(start, after_open) == 45


def test_fx_market_elapsed_minutes_handles_new_york_dst_transition():
    start = pd.Timestamp("2026-03-06T21:45:00Z")  # Friday 16:45 EST
    end = pd.Timestamp("2026-03-08T21:30:00Z")    # Sunday 17:30 EDT

    assert data_fetcher.fx_market_elapsed_minutes(start, end) == 45


def test_fetch_topdown_accepts_friday_cache_before_sunday_fx_open(monkeypatch):
    now = pd.Timestamp("2026-11-22T21:50:00Z")

    def fake_fetch(_symbol, timeframe):
        return _bars("2026-11-20T21:30:00Z")

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" not in result


def test_fetch_topdown_rejects_friday_cache_after_monday_market_reopen(monkeypatch):
    now = pd.Timestamp("2026-11-23T13:00:00Z")

    def fake_fetch(_symbol, timeframe):
        return _bars("2026-11-20T21:30:00Z")

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" in result
    assert "زمان فعال بازار FX" in result["error"]


def test_fetch_topdown_rejects_unclosed_m15_bar(monkeypatch):
    now = pd.Timestamp("2026-11-16T11:55:00Z")

    def fake_fetch(_symbol, timeframe):
        return _bars("2026-11-16T11:45:00Z")

    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", fake_fetch)
    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)

    assert "error" in result
    assert "هنوز بسته نشده" in result["error"]
