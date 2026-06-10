"""TurfCare state vector service — the MDP observation layer.

=============================================================================
MDP SCAFFOLDING NOTE (read this before extending)
-----------------------------------------------------------------------------
This endpoint is the observation space (S) in the MDP formulation. Each call
to GET /state/current materializes one state s_t: an aggregated snapshot of
the multivariate sensor time series, directly analogous to the 44-feature
"data fingerprint" that VentAI (Peine et al., npj Digital Medicine 2021)
extracted from ICU vitals in 4-hour time steps. Here the features are the
~8 turf sensor channels plus derived trend features.

The reward function R(s, a) and the action space A (irrigation on/off,
fertilizer dose) will be implemented in the RL module (future work). The
rule-based stand-in for the policy lives in the `policy/` service; the
`turf_health_score` computed below is a hand-crafted heuristic that a future
reward function will likely build on, but it is NOT the reward yet.
=============================================================================

Endpoints:
  GET /state/current        -> latest state vector + health score + stress flags
  GET /state/history?hours=N -> 5-minute-bucketed state vector time series
  GET /health               -> liveness/DB connectivity
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

import psycopg2
import psycopg2.pool
from fastapi import FastAPI, HTTPException, Query

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("state")

DB_DSN = (
    f"host={os.environ.get('POSTGRES_HOST', 'localhost')} "
    f"port={os.environ.get('POSTGRES_PORT', '5432')} "
    f"user={os.environ.get('POSTGRES_USER', 'turfcare')} "
    f"password={os.environ.get('POSTGRES_PASSWORD', '')} "
    f"dbname={os.environ.get('POSTGRES_DB', 'turfcare')}"
)

# Maps raw sensor_id (as published on MQTT / stored in DB) to the feature name
# used in the state vector. Adding a sensor channel = adding one line here.
SENSOR_TO_FEATURE: dict[str, str] = {
    "soil_moisture": "soil_moisture_pct",
    "soil_temp": "soil_temp_c",
    "soil_ph": "soil_ph",
    "ambient_temp": "ambient_temp_c",
    "ambient_humidity": "ambient_humidity_pct",
    "light": "light_lux",
}

# Heuristic turf-health weights and optima (agronomy rules of thumb; to be
# calibrated against real demonstrator data and, eventually, replaced or
# complemented by a learned reward model).
OPTIMAL_PH = 6.5
OPTIMAL_TEMP_RANGE = (18.0, 26.0)
SCORE_WEIGHTS = {"moisture": 0.5, "ph": 0.25, "temp": 0.25}

app = FastAPI(title="TurfCare State Vector Service",
              description="Observation space (S) of the TurfCare MDP.")

_pool: psycopg2.pool.SimpleConnectionPool | None = None


def get_pool() -> psycopg2.pool.SimpleConnectionPool:
    """Create the connection pool lazily, retrying with exponential backoff."""
    global _pool
    if _pool is None:
        delay = 1.0
        while True:
            try:
                _pool = psycopg2.pool.SimpleConnectionPool(1, 5, DB_DSN)
                log.info("Connected to TimescaleDB")
                break
            except psycopg2.OperationalError as exc:
                log.warning("DB connect failed (%s); retrying in %.0f s", exc, delay)
                time.sleep(delay)
                delay = min(delay * 2.0, 30.0)
    return _pool


@contextmanager
def db_cursor() -> Iterator[psycopg2.extensions.cursor]:
    pool = get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    finally:
        pool.putconn(conn)


# --- Feature engineering ------------------------------------------------------

def compute_turf_health_score(features: dict[str, float | None]) -> float:
    """Weighted heuristic turf health in [0, 1]. Higher is healthier.

    Components (see SCORE_WEIGHTS — soil moisture dominates by design):
      moisture: 1.0 inside the 45-70 % comfort band, falling linearly to 0.0
                at 20 % (wilting) and 85 % (waterlogged)
      ph:       1.0 at 6.5, falling linearly to 0.0 at +/-1.5 pH units
      temp:     1.0 inside the 18-26 degC optimum, falling linearly to 0.0
                at 8 degC below / above the band edges

    Missing features contribute 0 to their component, so a cold-started
    system reports a low score rather than crashing.
    """
    moisture = features.get("soil_moisture_pct")
    if moisture is None:
        moisture_score = 0.0
    elif moisture < 45.0:
        moisture_score = max(0.0, (moisture - 20.0) / 25.0)
    elif moisture <= 70.0:
        moisture_score = 1.0
    else:
        moisture_score = max(0.0, (85.0 - moisture) / 15.0)

    ph = features.get("soil_ph")
    ph_score = 0.0 if ph is None else max(0.0, 1.0 - abs(ph - OPTIMAL_PH) / 1.5)

    temp = features.get("soil_temp_c")
    low, high = OPTIMAL_TEMP_RANGE
    if temp is None:
        temp_score = 0.0
    elif low <= temp <= high:
        temp_score = 1.0
    elif temp < low:
        temp_score = max(0.0, 1.0 - (low - temp) / 8.0)
    else:
        temp_score = max(0.0, 1.0 - (temp - high) / 8.0)

    score = (SCORE_WEIGHTS["moisture"] * moisture_score
             + SCORE_WEIGHTS["ph"] * ph_score
             + SCORE_WEIGHTS["temp"] * temp_score)
    return round(score, 3)


def compute_stress_flags(features: dict[str, float | None]) -> list[str]:
    """Rule-triggered stress conditions. Each flag is a human-readable token
    the dashboard renders as a badge and the policy stub can key off."""
    flags: list[str] = []
    moisture = features.get("soil_moisture_pct")
    if moisture is not None and moisture < 30.0:
        flags.append("moisture_below_30")
    trend_1h = features.get("moisture_trend_1h")
    if trend_1h is not None and trend_1h < -2.0:
        flags.append("moisture_declining")
    temp = features.get("soil_temp_c")
    if temp is not None and temp > 28.0:
        flags.append("temp_above_28")
    ph = features.get("soil_ph")
    if ph is not None and (ph < 6.0 or ph > 7.0):
        flags.append("ph_out_of_range")
    humidity = features.get("ambient_humidity_pct")
    if humidity is not None and humidity < 35.0:
        flags.append("humidity_low")
    return flags


def moisture_trend(cur: psycopg2.extensions.cursor, hours: float) -> float | None:
    """Soil-moisture change rate over the past `hours`, in %-points per hour.

    Compares the latest reading against the last reading at or before
    now - `hours`. If history is shorter than that, the earliest available
    reading is used and the rate is scaled by the actual time span. Returns
    None when the span is under 5 minutes (too short for a meaningful rate).
    """
    cur.execute(
        "SELECT time, value FROM sensor_readings "
        "WHERE sensor_id = 'soil_moisture' AND NOT anomaly "
        "ORDER BY time DESC LIMIT 1"
    )
    latest = cur.fetchone()
    if latest is None:
        return None
    latest_time, latest_value = latest

    cur.execute(
        "SELECT time, value FROM sensor_readings "
        "WHERE sensor_id = 'soil_moisture' AND NOT anomaly "
        "  AND time <= %s - (%s * interval '1 hour') "
        "ORDER BY time DESC LIMIT 1",
        (latest_time, hours),
    )
    past = cur.fetchone()
    if past is None:
        cur.execute(
            "SELECT time, value FROM sensor_readings "
            "WHERE sensor_id = 'soil_moisture' AND NOT anomaly "
            "ORDER BY time ASC LIMIT 1"
        )
        past = cur.fetchone()

    past_time, past_value = past
    span_hours = (latest_time - past_time).total_seconds() / 3600.0
    if span_hours < 5.0 / 60.0:
        return None
    return round((latest_value - past_value) / span_hours, 2)


def build_state(features: dict[str, float | None], timestamp: str) -> dict:
    """Assemble the full state document returned by the API."""
    return {
        "timestamp": timestamp,
        "state_vector": features,
        "turf_health_score": compute_turf_health_score(features),
        "stress_flags": compute_stress_flags(features),
    }


# --- Endpoints -----------------------------------------------------------------

@app.get("/state/current")
def state_current() -> dict:
    """The current observation s_t for the (future) RL agent."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (sensor_id) sensor_id, time, value "
            "FROM sensor_readings WHERE NOT anomaly "
            "ORDER BY sensor_id, time DESC"
        )
        rows = cur.fetchall()
        if not rows:
            raise HTTPException(status_code=503,
                                detail="No sensor data yet — is the simulator running?")

        features: dict[str, float | None] = {f: None for f in SENSOR_TO_FEATURE.values()}
        latest_time = None
        for sensor_id, ts, value in rows:
            feature = SENSOR_TO_FEATURE.get(sensor_id)
            if feature is not None:
                features[feature] = round(value, 3)
            if latest_time is None or ts > latest_time:
                latest_time = ts

        features["moisture_trend_1h"] = moisture_trend(cur, 1.0)
        features["moisture_trend_6h"] = moisture_trend(cur, 6.0)

    return build_state(features, latest_time.astimezone(timezone.utc).isoformat())


@app.get("/state/history")
def state_history(hours: float = Query(default=24.0, gt=0.0, le=24.0 * 14)) -> dict:
    """State vector time series for the last N hours, in 5-minute buckets.

    This is the trajectory view: a list of consecutive observations s_t,
    which together with the `policy_actions` log forms the (s, a) pairs
    needed for offline RL later.
    """
    with db_cursor() as cur:
        cur.execute(
            "SELECT time_bucket('5 minutes', time) AS bucket, sensor_id, AVG(value) "
            "FROM sensor_readings "
            "WHERE NOT anomaly AND time > now() - (%s * interval '1 hour') "
            "GROUP BY bucket, sensor_id ORDER BY bucket ASC",
            (hours,),
        )
        rows = cur.fetchall()

    buckets: dict[datetime, dict[str, float | None]] = {}
    for bucket, sensor_id, avg_value in rows:
        feature = SENSOR_TO_FEATURE.get(sensor_id)
        if feature is None:
            continue
        buckets.setdefault(bucket, {f: None for f in SENSOR_TO_FEATURE.values()})
        buckets[bucket][feature] = round(avg_value, 3)

    history = [
        build_state(features, bucket.astimezone(timezone.utc).isoformat())
        for bucket, features in sorted(buckets.items())
    ]
    return {"hours": hours, "count": len(history), "states": history}


@app.get("/health")
def health() -> dict:
    try:
        with db_cursor() as cur:
            cur.execute("SELECT 1")
        return {"status": "ok", "db_connected": True}
    except psycopg2.Error:
        return {"status": "degraded", "db_connected": False}
