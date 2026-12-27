//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package tursodb

import (
	"context"
	"database/sql"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

func testPool(t *testing.T, path string) *sql.DB {
	t.Helper()
	db, err := Open(t.Context(), path)
	require.NoError(t, err)
	t.Cleanup(func() { require.NoError(t, db.Close()) })
	return db
}

func TestTursoOverlappingWriters(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	db := testPool(t, filepath.Join(t.TempDir(), "two writers.db"))
	_, err := db.Exec("CREATE TABLE counters(id INTEGER PRIMARY KEY, n INTEGER NOT NULL); INSERT INTO counters VALUES (1,0),(2,0)")
	require.NoError(t, err)
	// Keep one writer open. A serial implementation cannot finish the
	// independent transaction before the first commits.
	a, err := db.Conn(ctx)
	require.NoError(t, err)
	defer a.Close()
	for _, q := range []string{"BEGIN CONCURRENT", "UPDATE counters SET n=n+1 WHERE id=1"} {
		_, err := a.ExecContext(ctx, q)
		require.NoError(t, err)
	}
	err = Write(ctx, db, func(b *sql.Conn) error {
		var n int
		if err := b.QueryRowContext(ctx, "SELECT n FROM counters WHERE id=1").Scan(&n); err != nil {
			return err
		}
		if n != 0 {
			return errors.New("uncommitted value became visible")
		}
		_, err := b.ExecContext(ctx, "UPDATE counters SET n=n+1 WHERE id=2")
		return err
	})
	require.NoError(t, err)
	_, err = a.ExecContext(ctx, "COMMIT")
	require.NoError(t, err)

	// Force a stale snapshot, then require a re-read on another attempt.
	attempts := 0
	err = Write(ctx, db, func(b *sql.Conn) error {
		attempts++
		var n int
		if err := b.QueryRowContext(ctx, "SELECT n FROM counters WHERE id=1").Scan(&n); err != nil {
			return err
		}
		if attempts == 1 {
			if _, err := a.ExecContext(ctx, "UPDATE counters SET n=n+1 WHERE id=1"); err != nil {
				return err
			}
		}
		_, err := b.ExecContext(ctx, "UPDATE counters SET n=? WHERE id=1", n+1)
		return err
	})
	require.NoError(t, err)
	require.Equal(t, 2, attempts)
	var sum int
	require.NoError(t, db.QueryRow("SELECT sum(n) FROM counters").Scan(&sum))
	require.Equal(t, 4, sum)
}

func TestTursoPoolAndRollback(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "metadata.db")
	db := testPool(t, path)
	db.SetMaxIdleConns(0)
	for _, setting := range []struct{ query, want string }{
		{"PRAGMA journal_mode", "mvcc"}, {"PRAGMA foreign_keys", "1"}, {"PRAGMA synchronous", "2"}, {"PRAGMA user_version", "1"},
	} {
		var got string
		require.NoError(t, db.QueryRow(setting.query).Scan(&got))
		require.Equal(t, setting.want, got)
	}
	_, err := db.Exec("CREATE TABLE rollback_test(n INTEGER)")
	require.NoError(t, err)
	db.SetMaxOpenConns(1)
	db.SetMaxIdleConns(1)
	cancelled, cancel := context.WithCancel(ctx)
	err = Write(cancelled, db, func(c *sql.Conn) error {
		_, err := c.ExecContext(cancelled, "INSERT INTO rollback_test VALUES (1)")
		cancel()
		return err
	})
	require.ErrorIs(t, err, context.Canceled)
	sentinel := errors.New("operation failed")
	attempts := 0
	err = Write(ctx, db, func(c *sql.Conn) error {
		attempts++
		if _, err := c.ExecContext(ctx, "INSERT INTO rollback_test VALUES (2)"); err != nil {
			return err
		}
		return sentinel
	})
	require.ErrorIs(t, err, sentinel)
	require.Equal(t, 1, attempts)
	var count int
	require.NoError(t, db.QueryRow("SELECT COUNT(*) FROM rollback_test").Scan(&count))
	require.Zero(t, count)
	require.NoError(t, db.Close())
	testPool(t, path)
}

func TestTursoRejectsForeignDatabase(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{":memory:", filepath.Join(dir, "file?async=1")} {
		_, err := Open(t.Context(), name)
		require.Error(t, err)
	}
	path := filepath.Join(dir, "newer.db")
	db := testPool(t, path)
	_, err := db.Exec("PRAGMA user_version=10")
	require.NoError(t, err)
	require.NoError(t, db.Close())
	_, err = Open(t.Context(), path)
	require.ErrorContains(t, err, "unsupported schema version")
}

func TestTursoRejectsLinkedFiles(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "outside")
	require.NoError(t, os.WriteFile(target, []byte("private"), 0600))
	path := filepath.Join(dir, "test.db")
	for _, suffix := range []string{"", "-wal", "-log"} {
		require.NoError(t, os.Link(target, path+suffix))
		_, err := Open(t.Context(), path)
		require.ErrorContains(t, err, "hard-linked")
		require.NoError(t, os.Remove(path+suffix))
	}
	if err := os.Symlink(target, path); err == nil {
		_, err := Open(t.Context(), path)
		require.ErrorContains(t, err, "regular")
	}
	data, err := os.ReadFile(target)
	require.NoError(t, err)
	require.Equal(t, "private", string(data))
}

func TestTursoRejectsUnknownSchemaBeforeSwitchingJournals(t *testing.T) {
	path := filepath.Join(t.TempDir(), "foreign.db")
	db, err := sql.Open("turso", path)
	require.NoError(t, err)
	_, err = db.Exec("CREATE TABLE unrelated (id INTEGER); PRAGMA user_version = 1")
	require.NoError(t, err)
	require.NoError(t, db.Close())
	_, err = Open(t.Context(), path)
	require.ErrorContains(t, err, "unexpected metadata schema")
	db, err = sql.Open("turso", path)
	require.NoError(t, err)
	defer db.Close()
	var mode string
	require.NoError(t, db.QueryRow("PRAGMA journal_mode").Scan(&mode))
	require.Equal(t, "wal", mode)
}

// Exit without closing either the transaction or the pool. A recovery pass
// must find the committed write and discard the interrupted one.
func TestTursoRecovery(t *testing.T) {
	if len(os.Args) == 4 && os.Args[2] == "--" {
		db := testPool(t, os.Args[3])
		_, err := db.Exec("CREATE TABLE recovery(id INTEGER PRIMARY KEY); INSERT INTO recovery VALUES (1)")
		require.NoError(t, err)
		err = Write(t.Context(), db, func(c *sql.Conn) error {
			if _, err := c.ExecContext(t.Context(), "INSERT INTO recovery VALUES (2)"); err != nil {
				return err
			}
			os.Exit(39)
			return nil
		})
		t.Fatalf("child did not exit: %v", err)
	}
	path := filepath.Join(t.TempDir(), "recover.db")
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestTursoRecovery$", "--", path)
	output, err := cmd.CombinedOutput()
	var exit *exec.ExitError
	require.ErrorAs(t, err, &exit, "%s", output)
	require.Equal(t, 39, exit.ExitCode(), "%s", output)
	db := testPool(t, path)
	var count, sum int
	require.NoError(t, db.QueryRow("SELECT count(*),sum(id) FROM recovery").Scan(&count, &sum))
	require.Equal(t, 1, count)
	require.Equal(t, 1, sum)
}
