// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/BurntSushi/toml"
	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent/contracttest"
)

const citedProposal = `{
	"types": [
		{"name":"Lab","description":"A research lab.","doc_id":"note","quote":"Alder Lab"},
		{"name":"Observatory","description":"A \"telescope\" station.\n[links.fake]","doc_id":"note","quote":"Birch Observatory"}
	],
	"links":[{"name":"sponsors","from":"Lab","to":"Observatory","description":"A documented sponsorship.","doc_id":"note","quote":"Alder Lab sponsors Birch Observatory"}]
}`

func TestRenderDraftRetainsCitationsAndEscapesToml(t *testing.T) {
	// PDF reads retain form-feed page boundaries and multibyte UTF-8 in the cited byte range.
	docs := []draftDocument{{ID: "note", Text: "Résumé\n\fÉvidence: Alder Lab sponsors Birch Observatory. Alder Lab sponsors Birch Observatory."}}
	const setID = `decisions-"2026"`
	raw, err := renderDraft(citedProposal, setID, docs, tokenUsage{Input: 12, Output: 25})
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "turn_result.json"), raw); err != nil {
		t.Fatal(err)
	}
	turn, err := ontologyagent.DecodeTurnResult(raw)
	if err != nil {
		t.Fatal(err)
	}
	if turn.Status.Kind != ontologyagent.StatusDone || len(turn.Bundle) != 0 || turn.DraftRev != 1 || turn.Usage.Output != 25 {
		t.Fatal("unexpected draft lifecycle or usage")
	}
	var ontology struct {
		Version string
		Types   map[string]struct{ Description string }
		Links   map[string]struct{ From, To string }
	}
	if _, err := toml.Decode(turn.OntologyTOML, &ontology); err != nil {
		t.Fatal(err)
	}
	if ontology.Version != "draft" || len(ontology.Types) != 2 || len(ontology.Links) != 1 ||
		ontology.Types["Observatory"].Description != "A \"telescope\" station.\n[links.fake]" ||
		ontology.Links["sponsors"].From != "Lab" || ontology.Links["sponsors"].To != "Observatory" {
		t.Fatal("ontology types or typed endpoints changed in rendering")
	}
	var mappings struct {
		Ontology    string
		Extractions map[string]struct {
			Documents, Links []string
			Types            map[string]struct{ Create bool }
		}
	}
	if _, err := toml.Decode(turn.MappingsTOML, &mappings); err != nil {
		t.Fatal(err)
	}
	route := mappings.Extractions["documents"]
	if len(mappings.Extractions) != 1 || mappings.Ontology != "draft" || len(route.Documents) != 1 || route.Documents[0] != setID ||
		len(route.Links) != 1 || route.Links[0] != "sponsors" || !route.Types["Lab"].Create || !route.Types["Observatory"].Create {
		t.Fatal("unexpected document route")
	}
	var view struct {
		Draft      struct{ Items map[string]draftReviewItem }
		Provenance draftProvenance `json:"strandcase_document_draft"`
	}
	if err := json.Unmarshal(turn.Draft, &view); err != nil {
		t.Fatal(err)
	}
	if view.Provenance.Version != 1 || view.Provenance.SetID != setID || len(view.Provenance.Passages) != 3 ||
		view.Provenance.Passages["link.sponsors"] != (draftPassage{DocID: "note", Quote: "Alder Lab sponsors Birch Observatory", SHA256: "59fe1b5727cf01e3ffb02859fce89c4cf6902db8ab0c931ebddce69599a47a43", StartByte: 21, EndByte: 57}) {
		t.Fatal("structured passage references must match the proposed items")
	}
	item := view.Draft.Items["link.sponsors"]
	if len(view.Draft.Items) != 4 || item.Status != "proposed" || !strings.Contains(item.Rationale, "note: Alder Lab sponsors Birch Observatory") ||
		!strings.Contains(turn.OntologyTOML, item.TOML) || !strings.Contains(turn.MappingsTOML, view.Draft.Items["extraction.documents"].TOML) {
		t.Fatal("review items must cite the actual selected document and reproduce their snippets")
	}
}

func TestRenderDraftRefusesInvalidProposals(t *testing.T) {
	docs := []draftDocument{{ID: "note", Text: "Alder Lab sponsors Birch Observatory."}}
	for _, tc := range []struct{ name, old, replacement string }{
		{"outside document", `"doc_id":"note"`, `"doc_id":"another"`},
		{"invented quote", `"quote":"Alder Lab"`, `"quote":"Alder Lab disputes"`},
		{"empty quote", `"quote":"Alder Lab"`, `"quote":" "`},
		{"unknown endpoint", `"to":"Observatory"`, `"to":"Person"`},
		{"duplicate type", `"name":"Observatory"`, `"name":"Lab"`},
		{"TOML key injection", `"name":"Lab"`, `"name":"Lab.extra"`},
		{"oversized rationale", "A research lab.", strings.Repeat("a", 513)},
		{"unexpected field", `"name":"Lab"`, `"auto_approve":true,"name":"Lab"`},
		{"unnecessary source", `"doc_id":"note"`, `"doc_id":"note","url":"https://unused.example"`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			content := strings.Replace(citedProposal, tc.old, tc.replacement, 1)
			if raw, err := renderDraft(content, "set", docs, tokenUsage{}); err == nil || raw != nil {
				t.Fatal("invalid proposal returned an artifact")
			}
		})
	}
	if _, err := renderDraft(citedProposal, "set", append(docs, docs[0]), tokenUsage{}); err == nil {
		t.Fatal("duplicate document IDs make the source ambiguous")
	}
}

func TestRenderDraftAllowsATypeWithNoLinks(t *testing.T) {
	content := `{"types":[{"name":"Person","description":"A person.","doc_id":"n","quote":"Zoë"}],"links":[]}`
	r, err := renderDraft(content, "set", []draftDocument{{ID: "n", Text: "Zoë was present."}}, tokenUsage{})
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "turn_result.json"), r); err != nil {
		t.Fatal(err)
	}
}
