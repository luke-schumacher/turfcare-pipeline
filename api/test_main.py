"""Tests for the API gateway. DB/network access is monkeypatched out."""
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
