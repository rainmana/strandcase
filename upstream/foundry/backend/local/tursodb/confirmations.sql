-- SPDX-License-Identifier: Apache-2.0
-- Times are UTC Unix microseconds. Never store the plaintext token.
CREATE TABLE foundry_local_mcp_confirmations (
    id TEXT PRIMARY KEY NOT NULL,
    token_hash TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    target TEXT NOT NULL,
    audience TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    consumed_at INTEGER
);
CREATE INDEX ix_local_confirmations_expiry ON foundry_local_mcp_confirmations(expires_at);
