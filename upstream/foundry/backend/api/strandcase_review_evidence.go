// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"encoding/json"
	"strings"
	"unicode"

	"github.com/helixdb/helix-foundry/backend/reviewcards"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// StrandcaseReviewEvidence is one held relationship and the exact passage cited
// by its extraction. Offsets are UTF-8 bytes within the zero-based section.
type StrandcaseReviewEvidence struct {
	Statement               json.RawMessage
	Link, Quote, DocumentID string
	Section, Start, End     uint32
}

// StrandcaseReviewEvidence reads the same current, servable load as the review
// queue. The local route authorizes the caller before entering this method.
func (s *Service) StrandcaseReviewEvidence(ctx context.Context, workspaceID, ontologyID, loadID, reviewID, statementHash string) (*StrandcaseReviewEvidence, error) {
	if loadID == "" || reviewID == "" || len(reviewID) > maxReviewKeyBytes || strings.ContainsFunc(reviewID, unicode.IsControl) || !model.ValidSHA256Hex(statementHash) {
		return nil, status.Error(codes.InvalidArgument, "a load, review key and lowercase SHA-256 statement hash are required")
	}
	o, err := s.liveFoundryOntology(ctx, workspaceID, ontologyID)
	if err != nil {
		return nil, err
	}
	load, err := s.currentReviewLoad(ctx, o)
	if err != nil {
		return nil, err
	}
	if load.ID != loadID {
		return nil, status.Error(codes.FailedPrecondition, "the current load changed; reopen the review")
	}
	if s.deps.Graph == nil {
		return nil, status.Error(codes.Unavailable, "graph reads are not available here")
	}
	query, err := strandcaseEvidenceQuery(loadID, reviewID)
	if err != nil {
		return nil, err
	}
	code, body, err := s.deps.Graph.ReadQuery(ctx, o.TenantID, query)
	if err != nil {
		return nil, err
	}
	if code != 200 {
		return nil, status.Error(codes.Unavailable, "could not read the review graph")
	}
	return parseStrandcaseEvidence(body, reviewID, statementHash)
}

// Read one graph snapshot. Every vertex stays in the requested load. An edge
// may lack its optional load stamp, but a conflicting one cannot bridge the
// citation. Keeping two results distinguishes a unique match from an
// ambiguous review or citation without retrieving the rest of the graph.
func strandcaseEvidenceQuery(load, review string) ([]byte, error) {
	type ast = map[string]any
	entry := func(name string, root ast) ast { return ast{"query": ast{"name": name, "root": root}} }
	nodes := func(name string) ast { return ast{"nodes": ast{"reference": ast{"var": name}}} }
	limit := func(input ast) ast { return ast{"limit": ast{"input": input, "count": ast{"literal": 2}}} }
	scope := func(label string, extra ...ast) ast {
		return ast{"and": ast{"predicates": append([]ast{eqConstant("foundry_load", load), eqConstant("$label", label)}, extra...)}}
	}
	next := func(from, edge, label string) ast {
		edges := ast{"out_e": ast{"input": nodes(from), "label": edge}}
		sameOrUnstamped := ast{"or": ast{"predicates": []ast{
			eqConstant("foundry_load", load), {"is_null": ast{"property": "foundry_load"}},
		}}}
		inLoad := ast{"where": ast{"input": edges, "predicate": sameOrUnstamped}}
		targets := ast{"out_n": ast{"input": inLoad}}
		return limit(ast{"where": ast{"input": targets, "predicate": scope(label)}})
	}
	project := func(from string, properties ...string) ast {
		return ast{"value_map": ast{"input": nodes(from), "properties": properties}}
	}
	entries := []ast{
		entry("r", limit(ast{"nodes_where": ast{"predicate": scope("FoundryReview", eqConstant("review_key", review))}})),
		entry("s", next("r", "FOUNDRY_FROM_SECTION", "FoundrySection")),
		entry("d", next("s", "FOUNDRY_IN_DOCUMENT", "FoundryDocument")),
		entry("reviews", project("r", "review_key", "reason", "claim_key", "suggested_link", "statement", "doc_id", "section", "start", "end", "quote")),
		entry("sections", project("s", "ordinal", "text")),
		entry("documents", project("d", "doc_id")),
	}
	return json.Marshal(ast{"request_type": "read", "query_name": "strandcase_review_evidence", "query": ast{
		"read": ast{"entries": entries, "returns": []string{"reviews", "sections", "documents"}},
	}})
}

func parseStrandcaseEvidence(body []byte, reviewID, statementHash string) (*StrandcaseReviewEvidence, error) {
	var rows struct {
		Reviews []struct {
			Key                 string `json:"review_key"`
			Reason              string
			ClaimKey            string `json:"claim_key"`
			Link                string `json:"suggested_link"`
			Statement, Quote    string
			DocumentID          string `json:"doc_id"`
			Section, Start, End *uint32
		}
		Sections []struct {
			Ordinal *uint32
			Text    string
		}
		Documents []struct {
			ID string `json:"doc_id"`
		}
	}
	if err := json.Unmarshal(body, &rows); err != nil {
		return nil, status.Error(codes.FailedPrecondition, "the graph returned malformed review evidence")
	}
	if len(rows.Reviews) == 0 {
		return nil, status.Error(codes.NotFound, "review not found in the current load")
	}
	if len(rows.Reviews) != 1 || rows.Reviews[0].Key != reviewID {
		return nil, status.Error(codes.FailedPrecondition, "the review key is ambiguous or changed")
	}
	r := rows.Reviews[0]
	if !heldReasons[r.Reason] || !model.ValidSHA256Hex(r.ClaimKey) || r.Link == "" || r.Statement == "" {
		return nil, status.Error(codes.FailedPrecondition, "the review does not hold a relationship claim")
	}
	if reviewcards.StatementHash(r.Link, r.Statement) != statementHash {
		return nil, status.Error(codes.FailedPrecondition, "the statement changed; reopen the review")
	}
	statement, err := visibleRelationshipStatement(r.Statement)
	if err != nil {
		return nil, err
	}
	if len(rows.Sections) != 1 || len(rows.Documents) != 1 || r.DocumentID == "" || rows.Documents[0].ID != r.DocumentID {
		return nil, status.Error(codes.FailedPrecondition, "the cited document and section could not be resolved uniquely")
	}
	section := rows.Sections[0]
	if r.Section == nil || section.Ordinal == nil || *section.Ordinal != *r.Section ||
		r.Start == nil || r.End == nil || *r.Start >= *r.End || uint64(*r.End) > uint64(len(section.Text)) ||
		strings.TrimSpace(r.Quote) == "" || section.Text[*r.Start:*r.End] != r.Quote {
		return nil, status.Error(codes.FailedPrecondition, "the quoted passage does not match the cited section's byte range")
	}
	return &StrandcaseReviewEvidence{Statement: statement, Link: r.Link, Quote: r.Quote, DocumentID: r.DocumentID, Section: *r.Section, Start: *r.Start, End: *r.End}, nil
}

// visibleRelationshipStatement follows the review card's case-sensitive field
// names. A provider receives only the two displayed endpoints and scalar claim
// properties. Keep numbers as raw JSON to preserve large integers and decimals.
func visibleRelationshipStatement(stored string) (json.RawMessage, error) {
	var fields map[string]json.RawMessage
	malformed := status.Error(codes.FailedPrecondition, "the statement has incomplete or unsupported relationship fields")
	if err := json.Unmarshal([]byte(stored), &fields); err != nil {
		return nil, malformed
	}
	visible := map[string]any{}
	for _, side := range []string{"subject", "object"} {
		var endpoint map[string]json.RawMessage
		if json.Unmarshal(fields[side], &endpoint) != nil {
			return nil, malformed
		}
		name, kind := text(endpoint, "name"), text(endpoint, "type")
		if name == "" || kind == "" {
			return nil, malformed
		}
		visible[side] = map[string]string{"type": kind, "name": name}
	}
	props := map[string]json.RawMessage{}
	if raw := fields["props"]; raw != nil {
		if err := json.Unmarshal(raw, &props); err != nil {
			return nil, malformed
		}
		for _, value := range props {
			if value[0] == '{' || value[0] == '[' {
				return nil, malformed
			}
		}
	}
	if len(props) != 0 {
		visible["props"] = props
	}
	return json.Marshal(visible)
}
