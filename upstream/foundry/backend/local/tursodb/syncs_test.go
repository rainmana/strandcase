//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package tursodb_test

import (
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/require"

	"github.com/helixdb/helix-foundry/backend/local/tursodb"
	"github.com/helixdb/helix-foundry/backend/store"
	"github.com/helixdb/helix-foundry/backend/store/model"
)

func openSyncQueue(t *testing.T, path string) tursodb.SyncQueue {
	t.Helper()
	db, err := tursodb.Open(t.Context(), path)
	require.NoError(t, err)
	t.Cleanup(func() { require.NoError(t, db.Close()) })
	return tursodb.SyncQueue{DB: db}
}

func TestSyncQueueRecoverExpiredLease(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "metadata.db")
	q := openSyncQueue(t, path)
	requester := "owner"
	job := &model.ConnectorSync{ID: "a", ConnectorID: "c", WorkspaceID: "w", RequestedByUserID: &requester}
	require.NoError(t, q.EnqueueConnectorSync(ctx, job))
	other := &model.ConnectorSync{ID: "b", ConnectorID: "c", WorkspaceID: "w"}
	require.ErrorIs(t, q.EnqueueConnectorSync(ctx, other), store.ErrConflict)
	_, err := q.GetConnectorSync(ctx, "another-workspace", "a")
	require.ErrorIs(t, err, store.ErrNotFound)
	first, err := q.ClaimConnectorSync(ctx, "stopped", -time.Minute)
	require.NoError(t, err)
	require.NotNil(t, first)
	require.Equal(t, model.ConnectorSyncManual, first.Origin)
	require.Equal(t, model.ConnectorSyncChanges, first.Mode)
	require.Equal(t, &requester, first.RequestedByUserID)
	require.Equal(t, time.UTC, first.CreatedAt.Location())
	require.NotNil(t, first.StartedAt)
	require.NoError(t, q.DB.Close())

	q = openSyncQueue(t, path)
	won, err := q.ClaimConnectorSync(ctx, "replacement", time.Minute)
	require.NoError(t, err)
	require.NotNil(t, won)
	require.Equal(t, first.StartedAt, won.StartedAt)
	require.Equal(t, 2, won.Attempts)
	rows := int64(9)
	ok := model.ConnectorSyncOutcome{Status: model.ConnectorSyncSucceeded, RowsSynced: &rows, Mode: model.ConnectorSyncFull}
	require.ErrorIs(t, q.RenewConnectorSyncLease(ctx, "a", "stopped", time.Hour), store.ErrNotFound)
	require.ErrorIs(t, q.RequeueConnectorSync(ctx, "a", "stopped"), store.ErrNotFound)
	require.ErrorIs(t, q.FinishConnectorSync(ctx, "a", "stopped", ok), store.ErrNotFound)
	require.NoError(t, q.RenewConnectorSyncLease(ctx, "a", "replacement", time.Hour))
	active, err := q.GetActiveConnectorSync(ctx, "w", "c")
	require.NoError(t, err)
	require.True(t, active.LeaseUntil.After(*won.LeaseUntil))

	unsupported := ok
	unsupported.Schedule = &model.ConnectorScheduleOutcome{}
	require.Error(t, q.FinishConnectorSync(ctx, "a", "replacement", unsupported))
	require.NoError(t, q.FinishConnectorSync(ctx, "a", "replacement", ok))
	require.ErrorIs(t, q.FinishConnectorSync(ctx, "a", "replacement", ok), store.ErrNotFound)
	_, err = q.GetActiveConnectorSync(ctx, "w", "c")
	require.ErrorIs(t, err, store.ErrNotFound)
	require.ErrorIs(t, q.EnqueueConnectorSync(ctx, job), store.ErrConflict, "a terminal job ID cannot be reused")
	require.NoError(t, q.EnqueueConnectorSync(ctx, other))
	next, err := q.ClaimConnectorSync(ctx, "replacement", time.Minute)
	require.NoError(t, err)
	require.NotNil(t, next)
	require.Equal(t, "b", next.ID)
	require.NoError(t, q.FinishConnectorSync(ctx, "b", "replacement", ok))
	history, err := q.ListConnectorSyncs(ctx, "w", "c", 10)
	require.NoError(t, err)
	require.Len(t, history, 2)
	require.Equal(t, "b", history[0].ID)
	done := history[1]
	require.Equal(t, model.ConnectorSyncSucceeded, done.Status)
	require.Equal(t, ok.Mode, done.Mode)
	require.Equal(t, &rows, done.RowsSynced)
	require.NotNil(t, done.FinishedAt)
	require.Nil(t, done.LeaseOwner)
	require.Nil(t, done.LeaseUntil)
}

func TestSyncQueueRetryAndGiveBack(t *testing.T) {
	ctx := t.Context()
	q := openSyncQueue(t, filepath.Join(t.TempDir(), "metadata.db"))
	require.NoError(t, q.EnqueueConnectorSync(ctx, &model.ConnectorSync{ID: "job", WorkspaceID: "w", ConnectorID: "c"}))
	first, err := q.ClaimConnectorSync(ctx, "a", time.Minute)
	require.NoError(t, err)
	require.NotNil(t, first)
	require.NoError(t, q.RequeueConnectorSync(ctx, "job", "a"))
	require.ErrorIs(t, q.RequeueConnectorSync(ctx, "job", "a"), store.ErrNotFound)
	second, err := q.ClaimConnectorSync(ctx, "b", time.Minute)
	require.NoError(t, err)
	require.NotNil(t, second)
	require.Equal(t, 1, second.Attempts)
	require.Equal(t, first.NextAttemptAt, second.NextAttemptAt)
	later := time.Now().In(time.FixedZone("west", -7*3600)).Add(time.Hour)
	retry := model.ConnectorSyncOutcome{RetryAt: &later, Error: "temporarily offline"}
	require.NoError(t, q.FinishConnectorSync(ctx, "job", "b", retry))
	none, err := q.ClaimConnectorSync(ctx, "c", time.Minute)
	require.NoError(t, err)
	require.Nil(t, none)
	queued, err := q.GetActiveConnectorSync(ctx, "w", "c")
	require.NoError(t, err)
	require.Equal(t, model.ConnectorSyncQueued, queued.Status)
	require.Equal(t, later.UTC().Truncate(time.Microsecond), queued.NextAttemptAt)
	require.Equal(t, &retry.Error, queued.Error)
	require.Nil(t, queued.LeaseUntil)
	require.Nil(t, queued.LeaseOwner)
}

func TestSyncQueueFairness(t *testing.T) {
	ctx := t.Context()
	q := openSyncQueue(t, filepath.Join(t.TempDir(), "metadata.db"))
	for _, job := range []*model.ConnectorSync{
		{ID: "a", WorkspaceID: "w", ConnectorID: "one"},
		{ID: "b", WorkspaceID: "w", ConnectorID: "two"},
		{ID: "c", WorkspaceID: "w", ConnectorID: "three", Origin: model.ConnectorSyncEvents},
		{ID: "d", WorkspaceID: "w", ConnectorID: "four", Origin: model.ConnectorSyncEvents},
		{ID: "e", WorkspaceID: "other", ConnectorID: "five"},
	} {
		require.NoError(t, q.EnqueueConnectorSync(ctx, job))
	}
	for _, id := range []string{"a", "c", "e"} {
		got, err := q.ClaimConnectorSync(ctx, "worker", time.Minute)
		require.NoError(t, err)
		require.NotNil(t, got)
		require.Equal(t, id, got.ID)
	}
	none, err := q.ClaimConnectorSync(ctx, "another", time.Minute)
	require.NoError(t, err)
	require.Nil(t, none)
	require.NoError(t, q.FinishConnectorSync(ctx, "a", "worker", model.ConnectorSyncOutcome{Status: model.ConnectorSyncFailed}))
	got, err := q.ClaimConnectorSync(ctx, "another", time.Minute)
	require.NoError(t, err)
	require.NotNil(t, got)
	require.Equal(t, "b", got.ID)
}

func TestSyncQueueConcurrentClaim(t *testing.T) {
	ctx := t.Context()
	q := openSyncQueue(t, filepath.Join(t.TempDir(), "metadata.db"))
	type result struct {
		job *model.ConnectorSync
		err error
	}
	const workers = 4
	results := make(chan result, workers)
	enqueue := make(chan struct{})
	for i := range workers {
		go func() {
			job := &model.ConnectorSync{ID: fmt.Sprint(i), WorkspaceID: "w", ConnectorID: "c"}
			<-enqueue
			results <- result{job, q.EnqueueConnectorSync(ctx, job)}
		}()
	}
	close(enqueue)
	var queued *model.ConnectorSync
	for range workers {
		r := <-results
		if r.err != nil {
			require.ErrorIs(t, r.err, store.ErrConflict)
			continue
		}
		require.Nil(t, queued, "only one job can be live for a connector")
		queued = r.job
	}
	require.NotNil(t, queued)

	start := make(chan struct{})
	for i := range workers {
		go func() {
			<-start
			job, err := q.ClaimConnectorSync(ctx, fmt.Sprint(i), time.Minute)
			results <- result{job, err}
		}()
	}
	close(start)
	var winners []*model.ConnectorSync
	for range workers {
		r := <-results
		require.NoError(t, r.err)
		if r.job != nil {
			winners = append(winners, r.job)
		}
	}
	require.Len(t, winners, 1)
	stored, err := q.GetConnectorSync(ctx, "w", queued.ID)
	require.NoError(t, err)
	require.Equal(t, winners[0], stored)
	require.Equal(t, 1, stored.Attempts)
}
