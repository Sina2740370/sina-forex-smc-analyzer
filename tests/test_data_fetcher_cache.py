import time

import pytest

from backend import data_fetcher


def _cached_record():
    return [{
        "time": "2026-11-16T10:00:00+00:00",
        "open": 1.0,
        "high": 1.1,
        "low": 0.9,
        "close": 1.05,
        "volume": 1.0,
    }]


def _raise_download(*args, **kwargs):
    raise RuntimeError("provider unavailable")


def test_fetch_ohlcv_rejects_expired_cache_after_provider_error(monkeypatch):
    key = data_fetcher._cache_key("EURUSD=X", "15m")
    ttl = data_fetcher.CACHE_TTL.get("15m", 15)
    monkeypatch.setitem(data_fetcher._cache, key, {
        "data": _cached_record(),
        "ts": time.time() - (ttl * 60) - 1,
    })
    monkeypatch.setattr(data_fetcher.yf, "download", _raise_download)

    assert data_fetcher.fetch_ohlcv("EURUSD=X", "15m") == []


def test_fetch_ohlcv_uses_cache_only_within_ttl_after_provider_error(monkeypatch):
    key = data_fetcher._cache_key("EURUSD=X", "15m")
    monkeypatch.setitem(data_fetcher._cache, key, {
        "data": _cached_record(),
        "ts": time.time(),
    })
    monkeypatch.setattr(data_fetcher.yf, "download", _raise_download)

    assert data_fetcher.fetch_ohlcv("EURUSD=X", "15m") == _cached_record()


def test_fetch_ohlcv_does_not_use_cache_when_disabled(monkeypatch):
    key = data_fetcher._cache_key("EURUSD=X", "15m")
    monkeypatch.setitem(data_fetcher._cache, key, {
        "data": _cached_record(),
        "ts": time.time(),
    })
    monkeypatch.setattr(data_fetcher.yf, "download", _raise_download)

    assert data_fetcher.fetch_ohlcv("EURUSD=X", "15m", use_cache=False) == []


def test_cache_timestamp_in_future_is_invalid(monkeypatch):
    key = data_fetcher._cache_key("EURUSD=X", "15m")
    monkeypatch.setitem(data_fetcher._cache, key, {
        "data": _cached_record(),
        "ts": time.time() + 60,
    })

    assert not data_fetcher._is_cache_valid(key, 15)


def _topdown_records(overrides=None):
    records = {
        "1wk": [{"time": "2026-11-13T00:00:00+00:00"}],
        "1d": [{"time": "2026-11-14T00:00:00+00:00"}],
        "4h": [{"time": "2026-11-16T00:00:00+00:00"}],
        "1h": [{"time": "2026-11-16T08:00:00+00:00"}],
        "15m": [{"time": "2026-11-16T09:45:00+00:00"}],
    }
    records.update(overrides or {})
    return records


def test_fetch_topdown_rejects_future_timestamp_on_any_timeframe(monkeypatch):
    records = _topdown_records({
        "1h": [{"time": "2026-11-16T10:16:00+00:00"}],
    })
    monkeypatch.setattr(data_fetcher, "MIN_CANDLES", 1)
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda symbol, tf: records[tf])

    result = data_fetcher.fetch_topdown(
        "EURUSD=X", now="2026-11-16T10:15:00+00:00"
    )
    assert "error" in result
    assert "1h" in result["error"] and "آینده" in result["error"]


def test_fetch_topdown_rejects_unclosed_m15_candle(monkeypatch):
    records = _topdown_records({"15m": [{"time": "2026-11-16T10:00:00+00:00"}]})
    monkeypatch.setattr(data_fetcher, "MIN_CANDLES", 1)
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda symbol, tf: records[tf])

    result = data_fetcher.fetch_topdown(
        "EURUSD=X", now="2026-11-16T10:10:00+00:00"
    )
    assert "error" in result
    assert "بسته نشده" in result["error"]


def _fresh_topdown_records(now):
    import pandas as pd

    return {
        "1wk": [{"time": (now - pd.Timedelta(days=8)).isoformat()}],
        "1d": [{"time": (now - pd.Timedelta(days=2)).isoformat()}],
        "4h": [{"time": (now - pd.Timedelta(hours=8)).isoformat()}],
        "1h": [{"time": (now - pd.Timedelta(hours=2)).isoformat()}],
        "15m": [{"time": (now - pd.Timedelta(minutes=30)).isoformat()}],
    }


@pytest.mark.parametrize(
    ("timeframe", "age"),
    [
        ("15m", "90m"),
        ("1h", "5h"),
        ("4h", "17h"),
        ("1d", "5d"),
        ("1wk", "11d"),
    ],
)
def test_fetch_topdown_rejects_stale_data_on_every_timeframe(monkeypatch, timeframe, age):
    import pandas as pd

    now = pd.Timestamp("2026-11-16T10:15:00+00:00")
    stale_open = now - pd.Timedelta(age)
    records = _fresh_topdown_records(now)
    records[timeframe] = [{"time": stale_open.isoformat()}]
    monkeypatch.setattr(data_fetcher, "MIN_CANDLES", 1)
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda symbol, tf: records[tf])

    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)
    assert "error" in result
    assert timeframe in result["error"] and "کهنه" in result["error"]


@pytest.mark.parametrize("timeframe", ["1h", "4h", "1d", "1wk"])
def test_fetch_topdown_rejects_forming_higher_timeframe_candle(monkeypatch, timeframe):
    import pandas as pd

    now = pd.Timestamp("2026-11-16T10:15:00+00:00")
    records = _fresh_topdown_records(now)
    records[timeframe] = [{"time": (now - pd.Timedelta(minutes=30)).isoformat()}]
    monkeypatch.setattr(data_fetcher, "MIN_CANDLES", 1)
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda symbol, tf: records[tf])

    result = data_fetcher.fetch_topdown("EURUSD=X", now=now)
    assert "error" in result
    assert timeframe in result["error"] and "بسته نشده" in result["error"]
