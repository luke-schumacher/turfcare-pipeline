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
