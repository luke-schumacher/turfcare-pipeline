"""Tests for the API gateway. DB/network access is monkeypatched out."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

import main


client = TestClient(main.app)


def test_health():
    assert client.get("/health").status_code == 200


def test_source_defaults_to_simulated():
    main.reset_source()
    body = client.get("/api/source").json()
    assert body == {"source": "simulated"}


def test_source_can_flip_to_live_and_back():
    main.reset_source()
    assert client.post("/api/source", json={"source": "live"}).json() == {"source": "live"}
    assert client.get("/api/source").json() == {"source": "live"}
    assert client.post("/api/source", json={"source": "simulated"}).json() == {"source": "simulated"}


def test_source_rejects_unknown_value():
    main.reset_source()
    assert client.post("/api/source", json={"source": "banana"}).status_code == 422
    assert client.get("/api/source").json() == {"source": "simulated"}


T0 = datetime(2026, 6, 12, 12, 0, 0, tzinfo=timezone.utc)


def test_readings_groups_by_channel(monkeypatch):
    rows = [
        ("soil_moisture", T0, 54.7),
        ("soil_moisture", T0.replace(minute=1), 54.2),
        ("soil_temp", T0, 24.8),
    ]
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): rows)
    body = client.get("/api/readings?hours=2").json()
    assert body["bucket_seconds"] == 24
    assert [p["v"] for p in body["channels"]["soil_moisture"]] == [54.7, 54.2]
    assert body["channels"]["soil_temp"][0]["t"].startswith("2026-06-12T12:00")


def test_readings_db_down_returns_503(monkeypatch):
    def boom(sql, params=()):
        raise main.psycopg2.OperationalError("db down")
    monkeypatch.setattr(main, "query_rows", boom)
    assert client.get("/api/readings").status_code == 503


def test_actions_shape(monkeypatch):
    rows = [(T0, "irrigate_short", 120, "moisture low", "rule_based_baseline")]
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): rows)
    body = client.get("/api/actions?limit=5").json()
    assert body["actions"][0]["action"] == "irrigate_short"
    assert body["actions"][0]["duration_seconds"] == 120


def test_frames_latest_404_when_empty(monkeypatch):
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): [])
    assert client.get("/api/frames/latest").status_code == 404


def test_status_aggregates_and_degrades(monkeypatch):
    monkeypatch.setattr(main, "check_tcp", lambda host, port: True)
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): [(T0,)])

    def fake_get(url, timeout):
        raise main.requests.RequestException("down")
    monkeypatch.setattr(main.requests, "get", fake_get)

    body = client.get("/api/status").json()
    assert body["mqtt"]["ok"] is True
    assert body["db"]["ok"] is True
    assert body["db"]["last_reading_at"].startswith("2026-06-12")
    assert body["ingestion"]["ok"] is False
    assert body["state"]["ok"] is False
    assert body["data_source"] in ("simulated", "live")
