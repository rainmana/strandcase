// SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"slices"

	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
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
		return nil, status.Error(codes.FailedPrecondition, "select one set with one to five uploaded text, Markdown or PDF documents")
	}
	var remaining int64 = ontologyagent.PortableDraftBytes
	var ids []string
	for _, d := range docs {
		if d.Status != model.FoundryDocumentUploaded || d.Source != nil {
			return nil, status.Error(codes.FailedPrecondition, "every document in the set must be a completed upload")
		}
		switch d.MediaType {
		case model.FoundryMediaMarkdown, model.FoundryMediaPlainText:
			remaining -= d.SizeBytes
		case model.FoundryMediaPDF:
			if _, ok := ontologyagent.PortableDraftPDFTextKey(d); !ok && d.ReadState() == model.FoundryFileReadReady {
				return nil, status.Error(codes.FailedPrecondition, "the PDF's stored read does not identify its extracted text")
			}
			text, err := s.foundryPDFText(ctx, d, remaining+1)
			if err != nil {
				return nil, err
			}
			remaining -= int64(len(text))
			if remaining >= 0 && !ontologyagent.PortableDraftTextMatches(d, text) {
				return nil, status.Error(codes.FailedPrecondition, "the extracted PDF text is empty or no longer matches its stored read")
			}
		default:
			return nil, status.Error(codes.FailedPrecondition, "every document in the set must be a text, Markdown or PDF file")
		}
		if remaining < 0 {
			return nil, status.Error(codes.FailedPrecondition, "portable drafts accept at most 24 KiB of source text per generation")
		}
		ids = append(ids, d.ID)
	}
	slices.Sort(ids)
	return ids, nil
}
