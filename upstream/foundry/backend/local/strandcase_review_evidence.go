// SPDX-License-Identifier: Apache-2.0
package local

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strings"

	"github.com/helixdb/helix-foundry/backend/api"
	"github.com/helixdb/helix-foundry/backend/local/strandcasejev"
	directoryv1 "github.com/helixdb/helix-foundry/backend/pb/gen/go/helix/foundry/directory/v1"
	foundryv1 "github.com/helixdb/helix-foundry/backend/pb/gen/go/helix/foundry/v1"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

const ReviewEvidencePath = "/v1/strandcase/review-evidence"

type evidenceReader func(context.Context, string, string, string, string, string) (*api.StrandcaseReviewEvidence, error)

type reviewRoute struct {
	Configured bool   `json:"configured"`
	Provider   string `json:"provider,omitempty"`
	Model      string `json:"model,omitempty"`
	RouteID    string `json:"routeId,omitempty"`
}

type reviewEvaluator func(context.Context, json.RawMessage, string, string) (string, error)

// StrandcaseReviewEvidenceHandler serves only an explicit owner's evaluation of one held review.
// Reading the configured destination never contacts the model.
func StrandcaseReviewEvidenceHandler(auth *Authenticator, siteOrigin string, read evidenceReader, runner *strandcasejev.Runner) http.Handler {
	var route reviewRoute
	var evaluate reviewEvaluator
	if runner != nil {
		route = reviewRoute{Configured: true, Provider: runner.Provider, Model: runner.Model, RouteID: runner.RouteID}
		evaluate = runner.Evaluate
	}
	return reviewEvidenceHandler(auth, siteOrigin, read, route, evaluate)
}

func evidenceError(w http.ResponseWriter, code int, message string) {
	writeHost(w, code, map[string]string{"error": message})
}

func readError(w http.ResponseWriter, err error) {
	switch status.Code(err) {
	case codes.Unauthenticated:
		evidenceError(w, 401, "Owner authentication is required.")
	case codes.PermissionDenied:
		evidenceError(w, 403, "Access to this workspace is required.")
	case codes.NotFound:
		evidenceError(w, 404, "The requested ontology or review was not found.")
	case codes.FailedPrecondition, codes.Aborted:
		evidenceError(w, 409, "The load or review changed, or the source evidence is unavailable. Refresh the review.")
	case codes.InvalidArgument:
		evidenceError(w, 400, "Invalid review identifiers or statement hash.")
	case codes.ResourceExhausted:
		evidenceError(w, 413, "Review evidence exceeds the supported size.")
	case codes.Unavailable:
		evidenceError(w, 503, "Review evidence is temporarily unavailable.")
	case codes.DeadlineExceeded:
		evidenceError(w, 504, "The review evidence lookup timed out.")
	default:
		evidenceError(w, 500, "Could not read the review evidence.")
	}
}

// Decode only the exact named strings. A duplicated field, trailing value, or a
// caller-supplied quote, destination or credential must not change what is read or sent.
func reviewSelector(body io.Reader) (map[string]string, bool) {
	d := json.NewDecoder(body)
	start, err := d.Token()
	if err != nil || start != json.Delim('{') {
		return nil, false
	}
	fields := make(map[string]string, 9)
	for d.More() {
		name, err := d.Token()
		if err != nil {
			return nil, false
		}
		key, _ := name.(string)
		switch key {
		case "workspaceId", "ontologyId", "loadId", "reviewId", "statementHash", "quoteHash", "provider", "model", "routeId":
		default:
			return nil, false
		}
		var value string
		if fields[key] != "" || d.Decode(&value) != nil || strings.TrimSpace(value) == "" {
			return nil, false
		}
		fields[key] = value
	}
	end, err := d.Token()
	if err != nil || end != json.Delim('}') || d.Decode(new(any)) != io.EOF || len(fields) != 9 {
		return nil, false
	}
	return fields, model.ValidSHA256Hex(fields["statementHash"]) && model.ValidSHA256Hex(fields["quoteHash"])
}

func reviewEvidenceHandler(auth *Authenticator, siteOrigin string, read evidenceReader, route reviewRoute, evaluate reviewEvaluator) http.Handler {
	hosts := integrationHosts(siteOrigin)
	siteOrigin = strings.TrimRight(siteOrigin, "/")
	origins := http.NewCrossOriginProtection()
	_ = origins.AddTrustedOrigin(siteOrigin)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		scheme := "http://"
		if r.TLS != nil {
			scheme = "https://"
		}
		if !hosts[requestHost(r.Host)] || (r.Header.Get("Origin") != "" && r.Header.Get("Origin") != siteOrigin && r.Header.Get("Origin") != scheme+r.Host) || len(r.Header.Values("Origin")) > 1 || origins.Check(r) != nil {
			evidenceError(w, 403, "Request host or origin is not permitted.")
			return
		}
		if r.URL.Path != ReviewEvidencePath || r.URL.RawQuery != "" {
			evidenceError(w, 404, "Unknown review evidence route.")
			return
		}
		header := r.Header.Values("Authorization")
		if len(header) != 1 {
			evidenceError(w, 401, "Owner authentication is required.")
			return
		}
		ctx := metadata.NewIncomingContext(r.Context(), metadata.Pairs("authorization", header[0]))
		if !auth.verify(ctx) {
			evidenceError(w, 401, "Owner authentication is required.")
			return
		}
		switch r.Method {
		case http.MethodGet:
			if _, err := auth.gate(ctx, directoryv1.DirectoryService_Whoami_FullMethodName, &directoryv1.WhoamiRequest{}); err != nil {
				readError(w, err)
				return
			}
			writeHost(w, 200, route)
			return
		case http.MethodPost:
		default:
			w.Header().Set("Allow", "GET, POST")
			evidenceError(w, 405, "Use GET or POST.")
			return
		}
		media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
		if err != nil || media != "application/json" {
			evidenceError(w, 415, "Expected application/json.")
			return
		}
		body := http.MaxBytesReader(w, r.Body, 8<<10)
		defer body.Close()
		fields, ok := reviewSelector(body)
		if !ok {
			evidenceError(w, 400, "Expected one bounded review selector and the displayed model configuration.")
			return
		}
		request := &foundryv1.ListFoundryReviewsRequest{WorkspaceId: fields["workspaceId"], OntologyId: fields["ontologyId"]}
		ctx, err = auth.gate(ctx, foundryv1.FoundryService_ListFoundryReviews_FullMethodName, request)
		if err != nil {
			readError(w, err)
			return
		}
		if !route.Configured || evaluate == nil {
			evidenceError(w, 503, "Review evidence evaluation is not configured.")
			return
		}
		if fields["provider"] != route.Provider || fields["model"] != route.Model || fields["routeId"] != route.RouteID {
			evidenceError(w, 409, "The review model configuration changed. Refresh before sending evidence.")
			return
		}
		evidence, err := read(ctx, request.WorkspaceId, request.OntologyId, fields["loadId"], fields["reviewId"], fields["statementHash"])
		if err != nil {
			readError(w, err)
			return
		}
		quoteHash := sha256.Sum256([]byte(evidence.Quote))
		if fields["quoteHash"] != hex.EncodeToString(quoteHash[:]) {
			evidenceError(w, 409, "The source quote changed. Refresh before sending evidence.")
			return
		}
		verdict, err := evaluate(ctx, evidence.Statement, evidence.Link, evidence.Quote)
		if err != nil {
			switch {
			case errors.Is(err, strandcasejev.ErrBusy):
				evidenceError(w, 429, "The review evaluator is busy.")
			case errors.Is(err, strandcasejev.ErrInvalidEvidence):
				evidenceError(w, 422, "The stored review evidence cannot be evaluated.")
			case errors.Is(err, context.DeadlineExceeded):
				evidenceError(w, 504, "The review evaluator timed out.")
			default:
				evidenceError(w, 502, "The review evaluator did not return a valid decision.")
			}
			return
		}
		writeHost(w, 200, map[string]any{
			"verdict": verdict, "provider": route.Provider, "model": route.Model,
			"statementHash": fields["statementHash"], "loadId": fields["loadId"], "reviewId": fields["reviewId"],
			"citation": map[string]any{"documentId": evidence.DocumentID, "section": evidence.Section, "start": evidence.Start, "end": evidence.End, "quote": evidence.Quote},
		})
	})
}
