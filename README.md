# TurfCare Lab Pipeline 🌱

Data infrastructure for **AI-driven turf (sports grass) quality monitoring** — the
foundation for a research project on reinforcement-learning-controlled irrigation
and fertilization.

A lab incubator ("demonstrator") with a Raspberry Pi, environmental sensors, and a
camera observes a turf sample. This repository contains the full data pipeline that
turns those raw signals into an **MDP-ready data layer**: sensor simulation, MQTT
transport, validated time-series storage, a state-vector (observation) service, a
rule-based baseline policy, and a live dashboard. No hardware is required — all
sensors are simulated with physically plausible synthetic data.

## Research framing

The approach follows **VentAI** (Peine, A., Hallawa, A., Bickenbach, J., *et al.*
"Development and validation of a reinforcement learning algorithm to dynamically
optimize mechanical ventilation in critical care." *npj Digital Medicine* **4**, 32
(2021). https://doi.org/10.1038/s41746-021-00388-6), which extracted a 44-feature
patient state from ICU multivariate time series (4-hour steps) and trained a
Q-learning agent to recommend ventilator settings, evaluated against the attending
clinicians' standard care.

TurfCare transfers that formulation to turf management:

| | VentAI (ICU) | TurfCare |
|---|---|---|
| Environment | patient under mechanical ventilation | turf sample in lab incubator |
| Observations | 44 vitals / labs / settings | ~8 sensor channels + derived trends |
| Actions | PEEP, FiO₂, tidal volume | irrigation, fertilization |
| Baseline policy | attending clinician | rule-based threshold policy |
| Learned policy | Q-learning (MDP) | Q-learning / PPO (future work) |

The plant/incubator dynamics will eventually be formalized as a **hybrid Petri net**
(stochastic + deterministic transitions); the simulator's continuous decay +
discrete irrigation events are a deliberately simple stand-in for that model.

## Architecture

```
 ┌────────────┐   MQTT (sensor topics)   ┌───────────┐
 │ simulator  ├─────────────────────────▶│ mosquitto │
 │ (synthetic │                          │  broker   │
 │  lab rig)  │◀─────────────────────────┤           │
 └────────────┘  turfcare/actuator/      └─────┬─────┘
                 irrigate                      │ turfcare/sensor/#
                                               ▼
                                         ┌───────────┐   validated    ┌─────────────┐
                                         │ ingestion │   readings     │ TimescaleDB │
                                         │ (validate,├───────────────▶│ hypertable  │
                                         │  flag     │   + frame      │ + frames on │
                                         │  anomaly) │     paths      │   volume    │
                                         └───────────┘                └──────┬──────┘
                                                                             │
              observation s_t   ┌───────────────┐        SQL aggregation    │
        ┌──────────────────────▶│ state service │◀──────────────────────────┤
        │                       │ (S of the MDP)│                           │
 ┌──────┴─────┐                 └───────┬───────┘                           │
 │   policy   │  action a_t → policy_actions table + MQTT irrigation cmd    │
 │ (rule stub,│                         │ proxy                             │
 │ future RL) │                 ┌───────▼───────┐       SQL (read-only)     │
 └────────────┘                 │  api gateway  │◀──────────────────────────┘
                                │     :8003     │
                                └───────┬───────┘
                                        │ /api/* (nginx proxy)
                                ┌───────▼───────┐
                                │   dashboard   │
                                │ :8501 (React) │
                                └───────────────┘
```

## Quick start

Requires Docker with the compose plugin.

```bash
cp .env.example .env
docker compose up --build
```

After ~30 seconds, open **http://localhost:8501** — the dashboard shows live
(simulated) sensor data, updating every 5 s. The default `.env` samples every 10 s
and runs the policy every 60 s so demos fill up quickly; the eventual lab default
is 60 s sampling.

The dashboard runs on synthetic simulator data by default. The header's
SYNTHETIC DATA / LIVE HARDWARE stamp flips the expected data source
(`POST /api/source`) — real sensors publish to the same MQTT topics, and all
future real-hardware logic hooks in behind that endpoint.

Useful spot checks:

```bash
curl http://localhost:8001/state/current | python3 -m json.tool   # observation s_t
curl http://localhost:8000/health                                 # ingestion status
curl -X POST http://localhost:8002/action \
  -H 'Content-Type: application/json' \
  -d '{"state_vector": {"soil_moisture_pct": 25.0, "soil_ph": 6.4}}'
```

## Services and ports

| Service | Code | Port (host) | Role |
|---|---|---|---|
| `mosquitto` | — | 1883 | MQTT broker (no auth, local dev only) |
| `timescaledb` | `db/init.sql` | 5432 | PostgreSQL + TimescaleDB hypertable storage |
| `simulator` | `simulator/` | — | Synthetic sensor data + camera frames; reacts to irrigation commands |
| `ingestion` | `ingestion/` | 8000 | MQTT → validation → TimescaleDB; `/health` |
| `state` | `state/` | 8001 | **MDP observation space**: `/state/current`, `/state/history?hours=N` |
| `policy` | `policy/` | 8002 | Rule-based baseline policy: `POST /action`; autonomous control loop |
| `api` | `api/` | 8003 | Read-only API gateway for the dashboard; owns the data-source mode (`/api/source`) |
| `dashboard` | `dashboard/` | 8501 | React + Tailwind UI (Vite build, nginx); 5 s live updates |

## MDP formulation

* **S (state / observation)** — implemented in `state/`. `GET /state/current`
  returns the feature vector: latest value per sensor channel plus derived
  moisture trends (1 h, 6 h), a heuristic `turf_health_score` ∈ [0, 1], and
  rule-triggered `stress_flags`. `GET /state/history` returns the trajectory of
  states (5-minute buckets).
* **A (actions)** — stubbed in `policy/`:
  `{no_action, irrigate_short, irrigate_long, alert_fertilize}`. The baseline is
  a hand-written threshold policy (irrigate below 30 % moisture, never above
  60 %, pH alerts outside 6.0–7.0). Irrigation actions are *executed* by
  publishing to `turfcare/actuator/irrigate`, which the simulator (i.e. the
  environment) responds to — the control loop is closed end to end.
* **R (reward)** — **TBD** (future work). It will likely build on the turf
  health score, but the score is intentionally *not* called a reward anywhere.
* **Where the RL agent slots in** — replace `decide_action()` in
  `policy/main.py` with a trained Q-learning/PPO policy. The observe → decide →
  act → log loop, the trajectory tables, and every other service stay unchanged.
  `sensor_readings` + `policy_actions` together form the (s, a) trajectory log
  needed for offline RL from day one.

## Data schema

```sql
-- Raw multivariate time series (TimescaleDB hypertable)
sensor_readings (
    time        TIMESTAMPTZ NOT NULL,
    sensor_id   TEXT        NOT NULL,   -- soil_moisture | soil_temp | soil_ph |
                                        -- ambient_temp | ambient_humidity | light
    value       DOUBLE PRECISION,
    unit        TEXT,
    anomaly     BOOLEAN DEFAULT FALSE   -- outside plausible range (kept, flagged)
)

-- Camera frames: JPEG files on a shared volume, paths recorded here
camera_frames (time TIMESTAMPTZ, path TEXT)

-- Action half of the (s, a) trajectory log
policy_actions (
    time             TIMESTAMPTZ,
    action           TEXT,              -- no_action | irrigate_short | irrigate_long | alert_fertilize
    duration_seconds INTEGER,
    reasoning        TEXT,
    policy_type      TEXT,              -- 'rule_based_baseline' (later: 'q_learning', 'ppo')
    state            JSONB              -- the observed state the decision was based on
)
```

MQTT topics: `turfcare/sensor/<sensor_id>` (JSON: `timestamp`, `sensor_id`,
`unit`, `value`), `turfcare/sensor/camera` (value = base64 JPEG), and
`turfcare/actuator/irrigate` (JSON: `duration_seconds`, `source`).

## Configuration

All knobs live in `.env` (see `.env.example`): DB credentials,
`SAMPLE_INTERVAL_SECONDS`, `SEED` (reproducible synthetic data — `SEED=42`
always produces the same noise sequence), `MOISTURE_DECAY_PCT_PER_HOUR`, and
`POLICY_INTERVAL_SECONDS`.

## Contributing / next steps

Intentionally left as stubs, in rough priority order:

1. **Reward function R(s, a)** — define and implement in a new `rl/` module;
   the heuristic health score in `state/main.py` is the starting point.
2. **RL agent** — Q-learning first (mirroring VentAI), then PPO; replaces
   `decide_action()` in `policy/main.py`. No ML libraries are in this repo yet
   by design — this is purely the data layer.
3. **Petri net system model** — hybrid stochastic/deterministic model of the
   turf + incubator dynamics, replacing the simulator's ad-hoc equations and
   enabling model-based RL / simulation-to-real transfer.
4. **Real hardware** — point the Raspberry Pi's sensor scripts at the same MQTT
   topics and the rest of the pipeline works unchanged.
5. **Camera-based features** — extract greenness/coverage indices from frames
   and add them to the state vector (`SENSOR_TO_FEATURE` in `state/main.py`).
6. **Broker auth/TLS** — required before anything leaves the lab network.

See `docs/architecture.md` for a deeper dive.
