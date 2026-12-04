// SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"

	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"slices"
)

func (s *Service) portableDraft() bool {
	return s.deps.AI != nil && s.deps.AI.PortableDraftModel != ""
}

func portableUnsupported() error {
	return status.Error(codes.FailedPrecondition, "the portable agent drafts document schemas; restart with a full ontology agent for this operation")
}

func (s *Service) portableDocumentIDs(ctx context.Context, workspaceID, setID string) ([]string, error) {
	docs, more, err := s.deps.DB.ListFoundryDocuments(ctx, workspaceID, setID, "", ontologyagent.MaxSetDocuments+1)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "list portable draft documents: %v", err)
	}
	if more != "" || len(docs) == 0 || len(docs) > ontologyagent.MaxSetDocuments {
		return nil, status.Error(codes.FailedPrecondition, "select one set with one to five uploaded plain-text or Markdown documents")
	}
	var size int64
	var ids []string
	for _, d := range docs {
		if d.Status != model.FoundryDocumentUploaded || d.Source != nil || (d.MediaType != model.FoundryMediaMarkdown && d.MediaType != model.FoundryMediaPlainText) {
			return nil, status.Error(codes.FailedPrecondition, "every document in the set must be an uploaded plain-text or Markdown file")
		}
		size += d.SizeBytes
		ids = append(ids, d.ID)
	}
	if size > ontologyagent.PortableDraftBytes {
		return nil, status.Error(codes.FailedPrecondition, "portable drafts accept at most 24 KiB of source text per generation")
	}
	slices.Sort(ids)
	return ids, nil
}
