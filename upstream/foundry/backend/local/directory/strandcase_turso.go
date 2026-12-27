//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package directory

import (
	"context"
	"database/sql"
	"time"

	"github.com/helixdb/helix-foundry/backend/integration"
	"github.com/helixdb/helix-foundry/backend/local/tursodb"
)

// NewStoreWithTursoConfirmations uses the migrated Turso database exclusively
// for MCP confirmations. An unknown or spent token never falls back to MySQL.
func NewStoreWithTursoConfirmations(db, confirmations *sql.DB) *Store {
	return &Store{db: db, confirmations: tursoConfirmations{confirmations}}
}

type tursoConfirmations struct{ db *sql.DB }

func (c tursoConfirmations) save(ctx context.Context, id string, record confirmationRecord, expires time.Time) error {
	if err := tursodb.Write(ctx, c.db, func(conn *sql.Conn) error {
		return record.insert(ctx, conn, id, expires.UnixMicro())
	}); err != nil {
		return err
	}
	// As on MySQL, a failed cleanup cannot invalidate a prepared token.
	_ = tursodb.Write(ctx, c.db, func(conn *sql.Conn) error {
		_, err := conn.ExecContext(ctx, purgeConfirmations, time.Now().Add(-24*time.Hour).UnixMicro())
		return err
	})
	return nil
}

func (c tursoConfirmations) consume(ctx context.Context, owner string, b integration.ConfirmationBinding) error {
	// A concurrent spend can lose at commit. Re-read and validate the entire
	// binding on each retry so only the original caller sees a replay error.
	return tursodb.Write(ctx, c.db, func(conn *sql.Conn) error {
		var record confirmationRecord
		var expires int64
		var consumed sql.NullInt64
		if err := record.scan(conn.QueryRowContext(ctx, selectConfirmation, b.ID), &expires, &consumed); err != nil {
			return err
		}
		if err := record.check(owner, b, time.UnixMicro(expires), consumed.Valid); err != nil {
			return err
		}
		result, err := conn.ExecContext(ctx, `UPDATE foundry_local_mcp_confirmations
 SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL`, time.Now().UnixMicro(), b.ID)
		if err != nil {
			return err
		}
		n, err := result.RowsAffected()
		if err != nil {
			return err
		}
		if n != 1 {
			return errConfirmationSpent
		}
		return nil
	})
}
