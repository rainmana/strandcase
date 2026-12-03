// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
package store_test

import (
	"context"
	"errors"
	"testing"

	"github.com/helixdb/helix-foundry/backend/store"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"github.com/stretchr/testify/require"
)

func TestStrandcaseUploadChecksReadersUnderLock(t *testing.T) {
	ctx := context.Background()
	for _, tc := range []struct {
		name                    string
		current, live, matching bool
		want                    model.FoundryDocumentReadOutcome
	}{
		{name: "no loads"},
		{name: "live load reads another set", live: true},
		{name: "current load reads another set", current: true},
		{name: "live reader", live: true, matching: true, want: model.FoundryDocumentReadOwed},
		{name: "current reader", current: true, matching: true, want: model.FoundryDocumentReadQueued},
		{name: "a new live load no longer reads the current reader's set", current: true, live: true, matching: true, want: model.FoundryDocumentReadOwed},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newSharedFixture(t, "OFF").a
			ws, set := f.ontology.WorkspaceID, generalSetID(f.ontology.ID)
			scope := []string{}
			if tc.matching {
				scope = []string{set}
			}
			if tc.current {
				f.loadReading(t, "current", scope...)
				f.loaded(t, "w")
			}
			if tc.live {
				if tc.current {
					scope = nil
				}
				f.loadReading(t, "live", scope...)
			}
			doc := foundryDocument(f.ontology, "case")
			doc.Name, doc.MediaType = "case.txt", model.FoundryMediaPlainText
			f.created(t, doc)
			fan := f.fan("upload")
			fan.RequireNoReaders = true
			done, reads, err := f.db.CompleteFoundryDocumentUpload(ctx, ws, doc.ID, fan)
			if !tc.matching {
				require.NoError(t, err)
				require.Equal(t, model.FoundryDocumentUploaded, done.Status)
				require.Empty(t, reads)
				return
			}
			require.ErrorIs(t, err, store.ErrFoundryDocumentReader)
			pending, err := f.db.GetFoundryDocument(ctx, ws, doc.ID)
			require.NoError(t, err)
			require.Equal(t, model.FoundryDocumentPendingUpload, pending.Status)
			require.Nil(t, pending.UploadedAt)
			require.False(t, f.ontologyNow(t).ExtractOwed)
			// Configuring a model and retrying must enqueue or owe the ordinary work.
			fan.RequireNoReaders = false
			_, reads, err = f.db.CompleteFoundryDocumentUpload(ctx, ws, doc.ID, fan)
			require.NoError(t, err)
			require.Equal(t, []model.FoundryDocumentRead{{OntologyID: f.ontology.ID, Outcome: tc.want}}, reads)
		})
	}
}

func TestStrandcaseStorageOnlyUploadRacesNewLoad(t *testing.T) {
	ctx := context.Background()
	f := newFoundryFixture(t, "OFFRACE")
	doc := foundryDocument(f.ontology, "race")
	doc.Name, doc.MediaType = "race.txt", model.FoundryMediaPlainText
	f.created(t, doc)
	f.versionReading(t, "racing", doc.SetID)
	job := loadJob(f.ontology, "racing")
	fan := f.fan("racing")
	fan.RequireNoReaders = true
	ready := make(chan struct{})
	loaded := make(chan error, 1)
	go func() { <-ready; loaded <- f.db.CreateFoundryLoad(ctx, job) }()
	close(ready)
	_, _, uploadErr := f.db.CompleteFoundryDocumentUpload(ctx, doc.WorkspaceID, doc.ID, fan)
	require.NoError(t, <-loaded)
	held, err := f.db.FoundryLoadHoldsDocument(ctx, job.LoadID, doc.ID)
	require.NoError(t, err)
	stored, err := f.db.GetFoundryDocument(ctx, doc.WorkspaceID, doc.ID)
	require.NoError(t, err)
	switch {
	case uploadErr == nil:
		require.Equal(t, model.FoundryDocumentUploaded, stored.Status)
		require.True(t, held, "a later load must snapshot the completed upload")
	case errors.Is(uploadErr, store.ErrFoundryDocumentReader):
		require.Equal(t, model.FoundryDocumentPendingUpload, stored.Status)
		require.False(t, held, "an earlier load must leave the rejected upload pending")
	default:
		t.Fatal(uploadErr)
	}
}
