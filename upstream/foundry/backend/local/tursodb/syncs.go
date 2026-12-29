//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package tursodb

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/helixdb/helix-foundry/backend/store"
	"github.com/helixdb/helix-foundry/backend/store/model"
)

// SyncQueue implements the job lifecycle in store.Store. It stays separate
// from the live sync worker until connector schedules and snapshots can be
// updated in the same transaction as the job.
type SyncQueue struct{ DB *sql.DB }

const syncColumns = `id, connector_id, workspace_id, status, lease_owner, lease_until, attempts,
    next_attempt_at, error, rows_synced, requested_by_user_id, created_at, started_at, finished_at, origin, mode`

func syncTime(us *int64) *time.Time {
	if us == nil {
		return nil
	}
	t := time.UnixMicro(*us).UTC()
	return &t
}

func scanSync(row interface{ Scan(...any) error }) (*model.ConnectorSync, error) {
	var s model.ConnectorSync
	var lease, started, finished *int64
	var next, created int64
	err := row.Scan(&s.ID, &s.ConnectorID, &s.WorkspaceID, &s.Status, &s.LeaseOwner, &lease, &s.Attempts,
		&next, &s.Error, &s.RowsSynced, &s.RequestedByUserID, &created, &started, &finished, &s.Origin, &s.Mode)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, store.ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	s.CreatedAt, s.NextAttemptAt = time.UnixMicro(created).UTC(), time.UnixMicro(next).UTC()
	s.LeaseUntil, s.StartedAt, s.FinishedAt = syncTime(lease), syncTime(started), syncTime(finished)
	return &s, nil
}

func (q SyncQueue) GetConnectorSync(ctx context.Context, workspaceID, id string) (*model.ConnectorSync, error) {
	return scanSync(q.DB.QueryRowContext(ctx, "SELECT "+syncColumns+`
FROM connector_syncs WHERE workspace_id=? AND id=?`, workspaceID, id))
}

func (q SyncQueue) GetActiveConnectorSync(ctx context.Context, workspaceID, connectorID string) (*model.ConnectorSync, error) {
	return scanSync(q.DB.QueryRowContext(ctx, "SELECT "+syncColumns+`
FROM connector_syncs WHERE workspace_id=? AND connector_id=? AND active_key=1`, workspaceID, connectorID))
}

func (q SyncQueue) ListConnectorSyncs(ctx context.Context, workspaceID, connectorID string, limit int) ([]*model.ConnectorSync, error) {
	rows, err := q.DB.QueryContext(ctx, "SELECT "+syncColumns+`
FROM connector_syncs WHERE workspace_id=? AND connector_id=? ORDER BY created_at DESC, id DESC LIMIT ?`,
		workspaceID, connectorID, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var result []*model.ConnectorSync
	for rows.Next() {
		s, err := scanSync(rows)
		if err != nil {
			return nil, err
		}
		result = append(result, s)
	}
	return result, rows.Err()
}

func (q SyncQueue) EnqueueConnectorSync(ctx context.Context, s *model.ConnectorSync) error {
	origin, mode := s.Origin, s.Mode
	if origin == "" {
		origin = model.ConnectorSyncManual
	}
	if mode == "" {
		mode = model.ConnectorSyncChanges
	}
	return Write(ctx, q.DB, func(c *sql.Conn) error {
		now := time.Now().UnixMicro()
		var id string
		err := c.QueryRowContext(ctx, `INSERT INTO connector_syncs
(id, connector_id, workspace_id, status, requested_by_user_id, origin, mode, next_attempt_at, created_at)
VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING RETURNING id`,
			s.ID, s.ConnectorID, s.WorkspaceID, s.RequestedByUserID, origin, mode, now, now).Scan(&id)
		if errors.Is(err, sql.ErrNoRows) {
			return store.ErrConflict
		}
		return err
	})
}

// ClaimConnectorSync claims the oldest due job, allowing a workspace's fast
// event source syncs to run alongside its ordinary syncs. When two snapshots
// pick the same row, Write retries the loser with a fresh selection.
func (q SyncQueue) ClaimConnectorSync(ctx context.Context, workerID string, lease time.Duration) (*model.ConnectorSync, error) {
	var claimed *model.ConnectorSync
	err := Write(ctx, q.DB, func(c *sql.Conn) error {
		now := time.Now()
		us := now.UnixMicro()
		var err error
		claimed, err = scanSync(c.QueryRowContext(ctx, `UPDATE connector_syncs
SET status='running', lease_owner=?, lease_until=?, attempts=attempts+1, started_at=COALESCE(started_at, ?)
WHERE id=(
    SELECT j.id FROM connector_syncs j
    WHERE ((j.status='queued' AND j.next_attempt_at <= ?) OR (j.status='running' AND j.lease_until < ?))
      AND NOT EXISTS (
        SELECT 1 FROM connector_syncs r
        WHERE r.workspace_id=j.workspace_id AND r.status='running' AND r.lease_until >= ?
          AND (r.origin='events')=(j.origin='events'))
    ORDER BY j.next_attempt_at, j.id LIMIT 1
) RETURNING `+syncColumns, workerID, now.Add(lease).UnixMicro(), us, us, us, us))
		if errors.Is(err, store.ErrNotFound) {
			return nil
		}
		return err
	})
	if err != nil {
		return nil, err
	}
	return claimed, nil
}

// Only the running job's current lease owner can modify it. An expired job
// reclaimed by another worker no longer matches the old owner's write.
func (q SyncQueue) updateLease(ctx context.Context, id, workerID, set string, args ...any) error {
	return Write(ctx, q.DB, func(c *sql.Conn) error {
		var updated string
		err := c.QueryRowContext(ctx, "UPDATE connector_syncs SET "+set+`
WHERE id=? AND status='running' AND lease_owner=? RETURNING id`, append(args, id, workerID)...).Scan(&updated)
		if errors.Is(err, sql.ErrNoRows) {
			return store.ErrNotFound
		}
		return err
	})
}

func (q SyncQueue) RenewConnectorSyncLease(ctx context.Context, id, workerID string, lease time.Duration) error {
	return q.updateLease(ctx, id, workerID, "lease_until=?", time.Now().Add(lease).UnixMicro())
}

func (q SyncQueue) RequeueConnectorSync(ctx context.Context, id, workerID string) error {
	return q.updateLease(ctx, id, workerID,
		`status='queued', attempts=MAX(attempts-1, 0), lease_owner=NULL, lease_until=NULL`)
}

func (q SyncQueue) FinishConnectorSync(ctx context.Context, id, workerID string, outcome model.ConnectorSyncOutcome) error {
	if outcome.RetryAt != nil {
		return q.updateLease(ctx, id, workerID,
			`status='queued', next_attempt_at=?, error=NULLIF(?, ''), lease_owner=NULL, lease_until=NULL`,
			outcome.RetryAt.UnixMicro(), outcome.Error)
	}
	if outcome.Status != model.ConnectorSyncSucceeded && outcome.Status != model.ConnectorSyncFailed {
		return fmt.Errorf("connector sync outcome %q is not terminal", outcome.Status)
	}
	if outcome.Schedule != nil {
		return errors.New("cannot finish a scheduled sync before connector schedules use Turso")
	}
	return q.updateLease(ctx, id, workerID, `status=?, error=NULLIF(?, ''), rows_synced=?, active_key=NULL,
lease_owner=NULL, lease_until=NULL, finished_at=?, mode=COALESCE(NULLIF(?, ''), mode)`,
		outcome.Status, outcome.Error, outcome.RowsSynced, time.Now().UnixMicro(), outcome.Mode)
}
