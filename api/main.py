"""TurfCare API gateway — the read-only data layer for the dashboard frontend.

The browser cannot query TimescaleDB directly, so this service exposes
everything the dashboard needs over HTTP: sensor history, the policy log,
camera frames, an aggregated status check, and proxies to the state service.
It never writes to the pipeline, so it can be restarted or removed freely.

It also owns the DATA-SOURCE MODE: `simulated` (default — the demo simulator
feeds the pipeline) vs `live` (real hardware expected on the same MQTT
topics). Today the mode is a labeled expectation, not a filter — real sensors
publish to the same topics, so origins are indistinguishable downstream.
All future real-hardware logic (payload source tags, query filtering,
stopping the simulator) must hook in behind this /api/source contract.
"""

from __future__ import annotations

import logging
import os
import socket
from datetime import datetime, timezone
from typing import Any, Literal

import psycopg2
import psycopg2.pool
import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("api")

DB_DSN = (
    f"host={os.environ.get('POSTGRES_HOST', 'localhost')} "
    f"port={os.environ.get('POSTGRES_PORT', '5432')} "
    f"user={os.environ.get('POSTGRES_USER', 'turfcare')} "
    f"password={os.environ.get('POSTGRES_PASSWORD', '')} "
    f"dbname={os.environ.get('POSTGRES_DB', 'turfcare')}"
)
STATE_URL = os.environ.get("STATE_URL", "http://localhost:8001")
INGESTION_URL = os.environ.get("INGESTION_URL", "http://localhost:8000")
MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
FRAMES_DIR = os.environ.get("FRAMES_DIR", "/data/frames")
DEFAULT_SOURCE = os.environ.get("DATA_SOURCE", "simulated")

app = FastAPI(title="TurfCare API Gateway")

# --- DB access ---------------------------------------------------------------

_pool: psycopg2.pool.SimpleConnectionPool | None = None


def query_rows(sql: str, params: tuple = ()) -> list[tuple]:
    """Run a read-only query against TimescaleDB (lazy pooled connection)."""
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.SimpleConnectionPool(1, 4, DB_DSN)
    conn = _pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    except psycopg2.Error:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


# --- Data-source mode ----------------------------------------------------------

Source = Literal["simulated", "live"]


class SourceBody(BaseModel):
    source: Source


_source: Source = DEFAULT_SOURCE  # type: ignore[assignment]


def reset_source() -> None:
    """Restore the env-configured default (used by tests)."""
    global _source
    _source = DEFAULT_SOURCE  # type: ignore[assignment]


@app.get("/api/source")
def get_source() -> dict:
    return {"source": _source}


@app.post("/api/source")
def set_source(body: SourceBody) -> dict:
    global _source
    _source = body.source
    log.info("data source switched to %s", _source)
    return {"source": _source}


# --- Liveness ------------------------------------------------------------------


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# --- Data endpoints --------------------------------------------------------------

MAX_POINTS_PER_CHANNEL = 300


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


@app.get("/api/readings")
def readings(hours: float = Query(default=2.0, gt=0, le=168)) -> dict:
    """Sensor history for all channels, time-bucketed to <= ~300 points each."""
    bucket_seconds = max(int(hours * 3600 / MAX_POINTS_PER_CHANNEL), 10)
    try:
        rows = query_rows(
            "SELECT sensor_id,"
            "       time_bucket(make_interval(secs => %s), time) AS bucket,"
            "       avg(value) AS value"
            " FROM sensor_readings"
            " WHERE NOT anomaly AND time > now() - (%s * interval '1 hour')"
            " GROUP BY sensor_id, bucket ORDER BY bucket ASC",
            (bucket_seconds, hours),
        )
    except psycopg2.Error as exc:
        raise HTTPException(503, detail=f"database unavailable: {exc}")
    channels: dict[str, list[dict]] = {}
    for sensor_id, bucket, value in rows:
        channels.setdefault(sensor_id, []).append({"t": _iso(bucket), "v": round(float(value), 3)})
    return {"channels": channels, "bucket_seconds": bucket_seconds}


@app.get("/api/actions")
def actions(limit: int = Query(default=50, gt=0, le=500)) -> dict:
    try:
        rows = query_rows(
            "SELECT time, action, duration_seconds, reasoning, policy_type"
            " FROM policy_actions ORDER BY time DESC LIMIT %s",
            (limit,),
        )
    except psycopg2.Error as exc:
        raise HTTPException(503, detail=f"database unavailable: {exc}")
    return {
        "actions": [
            {
                "time": _iso(t),
                "action": action,
                "duration_seconds": duration,
                "reasoning": reasoning,
                "policy_type": policy_type,
            }
            for t, action, duration, reasoning, policy_type in rows
        ]
    }


@app.get("/api/frames/latest")
def latest_frame():
    try:
        rows = query_rows("SELECT time, path FROM camera_frames ORDER BY time DESC LIMIT 1")
    except psycopg2.Error as exc:
        raise HTTPException(503, detail=f"database unavailable: {exc}")
    if not rows or not os.path.exists(rows[0][1]):
        raise HTTPException(404, detail="no camera frame available")
    frame_time, path = rows[0]
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Frame-Time": _iso(frame_time)},
    )


# --- State service proxies --------------------------------------------------------


def _proxy_state(path: str) -> Any:
    try:
        resp = requests.get(f"{STATE_URL}{path}", timeout=5)
    except requests.RequestException as exc:
        raise HTTPException(503, detail=f"state service unavailable: {exc}")
    if resp.status_code != 200:
        raise HTTPException(resp.status_code, detail=resp.text)
    return resp.json()


@app.get("/api/state/current")
def state_current() -> Any:
    return _proxy_state("/state/current")


@app.get("/api/state/history")
def state_history(hours: float = Query(default=6.0, gt=0, le=168)) -> Any:
    return _proxy_state(f"/state/history?hours={hours}")


# --- Aggregated status --------------------------------------------------------------


def check_tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


@app.get("/api/status")
def status() -> dict:
    result: dict[str, Any] = {"data_source": _source}
    result["mqtt"] = {"ok": check_tcp(MQTT_HOST, MQTT_PORT)}

    try:
        rows = query_rows("SELECT max(time) FROM sensor_readings")
        last = rows[0][0] if rows and rows[0][0] is not None else None
        result["db"] = {
            "ok": True,
            "last_reading_at": _iso(last) if last else None,
            "last_reading_age_seconds": (
                round((datetime.now(timezone.utc) - last).total_seconds(), 1) if last else None
            ),
        }
    except psycopg2.Error:
        result["db"] = {"ok": False, "last_reading_at": None, "last_reading_age_seconds": None}

    try:
        resp = requests.get(f"{INGESTION_URL}/health", timeout=3)
        result["ingestion"] = {"ok": resp.status_code == 200, "detail": resp.json()}
    except requests.RequestException:
        result["ingestion"] = {"ok": False, "detail": None}

    try:
        resp = requests.get(f"{STATE_URL}/health", timeout=3)
        result["state"] = {"ok": resp.status_code == 200}
    except requests.RequestException:
        result["state"] = {"ok": False}

    return result
