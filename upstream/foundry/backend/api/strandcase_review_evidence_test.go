// Copyright Strandcase contributors. SPDX-License-Identifier: Apache-2.0
package api

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/helixdb/helix-foundry/backend/reviewcards"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestStrandcaseReviewEvidence(t *testing.T) {
	const stored = `{"subject":{"name":"Azul","type":"Team","graph_id":"hidden"},"object":{"name":"Mar","type":"Team"},"props":{"count":9007199254740993,"odds":0.1200,"verified":false},"metadata":"hidden"}`
	const link, quote = "supports", "Azul meets Mar."
	const section = "🗒 " + quote + " Extra material."
	const start, end = len("🗒 "), len("🗒 ") + len(quote)
	hash := reviewcards.StatementHash(link, stored)

	build := func() map[string][]map[string]any {
		return map[string][]map[string]any{
			"reviews":   {{"review_key": "review-1", "reason": "unverified", "claim_key": testClaimKey, "suggested_link": link, "statement": stored, "doc_id": "d", "section": 1, "start": start, "end": end, "quote": quote}},
			"sections":  {{"ordinal": 1, "text": section}},
			"documents": {{"doc_id": "d"}},
		}
	}
	ctx := ports.WithActor(context.Background(), reviewer)
	for _, state := range []model.FoundryLoadStatus{model.FoundryLoadReady, model.FoundryLoadPartial} {
		s, db, _ := reviewService(t, "")
		db.load.Status = state
		s.deps.Graph = graphFunc(func(ctx context.Context, tenantID string, query []byte) (int, []byte, error) {
			if tenantID != "tenant-a" {
				t.Fatalf("tenant %q", tenantID)
			}
			for _, want := range []string{"strandcase_review_evidence", "review-1", "load-1", "FOUNDRY_FROM_SECTION", "FOUNDRY_IN_DOCUMENT", "FoundrySection", "FoundryDocument", "out_n"} {
				if !strings.Contains(string(query), want) {
					t.Fatalf("missing %q in %s", want, query)
				}
			}
			body, err := json.Marshal(build())
			return 200, body, err
		})
		got, err := s.StrandcaseReviewEvidence(ctx, "workspace-a", "o", "load-1", "review-1", hash)
		if err != nil || got.Link != link || got.Quote != quote || got.DocumentID != "d" || got.Section != 1 || got.Start != uint32(start) || got.End != uint32(end) {
			t.Fatalf("%s got %+v, %v", state, got, err)
		}
		want := `{"object":{"name":"Mar","type":"Team"},"props":{"count":9007199254740993,"odds":0.1200,"verified":false},"subject":{"name":"Azul","type":"Team"}}`
		if string(got.Statement) != want {
			t.Fatalf("visible relationship = %s", got.Statement)
		}
	}
	t.Run("namespace and load checked before graph", func(t *testing.T) {
		s, db, _ := reviewService(t, "")
		s.deps.Graph = graphFunc(func(context.Context, string, []byte) (int, []byte, error) {
			t.Fatal("unauthorized graph read")
			return 0, nil, nil
		})
		for _, tc := range []struct {
			workspace, ontology, load string
			want                      codes.Code
		}{
			{"workspace-b", "o", "load-1", codes.NotFound}, {"workspace-a", "other", "load-1", codes.NotFound}, {"workspace-a", "o", "load-previous", codes.FailedPrecondition},
		} {
			_, err := s.StrandcaseReviewEvidence(ctx, tc.workspace, tc.ontology, tc.load, "review-1", hash)
			if status.Code(err) != tc.want {
				t.Fatalf("%+v: %v", tc, err)
			}
		}
		db.load.Status = model.FoundryLoadWriting
		_, err := s.StrandcaseReviewEvidence(ctx, "workspace-a", "o", "load-1", "review-1", hash)
		if status.Code(err) != codes.FailedPrecondition {
			t.Fatalf("unready load: %v", err)
		}
	})
	for name, alter := range map[string]func(map[string][]map[string]any){
		"missing review":          func(r map[string][]map[string]any) { delete(r, "reviews") },
		"duplicate review":        func(r map[string][]map[string]any) { r["reviews"] = append(r["reviews"], r["reviews"][0]) },
		"stale statement hash":    func(r map[string][]map[string]any) { r["reviews"][0]["statement"] = stored + " " },
		"other review":            func(r map[string][]map[string]any) { r["reviews"][0]["review_key"] = "other" },
		"unheld":                  func(r map[string][]map[string]any) { r["reviews"][0]["reason"] = "unresolved" },
		"missing claim identity":  func(r map[string][]map[string]any) { delete(r["reviews"][0], "claim_key") },
		"missing section":         func(r map[string][]map[string]any) { delete(r, "sections") },
		"ambiguous section":       func(r map[string][]map[string]any) { r["sections"] = append(r["sections"], r["sections"][0]) },
		"missing section ordinal": func(r map[string][]map[string]any) { delete(r["sections"][0], "ordinal") },
		"different ordinal":       func(r map[string][]map[string]any) { r["sections"][0]["ordinal"] = 2 },
		"different document":      func(r map[string][]map[string]any) { r["documents"][0]["doc_id"] = "other" },
		"missing document":        func(r map[string][]map[string]any) { delete(r, "documents") },
		"different excerpt":       func(r map[string][]map[string]any) { r["reviews"][0]["quote"] = "Azul joins Mar." },
		"missing excerpt":         func(r map[string][]map[string]any) { delete(r["reviews"][0], "quote") },
		"wrong offset units":      func(r map[string][]map[string]any) { r["reviews"][0]["start"] = 2 },
		"end beyond text":         func(r map[string][]map[string]any) { r["reviews"][0]["end"] = len(section) + 1 },
		"missing start":           func(r map[string][]map[string]any) { delete(r["reviews"][0], "start") },
		"missing end":             func(r map[string][]map[string]any) { r["reviews"][0]["end"] = nil },
		"out of range ordinal":    func(r map[string][]map[string]any) { r["sections"][0]["ordinal"] = int64(1) << 32 },
	} {
		t.Run(name, func(t *testing.T) {
			r := build()
			alter(r)
			body, err := json.Marshal(r)
			if err != nil {
				t.Fatal(err)
			}
			got, err := parseStrandcaseEvidence(body, "review-1", hash)
			if err == nil || got != nil {
				t.Fatalf("returned %+v without verified citation", got)
			}
		})
	}
}

func TestStrandcaseVisibleStatementRejectsUndisplayedFieldsAsEndpointsAndComplexProps(t *testing.T) {
	for _, stored := range []string{
		`{"Subject":{"type":"T","name":"a"},"object":{"type":"T","name":"b"}}`,
		`{"subject":{"TYPE":"T","name":"a"},"object":{"type":"T","name":"b"}}`,
		`{"subject":{"type":"T","name":"a"},"object":{"type":"T","name":"b"},"props":{"extra":{"hidden":true}}}`,
		`{"subject":{"type":"T","name":"a"},"object":{"type":"T","name":"b"},"props":{"nested":[]}}`,
	} {
		if got, err := visibleRelationshipStatement(stored); got != nil || err == nil {
			t.Errorf("unsupported claim accepted: %s", got)
		}
	}
}
