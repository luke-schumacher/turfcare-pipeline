"""TurfCare data ingestion service.

Subscribes to every `turfcare/sensor/#` MQTT topic, validates each message,
and persists it to TimescaleDB:

  * numeric channels  -> `sensor_readings` hypertable (with an `anomaly` flag
    when a value falls outside its physically plausible range)
  * camera frames     -> JPEG files on the shared volume, with the file path
    recorded in `camera_frames`

This is the boundary between the (real or simulated) hardware world and the
structured data layer the future RL agent will learn from, so validation
happens here: downstream services can trust what is in the database.

A minimal HTTP health endpoint is served on :8000/health for the compose
healthcheck and the dashboard's status sidebar.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt
import psycopg2

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ingestion")

MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
FRAMES_DIR = os.environ.get("FRAMES_DIR", "/data/frames")
HEALTH_PORT = 8000

DB_DSN = (
    f"host={os.environ.get('POSTGRES_HOST', 'localhost')} "
    f"port={os.environ.get('POSTGRES_PORT', '5432')} "
    f"user={os.environ.get('POSTGRES_USER', 'turfcare')} "
    f"password={os.environ.get('POSTGRES_PASSWORD', '')} "
    f"dbname={os.environ.get('POSTGRES_DB', 'turfcare')}"
)

# Physically plausible range per channel. A reading outside its range is still
# stored (we never silently drop data) but flagged `anomaly = TRUE` so that
# downstream consumers — and eventually the RL data pipeline — can exclude or
# inspect it. Mirrors the data-cleaning step of the VentAI feature pipeline.
PLAUSIBLE_RANGES: dict[str, tuple[float, float]] = {
    "soil_moisture": (0.0, 100.0),
    "soil_temp": (0.0, 45.0),
    "soil_ph": (3.0, 10.0),
    "ambient_temp": (-10.0, 50.0),
    "ambient_humidity": (0.0, 100.0),
    "light": (0.0, 120000.0),
}


class Stats:
    """Shared counters for the health endpoint (updated from the MQTT thread)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.messages_ingested = 0
        self.anomalies_flagged = 0
        self.mqtt_connected = False
        self.db_connected = False
        self.last_message_at: str | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "status": "ok" if (self.mqtt_connected and self.db_connected) else "degraded",
                "mqtt_connected": self.mqtt_connected,
                "db_connected": self.db_connected,
                "messages_ingested": self.messages_ingested,
                "anomalies_flagged": self.anomalies_flagged,
                "last_message_at": self.last_message_at,
            }


stats = Stats()


def connect_db_with_backoff() -> psycopg2.extensions.connection:
    """Connect to TimescaleDB, retrying with exponential backoff."""
    delay = 1.0
    while True:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            log.info("Connected to TimescaleDB")
            with stats.lock:
                stats.db_connected = True
            return conn
        except psycopg2.OperationalError as exc:
            log.warning("DB connect failed (%s); retrying in %.0f s", exc, delay)
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)


class Ingestor:
    """Validates incoming MQTT messages and writes them to the database."""

    def __init__(self) -> None:
        self.conn = connect_db_with_backoff()
        os.makedirs(FRAMES_DIR, exist_ok=True)

    def _execute(self, query: str, params: tuple) -> None:
        """Run a write, reconnecting once if the connection has gone stale."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(query, params)
        except psycopg2.OperationalError:
            log.warning("DB connection lost; reconnecting")
            with stats.lock:
                stats.db_connected = False
            self.conn = connect_db_with_backoff()
            with self.conn.cursor() as cur:
                cur.execute(query, params)

    def handle_message(self, topic: str, payload_bytes: bytes) -> None:
        try:
            payload = json.loads(payload_bytes)
        except (json.JSONDecodeError, UnicodeDecodeError):
            log.warning("Dropping non-JSON message on %s", topic)
            return

        sensor_id = payload.get("sensor_id")
        timestamp_raw = payload.get("timestamp")
        if not isinstance(sensor_id, str) or not isinstance(timestamp_raw, str):
            log.warning("Dropping message on %s: missing sensor_id/timestamp", topic)
            return
        try:
            timestamp = datetime.fromisoformat(timestamp_raw)
        except ValueError:
            log.warning("Dropping message on %s: bad timestamp %r", topic, timestamp_raw)
            return

        if sensor_id == "camera":
            self._handle_camera(timestamp, payload)
        else:
            self._handle_numeric(timestamp, sensor_id, payload)

        with stats.lock:
            stats.messages_ingested += 1
            stats.last_message_at = timestamp_raw

    def _handle_numeric(self, timestamp: datetime, sensor_id: str, payload: dict) -> None:
        value = payload.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            log.warning("Dropping %s reading: non-numeric value %r", sensor_id, value)
            return
        value = float(value)

        low, high = PLAUSIBLE_RANGES.get(sensor_id, (float("-inf"), float("inf")))
        anomaly = not (low <= value <= high)
        if anomaly:
            log.warning("Anomaly: %s=%s outside plausible range [%s, %s]",
                        sensor_id, value, low, high)
            with stats.lock:
                stats.anomalies_flagged += 1

        self._execute(
            "INSERT INTO sensor_readings (time, sensor_id, value, unit, anomaly) "
            "VALUES (%s, %s, %s, %s, %s)",
            (timestamp, sensor_id, value, payload.get("unit"), anomaly),
        )

    def _handle_camera(self, timestamp: datetime, payload: dict) -> None:
        value = payload.get("value")
        if not isinstance(value, str):
            log.warning("Dropping camera frame: value is not a base64 string")
            return
        try:
            jpeg = base64.b64decode(value, validate=True)
        except binascii.Error:
            log.warning("Dropping camera frame: invalid base64")
            return

        filename = f"frame_{timestamp.strftime('%Y%m%dT%H%M%S%f')}.jpg"
        path = os.path.join(FRAMES_DIR, filename)
        with open(path, "wb") as f:
            f.write(jpeg)

        self._execute(
            "INSERT INTO camera_frames (time, path) VALUES (%s, %s)",
            (timestamp, path),
        )


# --- Health endpoint ---------------------------------------------------------

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if self.path != "/health":
            self.send_error(404)
            return
        body = json.dumps(stats.snapshot()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass  # keep healthcheck polling out of the logs


def serve_health() -> None:
    ThreadingHTTPServer(("0.0.0.0", HEALTH_PORT), HealthHandler).serve_forever()


# --- MQTT wiring ---------------------------------------------------------------

def main() -> None:
    threading.Thread(target=serve_health, daemon=True, name="health").start()

    ingestor = Ingestor()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="turfcare-ingestion")

    def on_connect(client: mqtt.Client, userdata: object, flags: dict,
                   reason_code: object, properties: object) -> None:
        log.info("Connected to MQTT broker (%s)", reason_code)
        with stats.lock:
            stats.mqtt_connected = True
        client.subscribe("turfcare/sensor/#", qos=1)

    def on_disconnect(client: mqtt.Client, userdata: object, flags: object,
                      reason_code: object, properties: object) -> None:
        log.warning("MQTT disconnected (%s)", reason_code)
        with stats.lock:
            stats.mqtt_connected = False

    def on_message(client: mqtt.Client, userdata: object, msg: mqtt.MQTTMessage) -> None:
        ingestor.handle_message(msg.topic, msg.payload)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    delay = 1.0
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
            break
        except OSError as exc:
            log.warning("MQTT connect failed (%s); retrying in %.0f s", exc, delay)
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)

    client.loop_forever()  # paho handles reconnects internally from here on


if __name__ == "__main__":
    main()
