from datetime import datetime, timezone

from engine.tools.signal_gate import next_market_open


def _utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_open_market_returns_none():
    assert next_market_open(_utc(2026, 12, 2, 12, 0)) is None          # چهارشنبه


def test_saturday_winter_reopens_sunday_2300_utc():
    assert next_market_open(_utc(2026, 12, 5, 13, 51)) == _utc(2026, 12, 6, 23, 0)   # EST


def test_saturday_summer_reopens_sunday_2200_utc():
    assert next_market_open(_utc(2026, 7, 4, 10, 0)) == _utc(2026, 7, 5, 22, 0)      # EDT


def test_friday_after_rollover_and_sunday_before_open():
    assert next_market_open(_utc(2026, 12, 4, 23, 0)) == _utc(2026, 12, 6, 23, 0)
    assert next_market_open(_utc(2026, 12, 6, 20, 0)) == _utc(2026, 12, 6, 23, 0)


def test_api_scan_reports_market_closed_instead_of_waiting(monkeypatch):
    from fastapi.testclient import TestClient
    import backend.main as m
    import engine.tools.signal_gate as sg

    monkeypatch.setattr(m, "ADMIN_KEY", "k")
    monkeypatch.setattr(m, "get_last_scan", lambda: {})
    monkeypatch.setattr(sg, "next_market_open", lambda now: _utc(2026, 12, 6, 23, 0))
    r = TestClient(m.app).get("/api/scan", headers={"X-Admin-Key": "k"})
    j = r.json()
    assert r.status_code == 200 and j["status"] == "market_closed"
    assert j["reopens_at"].startswith("2026-12-06T23:00")


def test_api_scan_still_waiting_when_market_open(monkeypatch):
    from fastapi.testclient import TestClient
    import backend.main as m
    import engine.tools.signal_gate as sg

    monkeypatch.setattr(m, "ADMIN_KEY", "k")
    monkeypatch.setattr(m, "get_last_scan", lambda: {})
    monkeypatch.setattr(sg, "next_market_open", lambda now: None)
    j = TestClient(m.app).get("/api/scan", headers={"X-Admin-Key": "k"}).json()
    assert j["status"] == "waiting"
