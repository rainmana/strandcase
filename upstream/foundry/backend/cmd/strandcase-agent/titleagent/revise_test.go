// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"reflect"
	"strings"
	"testing"

	"github.com/BurntSushi/toml"
	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent/contracttest"
	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type revisionTestView struct {
	OntologyTOML string          `json:"ontology_toml"`
	MappingsTOML string          `json:"mappings_toml"`
	Provenance   draftProvenance `json:"strandcase_document_draft"`
	Draft        struct {
		Rev   int
		Items map[string]draftReviewItem
	}
}

var revisionProposal = strings.Replace(citedProposal, `"links":[`, `"links":[{"name":"hosts","from":"Observatory","to":"Lab","description":"Hosts a lab.","doc_id":"note","quote":"Alder Lab"},`, 1)

func revisionFixture(t *testing.T, proposal string) (*Server, ontologyagent.ReviseDefinition) {
	t.Helper()
	ollama := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Errorf("offline revision contacted %s", r.URL.Path)
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	t.Cleanup(ollama.Close)
	s, err := New(ollama.URL, testModel)
	if err != nil {
		t.Fatal(err)
	}
	root, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { root.Close() })
	s.EnableDrafts(root)

	raw, err := renderDraft(proposal, "exhibits", []draftDocument{{ID: "note", Text: "Résumé\n\fÉvidence: Alder Lab sponsors Birch Observatory."}}, tokenUsage{})
	if err != nil {
		t.Fatal(err)
	}
	turn, err := ontologyagent.DecodeTurnResult(raw)
	if err != nil {
		t.Fatal(err)
	}
	// Generator.Run stores questions separately from the draft view.
	var view map[string]json.RawMessage
	if err := json.Unmarshal(turn.Draft, &view); err != nil {
		t.Fatal(err)
	}
	var draft map[string]json.RawMessage
	if err := json.Unmarshal(view["draft"], &draft); err != nil {
		t.Fatal(err)
	}
	delete(draft, "questions")
	view["draft"], err = json.Marshal(draft)
	if err != nil {
		t.Fatal(err)
	}
	stored, err := json.Marshal(view)
	if err != nil {
		t.Fatal(err)
	}
	return s, ontologyagent.ReviseDefinition{OntologyTOML: turn.OntologyTOML, MappingsTOML: turn.MappingsTOML, DraftJSON: string(stored), QuestionsJSON: string(turn.Questions)}
}

func readRevisionTestView(t *testing.T, def ontologyagent.ReviseDefinition) revisionTestView {
	t.Helper()
	var view revisionTestView
	if err := json.Unmarshal([]byte(def.DraftJSON), &view); err != nil {
		t.Fatal(err)
	}
	return view
}

func revisionTestMapping(t *testing.T, raw string) map[string]any {
	t.Helper()
	var tree map[string]any
	if _, err := toml.Decode(raw, &tree); err != nil {
		t.Fatal(err)
	}
	return tree
}

func callTestRevision(t *testing.T, s *Server, req ontologyagent.ReviseRequest) ontologyagent.ReviseResult {
	t.Helper()
	raw, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := s.Revise(t.Context(), &pb.ReviseRequest{RequestJson: string(raw)})
	if err != nil {
		t.Fatal(err)
	}
	reply := []byte(resp.ResultJson)
	if err := contracttest.Validate(t, contracttest.Schema(t, "revise_result.json"), reply); err != nil {
		t.Fatal(err)
	}
	result, err := ontologyagent.DecodeReviseResult(reply)
	if err != nil {
		t.Fatal(err)
	}
	return result
}

func TestPortableRevisionPreservesCitedItemsAcrossTwoEdits(t *testing.T) {
	s, original := revisionFixture(t, revisionProposal)
	initial := readRevisionTestView(t, original)
	const routeID = "extraction.documents"
	input := initial.Draft.Items[routeID].TOML
	changed := strings.Replace(input, "create = true", "create = false", 1)
	parent := original
	for i, edit := range []string{changed, input} {
		req := ontologyagent.ReviseRequest{Definition: parent, Edits: model.OntologyEdits{model.OntologyPut{ItemID: routeID, TOML: edit}}}
		result := callTestRevision(t, s, req)
		if result.Status != ontologyagent.ReviseRevised {
			t.Fatalf("revision %d: %+v", i+1, result.Findings)
		}
		// The worker submits the same RPC for preview and apply. Retrying it must produce the same definition.
		if again := callTestRevision(t, s, req); !reflect.DeepEqual(again, result) {
			t.Fatal("identical input produced different revisions")
		}
		child := *result.Definition
		view := readRevisionTestView(t, child)
		if child.OntologyTOML != original.OntologyTOML || view.OntologyTOML != child.OntologyTOML || child.QuestionsJSON != original.QuestionsJSON ||
			!reflect.DeepEqual(view.Provenance, initial.Provenance) || view.Draft.Rev != initial.Draft.Rev+i+1 || len(view.Draft.Items) != len(initial.Draft.Items) {
			t.Fatal("the ontology, questions, passage anchors or draft revision is incorrect")
		}
		for id, item := range initial.Draft.Items {
			if id != routeID && !reflect.DeepEqual(view.Draft.Items[id], item) {
				t.Fatalf("cited item %s changed", id)
			}
		}
		routeItem := view.Draft.Items[routeID]
		if routeItem.Status != "user_edited" || routeItem.Basis == nil || *routeItem.Basis != "process" {
			t.Fatal("the revised route must identify a user edit with a process basis")
		}
		wantMappings := strings.Replace(original.MappingsTOML, input, edit, 1)
		if view.MappingsTOML != child.MappingsTOML || !reflect.DeepEqual(revisionTestMapping(t, child.MappingsTOML), revisionTestMapping(t, wantMappings)) ||
			!reflect.DeepEqual(revisionTestMapping(t, routeItem.TOML), revisionTestMapping(t, edit)) {
			t.Fatal("the saved mappings and the review item disagree with the requested edit")
		}
		parent = child
	}
}

func TestPortableRevisionAcceptsStoredDraftWithNoLinks(t *testing.T) {
	const proposal = `{"types":[{"name":"Lab","description":"A lab.","doc_id":"note","quote":"Alder Lab"}],"links":[]}`
	s, def := revisionFixture(t, proposal)
	view := readRevisionTestView(t, def)
	route := strings.Replace(view.Draft.Items["extraction.documents"].TOML, "create = true", "create = false", 1)
	req := ontologyagent.ReviseRequest{Definition: def, Edits: model.OntologyEdits{model.OntologyPut{ItemID: "extraction.documents", TOML: route}}}
	result := callTestRevision(t, s, req)
	if result.Status != ontologyagent.ReviseRevised {
		t.Fatalf("initial edit: %+v", result.Findings)
	}

	// Simulate the database decoding and reserializing nested JSON on reload.
	req.Definition = *result.Definition
	var stored map[string]any
	if err := json.Unmarshal([]byte(req.Definition.DraftJSON), &stored); err != nil {
		t.Fatal(err)
	}
	encoded, err := json.MarshalIndent(stored, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	req.Definition.DraftJSON = string(encoded)
	req.Edits = model.OntologyEdits{model.OntologyPut{ItemID: "extraction.documents", TOML: view.Draft.Items["extraction.documents"].TOML}}
	reopened := callTestRevision(t, s, req)
	if reopened.Status != ontologyagent.ReviseRevised || !reflect.DeepEqual(revisionTestMapping(t, reopened.Definition.MappingsTOML), revisionTestMapping(t, def.MappingsTOML)) {
		t.Fatalf("reopened edit: %+v", reopened.Findings)
	}
}

func TestPortableRevisionRejectsEditsOutsideTheRoutePolicy(t *testing.T) {
	s, def := revisionFixture(t, revisionProposal)
	const routeID = "extraction.documents"
	route := readRevisionTestView(t, def).Draft.Items[routeID].TOML
	changed := strings.Replace(route, "create = true", "create = false", 1)
	for _, tc := range []struct {
		name string
		edit model.OntologyEdit
	}{
		{"edit a type", model.OntologyPut{ItemID: "type.Lab", TOML: "[types.Lab]\ndescription = 'updated'"}},
		{"remove the route", model.OntologyRemove{ItemID: routeID}},
		{"no change", model.OntologyPut{ItemID: routeID, TOML: route}},
		{"move to another set", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, `"exhibits"`, `"other"`, 1)}},
		{"remove a link", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, `"hosts", `, "", 1)}},
		{"reorder links", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, `"hosts", "sponsors"`, `"sponsors", "hosts"`, 1)}},
		{"rename a type", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, "types.Lab", "types.Library", 1)}},
		{"add another table", model.OntologyPut{ItemID: routeID, TOML: changed + "\n[unrelated]\nx = 1"}},
		{"omit the create flag", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, "create = false", "", 1)}},
		{"rename the case-sensitive create key", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, "create = false", "Create = false", 1)}},
		{"mistype create as a string", model.OntologyPut{ItemID: routeID, TOML: strings.Replace(changed, "create = false", "create = 'false'", 1)}},
		{"malformed TOML", model.OntologyPut{ItemID: routeID, TOML: "[extractions."}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			result := callTestRevision(t, s, ontologyagent.ReviseRequest{Definition: def, Edits: model.OntologyEdits{tc.edit}})
			if result.Status != ontologyagent.ReviseRefused || result.Definition != nil || len(result.Findings) == 0 {
				t.Fatalf("unsupported edit did not return a typed refusal: %s", tc.name)
			}
		})
	}
	req := ontologyagent.ReviseRequest{Definition: def, Edits: model.OntologyEdits{model.OntologyPut{ItemID: routeID, TOML: changed}}}
	for _, tc := range []struct {
		name   string
		mutate func(*ontologyagent.ReviseRequest)
		code   ontologyagent.ReviseFindingCode
	}{
		{"foreign parent", func(r *ontologyagent.ReviseRequest) {
			r.Definition.DraftJSON = strings.Replace(r.Definition.DraftJSON, "strandcase_document_draft", "foreign_draft", 1)
		}, ontologyagent.ReviseInvalidDefinition},
		{"parent mappings contradict review item", func(r *ontologyagent.ReviseRequest) {
			r.Definition.MappingsTOML = strings.Replace(r.Definition.MappingsTOML, "create = true", "create = false", 1)
		}, ontologyagent.ReviseInvalidDefinition},
		{"graph evaluation", func(r *ontologyagent.ReviseRequest) {
			r.Eval = &ontologyagent.ReviseEval{}
		}, ontologyagent.ReviseEvaluation},
	} {
		t.Run(tc.name, func(t *testing.T) {
			input := req
			tc.mutate(&input)
			result := callTestRevision(t, s, input)
			if result.Status != ontologyagent.ReviseRefused || len(result.Findings) != 1 || result.Findings[0].Code != tc.code {
				t.Fatalf("unexpected refusal: %+v", result.Findings)
			}
		})
	}

	info, err := s.GetInfo(t.Context(), &pb.GetInfoRequest{})
	if err != nil || info.GetBuild() != "strandcase-draft/2" {
		t.Fatalf("portable revision capability: %s, %v", info.GetBuild(), err)
	}
	s.EnableDrafts(nil)
	info, err = s.GetInfo(t.Context(), &pb.GetInfoRequest{})
	if err != nil || info.GetBuild() != "strandcase-title/1" {
		t.Fatalf("title-only capability: %s, %v", info.GetBuild(), err)
	}
	raw, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.Revise(t.Context(), &pb.ReviseRequest{RequestJson: string(raw)}); status.Code(err) != codes.Unimplemented {
		t.Fatalf("title-only server: %v", err)
	}
}
