# TurfCare Lab Pipeline — Architecture

This document explains the design decisions behind the pipeline and how each
piece maps onto the eventual reinforcement learning system. Read the README
first for the quick overview.

## Design goal

Build the *data layer* of an RL-controlled turf management system before any
ML exists, such that:

1. Every component the RL work will need later (observation space, action
   logging, environment feedback loop) already has a concrete, running home.
2. The simulated environment can be swapped for real hardware (or a formal
   system model) without touching downstream services.
3. A PhD student can read any single service top to bottom in one sitting.

The structure deliberately mirrors VentAI (Peine et al., *npj Digital
Medicine* 4, 32 (2021)): multivariate time series → feature/state extraction
→ MDP → Q-learning agent vs. clinician baseline. TurfCare replaces the ICU
patient with a turf sample and the clinician with a threshold rule set.

## Dataflow

```
simulator ──MQTT──▶ mosquitto ──MQTT──▶ ingestion ──SQL──▶ timescaledb
    ▲                                                          │
    │                                                          ├──▶ state service (S)
    │                                                          │         │
    └────────── turfcare/actuator/irrigate ◀── policy (A) ◀────┼─────────┘
                                                               │
                                                 dashboard ◀───┘
```

One full loop iteration:

1. **simulator** advances its internal dynamics and publishes one reading per
   channel to `turfcare/sensor/<sensor_id>`, plus a synthetic camera frame.
2. **ingestion** validates each message (type and plausibility-range checks),
   writes numeric readings to the `sensor_readings` hypertable (out-of-range
   values are kept but flagged `anomaly`), and saves camera frames to a shared
   volume with the path recorded in `camera_frames`.
3. **state** aggregates the raw series into the current observation
   s_t = (sensor values, moisture trends, health score, stress flags) on
   demand.
4. **policy** observes s_t on a fixed interval, applies the threshold rules,
   logs the decision to `policy_actions`, and — for irrigation actions —
   publishes a command to `turfcare/actuator/irrigate`.
5. **simulator** receives the command and raises soil moisture accordingly:
   the environment transition P(s'|s, a), closing the MDP loop.

## Why these technologies

* **MQTT (Mosquitto)** — the de-facto transport for Raspberry Pi sensor rigs;
  the real hardware will publish to the same topics with zero pipeline changes.
* **TimescaleDB** — plain PostgreSQL plus hypertables; time-bucketed
  aggregation (`time_bucket`) is exactly the operation needed to build fixed-step
  MDP state sequences (VentAI used 4-hour buckets; we default to 5 minutes).
* **Per-service containers** — each MDP concern (environment, perception,
  policy) is a separately replaceable process, so "swap the rule stub for a
  trained agent" is a one-service change.

## The MDP mapping, precisely

* **State space S** (`state/main.py`) — feature vector with the latest value
  per channel plus derived dynamics features (`moisture_trend_1h/6h`).
  Trend features matter because a Markov state must summarize the past well
  enough that the future is conditionally independent of it; instantaneous
  moisture alone does not tell the agent whether the turf is drying out.
* **Action space A** (`policy/main.py`) —
  `{no_action, irrigate_short, irrigate_long, alert_fertilize}`. Discrete and
  small on purpose: VentAI showed a coarse action grid is sufficient, and
  discrete actions keep tabular Q-learning on the table as a first agent.
* **Reward R(s, a)** — not implemented. The heuristic `turf_health_score`
  (weighted moisture/pH/temperature score in [0, 1]) is a candidate building
  block, but the reward needs research decisions (water-usage penalty?
  terminal states? discount horizon?) that belong to the RL phase.
* **Transition dynamics P(s'|s, a)** — currently the simulator's hand-written
  equations (exponential-ish moisture decay, diurnal cycles, mean-reverting
  pH, discrete irrigation gains). The research plan is to replace this with a
  **hybrid Petri net** (stochastic + deterministic transitions) of the
  turf/incubator system; the simulator's narrow interface (consume actuator
  messages, publish sensor messages) is the contract such a model must meet.
* **Trajectory log for offline RL** — `sensor_readings` (s) and
  `policy_actions` (a, with the observed s embedded as JSONB) accumulate from
  the first `docker compose up`. This mirrors how VentAI trained offline on
  logged clinician trajectories before any agent existed.

## Simulator realism notes

The synthetic signals are tuned to be *plausible*, not calibrated:

* Soil moisture: ~6 %/h evapotranspiration decay (configurable), accelerating
  slightly with soil temperature; +0.1 % per commanded irrigation-second;
  clamped to 20–80 %.
* Soil temperature: ambient damped toward 22 °C (thermal inertia of substrate).
* Ambient temperature: sinusoid, minimum ≈ 04:00, maximum ≈ 16:00.
* Humidity: linear inverse coupling to ambient temperature plus noise.
* Light: square wave (grow-light schedule 06:00–20:00).
* pH: slow mean reversion to 6.5 — pH moves over hours, not seconds.
* Camera: 96×96 RGB with per-pixel noise; hue interpolates green → yellow as
  moisture falls from 45 % to 20 %, simulating visible drought stress.

`SEED` makes the noise sequence reproducible across runs (demo insurance).

## Failure behavior

* All services retry their MQTT/DB connections with exponential backoff, so
  `docker compose up` ordering races resolve themselves.
* Ingestion never drops out-of-range data silently — it stores and flags it.
* The policy control loop logs and skips a tick on any failure rather than
  crashing; a missing state service degrades to "no actions" not "no system".
* Compose healthchecks gate dependent services on TimescaleDB and the broker
  being genuinely ready, and `restart: unless-stopped` covers the rest.

## Extension points

| You want to… | Touch |
|---|---|
| Add a sensor channel | `simulator/main.py` (generator), `PLAUSIBLE_RANGES` in `ingestion/main.py`, `SENSOR_TO_FEATURE` in `state/main.py`, `SENSOR_CHANNELS` in `dashboard/app.py` |
| Change health-score weights | `SCORE_WEIGHTS` / `compute_turf_health_score()` in `state/main.py` |
| Add a policy rule | `decide_action()` in `policy/main.py` |
| Plug in the RL agent | replace `decide_action()`; add an `rl/` training module |
| Connect real hardware | publish from the Pi to the same `turfcare/sensor/#` topics; subscribe the valve controller to `turfcare/actuator/irrigate` |
