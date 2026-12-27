//go:build !strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package main

import (
	"context"
	"database/sql"

	"github.com/helixdb/helix-foundry/backend/local/directory"
)

// Keep the native Turso driver entirely out of standard builds.
func openDirectory(_ context.Context, _ *Config, db *sql.DB) (*directory.Store, func() error, error) {
	return directory.NewStore(db), nil, nil
}
