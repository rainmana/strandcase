// SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"encoding/json"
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

// portableRevisionParent binds the saved evidence to the successful local job
// that wrote this exact version. A full agent's edit of a portable version
// has its own (untagged) job and cannot become a new portable parent.
func portableRevisionParent(parent *model.OntologyVersion, gen *model.OntologyGeneration, def ontologyagent.Definition) bool {
	input := gen.Input
	sets := input.DocumentSetIDs
	if gen.Status != model.OntologyGenerationSucceeded || gen.ResultVersionID == nil || *gen.ResultVersionID != parent.ID ||
		gen.WorkspaceID != parent.WorkspaceID || gen.OntologyID != parent.OntologyID ||
		input.PortableDraftModel == "" || len(input.PortableDocuments) == 0 || len(input.PortableDocuments) > ontologyagent.MaxSetDocuments ||
		len(sets) != 1 || sets[0] == "" || parent.DocumentSetIDs == nil || !slices.Equal(*parent.DocumentSetIDs, sets) {
		return false
	}
	if rev := input.Revise; rev != nil {
		if rev.DryRun || parent.Source != model.OntologySourceManual || !def.PortableRevision ||
			def.ParentVersionID == "" || def.ParentVersionID != rev.ParentVersionID || def.ParentVersionID == parent.ID {
			return false
		}
	} else if parent.Source != model.OntologySourceGenerated || def.ParentVersionID != "" || def.PortableRevision {
		return false
	}
	var view struct {
		Marker struct {
			Version  int    `json:"version"`
			SetID    string `json:"set_id"`
			Passages map[string]struct {
				DocID string `json:"doc_id"`
			} `json:"passages"`
		} `json:"strandcase_document_draft"`
	}
	if json.Unmarshal(def.Draft, &view) != nil || view.Marker.Version != 1 || view.Marker.SetID != sets[0] || len(view.Marker.Passages) == 0 {
		return false
	}
	for _, passage := range view.Marker.Passages {
		if !slices.Contains(input.PortableDocuments, passage.DocID) {
			return false
		}
	}
	return true
}
