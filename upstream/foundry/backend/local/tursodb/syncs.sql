-- SPDX-License-Identifier: Apache-2.0
-- Times are UTC Unix microseconds, including lease and retry deadlines.
CREATE TABLE connector_syncs (
    id TEXT PRIMARY KEY NOT NULL,
    connector_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    status TEXT NOT NULL,
    active_key INTEGER DEFAULT 1,
    lease_owner TEXT,
    lease_until INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    error TEXT,
    rows_synced INTEGER,
    requested_by_user_id TEXT,
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    origin TEXT NOT NULL,
    mode TEXT NOT NULL,
    UNIQUE (connector_id, active_key),
    CHECK ((active_key IS 1 AND status IN ('queued', 'running'))
        OR (active_key IS NULL AND status IN ('succeeded', 'failed')))
);

CREATE INDEX connector_syncs_claim ON connector_syncs (status, next_attempt_at, id);
CREATE INDEX connector_syncs_running ON connector_syncs (workspace_id, status, lease_until);
CREATE INDEX connector_syncs_history ON connector_syncs (connector_id, created_at, id);
