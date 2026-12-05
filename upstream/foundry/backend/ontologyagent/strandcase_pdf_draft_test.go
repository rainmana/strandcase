// SPDX-License-Identifier: Apache-2.0
package ontologyagent

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/helixdb/helix-foundry/backend/document"
	"github.com/helixdb/helix-foundry/backend/store/model"
)

type portablePDFObjects struct {
	memDocuments
	opened []string
}

func (s *portablePDFObjects) Open(ctx context.Context, key string) (io.ReadCloser, error) {
	s.opened = append(s.opened, key)
	return s.memDocuments.Open(ctx, key)
}

func TestPortableDraftStagesVerifiedPDFText(t *testing.T) {
	const pdfText = "Résumé\n\fPage two: café in Lima.\n"
	const markdown = "# Notes\nA companion text."
	output := fmt.Sprintf("%x", sha256.Sum256([]byte(pdfText)))
	derived := document.TextKey("ws", "pdf", model.FoundryFileReadStandard, output)
	md := &model.FoundryDocument{
		ID: "md", MediaType: model.FoundryMediaMarkdown, S3Key: "notes", SizeBytes: int64(len(markdown)),
		SHA256: fmt.Sprintf("%x", sha256.Sum256([]byte(markdown))),
	}
	test := func(t *testing.T, change func(*model.FoundryDocument, map[string]string), wantErr error) {
		t.Helper()
		pdf := &model.FoundryDocument{
			ID: "pdf", WorkspaceID: "ws", MediaType: model.FoundryMediaPDF, S3Key: "raw-pdf",
			SizeBytes: 80 << 10, SHA256: strings.Repeat("a", 64),
			Read: &model.FoundryFileRead{Mode: model.FoundryFileReadStandard, Status: model.FoundryFileReadSucceeded, ArtifactKey: &derived, TextSHA256: &output},
		}
		objects := map[string]string{derived: pdfText, "notes": markdown, "raw-pdf": "%PDF-1.7 binary upload"}
		if change != nil {
			change(pdf, objects)
		}
		store := &portablePDFObjects{memDocuments: memDocuments{objects: objects}}
		g := Generator{WorkDir: t.TempDir(), Documents: store, DB: &memStore{
			sets:      map[string]*model.FoundryDocumentSet{"set": {ID: "set", WorkspaceID: "ws"}},
			documents: map[string][]*model.FoundryDocument{"set": {md, pdf}},
		}}
		gen := &model.OntologyGeneration{ID: "g", WorkspaceID: "ws", Input: model.OntologyGenerationInput{
			DocumentSetIDs: []string{"set"}, PortableDocuments: []string{"md", "pdf"}, PortableDraftModel: "local",
		}}
		sources, err := g.stageDocumentSets(t.Context(), gen)
		for _, key := range store.opened {
			if key != md.S3Key && key != derived {
				t.Fatalf("opened an object outside the selected PDF read or companion text: %q", key)
			}
		}
		if !errors.Is(err, wantErr) {
			t.Fatalf("stage error = %v, want %v", err, wantErr)
		}
		path := filepath.Join(g.WorkDir, "generations", "g", "pdf.txt")
		b, err := os.ReadFile(path)
		if wantErr != nil {
			if len(sources) != 0 || !os.IsNotExist(err) {
				t.Fatal("a rejected PDF became a staged source")
			}
			return
		}
		if err != nil || string(b) != pdfText || len(sources) != 1 || len(sources[0].Documents) != 2 ||
			sources[0].Documents[0].MediaType != MediaMarkdown || sources[0].Documents[1].MediaType != MediaPlainText {
			t.Fatalf("PDF bytes or mixed-source metadata changed: %q, %v, %v", b, sources, err)
		}
	}
	t.Run("reads extracted UTF-8 including its page boundaries", func(t *testing.T) { test(t, nil, nil) })
	t.Run("refuses unread PDFs", func(t *testing.T) {
		test(t, func(pdf *model.FoundryDocument, _ map[string]string) { pdf.Read.Status = model.FoundryFileReadRunning }, errPortableSourcesChanged)
	})
	t.Run("refuses missing extracted checksum", func(t *testing.T) {
		test(t, func(pdf *model.FoundryDocument, _ map[string]string) { pdf.Read.TextSHA256 = nil }, errPortableSourcesChanged)
	})
	t.Run("refuses an original used as the read artifact", func(t *testing.T) {
		test(t, func(pdf *model.FoundryDocument, _ map[string]string) { pdf.Read.ArtifactKey = &pdf.S3Key }, errPortableSourcesChanged)
	})
	t.Run("refuses a different document's artifact before opening it", func(t *testing.T) {
		test(t, func(pdf *model.FoundryDocument, _ map[string]string) {
			other := document.TextKey("ws", "another", model.FoundryFileReadStandard, output)
			pdf.Read.ArtifactKey = &other
		}, errPortableSourcesChanged)
	})
	t.Run("refuses a malformed digest in a scoped key before opening it", func(t *testing.T) {
		test(t, func(pdf *model.FoundryDocument, _ map[string]string) {
			hash := "broken"
			key := document.TextKey("ws", "pdf", model.FoundryFileReadStandard, hash)
			pdf.Read.ArtifactKey, pdf.Read.TextSHA256 = &key, &hash
		}, errPortableSourcesChanged)
	})
	t.Run("refuses changed or missing text", func(t *testing.T) {
		test(t, func(_ *model.FoundryDocument, objects map[string]string) { objects[derived] = strings.ToUpper(pdfText) }, errPortableSourcesChanged)
		test(t, func(_ *model.FoundryDocument, objects map[string]string) { delete(objects, derived) }, errPortableSourcesChanged)
	})
	t.Run("bounds the combined extracted corpus", func(t *testing.T) {
		test(t, func(_ *model.FoundryDocument, objects map[string]string) {
			objects[derived] = strings.Repeat("x", PortableDraftBytes)
		}, errPortableTextTooLarge)
	})
}

func TestPortableDraftRejectsAnotherReadableDocument(t *testing.T) {
	var docs []*model.FoundryDocument
	var pinned []string
	for i := range MaxSetDocuments {
		id := fmt.Sprint(i)
		docs = append(docs, &model.FoundryDocument{
			ID: id, MediaType: model.FoundryMediaPlainText, S3Key: "note",
			SizeBytes: 1, SHA256: fmt.Sprintf("%x", sha256.Sum256([]byte("a"))),
		})
		pinned = append(pinned, id)
	}
	// An older document can become readable after the five newer ones were pinned.
	docs = append(docs, &model.FoundryDocument{ID: "older-pdf"})
	db := &memStore{
		sets:      map[string]*model.FoundryDocumentSet{"set": {ID: "set", WorkspaceID: "ws"}},
		documents: map[string][]*model.FoundryDocument{"set": docs},
	}
	g := Generator{WorkDir: t.TempDir(), DB: db, Documents: &memDocuments{objects: map[string]string{"note": "a"}}}
	gen := &model.OntologyGeneration{ID: "g", WorkspaceID: "ws", Input: model.OntologyGenerationInput{
		DocumentSetIDs: []string{"set"}, PortableDocuments: pinned, PortableDraftModel: "local",
	}}
	if _, err := g.stageDocumentSets(t.Context(), gen); !errors.Is(err, errPortableSourcesChanged) {
		t.Fatalf("expected a changed document set, got %v", err)
	}
}
