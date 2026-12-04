// SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ai"
	foundryv1 "github.com/helixdb/helix-foundry/backend/pb/gen/go/helix/foundry/v1"
	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"github.com/stretchr/testify/require"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestStrandcasePortableModelIsDraftOnly(t *testing.T) {
	ctx := ports.WithActor(context.Background(), owner)
	cfg := aiConfig(modeLocal, true)
	cfg.Foundry.AI.PortableDraftModel = "local:tag"
	dep := deployment(t, cfg)
	// No settings database or keyring is needed. A prior provider may have a real API key.
	resolver := ai.Resolver{Deployment: dep}
	draft, err := resolver.Draft(ctx, "ws-1", []string{"ollama"})
	require.NoError(t, err)
	require.Equal(t, "local:tag", draft.Models.Draft.Name)
	require.True(t, draft.Key.IsZero())
	require.Error(t, resolver.Usable(ctx, "ws-1"))
	_, err = resolver.Resolve(ctx, "ws-1")
	require.True(t, errors.Is(err, ai.ErrNotConfigured))
	_, err = resolver.Draft(ctx, "ws-1", []string{"openai"})
	require.Error(t, err)

	s, _, _ := foundryService(t)
	s.deps.AI = dep
	state, err := s.GetFoundryAI(ctx, &foundryv1.GetFoundryAIRequest{WorkspaceId: "ws-1"})
	require.NoError(t, err)
	require.Equal(t, "local:tag", state.Ai.Default.Models.Draft.Name)
	require.Nil(t, state.Ai.Default.Models.Ask)
	require.Empty(t, state.Ai.Offered)
	_, err = s.UpdateFoundryAI(ctx, &foundryv1.UpdateFoundryAIRequest{WorkspaceId: "ws-1"})
	require.Equal(t, codes.FailedPrecondition, status.Code(err))
}

func TestStrandcasePortableDraftSourceBounds(t *testing.T) {
	s, db, _ := foundryService(t)
	file := &model.FoundryDocument{ID: "case", SetID: "case-set", WorkspaceID: "ws-1", Status: model.FoundryDocumentUploaded, MediaType: model.FoundryMediaMarkdown, SizeBytes: 24 << 10}
	db.documents = []*model.FoundryDocument{file}
	ids, err := s.portableDocumentIDs(context.Background(), "ws-1", "case-set")
	require.NoError(t, err)
	require.Equal(t, []string{"case"}, ids)
	file.SizeBytes++
	_, err = s.portableDocumentIDs(context.Background(), "ws-1", "case-set")
	require.Equal(t, codes.FailedPrecondition, status.Code(err))
	file.SizeBytes = 5
	file.MediaType = model.FoundryMediaCSV
	_, err = s.portableDocumentIDs(context.Background(), "ws-1", "case-set")
	require.Equal(t, codes.FailedPrecondition, status.Code(err))
}

func TestStrandcaseMarkdownStorageOnlyInDraftSession(t *testing.T) {
	s, db, bucket := foundryService(t)
	cfg := aiConfig(modeLocal, true)
	cfg.Foundry.AI.PortableDraftModel = "local:tag"
	s.deps.AI = deployment(t, cfg)
	ctx := ports.WithActor(context.Background(), owner)
	const body = "# Local note\n"
	up, err := s.CreateFoundryDocument(ctx, &foundryv1.CreateFoundryDocumentRequest{WorkspaceId: "ws-1", SetId: "set-general",
		Name: "local.md", MediaType: "text/markdown", SizeBytes: int64(len(body)), Sha256: fmt.Sprintf("%x", sha256.Sum256([]byte(body))), ClientToken: "draft-md"})
	require.NoError(t, err)
	bucket.content = map[string]string{db.documents[0].S3Key: body}
	_, err = s.CompleteFoundryDocumentUpload(ctx, &foundryv1.CompleteFoundryDocumentUploadRequest{WorkspaceId: "ws-1", Id: up.GetDocument().GetId()})
	require.NoError(t, err)
	require.Len(t, db.fans, 1)
	require.True(t, db.fans[0].RequireNoReaders)
}
