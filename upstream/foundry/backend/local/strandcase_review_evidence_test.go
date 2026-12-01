// SPDX-License-Identifier: Apache-2.0
package local

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/helixdb/helix-foundry/backend/api"
	"github.com/helixdb/helix-foundry/backend/local/strandcasejev"
	"github.com/helixdb/helix-foundry/backend/ports"
	"github.com/stretchr/testify/require"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestStrandcaseReviewEvidence(t *testing.T) {
	const quote = "Person A met Person B at the gallery."
	const statement = `{"subject":{"type":"Person","name":"A"},"object":{"type":"Person","name":"B"}}`
	hash := strings.Repeat("a", 64)
	route := reviewRoute{true, "compatible (http://127.0.0.1:1234)", "jev-test", "launch-1"}
	selector := map[string]string{"workspaceId": "ws", "ontologyId": "o", "loadId": "load", "reviewId": "review", "statementHash": hash, "quoteHash": fmt.Sprintf("%x", sha256.Sum256([]byte(quote))), "provider": route.Provider, "model": route.Model, "routeId": route.RouteID}
	data, _ := json.Marshal(selector)
	body := string(data)
	reads, evaluations := 0, 0
	var lookupErr, modelErr error
	read := func(ctx context.Context, ws, o, l, r, h string) (*api.StrandcaseReviewEvidence, error) {
		reads++
		actor, ok := ports.ActorFrom(ctx)
		require.True(t, ok)
		require.Equal(t, ports.SourceUser, actor.Source)
		require.Equal(t, "owner", actor.UserID)
		require.Equal(t, "ws", actor.WorkspaceID)
		require.Equal(t, []string{"ws", "o", "load", "review", hash}, []string{ws, o, l, r, h})
		return &api.StrandcaseReviewEvidence{Statement: json.RawMessage(statement), Link: "MET", Quote: quote, DocumentID: "d", Section: 0, Start: 8, End: 44}, lookupErr
	}
	evaluate := func(ctx context.Context, s json.RawMessage, link, q string) (string, error) {
		evaluations++
		require.JSONEq(t, statement, string(s))
		require.Equal(t, "MET", link)
		require.Equal(t, quote, q)
		return "insufficient", modelErr
	}
	auth := newAuth(t, testDirectory())
	h := reviewEvidenceHandler(auth, "http://localhost:3000", read, route, evaluate)
	send := func(handler http.Handler, method, doc, auth string, edit func(*http.Request)) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(method, "http://127.0.0.1:8081"+ReviewEvidencePath, strings.NewReader(doc))
		req.Header.Set("Content-Type", "application/json")
		if auth != "" {
			req.Header.Set("Authorization", "Bearer "+auth)
		}
		if edit != nil {
			edit(req)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, req)
		require.Equal(t, "no-store", w.Header().Get("Cache-Control"))
		return w
	}
	expect := func(method, doc, auth string, edit func(*http.Request), code int) {
		t.Helper()
		w := send(h, method, doc, auth, edit)
		require.Equal(t, code, w.Code, w.Body.String())
		require.NotContains(t, w.Body.String(), token)
	}
	disabled := StrandcaseReviewEvidenceHandler(auth, "http://localhost:3000", read, nil)
	w := send(disabled, "GET", "", token, nil)
	require.Equal(t, 200, w.Code)
	require.JSONEq(t, `{"configured":false}`, w.Body.String())
	require.Equal(t, 503, send(disabled, "POST", body, token, nil).Code)
	expect("GET", "", "", nil, 401)
	expect("POST", body, "bad", nil, 401)
	expect("POST", body, "", func(r *http.Request) { r.Header.Set("x-helix-user-id", "owner") }, 401)
	expect("POST", body, token, func(r *http.Request) { r.Header.Add("Authorization", "Bearer duplicate") }, 401)
	expect("GET", "", token, func(r *http.Request) { r.Header.Set("Origin", "https://offsite.example") }, 403)
	expect("POST", body, token, func(r *http.Request) { r.Host = "rebound.example:8081" }, 403)
	expect("POST", body, token, func(r *http.Request) { r.Header.Set("Sec-Fetch-Site", "cross-site") }, 403)
	expect("POST", body, token, func(r *http.Request) { r.Header.Set("Content-Type", "text/plain") }, 415)
	expect("POST", body, token, func(r *http.Request) { r.URL.RawQuery = "target=https://offsite.example" }, 404)
	expect("PATCH", body, token, nil, 405)
	w = send(h, "GET", "", token, nil)
	require.JSONEq(t, `{"configured":true,"provider":"compatible (http://127.0.0.1:1234)","model":"jev-test","routeId":"launch-1"}`, w.Body.String())
	for _, bad := range []string{
		body + `{}`, strings.Replace(body, `"workspaceId"`, `"WorkspaceId"`, 1),
		strings.Replace(body, `"reviewId"`, `"reviewId":"duplicate","reviewId"`, 1),
		strings.Replace(body, `"reviewId"`, `"quote":"forged","reviewId"`, 1),
		strings.Replace(body, `"model"`, `"url":"https://offsite.example","model"`, 1),
		strings.Replace(body, `"provider"`, `"apiKey":"caller-key","provider"`, 1),
		strings.Replace(body, `"review"`, `null`, 1), strings.Repeat(" ", 9000) + body,
		strings.Replace(body, hash, strings.ToUpper(hash), 1),
	} {
		expect("POST", bad, token, nil, 400)
	}
	for _, field := range []string{"model", "provider", "routeId"} {
		old := selector[field]
		selector[field] = "changed"
		b, _ := json.Marshal(selector)
		expect("POST", string(b), token, nil, 409)
		selector[field] = old
	}
	expect("POST", strings.Replace(body, `"o"`, `"wrong"`, 1), token, nil, 404)
	expect("POST", strings.Replace(body, `"ws"`, `"gone"`, 1), token, nil, 403)
	require.Zero(t, reads)
	require.Zero(t, evaluations)
	expect("POST", strings.Replace(body, selector["quoteHash"], strings.Repeat("9", 64), 1), token, nil, 409)
	require.Equal(t, 1, reads)
	require.Zero(t, evaluations)
	for _, failure := range []struct {
		code codes.Code
		http int
	}{{codes.NotFound, 404}, {codes.FailedPrecondition, 409}, {codes.Internal, 500}} {
		lookupErr = status.Error(failure.code, "private-db-diagnostic")
		w = send(h, "POST", body, token, nil)
		require.Equal(t, failure.http, w.Code)
		require.NotContains(t, w.Body.String(), "private-db-diagnostic")
		require.NotContains(t, w.Body.String(), quote)
	}
	lookupErr = nil
	require.Zero(t, evaluations)
	w = send(h, "POST", body, token, func(r *http.Request) {
		r.Header.Set("Origin", "http://localhost:3000")
		r.Header.Set("X-Helix-User-Id", "impostor")
	})
	require.Equal(t, 200, w.Code, w.Body.String())
	require.JSONEq(t, fmt.Sprintf(`{"verdict":"insufficient","provider":"%s","model":"%s","statementHash":"%s","loadId":"load","reviewId":"review","citation":{"documentId":"d","section":0,"start":8,"end":44,"quote":"%s"}}`, route.Provider, route.Model, hash, quote), w.Body.String())
	for _, failure := range []struct {
		err  error
		code int
	}{
		{errors.New("provider echoed a private quote and endpoint"), 502},
		{strandcasejev.ErrBusy, 429}, {strandcasejev.ErrInvalidEvidence, 422}, {context.DeadlineExceeded, 504},
	} {
		modelErr = failure.err
		w = send(h, "POST", body, token, nil)
		require.Equal(t, failure.code, w.Code)
		require.NotContains(t, w.Body.String(), "private quote")
		require.NotContains(t, w.Body.String(), quote)
	}
	require.Equal(t, 5, evaluations)
}
