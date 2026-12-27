//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package main

import (
	"context"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/helixdb/helix-foundry/backend/local/directory"
	"github.com/helixdb/helix-foundry/backend/local/tursodb"
)

// The tagged service is a dedicated backend for strandcase workspace --foundry.
// The launcher validates and holds the private workspace lock across all calls.
// Bind this store to its workspace, never to a process-global data path.
func openDirectory(ctx context.Context, cfg *Config, db *sql.DB) (*directory.Store, func() error, error) {
	secrets := filepath.Clean(cfg.Local.SecretsDir)
	if !filepath.IsAbs(secrets) || filepath.Base(secrets) != "secrets" {
		return nil, nil, errors.New("Turso requires a Strandcase workspace secrets directory")
	}
	raw, err := os.ReadFile(filepath.Join(secrets, "workspace-id"))
	if err != nil {
		return nil, nil, fmt.Errorf("read Strandcase workspace identity: %w", err)
	}
	id := strings.TrimSpace(string(raw))
	if _, err := hex.DecodeString(id); err != nil || len(id) != 32 {
		return nil, nil, errors.New("invalid Strandcase workspace identity")
	}
	path := filepath.Join(filepath.Dir(secrets), "metadata-"+id+".db")
	pool, err := tursodb.Open(ctx, path)
	if err != nil {
		return nil, nil, err
	}
	return directory.NewStoreWithTursoConfirmations(db, pool), pool.Close, nil
}
