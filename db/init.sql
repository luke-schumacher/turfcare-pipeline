-- TurfCare Lab Pipeline — database schema.
-- Executed automatically by the TimescaleDB container on first start
-- (mounted into /docker-entrypoint-initdb.d/).

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- ---------------------------------------------------------------------------
-- Raw sensor time series. One row per reading per channel.
-- This table backs the MDP observation space: the state service aggregates
-- it into state vectors S_t for the (future) RL agent.
-- ---------------------------------------------------------------------------
CREATE TABLE sensor_readings (
    time        TIMESTAMPTZ      NOT NULL,
    sensor_id   TEXT             NOT NULL,
    value       DOUBLE PRECISION,
    unit        TEXT,
    anomaly     BOOLEAN          DEFAULT FALSE
);

SELECT create_hypertable('sensor_readings', 'time');

CREATE INDEX idx_sensor_readings_sensor_time
    ON sensor_readings (sensor_id, time DESC);

-- ---------------------------------------------------------------------------
-- Camera frames are stored on disk (shared Docker volume); only the file
-- path and capture time are recorded here.
-- ---------------------------------------------------------------------------
CREATE TABLE camera_frames (
    time        TIMESTAMPTZ NOT NULL,
    path        TEXT        NOT NULL
);

CREATE INDEX idx_camera_frames_time ON camera_frames (time DESC);

-- ---------------------------------------------------------------------------
-- Actions recommended by the policy service. Today these come from the
-- rule-based baseline; later they will come from the trained RL agent.
-- Together with sensor_readings this forms the (s, a) trajectory log needed
-- for offline RL, mirroring the VentAI approach.
-- ---------------------------------------------------------------------------
CREATE TABLE policy_actions (
    time             TIMESTAMPTZ NOT NULL,
    action           TEXT        NOT NULL,
    duration_seconds INTEGER,
    reasoning        TEXT,
    policy_type      TEXT        NOT NULL,
    state            JSONB
);

CREATE INDEX idx_policy_actions_time ON policy_actions (time DESC);
