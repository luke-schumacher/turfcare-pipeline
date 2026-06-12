# Dashboard Rework Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Streamlit dashboard with a Vite + React + Tailwind frontend (MobileFabs blueprint aesthetic, 5 s polling) backed by a new thin FastAPI `api` service.

**Architecture:** A new read-only `api` container (FastAPI, port 8003) exposes sensor history, policy log, camera frames, aggregated status, and a data-source mode switch; it proxies the state service. The dashboard container becomes a multi-stage build: Vite bundles a React+TS app, nginx serves it on port 8501 and proxies `/api/*` to `api:8003`. No pipeline service changes.

**Tech Stack:** Python 3.11, FastAPI, psycopg2 | Node 22, Vite 7, React 19, TypeScript, Tailwind CSS v4 (`@tailwindcss/vite`), Recharts 3, `@fontsource` (IBM Plex Mono, Saira Condensed), Vitest.

**Spec:** `docs/superpowers/specs/2026-06-12-dashboard-rework-design.md`

**Conventions:** All paths relative to `turfcare-pipeline/`. API tests run inside Docker so the host needs no Python deps:

```bash
docker run --rm -v ./api:/app -w /app python:3.11-slim \
  sh -c "pip install -q -r requirements.txt pytest httpx && python -m pytest -q"
```

---

### Task 1: `api` service — scaffold + data-source switch (TDD)

**Files:**
- Create: `api/requirements.txt`
- Create: `api/Dockerfile`
- Create: `api/main.py`
- Test: `api/test_main.py`

- [ ] **Step 1: Write requirements and Dockerfile** (mirrors `state/`)

`api/requirements.txt`:
```
fastapi==0.115.6
uvicorn==0.32.1
psycopg2-binary==2.9.10
requests==2.32.3
```

`api/Dockerfile`:
```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

EXPOSE 8003

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8003"]
```

- [ ] **Step 2: Write failing tests for the source switch and /health**

`api/test_main.py`:
```python
"""Tests for the API gateway. DB/network access is monkeypatched out."""
from fastapi.testclient import TestClient

import main


client = TestClient(main.app)


def test_health():
    assert client.get("/health").status_code == 200


def test_source_defaults_to_simulated():
    main.reset_source()
    body = client.get("/api/source").json()
    assert body == {"source": "simulated"}


def test_source_can_flip_to_live_and_back():
    main.reset_source()
    assert client.post("/api/source", json={"source": "live"}).json() == {"source": "live"}
    assert client.get("/api/source").json() == {"source": "live"}
    assert client.post("/api/source", json={"source": "simulated"}).json() == {"source": "simulated"}


def test_source_rejects_unknown_value():
    main.reset_source()
    assert client.post("/api/source", json={"source": "banana"}).status_code == 422
    assert client.get("/api/source").json() == {"source": "simulated"}
```

- [ ] **Step 3: Run tests, verify they fail**

Run: the Docker pytest command from Conventions.
Expected: collection error — `main` has no `app` (file doesn't exist yet).

- [ ] **Step 4: Write `api/main.py` (skeleton + source switch)**

```python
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
```

- [ ] **Step 5: Run tests, verify all 4 pass**

Run: the Docker pytest command. Expected: `4 passed`.

- [ ] **Step 6: Commit**

```bash
git add api/
git commit -m "feat(api): scaffold API gateway with data-source switch"
```

---

### Task 2: `api` service — data endpoints (TDD)

**Files:**
- Modify: `api/main.py` (append after the Liveness section)
- Test: `api/test_main.py` (append)

- [ ] **Step 1: Append failing tests**

Append to `api/test_main.py`:
```python
from datetime import datetime, timezone


T0 = datetime(2026, 6, 12, 12, 0, 0, tzinfo=timezone.utc)


def test_readings_groups_by_channel(monkeypatch):
    rows = [
        ("soil_moisture", T0, 54.7),
        ("soil_moisture", T0.replace(minute=1), 54.2),
        ("soil_temp", T0, 24.8),
    ]
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): rows)
    body = client.get("/api/readings?hours=2").json()
    assert body["bucket_seconds"] == 24
    assert [p["v"] for p in body["channels"]["soil_moisture"]] == [54.7, 54.2]
    assert body["channels"]["soil_temp"][0]["t"].startswith("2026-06-12T12:00")


def test_readings_db_down_returns_503(monkeypatch):
    def boom(sql, params=()):
        raise main.psycopg2.OperationalError("db down")
    monkeypatch.setattr(main, "query_rows", boom)
    assert client.get("/api/readings").status_code == 503


def test_actions_shape(monkeypatch):
    rows = [(T0, "irrigate_short", 120, "moisture low", "rule_based_baseline")]
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): rows)
    body = client.get("/api/actions?limit=5").json()
    assert body["actions"][0]["action"] == "irrigate_short"
    assert body["actions"][0]["duration_seconds"] == 120


def test_frames_latest_404_when_empty(monkeypatch):
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): [])
    assert client.get("/api/frames/latest").status_code == 404


def test_status_aggregates_and_degrades(monkeypatch):
    monkeypatch.setattr(main, "check_tcp", lambda host, port: True)
    monkeypatch.setattr(main, "query_rows", lambda sql, params=(): [(T0,)])

    def fake_get(url, timeout):
        raise main.requests.RequestException("down")
    monkeypatch.setattr(main.requests, "get", fake_get)

    body = client.get("/api/status").json()
    assert body["mqtt"]["ok"] is True
    assert body["db"]["ok"] is True
    assert body["db"]["last_reading_at"].startswith("2026-06-12")
    assert body["ingestion"]["ok"] is False
    assert body["state"]["ok"] is False
    assert body["data_source"] in ("simulated", "live")
```

- [ ] **Step 2: Run tests, verify the 5 new ones fail** (404s — routes missing)

- [ ] **Step 3: Append implementation to `api/main.py`**

```python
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
```

- [ ] **Step 4: Run tests, verify all 9 pass**

- [ ] **Step 5: Commit**

```bash
git add api/
git commit -m "feat(api): readings, actions, frames, state proxy, status endpoints"
```

---

### Task 3: Compose entry for `api` + live smoke test

**Files:**
- Modify: `docker-compose.yml` (insert between `policy` and `dashboard`)
- Modify: `.env.example` (append)

- [ ] **Step 1: Add the `api` service to `docker-compose.yml`**

Insert after the `policy` service block:
```yaml
  api:
    build: ./api
    container_name: turfcare-api
    depends_on:
      timescaledb:
        condition: service_healthy
      state:
        condition: service_started
    environment:
      POSTGRES_HOST: timescaledb
      POSTGRES_PORT: "5432"
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      POSTGRES_DB: ${POSTGRES_DB}
      STATE_URL: http://state:8001
      INGESTION_URL: http://ingestion:8000
      MQTT_HOST: mosquitto
      MQTT_PORT: "1883"
      FRAMES_DIR: /data/frames
      DATA_SOURCE: ${DATA_SOURCE}
    volumes:
      - camera-frames:/data/frames:ro
    ports:
      - "8003:8003"
    restart: unless-stopped
    networks:
      - turfcare-net
```

- [ ] **Step 2: Append to `.env.example`**

```
# --- Dashboard / API --------------------------------------------------------
# Data-source mode shown in the dashboard: "simulated" (demo simulator feeds
# the pipeline) or "live" (real hardware expected on the same MQTT topics).
# Flip at runtime via POST /api/source; this is only the boot default.
DATA_SOURCE=simulated
```

Also append `DATA_SOURCE=simulated` to the local `.env` (it is gitignored).

- [ ] **Step 3: Build and start, smoke-test every endpoint**

```bash
docker compose up --build -d api
sleep 5
curl -sf http://localhost:8003/health
curl -sf http://localhost:8003/api/source
curl -sf -X POST http://localhost:8003/api/source -H 'Content-Type: application/json' -d '{"source":"live"}'
curl -sf -X POST http://localhost:8003/api/source -H 'Content-Type: application/json' -d '{"source":"simulated"}'
curl -sf 'http://localhost:8003/api/readings?hours=2' | python3 -c 'import json,sys; d=json.load(sys.stdin); print(sorted(d["channels"]), d["bucket_seconds"])'
curl -sf 'http://localhost:8003/api/actions?limit=5' | python3 -m json.tool | head
curl -sfo /tmp/frame.jpg http://localhost:8003/api/frames/latest && file /tmp/frame.jpg
curl -sf http://localhost:8003/api/state/current | python3 -m json.tool | head
curl -sf http://localhost:8003/api/status | python3 -m json.tool
```
Expected: all succeed; readings lists the 6 channels; `file` reports JPEG; status shows every component `ok: true` and `data_source: simulated`.

- [ ] **Step 4: Commit**

```bash
git add docker-compose.yml .env.example
git commit -m "feat(compose): add api gateway service"
```

---

### Task 4: Frontend scaffold (Vite + React + TS + Tailwind v4 + theme)

**Files:**
- Delete: `dashboard/app.py`, `dashboard/requirements.txt`
- Create: `dashboard/package.json`, `dashboard/vite.config.ts`, `dashboard/tsconfig.json`, `dashboard/index.html`, `dashboard/nginx.conf`, `dashboard/.dockerignore`
- Replace: `dashboard/Dockerfile`
- Create: `dashboard/src/main.tsx`, `dashboard/src/App.tsx`, `dashboard/src/theme.css`

- [ ] **Step 1: Remove the Streamlit app**

```bash
git rm dashboard/app.py dashboard/requirements.txt
```

- [ ] **Step 2: Write project config files**

`dashboard/package.json`:
```json
{
  "name": "turfcare-dashboard",
  "private": true,
  "version": "2.0.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc -b && vite build",
    "test": "vitest run",
    "preview": "vite preview"
  },
  "dependencies": {
    "@fontsource/ibm-plex-mono": "^5.2.5",
    "@fontsource/saira-condensed": "^5.2.5",
    "react": "^19.1.0",
    "react-dom": "^19.1.0",
    "recharts": "^3.2.0"
  },
  "devDependencies": {
    "@tailwindcss/vite": "^4.1.8",
    "@types/react": "^19.1.0",
    "@types/react-dom": "^19.1.0",
    "@vitejs/plugin-react": "^5.0.0",
    "tailwindcss": "^4.1.8",
    "typescript": "~5.8.3",
    "vite": "^7.0.0",
    "vitest": "^3.2.0"
  }
}
```

`dashboard/vite.config.ts`:
```ts
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Dev-mode only: docker serves via nginx with the same /api prefix.
    proxy: { "/api": "http://localhost:8003" },
  },
});
```

`dashboard/tsconfig.json`:
```json
{
  "compilerOptions": {
    "target": "ES2022",
    "lib": ["ES2022", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "moduleResolution": "bundler",
    "jsx": "react-jsx",
    "strict": true,
    "noEmit": true,
    "skipLibCheck": true,
    "isolatedModules": true,
    "types": ["vite/client"]
  },
  "include": ["src"]
}
```

`dashboard/.dockerignore`:
```
node_modules
dist
```

`dashboard/index.html`:
```html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>TurfCare — Lab Pipeline</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
```

- [ ] **Step 3: Write nginx config and Dockerfile**

`dashboard/nginx.conf`:
```nginx
server {
    listen 8501;
    root /usr/share/nginx/html;
    index index.html;

    location /api/ {
        proxy_pass http://api:8003;
        proxy_read_timeout 10s;
        proxy_connect_timeout 3s;
    }

    location / {
        try_files $uri /index.html;
    }
}
```

`dashboard/Dockerfile`:
```dockerfile
FROM node:22-alpine AS build

WORKDIR /app

COPY package.json ./
RUN npm install

COPY . .
RUN npm run build

FROM nginx:alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8501
```

- [ ] **Step 4: Write the blueprint theme**

`dashboard/src/theme.css`:
```css
@import "tailwindcss";
@import "@fontsource/ibm-plex-mono/400.css";
@import "@fontsource/ibm-plex-mono/500.css";
@import "@fontsource/ibm-plex-mono/600.css";
@import "@fontsource/saira-condensed/600.css";
@import "@fontsource/saira-condensed/700.css";
@import "@fontsource/saira-condensed/800.css";

@theme {
  --color-paper: #f3f0e7;
  --color-panel: #fbfaf4;
  --color-ink: #16191d;
  --color-steel: #5d6571;
  --color-blue: #24559f;
  --color-blueline: rgba(36, 85, 159, 0.16);
  --color-accent: #e8500a;
  --color-ok: #1d7a3e;
  --color-bad: #c0321c;
  --color-warn: #a96a00;
  --font-mono: "IBM Plex Mono", "Courier New", monospace;
  --font-disp: "Saira Condensed", "Arial Narrow", sans-serif;
}

body {
  font-family: var(--font-mono);
  color: var(--color-ink);
  background:
    linear-gradient(var(--color-blueline) 1px, transparent 1px) 0 0 / 100% 28px,
    linear-gradient(90deg, var(--color-blueline) 1px, transparent 1px) 0 0 / 28px 100%,
    var(--color-paper);
  min-height: 100vh;
  font-size: 13px;
  line-height: 1.45;
}

/* Blueprint panel: hard ink border + offset shadow, like the MobileFabs demo */
.panel {
  background: var(--color-panel);
  border: 2px solid var(--color-ink);
  box-shadow: 5px 5px 0 rgba(22, 25, 29, 0.12);
}

.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  border-bottom: 2px solid var(--color-ink);
  padding: 6px 12px 4px;
}

.panel-head h2 {
  font-family: var(--font-disp);
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.14em;
  font-size: 15px;
}

.stamp {
  font-family: var(--font-disp);
  font-weight: 700;
  text-transform: uppercase;
  font-size: 12px;
  letter-spacing: 0.12em;
  padding: 4px 10px 3px;
  border: 2px solid var(--color-ink);
}
```

- [ ] **Step 5: Write the app shell**

`dashboard/src/main.tsx`:
```tsx
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./theme.css";
import App from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
```

`dashboard/src/App.tsx` (placeholder body — views land in Tasks 7–8):
```tsx
import { useState } from "react";

const TABS = ["Overview", "Policy Log", "System"] as const;
export type Tab = (typeof TABS)[number];

export default function App() {
  const [tab, setTab] = useState<Tab>("Overview");

  return (
    <div className="px-4 py-6 sm:px-8 max-w-[1600px] mx-auto">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b-[3px] border-ink pb-3 mb-4">
        <div>
          <h1 className="font-disp font-extrabold uppercase leading-[0.95] tracking-wide text-[clamp(32px,4.5vw,50px)]">
            TurfCare<span className="text-accent">_</span>Lab
          </h1>
          <p className="text-steel text-xs mt-1 tracking-wider">
            MDP-ready turf monitoring pipeline — live demo
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="stamp bg-ink text-paper">LAB-01</span>
        </div>
      </header>

      <nav className="flex gap-2 mb-5">
        {TABS.map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`stamp cursor-pointer ${
              tab === t ? "bg-ink text-paper" : "bg-panel hover:bg-paper"
            }`}
          >
            {t}
          </button>
        ))}
      </nav>

      <main>{tab}</main>
    </div>
  );
}
```

- [ ] **Step 6: Verify the Docker image builds**

```bash
docker build -t turfcare-dashboard-test ./dashboard
```
Expected: build succeeds (tsc + vite produce `dist/`).

- [ ] **Step 7: Commit**

```bash
git add dashboard/
git commit -m "feat(dashboard): Vite+React+Tailwind scaffold with blueprint theme"
```

---

### Task 5: Channel registry, API client, polling hook (TDD)

**Files:**
- Create: `dashboard/src/config/channels.ts`
- Create: `dashboard/src/api/client.ts`
- Create: `dashboard/src/api/usePoll.ts`
- Test: `dashboard/src/config/channels.test.ts`, `dashboard/src/api/client.test.ts`

- [ ] **Step 1: Write failing tests**

`dashboard/src/config/channels.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { CHANNELS, featureKey } from "./channels";

describe("channel registry", () => {
  it("covers the six pipeline sensors", () => {
    expect(CHANNELS.map((c) => c.id)).toEqual([
      "soil_moisture",
      "soil_temp",
      "soil_ph",
      "ambient_temp",
      "ambient_humidity",
      "light",
    ]);
  });

  it("every channel is fully specified", () => {
    for (const c of CHANNELS) {
      expect(c.label.length).toBeGreaterThan(0);
      expect(c.unit.length).toBeGreaterThan(0);
      expect(c.color).toMatch(/^#[0-9a-f]{6}$/i);
      expect(c.range[0]).toBeLessThan(c.range[1]);
      expect(featureKey(c.id).length).toBeGreaterThan(0);
    }
  });
});
```

`dashboard/src/api/client.test.ts`:
```ts
import { describe, expect, it, vi, afterEach } from "vitest";
import { getReadings, setSource } from "./client";

afterEach(() => vi.restoreAllMocks());

function mockFetch(body: unknown, ok = true) {
  return vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok, status: ok ? 200 : 503, json: async () => body })),
  );
}

describe("api client", () => {
  it("getReadings hits /api/readings with hours", async () => {
    mockFetch({ channels: {}, bucket_seconds: 24 });
    await getReadings(2);
    expect(fetch).toHaveBeenCalledWith("/api/readings?hours=2");
  });

  it("setSource POSTs the mode", async () => {
    mockFetch({ source: "live" });
    const out = await setSource("live");
    expect(out.source).toBe("live");
    expect(fetch).toHaveBeenCalledWith("/api/source", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: "live" }),
    });
  });

  it("throws on non-ok responses", async () => {
    mockFetch({ detail: "db down" }, false);
    await expect(getReadings()).rejects.toThrow("503");
  });
});
```

- [ ] **Step 2: Run tests, verify they fail**

```bash
cd dashboard && npm install && npm test
```
Expected: FAIL — modules don't exist.

- [ ] **Step 3: Implement the three modules**

`dashboard/src/config/channels.ts`:
```ts
/**
 * THE sensor channel registry. Every chart, tile, and type derives from this
 * list — adding a sensor channel to the whole dashboard is one entry here
 * (mirrors SENSOR_TO_FEATURE in state/main.py).
 */
export interface Channel {
  /** sensor_id as published on MQTT / stored in sensor_readings */
  id: string;
  label: string;
  unit: string;
  /** line color in charts */
  color: string;
  /** plausible operating range, drawn as a band behind the chart */
  range: [number, number];
  /** key of this channel in the state service's state_vector */
  feature: string;
}

export const CHANNELS: Channel[] = [
  { id: "soil_moisture", label: "Soil Moisture", unit: "%", color: "#24559f", range: [30, 60], feature: "soil_moisture_pct" },
  { id: "soil_temp", label: "Soil Temperature", unit: "°C", color: "#c0321c", range: [15, 28], feature: "soil_temp_c" },
  { id: "soil_ph", label: "Soil pH", unit: "pH", color: "#7b4ea3", range: [6.0, 7.0], feature: "soil_ph" },
  { id: "ambient_temp", label: "Ambient Temperature", unit: "°C", color: "#e8500a", range: [18, 32], feature: "ambient_temp_c" },
  { id: "ambient_humidity", label: "Ambient Humidity", unit: "%", color: "#1d7a3e", range: [40, 75], feature: "ambient_humidity_pct" },
  { id: "light", label: "Light Intensity", unit: "lux", color: "#a96a00", range: [5000, 25000], feature: "light_lux" },
];

export function featureKey(id: string): string {
  return CHANNELS.find((c) => c.id === id)?.feature ?? "";
}

/** Stress flag id -> severity + human description (from the state service rules). */
export const FLAG_DESCRIPTIONS: Record<string, { severity: "bad" | "warn"; text: string }> = {
  moisture_below_30: { severity: "bad", text: "Soil moisture below 30 %" },
  moisture_declining: { severity: "warn", text: "Soil moisture declining" },
  temp_above_28: { severity: "bad", text: "Soil temperature above 28 °C" },
  ph_out_of_range: { severity: "warn", text: "Soil pH outside 6.0–7.0" },
  humidity_low: { severity: "warn", text: "Ambient humidity low" },
};
```

`dashboard/src/api/client.ts`:
```ts
/** Typed fetchers for every API gateway endpoint. */

export interface Point {
  t: string;
  v: number;
}

export interface Readings {
  channels: Record<string, Point[]>;
  bucket_seconds: number;
}

export interface CurrentState {
  timestamp: string;
  state_vector: Record<string, number | null>;
  turf_health_score: number;
  stress_flags: string[];
}

export interface PolicyAction {
  time: string;
  action: string;
  duration_seconds: number | null;
  reasoning: string;
  policy_type: string;
}

export type DataSource = "simulated" | "live";

export interface Status {
  data_source: DataSource;
  mqtt: { ok: boolean };
  db: { ok: boolean; last_reading_at: string | null; last_reading_age_seconds: number | null };
  ingestion: { ok: boolean; detail: Record<string, unknown> | null };
  state: { ok: boolean };
}

async function getJson<T>(url: string): Promise<T> {
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`${url} -> ${resp.status}`);
  return resp.json() as Promise<T>;
}

export const getReadings = (hours = 2) => getJson<Readings>(`/api/readings?hours=${hours}`);
export const getCurrentState = () => getJson<CurrentState>("/api/state/current");
export const getActions = (limit = 50) =>
  getJson<{ actions: PolicyAction[] }>(`/api/actions?limit=${limit}`);
export const getStatus = () => getJson<Status>("/api/status");
export const getSource = () => getJson<{ source: DataSource }>("/api/source");

export async function setSource(source: DataSource): Promise<{ source: DataSource }> {
  const resp = await fetch("/api/source", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source }),
  });
  if (!resp.ok) throw new Error(`/api/source -> ${resp.status}`);
  return resp.json();
}
```

`dashboard/src/api/usePoll.ts`:
```ts
import { useEffect, useRef, useState } from "react";

export const POLL_INTERVAL_MS = 5000;

export interface Polled<T> {
  data: T | null;
  /** non-null while the most recent fetch failed (last good data is kept) */
  error: string | null;
  /** epoch ms of the last successful fetch */
  lastUpdated: number | null;
}

/** Poll `fetcher` every `intervalMs`, keeping stale data through failures. */
export function usePoll<T>(fetcher: () => Promise<T>, intervalMs = POLL_INTERVAL_MS): Polled<T> {
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const [state, setState] = useState<Polled<T>>({ data: null, error: null, lastUpdated: null });

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const data = await fetcherRef.current();
        if (alive) setState({ data, error: null, lastUpdated: Date.now() });
      } catch (err) {
        if (alive) setState((prev) => ({ ...prev, error: String(err) }));
      }
    };
    tick();
    const id = setInterval(tick, intervalMs);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [intervalMs]);

  return state;
}
```

- [ ] **Step 4: Run tests, verify all pass**

Run: `cd dashboard && npm test` — Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add dashboard/src dashboard/package.json
git commit -m "feat(dashboard): channel registry, typed api client, 5s polling hook"
```

---

### Task 6: Status/source/health/flags/action components

**Files:**
- Create: `dashboard/src/components/StatusBar.tsx`
- Create: `dashboard/src/components/SourceSwitch.tsx`
- Create: `dashboard/src/components/HealthGauge.tsx`
- Create: `dashboard/src/components/StressFlags.tsx`
- Create: `dashboard/src/components/ActionCard.tsx`

- [ ] **Step 1: Write the five components**

`dashboard/src/components/StatusBar.tsx`:
```tsx
import type { Status } from "../api/client";

/** Feed older than this is considered stale (3x the 10 s demo sample rate). */
const STALE_AFTER_SECONDS = 30;

export default function StatusBar({ status, error }: { status: Status | null; error: string | null }) {
  const age = status?.db.last_reading_age_seconds ?? null;
  const stale = error !== null || age === null || age > STALE_AFTER_SECONDS;
  const live = status?.data_source === "live";

  if (!stale) {
    return (
      <span className="stamp border-ok text-ok">
        LIVE ● {age !== null ? `${Math.round(age)}s` : ""}
      </span>
    );
  }
  // In live-hardware mode a quiet feed is an expectation gap, not an error.
  if (live) {
    return <span className="stamp border-warn text-warn">NO HARDWARE DATA</span>;
  }
  return <span className="stamp border-bad text-bad">STALE</span>;
}
```

`dashboard/src/components/SourceSwitch.tsx`:
```tsx
import { useState } from "react";
import { setSource, type DataSource } from "../api/client";

/**
 * The data-source mode stamp + toggle. Deliberately minimal: today the mode
 * is a labeled expectation (real sensors publish to the same MQTT topics).
 * Future real-hardware logic hooks in behind the same /api/source contract.
 */
export default function SourceSwitch({
  source,
  onChanged,
}: {
  source: DataSource;
  onChanged: (s: DataSource) => void;
}) {
  const [busy, setBusy] = useState(false);

  const flip = async () => {
    const next: DataSource = source === "simulated" ? "live" : "simulated";
    setBusy(true);
    try {
      const out = await setSource(next);
      onChanged(out.source);
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      onClick={flip}
      disabled={busy}
      title="Toggle expected data source (simulated demo vs live hardware)"
      className={`stamp cursor-pointer disabled:opacity-50 ${
        source === "simulated" ? "border-accent text-accent" : "border-blue text-blue"
      }`}
    >
      {source === "simulated" ? "SYNTHETIC DATA" : "LIVE HARDWARE"} ⇄
    </button>
  );
}
```

`dashboard/src/components/HealthGauge.tsx`:
```tsx
/** turf_health_score in [0,1] as a blueprint-style segmented bar gauge. */
export default function HealthGauge({ score }: { score: number | null }) {
  const tone = score === null ? "steel" : score >= 0.6 ? "ok" : score >= 0.35 ? "warn" : "bad";
  const toneClass = { ok: "bg-ok", warn: "bg-warn", bad: "bg-bad", steel: "bg-steel" }[tone];

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Turf Health</h2>
        <span className="text-steel text-[11px]">heuristic score — not the reward</span>
      </div>
      <div className="p-4">
        <div className="font-disp font-extrabold text-5xl leading-none mb-3">
          {score === null ? "—" : score.toFixed(2)}
        </div>
        <div className="h-5 border-2 border-ink flex">
          {Array.from({ length: 20 }, (_, i) => (
            <div
              key={i}
              className={`flex-1 border-r border-ink/20 last:border-r-0 ${
                score !== null && i / 20 < score ? toneClass : "bg-transparent"
              }`}
            />
          ))}
        </div>
        <div className="flex justify-between text-[10px] text-steel mt-1">
          <span>0.0</span>
          <span>0.35</span>
          <span>0.6</span>
          <span>1.0</span>
        </div>
      </div>
    </div>
  );
}
```

`dashboard/src/components/StressFlags.tsx`:
```tsx
import { FLAG_DESCRIPTIONS } from "../config/channels";

export default function StressFlags({ flags }: { flags: string[] | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Stress Flags</h2>
        <span className="text-steel text-[11px]">rule-triggered</span>
      </div>
      <div className="p-4 space-y-2">
        {flags === null ? (
          <p className="text-steel">no state data</p>
        ) : flags.length === 0 ? (
          <p className="text-ok font-semibold">● NO STRESS CONDITIONS</p>
        ) : (
          flags.map((flag) => {
            const meta = FLAG_DESCRIPTIONS[flag] ?? { severity: "warn" as const, text: flag };
            return (
              <p key={flag} className={meta.severity === "bad" ? "text-bad" : "text-warn"}>
                ▲ <span className="font-semibold">{flag}</span> — {meta.text}
              </p>
            );
          })
        )}
      </div>
    </div>
  );
}
```

`dashboard/src/components/ActionCard.tsx`:
```tsx
import type { PolicyAction } from "../api/client";

const ACTION_TONE: Record<string, string> = {
  no_action: "text-steel",
  irrigate_short: "text-blue",
  irrigate_long: "text-blue",
  alert_fertilize: "text-accent",
};

export default function ActionCard({ action }: { action: PolicyAction | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Last Policy Action</h2>
        <span className="text-steel text-[11px]">{action?.policy_type ?? ""}</span>
      </div>
      <div className="p-4">
        {action === null ? (
          <p className="text-steel">no actions logged yet</p>
        ) : (
          <>
            <p className={`font-disp font-bold uppercase text-2xl tracking-wider ${ACTION_TONE[action.action] ?? "text-ink"}`}>
              {action.action.replaceAll("_", " ")}
              {action.duration_seconds ? (
                <span className="text-steel text-base ml-2">{action.duration_seconds}s</span>
              ) : null}
            </p>
            <p className="mt-2 text-xs">{action.reasoning}</p>
            <p className="mt-2 text-[11px] text-steel">
              {new Date(action.time).toLocaleTimeString()} UTC offset applied
            </p>
          </>
        )}
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Verify it compiles**

Run: `cd dashboard && npx tsc -b` — Expected: no errors (components are not yet imported anywhere; that's fine).

- [ ] **Step 3: Commit**

```bash
git add dashboard/src/components
git commit -m "feat(dashboard): status, source switch, gauge, flags, action components"
```

---

### Task 7: Charts, camera, Overview view

**Files:**
- Create: `dashboard/src/components/SensorChart.tsx`
- Create: `dashboard/src/components/CameraPanel.tsx`
- Create: `dashboard/src/views/Overview.tsx`

- [ ] **Step 1: Write SensorChart**

`dashboard/src/components/SensorChart.tsx`:
```tsx
import {
  Line,
  LineChart,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Channel } from "../config/channels";
import type { Point } from "../api/client";

export default function SensorChart({
  channel,
  points,
  current,
}: {
  channel: Channel;
  points: Point[];
  current: number | null;
}) {
  const data = points.map((p) => ({ ...p, ts: new Date(p.t).getTime() }));
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>{channel.label}</h2>
        <span className="font-disp font-bold text-lg" style={{ color: channel.color }}>
          {current === null ? "—" : `${current.toLocaleString()} ${channel.unit}`}
        </span>
      </div>
      <div className="h-36 p-1">
        <ResponsiveContainer>
          <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
            <ReferenceArea
              y1={channel.range[0]}
              y2={channel.range[1]}
              fill={channel.color}
              fillOpacity={0.07}
              stroke="none"
            />
            <XAxis
              dataKey="ts"
              type="number"
              domain={["dataMin", "dataMax"]}
              tickFormatter={(ts: number) =>
                new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
              }
              tick={{ fontSize: 10, fontFamily: "var(--font-mono)" }}
              stroke="#5d6571"
            />
            <YAxis
              tick={{ fontSize: 10, fontFamily: "var(--font-mono)" }}
              stroke="#5d6571"
              domain={["auto", "auto"]}
            />
            <Tooltip
              labelFormatter={(ts) => new Date(ts as number).toLocaleTimeString()}
              formatter={(v) => [`${Number(v).toFixed(2)} ${channel.unit}`, channel.label]}
              contentStyle={{
                fontFamily: "var(--font-mono)",
                fontSize: 11,
                border: "2px solid #16191d",
                borderRadius: 0,
                background: "#fbfaf4",
              }}
            />
            <Line
              type="monotone"
              dataKey="v"
              stroke={channel.color}
              strokeWidth={2}
              dot={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Write CameraPanel**

`dashboard/src/components/CameraPanel.tsx`:
```tsx
/** Latest camera frame; `tick` busts the browser cache each poll cycle. */
export default function CameraPanel({ tick }: { tick: number | null }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Camera</h2>
        <span className="text-steel text-[11px]">synthetic frame — yellows as moisture drops</span>
      </div>
      <div className="p-3">
        {tick === null ? (
          <p className="text-steel">no frame yet</p>
        ) : (
          <img
            src={`/api/frames/latest?tick=${tick}`}
            alt="Latest turf camera frame"
            className="w-full border-2 border-ink"
            onError={(e) => {
              (e.target as HTMLImageElement).style.display = "none";
            }}
          />
        )}
      </div>
    </div>
  );
}
```

- [ ] **Step 3: Write the Overview view**

`dashboard/src/views/Overview.tsx`:
```tsx
import { getActions, getCurrentState, getReadings } from "../api/client";
import { usePoll } from "../api/usePoll";
import { CHANNELS } from "../config/channels";
import ActionCard from "../components/ActionCard";
import CameraPanel from "../components/CameraPanel";
import HealthGauge from "../components/HealthGauge";
import SensorChart from "../components/SensorChart";
import StressFlags from "../components/StressFlags";

export default function Overview() {
  const state = usePoll(getCurrentState);
  const readings = usePoll(() => getReadings(2));
  const actions = usePoll(() => getActions(1));

  const vector = state.data?.state_vector ?? null;

  return (
    <div className="grid gap-5">
      <div className="grid gap-5 md:grid-cols-3">
        <HealthGauge score={state.data?.turf_health_score ?? null} />
        <StressFlags flags={state.data?.stress_flags ?? null} />
        <ActionCard action={actions.data?.actions[0] ?? null} />
      </div>

      <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
        {CHANNELS.map((channel) => (
          <SensorChart
            key={channel.id}
            channel={channel}
            points={readings.data?.channels[channel.id] ?? []}
            current={(vector?.[channel.feature] as number | null) ?? null}
          />
        ))}
      </div>

      <div className="grid gap-5 md:grid-cols-3">
        <CameraPanel tick={readings.lastUpdated} />
        <div className="panel md:col-span-2">
          <div className="panel-head">
            <h2>Observation s_t</h2>
            <span className="text-steel text-[11px]">
              what a future RL agent will see · {state.data?.timestamp ?? "—"}
            </span>
          </div>
          <pre className="p-4 text-[11px] overflow-x-auto">
            {state.data ? JSON.stringify(state.data, null, 2) : "no state data"}
          </pre>
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 4: Verify compile** — `cd dashboard && npx tsc -b`. Expected: clean.

- [ ] **Step 5: Commit**

```bash
git add dashboard/src
git commit -m "feat(dashboard): sensor charts, camera panel, overview view"
```

---

### Task 8: Policy Log + System views, wire up App

**Files:**
- Create: `dashboard/src/views/Policy.tsx`
- Create: `dashboard/src/views/System.tsx`
- Modify: `dashboard/src/App.tsx` (full replacement below)

- [ ] **Step 1: Write the Policy view**

`dashboard/src/views/Policy.tsx`:
```tsx
import { getActions } from "../api/client";
import { usePoll } from "../api/usePoll";

export default function Policy() {
  const { data, error } = usePoll(() => getActions(50));

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Policy Log</h2>
        <span className="text-steel text-[11px]">
          (s, a) trajectory — the baseline a future RL agent is compared against
        </span>
      </div>
      <div className="p-3 overflow-x-auto">
        {error && <p className="text-bad mb-2">feed error — showing last known data</p>}
        {!data || data.actions.length === 0 ? (
          <p className="text-steel">no policy actions logged yet</p>
        ) : (
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="font-disp uppercase tracking-wider border-b-2 border-ink">
                <th className="py-1 pr-3">Time (UTC)</th>
                <th className="py-1 pr-3">Action</th>
                <th className="py-1 pr-3">Duration</th>
                <th className="py-1 pr-3">Reasoning</th>
                <th className="py-1">Policy</th>
              </tr>
            </thead>
            <tbody>
              {data.actions.map((a, i) => (
                <tr key={i} className="border-b border-ink/15">
                  <td className="py-1.5 pr-3 whitespace-nowrap">
                    {new Date(a.time).toISOString().slice(0, 19).replace("T", " ")}
                  </td>
                  <td className="py-1.5 pr-3 font-semibold">{a.action}</td>
                  <td className="py-1.5 pr-3">{a.duration_seconds ? `${a.duration_seconds}s` : "—"}</td>
                  <td className="py-1.5 pr-3">{a.reasoning}</td>
                  <td className="py-1.5 text-steel">{a.policy_type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Write the System view**

`dashboard/src/views/System.tsx`:
```tsx
import type { Status } from "../api/client";

function Check({ ok, label, detail }: { ok: boolean; label: string; detail?: string }) {
  return (
    <p>
      <span className={ok ? "text-ok" : "text-bad"}>{ok ? "●" : "✕"}</span>{" "}
      <span className="font-semibold">{label}</span>
      {detail ? <span className="text-steel"> — {detail}</span> : null}
    </p>
  );
}

const ARCHITECTURE = String.raw`
 simulator --> mosquitto --> ingestion --> timescaledb <-- state <-- policy
     ^                                          ^                     |
     |          (irrigation cmd via MQTT)       |                     |
     +------------------------------------- api gateway <------------+
                                                ^
                                            dashboard (you are here)
`;

export default function System({ status }: { status: Status | null }) {
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="panel">
        <div className="panel-head">
          <h2>Component Status</h2>
          <span className="text-steel text-[11px]">via /api/status</span>
        </div>
        <div className="p-4 space-y-2">
          {status === null ? (
            <p className="text-steel">status unavailable</p>
          ) : (
            <>
              <Check ok={status.mqtt.ok} label="MQTT broker" />
              <Check
                ok={status.db.ok}
                label="TimescaleDB"
                detail={
                  status.db.last_reading_age_seconds !== null
                    ? `last reading ${Math.round(status.db.last_reading_age_seconds)}s ago`
                    : "no readings"
                }
              />
              <Check
                ok={status.ingestion.ok}
                label="Ingestion"
                detail={
                  status.ingestion.detail
                    ? `${status.ingestion.detail["messages_ingested"]} ingested, ${status.ingestion.detail["anomalies_flagged"]} anomalies`
                    : undefined
                }
              />
              <Check ok={status.state.ok} label="State service" />
              <p className="pt-2 border-t border-ink/15">
                <span className="font-semibold">Data source:</span>{" "}
                <span className={status.data_source === "simulated" ? "text-accent" : "text-blue"}>
                  {status.data_source === "simulated" ? "SYNTHETIC (demo simulator)" : "LIVE HARDWARE expected"}
                </span>
              </p>
            </>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-head">
          <h2>Architecture</h2>
          <span className="text-steel text-[11px]">data flow</span>
        </div>
        <pre className="p-4 text-[11px] leading-relaxed overflow-x-auto">{ARCHITECTURE}</pre>
      </div>

      <div className="panel lg:col-span-2">
        <div className="panel-head">
          <h2>MDP Formulation</h2>
          <span className="text-steel text-[11px]">following VentAI (Peine et al., npj Digit. Med. 2021)</span>
        </div>
        <div className="p-4 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="font-disp uppercase tracking-wider border-b-2 border-ink">
                <th className="py-1 pr-3">MDP element</th>
                <th className="py-1 pr-3">VentAI (ICU)</th>
                <th className="py-1">TurfCare (this system)</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">State S</td>
                <td className="py-1.5 pr-3">44 vitals/labs, 4 h steps</td>
                <td className="py-1.5">~8 sensor channels + trends (/api/state/current)</td>
              </tr>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">Actions A</td>
                <td className="py-1.5 pr-3">PEEP / FiO₂ / Vt settings</td>
                <td className="py-1.5">no_action · irrigate_short · irrigate_long · alert_fertilize</td>
              </tr>
              <tr className="border-b border-ink/15">
                <td className="py-1.5 pr-3 font-semibold">Reward R</td>
                <td className="py-1.5 pr-3">mortality-based return</td>
                <td className="py-1.5">TBD (future work) — will build on the turf health score</td>
              </tr>
              <tr>
                <td className="py-1.5 pr-3 font-semibold">Baseline policy</td>
                <td className="py-1.5 pr-3">attending clinician</td>
                <td className="py-1.5">rule-based threshold policy (policy/)</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 3: Replace `dashboard/src/App.tsx` entirely**

```tsx
import { useState } from "react";
import { getStatus, type DataSource } from "./api/client";
import { usePoll } from "./api/usePoll";
import SourceSwitch from "./components/SourceSwitch";
import StatusBar from "./components/StatusBar";
import Overview from "./views/Overview";
import Policy from "./views/Policy";
import System from "./views/System";

const TABS = ["Overview", "Policy Log", "System"] as const;
export type Tab = (typeof TABS)[number];

export default function App() {
  const [tab, setTab] = useState<Tab>("Overview");
  const status = usePoll(getStatus);
  // Optimistic local copy so the switch flips instantly; the status poll
  // reconciles it within one cycle.
  const [sourceOverride, setSourceOverride] = useState<DataSource | null>(null);
  const source = sourceOverride ?? status.data?.data_source ?? "simulated";

  return (
    <div className="px-4 py-6 sm:px-8 max-w-[1600px] mx-auto">
      <header className="flex flex-wrap items-end justify-between gap-4 border-b-[3px] border-ink pb-3 mb-4">
        <div>
          <h1 className="font-disp font-extrabold uppercase leading-[0.95] tracking-wide text-[clamp(32px,4.5vw,50px)]">
            TurfCare<span className="text-accent">_</span>Lab
          </h1>
          <p className="text-steel text-xs mt-1 tracking-wider">
            MDP-ready turf monitoring pipeline — updates every 5 s
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <SourceSwitch source={source} onChanged={setSourceOverride} />
          <StatusBar status={status.data ? { ...status.data, data_source: source } : null} error={status.error} />
          <span className="stamp bg-ink text-paper">LAB-01</span>
        </div>
      </header>

      <nav className="flex gap-2 mb-5">
        {TABS.map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`stamp cursor-pointer ${
              tab === t ? "bg-ink text-paper" : "bg-panel hover:bg-paper"
            }`}
          >
            {t}
          </button>
        ))}
      </nav>

      <main>
        {tab === "Overview" && <Overview />}
        {tab === "Policy Log" && <Policy />}
        {tab === "System" && <System status={status.data ? { ...status.data, data_source: source } : null} />}
      </main>

      <footer className="mt-8 pt-3 border-t-2 border-ink/20 text-[11px] text-steel flex justify-between">
        <span>TurfCare Lab Pipeline — research demonstrator</span>
        <span>state · policy · ingestion · api · dashboard</span>
      </footer>
    </div>
  );
}
```

- [ ] **Step 4: Run tests + compile + build**

```bash
cd dashboard && npm test && npm run build
```
Expected: 5 tests pass, `dist/` produced.

- [ ] **Step 5: Commit**

```bash
git add dashboard/src
git commit -m "feat(dashboard): policy log + system views, full app shell"
```

---

### Task 9: Compose integration, README, end-to-end verification

**Files:**
- Modify: `docker-compose.yml` (dashboard service block)
- Modify: `README.md`

- [ ] **Step 1: Replace the dashboard service block in `docker-compose.yml`**

Replace the entire existing `dashboard:` block with:
```yaml
  dashboard:
    build: ./dashboard
    container_name: turfcare-dashboard
    depends_on:
      - api
    ports:
      - "8501:8501"
    restart: unless-stopped
    networks:
      - turfcare-net
```
(The old DB/state env vars and frames volume move to `api`; nginx only needs the network.)

- [ ] **Step 2: Update `README.md`**

- In the architecture diagram, replace the `dashboard :8501` box's input arrow: it now reads from an `api gateway :8003` box, which reads TimescaleDB / state / ingestion / frames.
- In the services table, change the dashboard row and add the api row:

```markdown
| `api` | `api/` | 8003 | Read-only API gateway for the dashboard; owns the data-source mode (`/api/source`) |
| `dashboard` | `dashboard/` | 8501 | React + Tailwind UI (Vite build, nginx); 5 s live updates |
```

- In Quick start, after the dashboard URL sentence, add:

```markdown
The dashboard runs on synthetic simulator data by default. The header's
SYNTHETIC DATA / LIVE HARDWARE stamp flips the expected data source
(`POST /api/source`) — real sensors publish to the same MQTT topics, and all
future real-hardware logic hooks in behind that endpoint.
```

- [ ] **Step 3: Full stack rebuild and end-to-end verification**

```bash
docker compose up --build -d
sleep 15
curl -sf http://localhost:8003/api/status | python3 -m json.tool
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8501          # 200
curl -s http://localhost:8501 | grep -o '<title>[^<]*'                  # TurfCare
curl -sf http://localhost:8501/api/source                               # nginx proxy works
```

- [ ] **Step 4: Browser verification (the real check)**

Open `http://localhost:8501` in a browser (or drive headless Chromium and screenshot):
1. Overview renders gauge, flags, action card, 6 charts, camera frame.
2. Values change within 10 s (two poll ticks) without reloading.
3. `LIVE ●` stamp is green; SYNTHETIC DATA stamp shows.
4. Click the source switch → stamp flips to LIVE HARDWARE; System tab shows the mode.
5. Tabs all render.
6. `docker stop turfcare-simulator` → within ~35 s StatusBar shows NO HARDWARE DATA (live mode) or STALE (simulated mode); page intact. `docker start turfcare-simulator` afterwards.

- [ ] **Step 5: Commit**

```bash
git add docker-compose.yml README.md
git commit -m "feat: wire new dashboard + api into compose, update README"
```
