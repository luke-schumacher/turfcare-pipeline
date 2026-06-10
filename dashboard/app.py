"""TurfCare dashboard — Streamlit front end for the lab pipeline.

Four pages (sidebar navigation):
  1. Live Sensor Feed  — auto-refreshing charts for all channels + camera frame
  2. Turf Health State — current state vector, health score gauge, stress flags
  3. Policy Log        — recent actions recommended by the policy service
  4. About             — architecture and MDP formulation reference

The dashboard is a pure consumer: it reads sensor data from TimescaleDB,
state vectors from the state service, and camera frames from the shared
volume. It never writes anything, so it can be restarted or removed without
affecting the pipeline.
"""

from __future__ import annotations

import os
import socket
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import psycopg2
import requests
import streamlit as st

# --- Configuration ----------------------------------------------------------
STATE_URL = os.environ.get("STATE_URL", "http://localhost:8001")
POLICY_URL = os.environ.get("POLICY_URL", "http://localhost:8002")
INGESTION_URL = os.environ.get("INGESTION_URL", "http://localhost:8000")
MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
FRAMES_DIR = os.environ.get("FRAMES_DIR", "/data/frames")

DB_DSN = (
    f"host={os.environ.get('POSTGRES_HOST', 'localhost')} "
    f"port={os.environ.get('POSTGRES_PORT', '5432')} "
    f"user={os.environ.get('POSTGRES_USER', 'turfcare')} "
    f"password={os.environ.get('POSTGRES_PASSWORD', '')} "
    f"dbname={os.environ.get('POSTGRES_DB', 'turfcare')}"
)

# (sensor_id, display label, unit, line color) for the live feed charts.
SENSOR_CHANNELS: list[tuple[str, str, str, str]] = [
    ("soil_moisture", "Soil Moisture", "%", "#1f77b4"),
    ("soil_temp", "Soil Temperature", "°C", "#d62728"),
    ("soil_ph", "Soil pH", "pH", "#9467bd"),
    ("ambient_temp", "Ambient Temperature", "°C", "#ff7f0e"),
    ("ambient_humidity", "Ambient Humidity", "%", "#2ca02c"),
    ("light", "Light Intensity", "lux", "#bcbd22"),
]

FLAG_DESCRIPTIONS = {
    "moisture_below_30": ("🔴", "Soil moisture below 30 %"),
    "moisture_declining": ("🟠", "Soil moisture declining"),
    "temp_above_28": ("🔴", "Soil temperature above 28 °C"),
    "ph_out_of_range": ("🟠", "Soil pH outside 6.0–7.0"),
    "humidity_low": ("🟡", "Ambient humidity low"),
}

st.set_page_config(page_title="TurfCare Lab Pipeline", page_icon="🌱", layout="wide")


# --- Data access -------------------------------------------------------------

@st.cache_resource
def db_connection() -> psycopg2.extensions.connection:
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    return conn


def query_df(query: str, params: tuple = ()) -> pd.DataFrame:
    """Run a read-only query, reconnecting once if the cached connection died."""
    try:
        conn = db_connection()
        if conn.closed:
            raise psycopg2.OperationalError("connection closed")
        return pd.read_sql_query(query, conn, params=params)
    except psycopg2.OperationalError:
        db_connection.clear()
        return pd.read_sql_query(query, db_connection(), params=params)


def fetch_recent_readings(hours: float = 2.0) -> pd.DataFrame:
    return query_df(
        "SELECT time, sensor_id, value FROM sensor_readings "
        "WHERE NOT anomaly AND time > now() - (%s * interval '1 hour') "
        "ORDER BY time ASC",
        (hours,),
    )


def fetch_latest_frame() -> tuple[datetime, str] | None:
    df = query_df("SELECT time, path FROM camera_frames ORDER BY time DESC LIMIT 1")
    if df.empty:
        return None
    return df.iloc[0]["time"], df.iloc[0]["path"]


def fetch_policy_log(limit: int = 50) -> pd.DataFrame:
    return query_df(
        "SELECT time, action, duration_seconds, reasoning, policy_type "
        "FROM policy_actions ORDER BY time DESC LIMIT %s",
        (limit,),
    )


def fetch_current_state() -> dict | None:
    try:
        response = requests.get(f"{STATE_URL}/state/current", timeout=5)
        return response.json() if response.status_code == 200 else None
    except requests.RequestException:
        return None


# --- Sidebar: navigation + system status --------------------------------------

def check_tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def render_sidebar() -> str:
    st.sidebar.title("🌱 TurfCare")
    page = st.sidebar.radio(
        "Page",
        ["Live Sensor Feed", "Turf Health State", "Policy Log", "About / Architecture"],
        label_visibility="collapsed",
    )

    st.sidebar.divider()
    st.sidebar.subheader("System status")

    mqtt_ok = check_tcp(MQTT_HOST, MQTT_PORT)
    st.sidebar.markdown(f"{'🟢' if mqtt_ok else '🔴'} MQTT broker")

    try:
        last = query_df("SELECT max(time) AS last FROM sensor_readings").iloc[0]["last"]
        db_ok = True
    except Exception:
        last, db_ok = None, False
    st.sidebar.markdown(f"{'🟢' if db_ok else '🔴'} TimescaleDB")

    if last is not None and not pd.isna(last):
        age = (datetime.now(timezone.utc) - last).total_seconds()
        st.sidebar.markdown(f"🕒 Last reading: {last:%H:%M:%S} UTC ({age:.0f} s ago)")
    else:
        st.sidebar.markdown("🕒 Last reading: no data yet")

    return page


# --- Page 1: Live Sensor Feed ----------------------------------------------------

def sensor_chart(df: pd.DataFrame, sensor_id: str, label: str, unit: str, color: str) -> go.Figure:
    channel = df[df["sensor_id"] == sensor_id]
    fig = go.Figure(
        go.Scatter(x=channel["time"], y=channel["value"], mode="lines",
                   line=dict(color=color, width=2), name=label)
    )
    fig.update_layout(
        title=f"{label} ({unit})",
        height=260,
        margin=dict(l=40, r=20, t=40, b=30),
        showlegend=False,
        xaxis_title=None,
        yaxis_title=unit,
    )
    return fig


@st.fragment(run_every=30)
def page_live_feed() -> None:
    st.header("Live Sensor Feed")
    st.caption("Last 2 hours · refreshes every 30 s")

    df = fetch_recent_readings(hours=2.0)
    if df.empty:
        st.info("No sensor data yet — the simulator publishes its first readings "
                "within one sample interval of starting.")
        return

    charts_col, camera_col = st.columns([3, 1])

    with charts_col:
        left, right = st.columns(2)
        for i, (sensor_id, label, unit, color) in enumerate(SENSOR_CHANNELS):
            target = left if i % 2 == 0 else right
            with target:
                st.plotly_chart(sensor_chart(df, sensor_id, label, unit, color),
                                use_container_width=True)

    with camera_col:
        st.subheader("Camera")
        frame = fetch_latest_frame()
        if frame is None:
            st.info("No frames yet")
        else:
            frame_time, path = frame
            if os.path.exists(path):
                st.image(path, caption=f"{frame_time:%H:%M:%S} UTC",
                         use_container_width=True)
                st.caption("Synthetic turf image — shifts from green toward "
                           "yellow as simulated soil moisture drops.")
            else:
                st.warning(f"Frame file missing: {path}")


# --- Page 2: Turf Health State ------------------------------------------------------

def trend_arrow(trend: float | None) -> str:
    if trend is None:
        return "—"
    if trend < -0.5:
        return f"↘ {trend:+.1f} %/h"
    if trend > 0.5:
        return f"↗ {trend:+.1f} %/h"
    return f"→ {trend:+.1f} %/h"


@st.fragment(run_every=30)
def page_turf_health() -> None:
    st.header("Turf Health State")
    st.caption("The observation s_t a future RL agent will see · refreshes every 30 s")

    state = fetch_current_state()
    if state is None:
        st.warning("State service unavailable or no data yet.")
        return

    vector = state["state_vector"]
    score = state["turf_health_score"]

    gauge_col, info_col = st.columns([1, 2])

    with gauge_col:
        gauge = go.Figure(go.Indicator(
            mode="gauge+number",
            value=score,
            number=dict(valueformat=".2f"),
            title=dict(text="Turf Health Score"),
            gauge=dict(
                axis=dict(range=[0.0, 1.0]),
                bar=dict(color="#2ca02c" if score >= 0.6 else
                         "#ff7f0e" if score >= 0.35 else "#d62728"),
                steps=[
                    dict(range=[0.0, 0.35], color="#fde2e2"),
                    dict(range=[0.35, 0.6], color="#fff3d6"),
                    dict(range=[0.6, 1.0], color="#e3f5e3"),
                ],
            ),
        ))
        gauge.update_layout(height=320, margin=dict(l=30, r=30, t=60, b=10))
        st.plotly_chart(gauge, use_container_width=True)

    with info_col:
        st.subheader("Stress flags")
        flags = state["stress_flags"]
        if flags:
            for flag in flags:
                icon, description = FLAG_DESCRIPTIONS.get(flag, ("⚠️", flag))
                st.markdown(f"{icon} **`{flag}`** — {description}")
        else:
            st.markdown("🟢 No stress conditions triggered")

        st.subheader("Moisture trends")
        col_1h, col_6h = st.columns(2)
        col_1h.metric("Trend (1 h)", trend_arrow(vector.get("moisture_trend_1h")))
        col_6h.metric("Trend (6 h)", trend_arrow(vector.get("moisture_trend_6h")))

    st.subheader("State vector")
    metrics = [
        ("Soil moisture", vector.get("soil_moisture_pct"), "%"),
        ("Soil temp", vector.get("soil_temp_c"), "°C"),
        ("Soil pH", vector.get("soil_ph"), ""),
        ("Ambient temp", vector.get("ambient_temp_c"), "°C"),
        ("Ambient humidity", vector.get("ambient_humidity_pct"), "%"),
        ("Light", vector.get("light_lux"), "lux"),
    ]
    cols = st.columns(len(metrics))
    for col, (label, value, unit) in zip(cols, metrics):
        col.metric(label, "—" if value is None else f"{value:g} {unit}".strip())

    st.caption(f"Observed at {state['timestamp']}")
    with st.expander("Raw state JSON (what the RL agent will consume)"):
        st.json(state)


# --- Page 3: Policy Log ---------------------------------------------------------------

@st.fragment(run_every=30)
def page_policy_log() -> None:
    st.header("Policy Log")
    st.caption("Decisions of the rule-based baseline policy — the trajectory "
               "log a future RL agent will be compared against · refreshes every 30 s")

    df = fetch_policy_log(limit=50)
    if df.empty:
        st.info("No policy actions logged yet — the policy evaluates the state "
                "on a fixed interval (POLICY_INTERVAL_SECONDS).")
        return

    df = df.rename(columns={
        "time": "Time (UTC)", "action": "Action",
        "duration_seconds": "Duration (s)", "reasoning": "Reasoning",
        "policy_type": "Policy",
    })
    st.dataframe(df, use_container_width=True, hide_index=True)


# --- Page 4: About / Architecture --------------------------------------------------------

ABOUT_MD = """
## TurfCare Lab Pipeline

Data infrastructure for AI-driven monitoring and (eventually) autonomous
control of sports turf quality. A lab incubator ("demonstrator") with a
Raspberry Pi, environmental sensors, and a camera observes a turf sample;
this pipeline turns those raw signals into an **MDP-ready data layer** on
which a reinforcement learning agent will later be trained to control
irrigation and fertilization.

### Architecture

```
 ┌────────────┐   MQTT    ┌───────────┐        ┌─────────────┐
 │ Simulator  ├──────────▶│ Mosquitto ├───────▶│  Ingestion  │
 │ (lab rig   │  sensor   │  broker   │        │ (validate)  │
 │  stand-in) │  topics   └───────────┘        └──────┬──────┘
 └─────▲──────┘                                       │ SQL
       │ turfcare/actuator/irrigate            ┌──────▼──────┐
       │                                       │ TimescaleDB │
 ┌─────┴──────┐  GET /state/current   ┌────────┤ (hypertable)│
 │   Policy   │◀──────────────────────┤ State  └──────┬──────┘
 │ (rule stub)│   observation s_t     │ vector        │
 └─────┬──────┘                       │ service       │
       │ log a_t                      └────▲──────────┘
       └───────────────▶ policy_actions    │
                                      ┌────┴──────┐
                                      │ Dashboard │  ← you are here
                                      └───────────┘
```

### MDP formulation (following VentAI)

The design mirrors *Peine et al., "Development and validation of a
reinforcement learning algorithm to dynamically optimize mechanical
ventilation in critical care", npj Digital Medicine 4, 32 (2021)*, which
extracted a 44-feature patient state from ICU time series and trained a
Q-learning agent to recommend ventilator settings against a clinician
baseline.

| MDP element | VentAI (ICU) | TurfCare (this system) |
|---|---|---|
| State **S** | 44 vitals/labs, 4 h steps | ~8 sensor channels + trends (`/state/current`) |
| Actions **A** | PEEP / FiO₂ / Vt settings | `{no_action, irrigate_short, irrigate_long, alert_fertilize}` |
| Reward **R** | mortality-based return | **TBD** — will build on the turf health score |
| Baseline policy | attending clinician | rule-based policy stub (`policy/`) |
| Environment | patient dynamics | turf + incubator (now simulated; later a hybrid stochastic/deterministic **Petri net** model) |

The state service is where the agent will *observe*; the policy service is
where the trained agent will *act*. Everything else (broker, ingestion,
storage, dashboard) stays unchanged when the rule stub is replaced by
Q-learning or PPO.
"""


def page_about() -> None:
    st.markdown(ABOUT_MD)


# --- Main ------------------------------------------------------------------------

def main() -> None:
    page = render_sidebar()
    if page == "Live Sensor Feed":
        page_live_feed()
    elif page == "Turf Health State":
        page_turf_health()
    elif page == "Policy Log":
        page_policy_log()
    else:
        page_about()


main()
