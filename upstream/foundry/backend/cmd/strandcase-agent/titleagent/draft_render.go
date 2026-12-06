// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Only the proposed names, descriptions and evidence come from the model.
// The agent owns the TOML structure, route scope, review state and link endpoints.
type draftProposalItem struct {
	Name        string `json:"name"`
	Description string `json:"description"`
	DocID       string `json:"doc_id"`
	Quote       string `json:"quote"`
}

type draftProposalLink struct {
	draftProposalItem
	From string `json:"from"`
	To   string `json:"to"`
}

var (
	draftTypeName = regexp.MustCompile(`^[A-Z][A-Za-z0-9_]{0,63}$`)
	draftLinkName = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}$`)
)

func boundedDraftText(s string, max int, multiline bool) bool {
	return len(s) <= max && strings.TrimSpace(s) != "" && utf8.ValidString(s) &&
		strings.IndexFunc(s, func(r rune) bool {
			return unicode.IsControl(r) && !(multiline && (r == '\t' || r == '\n' || r == '\r'))
		}) < 0
}

type stagedText struct {
	text string
	hash string
}

func (item draftProposalItem) passage(documents map[string]stagedText) (draftPassage, bool) {
	doc, ok := documents[item.DocID]
	if !ok || !boundedDraftText(item.Description, 512, true) || !boundedDraftText(item.Quote, 512, true) {
		return draftPassage{}, false
	}
	// A quote can occur more than once. Anchor its first exact occurrence
	// using a half-open byte range into the staged UTF-8 text.
	start := strings.Index(doc.text, item.Quote)
	if start < 0 {
		return draftPassage{}, false
	}
	return draftPassage{DocID: item.DocID, Quote: item.Quote, SHA256: doc.hash, StartByte: start, EndByte: start + len(item.Quote)}, true
}

// JSON basic strings also work in TOML for the validated UTF-8 text accepted here.
func tomlString(s string) string {
	quote, _ := json.Marshal(s)
	return string(quote)
}

// Foundry preserves the rendered view in the saved version. Carry source
// identities separately from the human-readable rationale so a review can
// reopen the original document without treating model text as a link.
type draftPassage struct {
	DocID     string `json:"doc_id"`
	Quote     string `json:"quote"`
	SHA256    string `json:"sha256"`
	StartByte int    `json:"start_byte"`
	EndByte   int    `json:"end_byte"`
}

type draftProvenance struct {
	Version  int                     `json:"version"`
	SetID    string                  `json:"set_id"`
	Passages map[string]draftPassage `json:"passages"`
}

type draftReviewItem struct {
	TOML        string   `json:"toml"`
	Status      string   `json:"status"`
	Rationale   string   `json:"rationale"`
	Serves      []string `json:"serves"`
	EvidenceIDs []string `json:"evidence_ids"`
	Basis       *string  `json:"basis"`
	Pending     *string  `json:"pending"`
}

func proposedItem(toml, rationale string) draftReviewItem {
	// Foundry reserves evidence_ids for stored tool results. This adapter reads
	// selected document text directly, so its source quotation lives in rationale.
	return draftReviewItem{TOML: toml, Status: "proposed", Rationale: rationale,
		Serves: []string{"probe"}, EvidenceIDs: []string{}}
}

func typeSnippet(name, description string) string {
	return fmt.Sprintf("[types.%s]\ndescription = %s\n", name, tomlString(description))
}

func linkSnippet(name, from, to, description string) string {
	return fmt.Sprintf("[links.%s]\nfrom = %s\nto = %s\ndescription = %s\n",
		name, tomlString(from), tomlString(to), tomlString(description))
}

const draftMappingsHeader = "version = \"draft\"\nontology = \"draft\"\n\n"

type routeType struct {
	name   string
	create bool
}

func documentRoute(setID string, links []string, types []routeType) string {
	quoted := make([]string, len(links))
	for i, link := range links {
		quoted[i] = tomlString(link)
	}
	var route strings.Builder
	fmt.Fprintf(&route, "[extractions.documents]\ndocuments = [%s]\nlinks = [%s]\n",
		tomlString(setID), strings.Join(quoted, ", "))
	for _, item := range types {
		fmt.Fprintf(&route, "\n[extractions.documents.types.%s]\ncreate = %t\n", item.name, item.create)
	}
	return route.String()
}

func renderDraft(content string, setID string, documents []draftDocument, usage tokenUsage) ([]byte, error) {
	var proposal struct {
		Types []draftProposalItem `json:"types"`
		Links []draftProposalLink `json:"links"`
	}
	if len(content) > 64<<10 || !utf8.ValidString(content) || !strict([]byte(content), &proposal) ||
		len(proposal.Types) == 0 || len(proposal.Types) > 16 || proposal.Links == nil || len(proposal.Links) > 32 {
		return nil, errors.New("invalid model draft proposal")
	}
	if !boundedDraftText(setID, 256, false) {
		return nil, errors.New("invalid draft document set")
	}
	source := make(map[string]stagedText, len(documents))
	for _, doc := range documents {
		if _, duplicate := source[doc.ID]; duplicate || !boundedDraftText(doc.ID, 256, false) {
			return nil, errors.New("invalid draft document identity")
		}
		sum := sha256.Sum256([]byte(doc.Text))
		source[doc.ID] = stagedText{text: doc.Text, hash: hex.EncodeToString(sum[:])}
	}

	items := make(map[string]draftReviewItem)
	passages := make(map[string]draftPassage)
	var ontology strings.Builder
	ontology.WriteString("version = \"draft\"\n")
	add := func(id, snippet string, passage draftPassage) {
		items[id] = proposedItem(snippet, "Document "+passage.DocID+": "+passage.Quote)
		passages[id] = passage
		ontology.WriteString("\n" + snippet)
	}
	for _, item := range proposal.Types {
		id := "type." + item.Name
		passage, cited := item.passage(source)
		if _, exists := items[id]; exists || !draftTypeName.MatchString(item.Name) || !cited {
			return nil, errors.New("invalid draft type or cited passage")
		}
		add(id, typeSnippet(item.Name, item.Description), passage)
	}
	linkNames := make([]string, 0, len(proposal.Links))
	for _, link := range proposal.Links {
		id := "link." + link.Name
		passage, cited := link.passage(source)
		_, from := items["type."+link.From]
		_, to := items["type."+link.To]
		if _, exists := items[id]; exists || !draftLinkName.MatchString(link.Name) || !from || !to || !cited {
			return nil, errors.New("invalid draft link, endpoint or cited passage")
		}
		add(id, linkSnippet(link.Name, link.From, link.To, link.Description), passage)
		linkNames = append(linkNames, link.Name)
	}

	types := make([]routeType, len(proposal.Types))
	for i, item := range proposal.Types {
		types[i] = routeType{name: item.Name, create: true}
	}
	route := documentRoute(setID, linkNames, types)
	items["extraction.documents"] = proposedItem(route,
		"The cited document passages support the proposed types and links in document set "+setID+".")
	summary := fmt.Sprintf("Drafted %d types and %d links for review.", len(proposal.Types), len(proposal.Links))
	mappings := draftMappingsHeader + route
	view := draftView(1, items, ontology.String(), mappings)
	view["strandcase_document_draft"] = draftProvenance{Version: 1, SetID: setID, Passages: passages}
	return encodeDraftResult("done", view, &summary, usage)
}

// The contract requires a draft view and usage even when a model failed.
func draftView(revision int, items map[string]draftReviewItem, ontology, mappings string) map[string]any {
	draft := map[string]any{
		"rev": revision, "base_version": nil, "items": items, "left_out": []any{}, "questions": []any{},
		"acknowledged": []any{}, "lint": []any{},
	}
	return map[string]any{"draft": draft, "ontology_toml": ontology, "mappings_toml": mappings}
}

func encodeDraftResult(status any, view map[string]any, summary *string, usage tokenUsage) ([]byte, error) {
	return json.Marshal(map[string]any{
		"status": status, "bundle": nil, "state": map[string]any{}, "summary": summary, "usage": usage, "draft": view,
	})
}
