//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0

// Package tursodb owns Strandcase's local, single-process Turso metadata store.
// SQL writes may run concurrently on different connections in this process.
package tursodb

import (
	"context"
	"database/sql"
	"database/sql/driver"
	_ "embed"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	turso "turso.tech/database/tursogo"
)

//go:embed confirmations.sql
var confirmationsSchema string

//go:embed syncs.sql
var syncsSchema string

// A connection can be replaced by database/sql at any time. Connection-local
// settings must apply to replacements too.
type connector struct{ driver.Connector }

func (c connector) Connect(ctx context.Context) (driver.Conn, error) {
	conn, err := c.Connector.Connect(ctx)
	if err != nil {
		return nil, err
	}
	for _, stmt := range []string{"PRAGMA foreign_keys = ON", "PRAGMA synchronous = FULL"} {
		if _, err := conn.(driver.ExecerContext).ExecContext(ctx, stmt, nil); err != nil {
			_ = conn.Close()
			return nil, fmt.Errorf("configure Turso connection: %w", err)
		}
	}
	return conn, nil
}

// Open takes a literal filename inside a private workspace directory. The
// launcher must hold its workspace lock until the returned pool is closed.
func Open(ctx context.Context, path string) (*sql.DB, error) {
	// The launcher accepts local Windows drives in verbatim form. Strip
	// only that prefix so the DSN parser cannot see its question mark.
	if runtime.GOOS == "windows" && strings.HasPrefix(path, `\\?\`) && len(filepath.VolumeName(path)) == 6 {
		path = path[4:]
	}
	if !filepath.IsAbs(path) || strings.ContainsAny(path, "?\x00") {
		return nil, errors.New("expected an absolute Turso path without DSN parameters")
	}
	// Never follow an existing link for the main file or any journal.
	for _, suffix := range []string{"", "-wal", "-shm", "-tshm", "-log", "-journal"} {
		info, err := os.Lstat(path + suffix)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, err
		}
		if !info.Mode().IsRegular() {
			return nil, errors.New("expected regular Turso workspace files")
		}
		single, err := singleLink(path+suffix, info)
		if err != nil {
			return nil, err
		}
		if !single {
			return nil, errors.New("refusing hard-linked Turso workspace file")
		}
	}
	file, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0600)
	if err != nil {
		return nil, err
	}
	if err := file.Close(); err != nil {
		return nil, err
	}
	base, err := turso.NewConnector(path, turso.WithBusyTimeout(100))
	if err != nil {
		return nil, err
	}
	db := sql.OpenDB(connector{base})
	db.SetMaxOpenConns(8)
	db.SetMaxIdleConns(4)
	if err := migrate(ctx, db); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("initialize Turso metadata: %w", err)
	}
	return db, nil
}

func migrate(ctx context.Context, db *sql.DB) error {
	var version int
	if err := db.QueryRowContext(ctx, "PRAGMA user_version").Scan(&version); err != nil {
		return err
	}
	if version != 0 && version != 1 {
		return fmt.Errorf("unsupported schema version %d", version)
	}
	if version == 0 {
		var count int
		if err := db.QueryRowContext(ctx, "SELECT COUNT(*) FROM sqlite_schema").Scan(&count); err != nil {
			return err
		}
		if count != 0 {
			return errors.New("refusing to initialize a nonempty database")
		}
	} else {
		// Check the expected schema before changing a foreign file's
		// journal mode. Never recreate missing tables on restart.
		for _, query := range []string{
			"SELECT id, token_hash, owner_id, operation, target, audience, payload_hash, expires_at, consumed_at FROM foundry_local_mcp_confirmations LIMIT 0",
			"SELECT " + syncColumns + ", active_key FROM connector_syncs LIMIT 0",
		} {
			rows, err := db.QueryContext(ctx, query)
			if err != nil {
				return fmt.Errorf("unexpected metadata schema: %w", err)
			}
			if err := rows.Close(); err != nil {
				return err
			}
		}
	}
	var mode string
	if err := db.QueryRowContext(ctx, "PRAGMA journal_mode = mvcc").Scan(&mode); err != nil {
		return err
	}
	if !strings.EqualFold(mode, "mvcc") {
		return fmt.Errorf("MVCC unavailable (journal mode %q)", mode)
	}
	if version == 0 {
		tx, err := db.BeginTx(ctx, nil)
		if err != nil {
			return err
		}
		defer tx.Rollback()
		for _, stmt := range []string{confirmationsSchema, syncsSchema, "PRAGMA user_version = 1"} {
			if _, err := tx.ExecContext(ctx, stmt); err != nil {
				return err
			}
		}
		if err := tx.Commit(); err != nil {
			return err
		}
	}
	return nil
}

// Write replays the complete transaction on an optimistic write conflict.
// fn must only perform database work and must tolerate being called again.
func Write(ctx context.Context, db *sql.DB, fn func(*sql.Conn) error) error {
	for attempt := 0; ; attempt++ {
		err := attemptWrite(ctx, db, fn)
		if err == nil || attempt >= 7 || !conflict(err) {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Millisecond << attempt):
		}
	}
}

// v0.8.4 reports MVCC write conflicts as generic errors. Never retry
// arbitrary failures (particularly an ambiguous commit or an I/O error).
func conflict(err error) bool {
	return errors.Is(err, turso.ErrTursoBusy) ||
		(errors.Is(err, turso.ErrTursoGeneric) && strings.HasSuffix(err.Error(), ": Write-write conflict"))
}

func attemptWrite(ctx context.Context, db *sql.DB, fn func(*sql.Conn) error) error {
	c, err := db.Conn(ctx)
	if err != nil {
		return err
	}
	defer c.Close()
	if _, err = c.ExecContext(ctx, "BEGIN CONCURRENT"); err != nil {
		return err
	}
	committed := false
	defer func() {
		if committed {
			return
		}
		// A failed statement may have rolled back automatically. If the
		// connection's state is uncertain, discard it rather than pooling it.
		if _, err := c.ExecContext(context.WithoutCancel(ctx), "ROLLBACK"); err != nil &&
			!strings.HasSuffix(err.Error(), ": cannot rollback - no transaction is active") {
			_ = c.Raw(func(any) error { return driver.ErrBadConn })
		}
	}()
	if err := fn(c); err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	_, err = c.ExecContext(context.WithoutCancel(ctx), "COMMIT")
	committed = err == nil
	return err
}
