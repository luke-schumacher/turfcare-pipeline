"""TurfCare policy stub — rule-based baseline controller.

=============================================================================
RL SCAFFOLDING NOTE (read this before extending)
-----------------------------------------------------------------------------
Replace this rule-based policy with a trained Q-learning or PPO agent.
The action space A = {no_action, irrigate_short, irrigate_long,
alert_fertilize}.

This service is the "attending clinician" baseline of the TurfCare MDP — the
same role that physicians' standard care played in VentAI (Peine et al.,
npj Digital Medicine 2021): a non-learned policy whose logged decisions
(a) provide a safe default for the demonstrator, and (b) accumulate the
(state, action) trajectories a future offline-RL agent will be evaluated
against. Every decision is written to the `policy_actions` table alongside
the observed state, so the trajectory log starts on day one.

The decision function below maps a state vector s_t to an action a_t with
hand-written threshold rules. Swapping in a learned agent means replacing
`decide_action()` with a policy network forward pass — the surrounding
plumbing (observe via the state service, act via MQTT, log to TimescaleDB)
stays exactly the same.
=============================================================================

Endpoints:
  POST /action  -> recommend (and log) an action for a given state vector
  GET  /health  -> liveness

In addition, a background loop polls the state service every
POLICY_INTERVAL_SECONDS and applies the policy autonomously, publishing
irrigation commands to `turfcare/actuator/irrigate` (which the simulator —
i.e. the environment — reacts to). This closes the control loop for demos.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

import paho.mqtt.client as mqtt
import psycopg2
import requests
from fastapi import FastAPI
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("policy")

STATE_URL = os.environ.get("STATE_URL", "http://localhost:8001")
MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
POLICY_INTERVAL_SECONDS = float(os.environ.get("POLICY_INTERVAL_SECONDS", "300"))
ACTUATOR_TOPIC = "turfcare/actuator/irrigate"

DB_DSN = (
    f"host={os.environ.get('POSTGRES_HOST', 'localhost')} "
    f"port={os.environ.get('POSTGRES_PORT', '5432')} "
    f"user={os.environ.get('POSTGRES_USER', 'turfcare')} "
    f"password={os.environ.get('POSTGRES_PASSWORD', '')} "
    f"dbname={os.environ.get('POSTGRES_DB', 'turfcare')}"
)

POLICY_TYPE = "rule_based_baseline"

# Threshold rules (the entire "policy" for now).
MOISTURE_CRITICAL = 20.0   # below: long irrigation
MOISTURE_LOW = 30.0        # below: short irrigation
MOISTURE_SATURATED = 60.0  # above: never irrigate
PH_LOW, PH_HIGH = 6.0, 7.0
IRRIGATE_SHORT_SECONDS = 120
IRRIGATE_LONG_SECONDS = 300


class StateVector(BaseModel):
    """Subset of the state service's state_vector that the rules use.

    Extra fields are accepted and ignored so the policy keeps working as the
    observation space grows.
    """
    soil_moisture_pct: float | None = None
    soil_ph: float | None = None

    model_config = {"extra": "allow"}


class ActionRequest(BaseModel):
    state_vector: StateVector
    timestamp: str | None = None
    turf_health_score: float | None = None
    stress_flags: list[str] = Field(default_factory=list)


def decide_action(state: StateVector) -> dict[str, Any]:
    """Map an observed state to a recommended action (the policy π(s) -> a).

    Rules, in priority order:
      1. moisture < 20 %        -> irrigate_long  (300 s)
      2. moisture < 30 %        -> irrigate_short (120 s)
      3. moisture > 60 %        -> no_action (substrate saturated)
      4. pH outside [6.0, 7.0]  -> alert_fertilize (pH correction needed)
      5. otherwise              -> no_action
    """
    moisture = state.soil_moisture_pct
    ph = state.soil_ph

    if moisture is not None and moisture < MOISTURE_CRITICAL:
        return {
            "action": "irrigate_long",
            "duration_seconds": IRRIGATE_LONG_SECONDS,
            "reasoning": f"soil_moisture critically low ({moisture:.1f}% < {MOISTURE_CRITICAL:.0f}%)",
        }
    if moisture is not None and moisture < MOISTURE_LOW:
        return {
            "action": "irrigate_short",
            "duration_seconds": IRRIGATE_SHORT_SECONDS,
            "reasoning": f"soil_moisture below threshold ({moisture:.1f}% < {MOISTURE_LOW:.0f}%)",
        }
    if moisture is not None and moisture > MOISTURE_SATURATED:
        return {
            "action": "no_action",
            "duration_seconds": 0,
            "reasoning": f"soil_moisture sufficient ({moisture:.1f}% > {MOISTURE_SATURATED:.0f}%)",
        }
    if ph is not None and (ph < PH_LOW or ph > PH_HIGH):
        return {
            "action": "alert_fertilize",
            "duration_seconds": 0,
            "reasoning": f"soil_ph out of range ({ph:.2f} outside [{PH_LOW}, {PH_HIGH}])",
        }
    return {
        "action": "no_action",
        "duration_seconds": 0,
        "reasoning": "all monitored variables within acceptable ranges",
    }


# --- Side effects: actuator + trajectory log -----------------------------------

class Actuator:
    """Publishes irrigation commands to the MQTT actuator topic."""

    def __init__(self) -> None:
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id="turfcare-policy")
        self._connect_with_backoff()
        self.client.loop_start()

    def _connect_with_backoff(self) -> None:
        delay = 1.0
        while True:
            try:
                self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
                log.info("Connected to MQTT broker")
                return
            except OSError as exc:
                log.warning("MQTT connect failed (%s); retrying in %.0f s", exc, delay)
                time.sleep(delay)
                delay = min(delay * 2.0, 30.0)

    def irrigate(self, duration_seconds: int) -> None:
        payload = json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": duration_seconds,
            "source": POLICY_TYPE,
        })
        self.client.publish(ACTUATOR_TOPIC, payload, qos=1)
        log.info("Published irrigation command: %d s", duration_seconds)


def connect_db_with_backoff() -> psycopg2.extensions.connection:
    delay = 1.0
    while True:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            log.info("Connected to TimescaleDB")
            return conn
        except psycopg2.OperationalError as exc:
            log.warning("DB connect failed (%s); retrying in %.0f s", exc, delay)
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)


class ActionLogger:
    """Appends every decision to `policy_actions` — the action half of the
    (s, a) trajectory log."""

    def __init__(self) -> None:
        self.conn = connect_db_with_backoff()
        self._lock = threading.Lock()  # shared by API requests and the control loop

    def record(self, decision: dict[str, Any], state: dict[str, Any]) -> None:
        query = (
            "INSERT INTO policy_actions "
            "(time, action, duration_seconds, reasoning, policy_type, state) "
            "VALUES (%s, %s, %s, %s, %s, %s)"
        )
        params = (
            datetime.now(timezone.utc),
            decision["action"],
            decision["duration_seconds"],
            decision["reasoning"],
            POLICY_TYPE,
            json.dumps(state),
        )
        with self._lock:
            try:
                with self.conn.cursor() as cur:
                    cur.execute(query, params)
            except psycopg2.OperationalError:
                log.warning("DB connection lost; reconnecting")
                self.conn = connect_db_with_backoff()
                with self.conn.cursor() as cur:
                    cur.execute(query, params)


actuator = Actuator()
action_logger = ActionLogger()

app = FastAPI(title="TurfCare Policy Service",
              description="Rule-based baseline policy (future RL agent slot).")


def apply_policy(request: ActionRequest) -> dict[str, Any]:
    """Decide, actuate, and log — the full π(s) -> a step with side effects."""
    decision = decide_action(request.state_vector)
    if decision["action"].startswith("irrigate"):
        actuator.irrigate(decision["duration_seconds"])
    action_logger.record(decision, request.model_dump())
    log.info("Action: %s (%s)", decision["action"], decision["reasoning"])
    return {**decision, "policy_type": POLICY_TYPE}


@app.post("/action")
def action(request: ActionRequest) -> dict[str, Any]:
    """Recommend an action for the supplied state vector (and execute/log it)."""
    return apply_policy(request)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "policy_type": POLICY_TYPE,
            "control_loop_interval_seconds": POLICY_INTERVAL_SECONDS}


# --- Autonomous control loop ----------------------------------------------------

def control_loop() -> None:
    """Observe -> decide -> act on a fixed interval.

    A future RL deployment keeps this exact loop and only swaps the decision
    function. Failures (state service not up yet, no data) are logged and
    retried on the next tick rather than crashing the service.
    """
    log.info("Control loop started (every %.0f s)", POLICY_INTERVAL_SECONDS)
    while True:
        time.sleep(POLICY_INTERVAL_SECONDS)
        try:
            response = requests.get(f"{STATE_URL}/state/current", timeout=10)
            if response.status_code != 200:
                log.info("State service not ready (HTTP %d); skipping tick",
                         response.status_code)
                continue
            apply_policy(ActionRequest(**response.json()))
        except requests.RequestException as exc:
            log.warning("Could not reach state service: %s", exc)
        except Exception:
            log.exception("Control loop tick failed")


threading.Thread(target=control_loop, daemon=True, name="control-loop").start()
