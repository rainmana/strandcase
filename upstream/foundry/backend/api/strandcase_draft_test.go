// SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ai"
	"github.com/helixdb/helix-foundry/backend/document"
	"github.com/helixdb/helix-foundry/backend/ontologyagent"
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

func TestStrandcaseStorageOnlyInDraftSession(t *testing.T) {
	for _, tc := range []struct{ name, media, body string }{
		{"local.md", "text/markdown", "# Local note\n"},
		{"report.pdf", "application/pdf", "%PDF-1.7\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, db, bucket := foundryService(t)
			cfg := aiConfig(modeLocal, true)
			cfg.Foundry.AI.PortableDraftModel = "local:tag"
			s.deps.AI = deployment(t, cfg)
			ctx := ports.WithActor(context.Background(), owner)
			up, err := s.CreateFoundryDocument(ctx, &foundryv1.CreateFoundryDocumentRequest{
				WorkspaceId: "ws-1", SetId: "set-general", Name: tc.name, MediaType: tc.media,
				SizeBytes: int64(len(tc.body)), Sha256: fmt.Sprintf("%x", sha256.Sum256([]byte(tc.body))), ClientToken: "draft-upload",
			})
			require.NoError(t, err)
			req := &foundryv1.CompleteFoundryDocumentUploadRequest{WorkspaceId: "ws-1", Id: up.GetDocument().GetId()}
			bucket.verifyErr = document.ErrMismatch
			_, err = s.CompleteFoundryDocumentUpload(ctx, req)
			require.ErrorContains(t, err, "not the declared ones")
			bucket.verifyErr = nil
			db.reads = []model.FoundryDocumentRead{{OntologyID: "ont-1", Outcome: model.FoundryDocumentReadOwed}}
			_, err = s.CompleteFoundryDocumentUpload(ctx, req)
			require.Error(t, err)
			require.Equal(t, model.FoundryDocumentPendingUpload, db.documents[0].Status)
			db.reads = nil
			for range 2 {
				done, err := s.CompleteFoundryDocumentUpload(ctx, req)
				require.NoError(t, err)
				require.Equal(t, "uploaded", done.GetDocument().GetStatus())
			}
			require.Len(t, db.fans, 1)
			require.True(t, db.fans[0].RequireNoReaders)
		})
	}
}

func TestStrandcasePortablePDFDraftAdmission(t *testing.T) {
	s, db, bucket := foundryService(t)
	ctx := ports.WithActor(context.Background(), owner)
	const source = "Signed in Zürich\n\fPurchase order\n"
	sum := fmt.Sprintf("%x", sha256.Sum256([]byte(source)))
	key := document.TextKey("ws-1", "report", model.FoundryFileReadStandard, sum)
	read := &model.FoundryFileRead{
		DocumentID: "report", WorkspaceID: "ws-1", Mode: model.FoundryFileReadStandard, Status: model.FoundryFileReadSucceeded,
		ArtifactKey: &key, TextSHA256: &sum,
	}
	pdf := &model.FoundryDocument{
		ID: "report", WorkspaceID: "ws-1", SetID: "set-general", Name: "order.pdf",
		Status: model.FoundryDocumentUploaded, MediaType: model.FoundryMediaPDF, SizeBytes: 1 << 20, S3Key: "original", Read: read,
	}
	note := &model.FoundryDocument{
		ID: "note", WorkspaceID: "ws-1", SetID: "set-general", Status: model.FoundryDocumentUploaded,
		MediaType: model.FoundryMediaMarkdown, SizeBytes: (24 << 10) - int64(len(source)),
	}
	db.documents = []*model.FoundryDocument{note, pdf}
	bucket.content = map[string]string{"original": "%PDF-1.7", key: source}
	admit := func() ([]string, error) { return s.portableDocumentIDs(ctx, pdf.WorkspaceID, pdf.SetID) }
	ids, err := admit()
	require.NoError(t, err)
	require.Equal(t, []string{"note", "report"}, ids)
	content, err := s.GetFoundryDocumentContent(ctx, &foundryv1.GetFoundryDocumentContentRequest{WorkspaceId: pdf.WorkspaceID, Id: pdf.ID})
	require.NoError(t, err)
	require.Equal(t, source, content.GetText())

	note.SizeBytes++
	_, err = admit()
	require.ErrorContains(t, err, "24 KiB")
	note.SizeBytes--

	// Invalid ready metadata must be refused before the object store sees a
	// request, even if it names another document's existing extracted text.
	other := document.TextKey(pdf.WorkspaceID, "other", model.FoundryFileReadStandard, sum)
	read.ArtifactKey = &other
	bucket.openErr = errors.New("unexpected object read")
	_, err = admit()
	require.ErrorContains(t, err, "does not identify its extracted text")
	read.ArtifactKey = &key
	bucket.openErr = nil
	bucket.content[key] = "altered"
	_, err = admit()
	require.ErrorContains(t, err, "stored read")
	bucket.openErr = document.ErrMissing
	_, err = admit()
	require.ErrorContains(t, err, "text is gone")
	bucket.openErr = nil

	pdf.Read = nil
	_, err = admit()
	require.ErrorContains(t, err, "still being read")
	pdf.Read = &model.FoundryFileRead{Status: model.FoundryFileReadFailed, Error: &model.FoundryFileReadError{Message: "a scan without text"}}
	_, err = admit()
	require.ErrorContains(t, err, "a scan without text")
}

func TestStrandcaseGranteeVersionWithholdsPortablePassages(t *testing.T) {
	s, db := accessService(t)
	for _, v := range db.versions {
		if v.ID == "ver-1" {
			v.Definition = json.RawMessage(`{"format":"agent_bundle","strandcase_portable_revision":true,"parent_version_id":"original","draft":{
				"draft":{"items":{"type.Order":{"status":"proposed","rationale":"Document pdf: private excerpt"}}},
				"strandcase_document_draft":{"version":1,"set_id":"set-general","passages":{"type.Order":{"doc_id":"pdf","quote":"private excerpt"}}}
			}}`)
		}
	}
	conn, as := served(t, s)
	client := foundryv1.NewFoundryServiceClient(conn)
	req := &foundryv1.GetOntologyVersionRequest{WorkspaceId: "ws-1", OntologyId: "ont-1", Id: "ver-1"}
	redacted, err := client.GetOntologyVersion(as(agent), req)
	require.NoError(t, err)
	require.True(t, redacted.GetVersion().GetEvidenceWithheld())
	view := redacted.GetVersion().GetDefinition().GetFields()["draft"].GetStructValue().GetFields()
	require.NotContains(t, view, "strandcase_document_draft")
	require.NotContains(t, redacted.GetVersion().GetDefinition().GetFields(), "strandcase_portable_revision")
	require.NotContains(t, redacted.GetVersion().GetDefinition().String(), "private excerpt")
	require.Contains(t, view, "draft")

	host, err := client.GetOntologyVersion(as(person), req)
	require.NoError(t, err)
	require.False(t, host.GetVersion().GetEvidenceWithheld())
	require.Contains(t, host.GetVersion().GetDefinition().String(), "private excerpt")
	require.True(t, host.GetVersion().GetDefinition().GetFields()["strandcase_portable_revision"].GetBoolValue())
}

func TestStrandcasePortableRevisionAdmission(t *testing.T) {
	for _, tc := range []struct {
		name     string
		change   func(*model.OntologyVersion, *model.OntologyGeneration, *ontologyagent.Definition)
		accepted bool
	}{
		{"existing generated portable draft", nil, true},
		{"saved portable child", func(v *model.OntologyVersion, g *model.OntologyGeneration, d *ontologyagent.Definition) {
			v.Source = model.OntologySourceManual
			g.Input.Revise = &model.OntologyRevision{ParentVersionID: "original"}
			d.PortableRevision, d.ParentVersionID = true, "original"
		}, true},
		{"full-agent generation with a copied marker", func(_ *model.OntologyVersion, g *model.OntologyGeneration, _ *ontologyagent.Definition) {
			g.Input.PortableDraftModel = ""
		}, false},
		{"generation produced another version", func(_ *model.OntologyVersion, g *model.OntologyGeneration, _ *ontologyagent.Definition) {
			id := "different"
			g.ResultVersionID = &id
		}, false},
		{"scope changed", func(v *model.OntologyVersion, _ *model.OntologyGeneration, _ *ontologyagent.Definition) {
			v.DocumentSetIDs = &[]string{"another"}
		}, false},
		{"unselected citation", func(_ *model.OntologyVersion, g *model.OntologyGeneration, _ *ontologyagent.Definition) {
			g.Input.PortableDocuments = []string{"another"}
		}, false},
		{"manual version with no portable revision job", func(v *model.OntologyVersion, _ *model.OntologyGeneration, d *ontologyagent.Definition) {
			v.Source = model.OntologySourceManual
			d.PortableRevision, d.ParentVersionID = true, "original"
		}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, db := generationService(t, 20)
			cfg := aiConfig(modeLocal, true)
			cfg.Foundry.AI.PortableDraftModel = "different:tag"
			s.deps.AI = deployment(t, cfg)
			sets := []string{"set"}
			g := &model.OntologyGeneration{ID: "gen", WorkspaceID: "ws-1", OntologyID: "ont-1",
				Status: model.OntologyGenerationSucceeded, Input: model.OntologyGenerationInput{
					DocumentSetIDs: sets, PortableDraftModel: "original:tag", PortableDocuments: []string{"pdf"},
				}}
			v := &model.OntologyVersion{ID: "saved", WorkspaceID: g.WorkspaceID, OntologyID: g.OntologyID,
				Format: model.OntologyFormatAgentBundle, Source: model.OntologySourceGenerated, GenerationID: &g.ID, DocumentSetIDs: &sets}
			g.ResultVersionID = &v.ID
			def := ontologyagent.Definition{Format: "agent_bundle", Status: ontologyagent.StatusDone, Draft: json.RawMessage(
				`{"strandcase_document_draft":{"version":1,"set_id":"set","passages":{"type.Order":{"doc_id":"pdf"}}}}`)}
			if tc.change != nil {
				tc.change(v, g, &def)
			}
			var err error
			v.Definition, err = json.Marshal(def)
			require.NoError(t, err)
			db.generations = append(db.generations, g)
			db.versions = append(db.versions, v)
			req := &foundryv1.ReviseOntologyVersionRequest{WorkspaceId: "ws-1", OntologyId: "ont-1", VersionId: v.ID,
				Edits: []*foundryv1.OntologyEdit{put("extraction.documents", "[extractions.documents]")}, DryRun: true}
			_, err = s.ReviseOntologyVersion(context.Background(), req)
			if !tc.accepted {
				require.Equal(t, codes.FailedPrecondition, status.Code(err))
				require.Len(t, db.generations, 1)
				return
			}
			require.NoError(t, err)
			require.Len(t, db.generations, 2)
			queued := db.generations[1].Input
			require.Equal(t, "different:tag", queued.PortableDraftModel)
			require.Equal(t, g.Input.PortableDocuments, queued.PortableDocuments)
			require.Equal(t, sets, queued.DocumentSetIDs)
			require.True(t, queued.Revise.DryRun)
			require.Equal(t, v.ID, queued.Revise.ParentVersionID)
		})
	}
}
