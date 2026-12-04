// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent/contracttest"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const testDocument = "Érable Studio restores maps of Hà Nội."

// Build the real worker's request with its platform-specific staging path and fingerprint.
func sampleTurn(t *testing.T, fixture *probeFixture) (ontologyagent.TurnRequest, *os.Root) {
	t.Helper()
	root, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { root.Close() })
	fixture.EnableDrafts(root)
	dir := filepath.Join("generations", "g-1")
	if err := root.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "doc-1.md")
	if err := root.WriteFile(path, []byte(testDocument), 0600); err != nil {
		t.Fatal(err)
	}
	setHash := sha256.Sum256([]byte(fmt.Sprintf("doc-1 %x\n", sha256.Sum256([]byte(testDocument)))))
	src := ontologyagent.Source{Kind: ontologyagent.SourceDocuments, ID: "set-1", Fingerprint: fmt.Sprintf("%x", setHash), DisplayName: "Notes",
		Documents: []ontologyagent.DocumentFile{{DocID: "doc-1", Path: path, Title: "Restoration", MediaType: ontologyagent.MediaMarkdown}}}
	model := ontologyagent.ModelSpec{Name: testModel, Price: ontologyagent.PriceFree{}}
	return ontologyagent.TurnRequest{SessionID: "g-1", RequestID: "g-1",
		Sources: []ontologyagent.Source{src}, Input: ontologyagent.Start{Workflow: "Model the work in the note.", Goals: []string{}},
		Limits: ontologyagent.Limits{MaxSteps: 1, MaxWallSecs: 5},
		Models: ontologyagent.TurnModels{Endpoint: ontologyagent.Endpoint{Provider: ontologyagent.Ollama{BaseURL: fixture.base}, CallTimeoutSecs: 5},
			Draft: model, Extract: model, Verify: model}}, root
}

func TestFoundryClientDraftAndProbe(t *testing.T) {
	x := newInferenceFixture(t, func(user string) string {
		var prompt struct {
			Documents []draftDocument `json:"documents"`
		}
		if err := json.Unmarshal([]byte(user), &prompt); err != nil || len(prompt.Documents) != 1 {
			t.Error("invalid draft prompt")
			return "{}"
		}
		doc := prompt.Documents[0]
		if doc.ID == "doc-1" && doc.Text != testDocument {
			t.Error("model received different document bytes")
		}
		proposal, _ := json.Marshal(map[string]any{"types": []map[string]string{{"name": "Studio", "description": "A place of work.", "doc_id": doc.ID, "quote": doc.Text}}, "links": []any{}})
		return string(proposal)
	})
	req, _ := sampleTurn(t, x)
	result := x.call(t, x.req(ontologyagent.ProbeDraft, ontologyagent.ProbeAsk, ontologyagent.ProbeTitle))
	if !result.Checks[0].Passed || result.Checks[1].Passed || !result.Checks[2].Passed ||
		result.Usage.Input != 43 || result.Usage.Output != 24 {
		t.Fatalf("wrong roles or usage: %+v", result)
	}
	body, _ := json.Marshal(req)
	if err := contracttest.Validate(t, contracttest.Schema(t, "turn_request.json"), body); err != nil {
		t.Fatal(err)
	}
	var events []string
	raw, err := x.client.Turn(t.Context(), body, ontologyagent.ModelKey{}, func(event json.RawMessage) {
		if err := contracttest.Validate(t, contracttest.Schema(t, "event.json"), event); err != nil {
			t.Error(err)
		}
		var e struct{ Event string }
		json.Unmarshal(event, &e)
		events = append(events, e.Event)
	})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(events, ",") != "turn_started,usage,turn_finished" {
		t.Fatal(events)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "turn_result.json"), raw); err != nil {
		t.Fatal(err)
	}
	turn, err := ontologyagent.DecodeTurnResult(raw)
	if err != nil || turn.Status.Kind != ontologyagent.StatusDone || !strings.Contains(turn.OntologyTOML, "[types.Studio]") || turn.Usage.Input != 31 ||
		!strings.Contains(string(turn.Draft), testDocument) {
		t.Fatal("unexpected document draft", err)
	}
}

func TestTurnRefusesOutOfScopeSourcesBeforeCallingModel(t *testing.T) {
	x := newProbeFixture(t)
	req, root := sampleTurn(t, x)
	original := req.Sources[0].Documents[0]
	try := func() {
		t.Helper()
		raw, _ := json.Marshal(req)
		_, err := x.client.Turn(t.Context(), raw, ontologyagent.ModelKey{}, func(json.RawMessage) {})
		if err == nil || x.calls.Load() != 0 {
			t.Fatalf("unexpected accepted source or model call: %v", err)
		}
	}
	req.Sources[0].Documents[0].Path = "../secrets/site-token"
	try()
	req.Sources[0].Documents[0] = original
	req.Sources[0].Fingerprint = strings.Repeat("0", 64)
	try()
	if err := root.WriteFile(original.Path, []byte(strings.Repeat("a", maxDocumentBytes+1)), 0600); err != nil {
		t.Fatal(err)
	}
	try()
	if err := root.Remove(original.Path); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(t.TempDir(), "private"), filepath.Join(root.Name(), original.Path)); err == nil {
		try()
	}
	// An existing title-only server retains its original capability boundary.
	x.EnableDrafts(nil)
	raw, _ := json.Marshal(req)
	_, err := x.client.Turn(t.Context(), raw, ontologyagent.ModelKey{}, func(json.RawMessage) {})
	if status.Code(err) != codes.Unimplemented {
		t.Fatal(err)
	}
}

func TestTurnReportsInventedQuoteAsModelFailure(t *testing.T) {
	x := newInferenceFixture(t, func(string) string {
		return `{"types":[{"name":"Studio","description":"A studio.","doc_id":"doc-1","quote":"Nowhere in the note."}],"links":[]}`
	})
	req, _ := sampleTurn(t, x)
	req.RequestID = "distinct-retry-key"
	raw, _ := json.Marshal(req)
	result, err := x.client.Turn(t.Context(), raw, ontologyagent.ModelKey{}, func(json.RawMessage) {})
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "turn_result.json"), result); err != nil {
		t.Fatal(err)
	}
	turn, err := ontologyagent.DecodeTurnResult(result)
	if err != nil || turn.Status.Kind != ontologyagent.StatusModelFailed || turn.Status.Failure != ontologyagent.ModelMalformed ||
		turn.Usage.Output != 21 || turn.OntologyTOML != "" || strings.Contains(string(result), "Nowhere") || strings.Contains(string(result), "strandcase_document_draft") {
		t.Fatal("model failed to supply a real quotation", err)
	}
}
