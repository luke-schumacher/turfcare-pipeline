"""TurfCare sensor simulator.

Stands in for the lab incubator ("demonstrator") hardware until the real
Raspberry Pi + sensor rig is available. Generates physically plausible
synthetic readings for all sensor channels and publishes them over MQTT
exactly the way the real Pi will, so every downstream service can be
developed and demoed against it unchanged.

Simulated channels (one MQTT topic each, `turfcare/sensor/<sensor_id>`):
  soil_moisture     %      decays between irrigation events, rises on irrigation
  soil_temp         °C     damped/lagged version of the ambient diurnal cycle
  soil_ph           pH     slow mean-reverting drift around 6.5
  ambient_temp      °C     24 h diurnal cycle + slow "weather" variation
  ambient_humidity  %      inversely correlated with ambient temperature
  light             lux    square-wave day/night cycle
  camera            JPEG   synthetic top-down turf image; hue shifts from green
                           toward yellow as soil moisture drops (turf stress)

The simulator also *listens* on `turfcare/actuator/irrigate`: when the policy
service commands irrigation, soil moisture rises accordingly. This closes the
sense → decide → act loop of the future MDP, with this process playing the
role of the environment dynamics. (The eventual system model is planned as a
hybrid stochastic/deterministic Petri net; the deterministic decay + discrete
irrigation events here are a deliberately simple stand-in for it.)

Reproducibility: set SEED (e.g. 42) and the noise sequence is identical
across runs — handy for demos.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np
import paho.mqtt.client as mqtt
from PIL import Image

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("simulator")

# --- Configuration (overridable via environment) ---------------------------
MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
SAMPLE_INTERVAL_SECONDS = float(os.environ.get("SAMPLE_INTERVAL_SECONDS", "60"))
SEED = int(os.environ.get("SEED", "42"))
MOISTURE_DECAY_PCT_PER_HOUR = float(os.environ.get("MOISTURE_DECAY_PCT_PER_HOUR", "6.0"))

SENSOR_TOPIC_PREFIX = "turfcare/sensor"
ACTUATOR_TOPIC = "turfcare/actuator/irrigate"

# How much soil moisture one second of irrigation adds (lab-scale guess; the
# real value will be calibrated against the demonstrator's pump).
MOISTURE_GAIN_PCT_PER_IRRIGATION_SECOND = 0.1

IMAGE_SIZE = 96  # synthetic camera frames are IMAGE_SIZE x IMAGE_SIZE RGB


@dataclass
class TurfState:
    """Internal state of the simulated turf environment.

    Only quantities with *memory* (their next value depends on their current
    value) live here; purely time-driven signals such as light and ambient
    temperature are computed directly from the clock.
    """

    soil_moisture_pct: float = 55.0
    soil_ph: float = 6.5
    # Seconds of commanded irrigation not yet absorbed into soil moisture.
    pending_irrigation_seconds: float = 0.0


class TurfSimulator:
    """Generates one reading per channel per tick and applies dynamics."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.state = TurfState()
        self._lock = threading.Lock()  # actuator messages arrive on the MQTT thread

    # -- environment dynamics ------------------------------------------------

    def step(self, now: datetime, dt_seconds: float) -> dict[str, tuple[float, str]]:
        """Advance the simulation by `dt_seconds` and return {sensor_id: (value, unit)}."""
        hour = now.hour + now.minute / 60.0 + now.second / 3600.0
        dt_hours = dt_seconds / 3600.0

        ambient_temp = self._ambient_temp(hour)
        soil_temp = self._soil_temp(ambient_temp)
        humidity = self._ambient_humidity(ambient_temp)
        light = self._light(hour)

        with self._lock:
            self._step_soil_moisture(soil_temp, dt_hours)
            self._step_soil_ph(dt_hours)
            moisture = self.state.soil_moisture_pct
            ph = self.state.soil_ph

        return {
            "soil_moisture": (round(moisture, 2), "%"),
            "soil_temp": (round(soil_temp, 2), "degC"),
            "soil_ph": (round(ph, 3), "pH"),
            "ambient_temp": (round(ambient_temp, 2), "degC"),
            "ambient_humidity": (round(humidity, 2), "%"),
            "light": (round(light, 0), "lux"),
        }

    def _ambient_temp(self, hour: float) -> float:
        """Diurnal cycle: minimum around 04:00, maximum around 16:00 (range ~18-28 °C)."""
        diurnal = 23.0 + 5.0 * math.sin(2.0 * math.pi * (hour - 10.0) / 24.0)
        return diurnal + self.rng.gauss(0.0, 0.4)

    def _soil_temp(self, ambient_temp: float) -> float:
        """Soil tracks ambient but damped toward 22 °C (thermal inertia), range ~15-30 °C."""
        damped = 22.0 + 0.6 * (ambient_temp - 22.0)
        return max(15.0, min(30.0, damped + self.rng.gauss(0.0, 0.3)))

    def _ambient_humidity(self, ambient_temp: float) -> float:
        """Relative humidity falls as temperature rises (simple inverse coupling)."""
        humidity = 100.0 - 1.8 * ambient_temp + self.rng.gauss(0.0, 2.0)
        return max(30.0, min(95.0, humidity))

    def _light(self, hour: float) -> float:
        """Square-wave grow-light schedule: ~15 klx 06:00-20:00, near darkness otherwise."""
        if 6.0 <= hour < 20.0:
            return max(0.0, 15000.0 + self.rng.gauss(0.0, 500.0))
        return max(0.0, self.rng.gauss(20.0, 10.0))

    def _step_soil_moisture(self, soil_temp: float, dt_hours: float) -> None:
        """Continuous evapotranspiration decay plus discrete irrigation gains.

        Decay accelerates slightly with soil temperature. Irrigation commanded
        by the policy service (via MQTT) is absorbed here. Clamped to the
        physically sensible 20-80 % range of the lab substrate.
        """
        temp_factor = 1.0 + 0.03 * (soil_temp - 20.0)
        decay = MOISTURE_DECAY_PCT_PER_HOUR * temp_factor * dt_hours
        gain = self.state.pending_irrigation_seconds * MOISTURE_GAIN_PCT_PER_IRRIGATION_SECOND
        self.state.pending_irrigation_seconds = 0.0
        noise = self.rng.gauss(0.0, 0.15)
        self.state.soil_moisture_pct = max(
            20.0, min(80.0, self.state.soil_moisture_pct - decay + gain + noise)
        )

    def _step_soil_ph(self, dt_hours: float) -> None:
        """Slow mean reversion toward 6.5 with small noise (pH changes over hours)."""
        ph = self.state.soil_ph
        ph += -0.05 * (ph - 6.5) * dt_hours + self.rng.gauss(0.0, 0.004)
        self.state.soil_ph = max(5.5, min(7.5, ph))

    def apply_irrigation(self, duration_seconds: float) -> None:
        """Called from the MQTT thread when the policy commands irrigation."""
        with self._lock:
            self.state.pending_irrigation_seconds += duration_seconds
        log.info("Irrigation command received: %.0f s", duration_seconds)

    # -- synthetic camera -----------------------------------------------------

    def render_frame(self) -> bytes:
        """Render a synthetic top-down turf image as JPEG bytes.

        Healthy, well-watered turf is rendered green; as soil moisture drops
        below ~45 % the red channel rises so the turf shifts toward yellow,
        mimicking visible drought stress. Per-pixel noise gives it a grassy
        texture so the stress trend is visible but not cartoonish.
        """
        with self._lock:
            moisture = self.state.soil_moisture_pct

        # stress: 0.0 (lush) .. 1.0 (fully stressed) as moisture falls 45 -> 20 %.
        stress = max(0.0, min(1.0, (45.0 - moisture) / 25.0))

        green = 140.0 + 40.0 * (1.0 - stress)
        red = 40.0 + 150.0 * stress
        blue = 30.0

        np_rng = np.random.default_rng(self.rng.getrandbits(32))
        base = np.zeros((IMAGE_SIZE, IMAGE_SIZE, 3), dtype=np.float64)
        base[:, :, 0] = red
        base[:, :, 1] = green
        base[:, :, 2] = blue
        texture = np_rng.normal(0.0, 18.0, size=(IMAGE_SIZE, IMAGE_SIZE, 1))
        frame = np.clip(base + texture, 0, 255).astype(np.uint8)

        buf = io.BytesIO()
        Image.fromarray(frame, mode="RGB").save(buf, format="JPEG", quality=85)
        return buf.getvalue()


# --- MQTT plumbing ----------------------------------------------------------

def connect_with_backoff(client: mqtt.Client) -> None:
    """Retry the initial broker connection — in compose the simulator can win
    the race against mosquitto's startup."""
    delay = 1.0
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
            return
        except OSError as exc:
            log.warning("MQTT connect to %s:%s failed (%s); retrying in %.0f s",
                        MQTT_HOST, MQTT_PORT, exc, delay)
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)


def main() -> None:
    simulator = TurfSimulator(seed=SEED)
    log.info("Starting simulator: seed=%d interval=%.0fs decay=%.1f%%/h",
             SEED, SAMPLE_INTERVAL_SECONDS, MOISTURE_DECAY_PCT_PER_HOUR)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="turfcare-simulator")

    def on_connect(client: mqtt.Client, userdata: object, flags: dict,
                   reason_code: mqtt.ReasonCode, properties: object) -> None:
        log.info("Connected to MQTT broker (%s)", reason_code)
        client.subscribe(ACTUATOR_TOPIC)

    def on_message(client: mqtt.Client, userdata: object, msg: mqtt.MQTTMessage) -> None:
        try:
            payload = json.loads(msg.payload)
            simulator.apply_irrigation(float(payload["duration_seconds"]))
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("Ignoring malformed actuator message on %s: %s", msg.topic, exc)

    client.on_connect = on_connect
    client.on_message = on_message
    connect_with_backoff(client)
    client.loop_start()  # handles reconnects and actuator messages in the background

    last_tick = time.monotonic()
    while True:
        now = datetime.now(timezone.utc)
        dt_seconds = time.monotonic() - last_tick
        last_tick = time.monotonic()

        readings = simulator.step(now, dt_seconds if dt_seconds > 0 else SAMPLE_INTERVAL_SECONDS)
        timestamp = now.isoformat()

        for sensor_id, (value, unit) in readings.items():
            payload = json.dumps({
                "timestamp": timestamp,
                "sensor_id": sensor_id,
                "unit": unit,
                "value": value,
            })
            client.publish(f"{SENSOR_TOPIC_PREFIX}/{sensor_id}", payload, qos=1)

        jpeg = simulator.render_frame()
        client.publish(
            f"{SENSOR_TOPIC_PREFIX}/camera",
            json.dumps({
                "timestamp": timestamp,
                "sensor_id": "camera",
                "unit": "image/jpeg;base64",
                "value": base64.b64encode(jpeg).decode("ascii"),
            }),
            qos=1,
        )

        log.info("Published readings: moisture=%.1f%% soil_temp=%.1f°C ph=%.2f",
                 readings["soil_moisture"][0], readings["soil_temp"][0],
                 readings["soil_ph"][0])
        time.sleep(SAMPLE_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
