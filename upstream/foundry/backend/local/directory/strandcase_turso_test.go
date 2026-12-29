//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package directory_test

import (
	"crypto/sha256"
	"encoding/hex"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/helixdb/helix-foundry/backend/integration"
	"github.com/helixdb/helix-foundry/backend/local/directory"
	"github.com/helixdb/helix-foundry/backend/local/tursodb"
	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/stretchr/testify/require"
)

func TestStrandcaseTursoConfirmations(t *testing.T) {
	ctx := ports.WithActor(t.Context(), ports.Actor{Source: ports.SourceUser, UserID: "owner"})
	path := filepath.Join(t.TempDir(), "metadata.db")
	db, err := tursodb.Open(ctx, path)
	require.NoError(t, err)
	defer func() { _ = db.Close() }()
	// No MySQL connection is available. Reopen the actual database before
	// competing consumers run and again after the winner commits.
	adapter := func() directory.Confirmations {
		return directory.Confirmations{Store: directory.NewStoreWithTursoConfirmations(nil, db)}
	}
	checkConfirmations(t, ctx, adapter(), func() directory.Confirmations {
		require.NoError(t, db.Close())
		reopened, err := tursodb.Open(ctx, path)
		require.NoError(t, err)
		db = reopened
		return adapter()
	}, func(id string) {
		_, err := db.ExecContext(ctx, `UPDATE foundry_local_mcp_confirmations SET expires_at=? WHERE id=?`, time.Now().Add(-time.Second).UnixMicro(), id)
		require.NoError(t, err)
	})
}

func TestStrandcaseTursoConfirmationRetention(t *testing.T) {
	ctx := ports.WithActor(t.Context(), ports.Actor{Source: ports.SourceUser, UserID: "owner"})
	db, err := tursodb.Open(ctx, filepath.Join(t.TempDir(), "metadata.db"))
	require.NoError(t, err)
	defer db.Close()
	c := directory.Confirmations{Store: directory.NewStoreWithTursoConfirmations(nil, db)}
	binding := integration.ConfirmationBinding{Operation: "foundry:create_load", Target: "ontology:ws/ontology", Audience: "http://localhost:8081/mcp", PayloadHash: strings.Repeat("b", 64)}
	// Clean up the oldest entry at the next prepare, retaining recently expired entries.
	old, err := c.Prepare(ctx, binding)
	require.NoError(t, err)
	recent, err := c.Prepare(ctx, binding)
	require.NoError(t, err)
	for id, age := range map[string]time.Duration{old.ID: 25 * time.Hour, recent.ID: time.Hour} {
		_, err = db.ExecContext(ctx, `UPDATE foundry_local_mcp_confirmations SET expires_at=? WHERE id=?`, time.Now().Add(-age).UnixMicro(), id)
		require.NoError(t, err)
	}
	live, err := c.Prepare(ctx, binding)
	require.NoError(t, err)
	var digest string
	var expires int64
	require.NoError(t, db.QueryRowContext(ctx, `SELECT token_hash,expires_at FROM foundry_local_mcp_confirmations WHERE id=?`, live.ID).Scan(&digest, &expires))
	expected := sha256.Sum256([]byte(live.Token))
	require.Equal(t, hex.EncodeToString(expected[:]), digest)
	require.Equal(t, live.ExpiresAt.UnixMicro(), expires)
	for id, want := range map[string]int{old.ID: 0, recent.ID: 1, live.ID: 1} {
		var count int
		require.NoError(t, db.QueryRowContext(ctx, `SELECT COUNT(*) FROM foundry_local_mcp_confirmations WHERE id=?`, id).Scan(&count))
		require.Equal(t, want, count)
	}
}
