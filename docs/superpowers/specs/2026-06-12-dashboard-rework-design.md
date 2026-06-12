# Dashboard Rework — Design

**Date:** 2026-06-12
**Status:** Approved
**Replaces:** `dashboard/` (Streamlit)

## Goal

Replace the Streamlit dashboard with a modular, editable React + Tailwind
frontend in the technical-blueprint style of the MobileFabs demo, updating
every 5 seconds to showcase live operation. Motivation: Streamlit is too
restrictive for where the project is going; the dashboard should be a real
frontend codebase with longevity.

## Decisions (made with user)

| Question | Decision |
|---|---|
| Stack | Vite + React + TypeScript + Tailwind, built to static bundle, served by nginx |
| Backend for browser | New thin FastAPI `api` service (port 8003); existing services untouched |
| Aesthetic | Technical-blueprint, like MobileFabs (paper grid, IBM Plex Mono + Saira Condensed, ink borders, stamps) |
| Layout | Single command view (Overview) + tabs for Policy Log and System |
| Update cadence | 5-second polling, visible LIVE/STALE indicator |

## Architecture

```
browser ─▶ dashboard container (nginx, host port 8501)
              ├── serves static Vite bundle
              └── proxies /api/* ─▶ api container (FastAPI, 8003)
                                       ├─▶ TimescaleDB (read-only queries)
                                       ├─▶ state service :8001 (proxy)
                                       ├─▶ ingestion :8000 (health)
                                       └─▶ frames volume (read-only mount)
```

Two containers replace the old one. Host port stays **8501** so demo URLs
don't change. Simulator, mosquitto, ingestion, state, policy, and the DB are
not modified. The `api` service is a pure consumer (SELECT-only DB user
semantics; no writes), preserving the old dashboard's "restart/remove without
affecting the pipeline" guarantee.

## `api` service (new, `api/`)

FastAPI + psycopg2, mirroring the structure of the existing Python services
(single `main.py`, Dockerfile, requirements.txt, env-based config).

Endpoints (all JSON unless noted):

- `GET /api/readings?hours=2` — sensor history for all channels, time-bucketed
  (`time_bucket`) to ≤ ~300 points per channel; excludes anomaly-flagged rows.
  Shape: `{channels: {soil_moisture: [{t, v}, …], …}, bucket_seconds}`
- `GET /api/state/current` — proxy of state service `/state/current`
- `GET /api/state/history?hours=N` — proxy of state service `/state/history`
- `GET /api/actions?limit=50` — recent `policy_actions`, newest first
- `GET /api/frames/latest` — newest camera JPEG (`image/jpeg`,
  `Cache-Control: no-store`); 404 if none
- `GET /api/status` — aggregate: MQTT TCP check, DB reachability, ingestion
  `/health` passthrough, state service reachability, last-reading timestamp/age,
  and the current `data_source`
- `GET /api/source` / `POST /api/source {"source": "simulated"|"live"}` —
  read/flip the data-source mode (see below)

### Data-source switch

The demo keeps running on synthetic data: the simulator is unchanged and
remains the default feed. On top of that, the system gets an explicit
**data-source mode** — deliberately minimal, but consolidated in one place so
real-hardware support can build on it later:

- The `api` service owns the mode: `DATA_SOURCE` env sets the default
  (`simulated` for the demo), `POST /api/source` flips it at runtime
  (in-memory; reverts to the env default on restart).
- The dashboard header shows the mode as a stamp — `SYNTHETIC DATA` vs
  `LIVE HARDWARE` — with a small toggle (`SourceSwitch.tsx`) to flip it.
- Semantics today: real sensors publish to the same MQTT topics by design,
  so the pipeline cannot yet distinguish origins — the mode is a labeled
  expectation, not a filter. In `live` mode the StatusBar treats a stale
  feed as "no hardware data received" rather than an error.
- Future work hooks here and only here: tagging payloads/schema with a
  `source` field, filtering queries by source, or stopping the simulator
  when live hardware connects — all behind the same `/api/source` contract.

Failure handling: each sub-check in `/api/status` reports independently;
data endpoints return 503 with a JSON `detail` when their backing store is
down. No endpoint failure should take down another.

## `dashboard` service (rebuilt, `dashboard/`)

Multi-stage Dockerfile: `node:22-alpine` (npm ci + vite build) →
`nginx:alpine` serving `dist/` with `/api/*` proxied to `api:8003`.

### Frontend structure

```
dashboard/
├── Dockerfile, nginx.conf, package.json, vite.config.ts, tsconfig.json
├── index.html
└── src/
    ├── main.tsx, App.tsx          # shell: header, tab bar, footer
    ├── theme.css                  # Tailwind + blueprint design tokens
    ├── config/channels.ts         # SENSOR CHANNEL REGISTRY (see below)
    ├── api/client.ts              # typed fetchers for every endpoint
    ├── api/usePoll.ts             # generic 5 s polling hook (data, error, age)
    ├── components/                # one file per panel, all independent
    │   ├── StatusBar.tsx          # LIVE ● / STALE indicator + last update age
    │   ├── SourceSwitch.tsx       # SYNTHETIC DATA / LIVE HARDWARE stamp + toggle
    │   ├── HealthGauge.tsx        # turf_health_score 0–1 bar gauge
    │   ├── StressFlags.tsx        # flags with severity styling
    │   ├── ActionCard.tsx         # latest policy action + reasoning
    │   ├── SensorChart.tsx        # generic chart panel (Recharts line)
    │   ├── CameraPanel.tsx        # latest frame, timestamp
    │   ├── PolicyLog.tsx          # actions table
    │   └── SystemPanel.tsx        # /api/status + architecture/MDP reference
    └── views/
        ├── Overview.tsx           # command view: gauge, flags, action, 6 charts, camera
        ├── Policy.tsx
        └── System.tsx
```

### Key mechanisms

- **Channel registry** (`config/channels.ts`): one entry per sensor —
  `{id, label, unit, color, range}`. Overview charts, state-vector tiles, and
  API typing all derive from it; adding a sensor channel is a one-line change.
- **Polling**: a single `usePoll(fetcher, 5000)` hook used by every panel.
  Returns `{data, error, lastUpdated}`. On fetch failure the panel keeps its
  last data and renders a per-panel stale marker; the global StatusBar flips
  from `LIVE ●` (green) to `STALE` (red) when any core feed exceeds 15 s.
- **Theme**: blueprint tokens as CSS variables consumed by Tailwind — paper
  `#f3f0e7`, panel `#fbfaf4`, ink `#16191d`, steel `#5d6571`, blue `#24559f`,
  accent `#e8500a`, ok `#1d7a3e`, bad `#c0321c`, warn `#a96a00`. Fonts: IBM
  Plex Mono (body), Saira Condensed (display), self-hosted via
  `@fontsource` (demo must work offline in the lab). Grid-paper body
  background, 2 px ink panel borders, hard offset shadows, stamp-style chips.
- **Charts**: Recharts, themed (mono axis labels, ink gridlines, channel
  color per line). Each chart shows current value + unit large, 2 h history
  line, and plausible-range band.

## Tab content

- **Overview** — health gauge, stress flags, last action card, 6 sensor
  charts (from registry), camera frame. Everything updates on the 5 s tick.
- **Policy Log** — full actions table (time, action, duration, reasoning,
  policy type), newest first, 50 rows.
- **System** — `/api/status` breakdown per component + the architecture
  diagram and VentAI/MDP reference content carried over from the old About
  page.

## compose changes

- Add `api` service (build `./api`, port 8003, depends_on db/state healthy,
  frames volume read-only).
- `dashboard` service: same name and host port 8501, new build, now
  depends_on `api` instead of the DB.
- Remove Streamlit-specific env from dashboard (DB creds move to `api`).

## Out of scope

WebSocket/SSE push (polling at 5 s is sufficient and simpler), auth, mobile
layout beyond responsive stacking, any change to the data pipeline or MDP
services, reward function / RL work.

## Verification

1. `docker compose up --build` from clean state.
2. curl smoke: every `api` endpoint returns 200 with plausible payloads
   (and `frames/latest` returns a JPEG).
3. Browser check at `localhost:8501`: Overview renders all panels, values
   change within 2 polling ticks (≤ 10 s), tab navigation works, LIVE
   indicator green; stop the simulator → indicator goes STALE without the
   page breaking.
