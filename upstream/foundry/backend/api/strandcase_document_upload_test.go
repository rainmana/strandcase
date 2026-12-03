// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"crypto/sha256"
	"fmt"
	"testing"

	"github.com/helixdb/helix-foundry/backend/document"
	foundryv1 "github.com/helixdb/helix-foundry/backend/pb/gen/go/helix/foundry/v1"
	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestStrandcaseStoresVerifiedPlainTextWithoutAI(t *testing.T) {
	ctx := ports.WithActor(context.Background(), owner)
	s, db, bucket := foundryService(t)
	s.deps.AI = deployment(t, aiConfig(modeLocal, true))
	const body = "Plain text, café.\n"
	create, err := s.CreateFoundryDocument(ctx, &foundryv1.CreateFoundryDocumentRequest{
		WorkspaceId: "ws-1", SetId: "set-general", Name: "case.txt", MediaType: "text/plain",
		SizeBytes: int64(len(body)), Sha256: fmt.Sprintf("%x", sha256.Sum256([]byte(body))), ClientToken: "offline-document",
	})
	if err != nil {
		t.Fatal(err)
	}
	id := create.Document.Id
	req := &foundryv1.CompleteFoundryDocumentUploadRequest{WorkspaceId: "ws-1", Id: id}
	for _, verifyErr := range []error{document.ErrMissing, document.ErrMismatch} {
		bucket.verifyErr = verifyErr
		if _, err = s.CompleteFoundryDocumentUpload(ctx, req); status.Code(err) != codes.FailedPrecondition || errorReason(err) == "FOUNDRY_AI_NOT_CONFIGURED" || len(db.fans) != 0 {
			t.Fatalf("unverified bytes: completion %v, fans %d", err, len(db.fans))
		}
	}
	bucket.verifyErr = nil
	bucket.content = map[string]string{db.documents[0].S3Key: body}
	db.reads = []model.FoundryDocumentRead{{OntologyID: "ont-1", Outcome: model.FoundryDocumentReadOwed}}
	if _, err = s.CompleteFoundryDocumentUpload(ctx, req); errorReason(err) != "FOUNDRY_AI_NOT_CONFIGURED" || db.documents[0].Status != model.FoundryDocumentPendingUpload {
		t.Fatalf("upload with a reader = %v, %s", err, db.documents[0].Status)
	}
	db.reads = nil
	for range 2 {
		done, err := s.CompleteFoundryDocumentUpload(ctx, req)
		if err != nil || done.GetDocument().GetStatus() != "uploaded" || len(done.GetReads()) != 0 {
			t.Fatalf("storage-only completion: %+v, %v", done, err)
		}
	}
	if len(db.fans) != 1 || !db.fans[0].RequireNoReaders {
		t.Fatalf("upload completed without checking reader scope: %+v", db.fans)
	}
	read, err := s.GetFoundryDocumentBytes(ctx, &foundryv1.GetFoundryDocumentBytesRequest{WorkspaceId: "ws-1", Id: id})
	if err != nil || string(read.GetData()) != body || read.GetMediaType() != "text/plain" {
		t.Fatalf("reopen bytes: %+v, %v", read, err)
	}
	content, err := s.GetFoundryDocumentContent(ctx, &foundryv1.GetFoundryDocumentContentRequest{WorkspaceId: "ws-1", Id: id})
	if err != nil || content.GetText() != body {
		t.Fatalf("reopen text: %+v, %v", content, err)
	}
	if _, err = s.GetFoundryDocumentBytes(ctx, &foundryv1.GetFoundryDocumentBytesRequest{WorkspaceId: "another-workspace", Id: id}); status.Code(err) != codes.NotFound {
		t.Fatalf("cross-workspace bytes: %v", err)
	}
}

// activeUploadModel supplies a saved hosted provider to the document fixture.
type activeUploadModel struct{ *foundryStore }

func (activeUploadModel) GetActiveFoundryAIConfig(context.Context, string) (*model.FoundryAIConfig, error) {
	return &model.FoundryAIConfig{}, nil
}

func TestStrandcaseStorageKeepsModelPreconditions(t *testing.T) {
	ctx := ports.WithActor(context.Background(), owner)
	for _, tc := range []struct {
		name, media, want string
		local             bool
	}{
		{"scan.pdf", "application/pdf", "FOUNDRY_AI_NOT_CONFIGURED", true},
		{"table.csv", "text/csv", "FOUNDRY_AI_NOT_CONFIGURED", true},
		{"hosted.txt", "text/plain", "FOUNDRY_PRO_REQUIRED", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, db, bucket := foundryService(t)
			if tc.local {
				s.deps.AI = deployment(t, aiConfig(modeLocal, true))
			} else {
				s.deps.AI = hostedAI(t)
				s.deps.DB = activeUploadModel{db}
				onPlans(s, &stubFoundryPlans{status: held("free")})
			}
			create, err := s.CreateFoundryDocument(ctx, &foundryv1.CreateFoundryDocumentRequest{
				WorkspaceId: "ws-1", SetId: "set-general", Name: tc.name, MediaType: tc.media, SizeBytes: 1,
				Sha256: fmt.Sprintf("%x", sha256.Sum256([]byte("x"))), ClientToken: "prerequisite",
			})
			if err != nil {
				t.Fatal(err)
			}
			bucket.verifyErr = document.ErrMissing
			_, err = s.CompleteFoundryDocumentUpload(ctx, &foundryv1.CompleteFoundryDocumentUploadRequest{WorkspaceId: "ws-1", Id: create.GetDocument().GetId()})
			if errorReason(err) != tc.want || len(db.fans) != 0 {
				t.Fatalf("prerequisite: %v, fans %d", err, len(db.fans))
			}
		})
	}
}
