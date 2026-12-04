// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent/contracttest"
	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const testModel = "archive:local"
const goodReply = `{"model":"archive:local","done":true,"done_reason":"stop","message":{"role":"assistant","content":"Photograph collections"},"prompt_eval_count":12,"eval_count":3}`

type probeFixture struct {
	*Server
	client *ontologyagent.Client
	calls  atomic.Int32
	digest atomic.Value
	chat   atomic.Value
	show   atomic.Value
	retag  atomic.Bool
}

func newProbeFixture(t *testing.T) *probeFixture {
	t.Helper()
	return newInferenceFixture(t, nil)
}

func newInferenceFixture(t *testing.T, draft func(user string) string) *probeFixture {
	t.Helper()
	x := &probeFixture{}
	x.digest.Store(strings.Repeat("b", 64))
	x.chat.Store(goodReply)
	x.show.Store(`{"model_info":{"general.architecture":"llama","llama.context_length":8192},"capabilities":["completion"]}`)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/tags", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "" {
			t.Error("model received credentials")
		}
		json.NewEncoder(w).Encode(map[string]any{"models": []map[string]any{{"name": testModel, "digest": x.digest.Load()}}})
	})
	mux.HandleFunc("POST /api/show", func(w http.ResponseWriter, _ *http.Request) { w.Write([]byte(x.show.Load().(string))) })
	mux.HandleFunc("POST /api/chat", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "" {
			t.Error("model received credentials")
		}
		var req struct {
			Model         string
			Think, Stream bool
			Tools, Format json.RawMessage
			Options       struct {
				Context int `json:"num_ctx"`
				Output  int `json:"num_predict"`
			}
			Messages []struct{ Role, Content string }
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil || req.Model != testModel || req.Think || req.Stream ||
			req.Tools != nil || len(req.Messages) != 2 ||
			req.Messages[0].Role != "system" || req.Messages[1].Role != "user" || req.Messages[1].Content == "" {
			t.Error("unexpected local inference wire shape")
			return
		}
		x.calls.Add(1)
		if x.retag.Load() {
			x.digest.Store(strings.Repeat("a", 64))
		}
		if draft != nil && string(req.Format) == `"json"` {
			if req.Options.Context != 8192 || req.Options.Output != 2048 {
				t.Error("unexpected draft inference limits")
			}
			json.NewEncoder(w).Encode(map[string]any{"model": testModel, "done": true, "done_reason": "stop",
				"message":           map[string]string{"role": "assistant", "content": draft(req.Messages[1].Content)},
				"prompt_eval_count": 31, "eval_count": 21})
			return
		}
		if req.Format != nil || req.Options.Context != 4096 || req.Options.Output != 128 {
			t.Error("unexpected title inference limits or format")
		}
		w.Write([]byte(x.chat.Load().(string)))
	})
	httpServer := httptest.NewServer(mux)
	t.Cleanup(httpServer.Close)
	s, err := New(httpServer.URL, testModel)
	if err != nil {
		t.Fatal(err)
	}
	x.Server = s
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	pb.RegisterAgentServer(server, s)
	go server.Serve(listener)
	t.Cleanup(server.Stop)
	x.client, err = ontologyagent.Dial(listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { x.client.Close() })
	return x
}

func (x *probeFixture) req(roles ...ontologyagent.ProbeRole) ontologyagent.ProbeRequest {
	req := ontologyagent.ProbeRequest{RequestID: "saved-local-setting", Endpoint: ontologyagent.Endpoint{
		Provider: ontologyagent.Ollama{BaseURL: x.base}, CallTimeoutSecs: 5, MaxCallsInFlight: 1},
		Limits: ontologyagent.ProbeLimits{MaxUSD: 0, MaxWallSecs: 5}}
	for _, role := range roles {
		req.Checks = append(req.Checks, ontologyagent.ProbeCheck{Role: role, Model: ontologyagent.ModelSpec{Name: testModel, Price: ontologyagent.PriceFree{}}})
	}
	return req
}

func (x *probeFixture) call(t *testing.T, req ontologyagent.ProbeRequest) ontologyagent.ProbeResult {
	t.Helper()
	raw, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "probe_request.json"), raw); err != nil {
		t.Fatal(err)
	}
	out, err := x.client.Probe(t.Context(), raw, ontologyagent.ModelKey{})
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "probe_result.json"), out); err != nil {
		t.Fatal(err)
	}
	roles := make([]ontologyagent.ProbeRole, 0, len(req.Checks))
	for _, c := range req.Checks {
		roles = append(roles, c.Role)
	}
	result, err := ontologyagent.DecodeProbeResult(out, roles)
	if err != nil {
		t.Fatal(err)
	}
	return result
}

func TestFoundryClientProbeMixedRoles(t *testing.T) {
	x := newProbeFixture(t)
	// Use a different order from Foundry's standard request to detect sorted responses.
	result := x.call(t, x.req(ontologyagent.ProbeAsk, ontologyagent.ProbeTitle, ontologyagent.ProbeVerify, ontologyagent.ProbeDraft, ontologyagent.ProbeExtract))
	for _, c := range result.Checks {
		if c.Role == ontologyagent.ProbeTitle {
			// Fast local probes can complete within a single platform clock tick.
			if !c.Passed || c.Reasoning || c.Seconds < 0 {
				t.Fatal("incorrect title result", c)
			}
		} else if c.Passed || c.Failure != ontologyagent.ModelUnsupported || c.Detail != ontologyagent.ProbeNoDetail {
			t.Fatal("unsupported role claimed a capability", c)
		}
	}
	if x.calls.Load() != 1 || result.Usage.Input != 12 || result.Usage.Output != 3 || result.Usage.USD != 0 ||
		result.Ollama == nil || result.Ollama.ContextLength != 8192 || result.Ollama.Digest != "sha256:"+strings.Repeat("b", 64) ||
		strings.Join(result.Ollama.Capabilities, ",") != "completion" {
		t.Fatalf("wrong observations/usage %+v", result)
	}
}

func TestProbeFailureEvidence(t *testing.T) {
	for _, tc := range []struct {
		name, reply string
		failure     ontologyagent.ModelFailure
		detail      ontologyagent.ProbeDetail
	}{
		{"wrong tool", strings.Replace(goodReply, `"content":"Photograph collections"`, `"content":"looks fine","tool_calls":[{"function":{"name":"invented","arguments":{}}}]`, 1), ontologyagent.ModelMalformed, ontologyagent.ProbeNoDetail},
		{"blank title", strings.Replace(goodReply, "Photograph collections", " ", 1), ontologyagent.ModelMalformed, ontologyagent.ProbeTextMissing},
		{"multiple lines", strings.Replace(goodReply, "Photograph collections", `first\nsecond`, 1), ontologyagent.ModelMalformed, ontologyagent.ProbeNoDetail},
		{"foreign model", strings.Replace(goodReply, testModel, "another:local", 1), ontologyagent.ModelChanged, ontologyagent.ProbeNoDetail},
		{"truncated", strings.Replace(goodReply, `"stop"`, `"length"`, 1), ontologyagent.ModelTruncated, ontologyagent.ProbeNoDetail},
	} {
		t.Run(tc.name, func(t *testing.T) {
			x := newProbeFixture(t)
			x.chat.Store(tc.reply)
			result := x.call(t, x.req(ontologyagent.ProbeTitle))
			c := result.Checks[0]
			if c.Passed || c.Failure != tc.failure || c.Detail != tc.detail || result.Usage.Input != 12 || result.Usage.Output != 3 {
				t.Fatal(c, result.Usage)
			}
		})
	}
	t.Run("unsupported context unpinned model and damaged metadata", func(t *testing.T) {
		x := newProbeFixture(t)
		r := x.req(ontologyagent.ProbeTitle)
		r.Checks[0].Model.ContextTokens = 65536
		if f := x.call(t, r).Failed(); f == nil || f.Detail != ontologyagent.ProbeContextTooSmall {
			t.Fatal(f)
		}
		r.Checks[0].Model.ContextTokens = 0
		r.Checks[0].Model.Name = "different:local"
		if f := x.call(t, r).Failed(); f == nil || f.Failure != ontologyagent.ModelUnsupported {
			t.Fatal(f)
		}
		x.show.Store(`{"model_info":{"general.architecture":"llama","vision.context_length":8192},"capabilities":["completion"]}`)
		if f := x.call(t, x.req(ontologyagent.ProbeTitle)).Failed(); f == nil || f.Failure != ontologyagent.ModelMalformed {
			t.Fatal(f)
		}
		if x.calls.Load() != 0 {
			t.Fatal("unsatisfiable checks invoked inference")
		}
	})
}

func TestProbeRequestBoundaries(t *testing.T) {
	x := newProbeFixture(t)
	raw, _ := json.Marshal(x.req(ontologyagent.ProbeTitle))
	for _, tc := range []struct {
		req  string
		key  ontologyagent.ModelKey
		code codes.Code
	}{
		{string(raw), ontologyagent.NewModelKey("test-key"), codes.InvalidArgument},
		{strings.Replace(string(raw), x.base, "http://127.0.0.1:1", 1), ontologyagent.ModelKey{}, codes.FailedPrecondition},
		{strings.Replace(string(raw), `"title"`, `"invented"`, 1), ontologyagent.ModelKey{}, codes.InvalidArgument},
		{strings.Replace(string(raw), `"max_usd":0`, `"max_usd":-1`, 1), ontologyagent.ModelKey{}, codes.InvalidArgument},
	} {
		_, err := x.client.Probe(t.Context(), []byte(tc.req), tc.key)
		if status.Code(err) != tc.code {
			t.Fatal("unexpected status", err)
		}
	}
	dup, _ := json.Marshal(x.req(ontologyagent.ProbeTitle, ontologyagent.ProbeTitle))
	if _, err := x.client.Probe(t.Context(), dup, ontologyagent.ModelKey{}); status.Code(err) != codes.InvalidArgument {
		t.Fatal(err)
	}
	x.busy <- struct{}{}
	if _, err := x.client.Probe(t.Context(), raw, ontologyagent.ModelKey{}); status.Code(err) != codes.ResourceExhausted {
		t.Fatal(err)
	}
	<-x.busy
	if x.calls.Load() != 0 {
		t.Fatal("malformed or unauthorized check invoked inference")
	}
}

func TestManagedDigestAndUserTitle(t *testing.T) {
	x := newProbeFixture(t)
	summary, err := x.TestTitle(t.Context(), true)
	if err != nil || summary.Context != 4096 || x.pinnedDigest != summary.Digest {
		t.Fatal("startup did not pin", err)
	}
	var r request
	r.Models.Title.Name = testModel
	r.Goal = "Make an archive"
	if out, _, f := x.generate(t.Context(), &r); f != "" || out != "Photograph collections" {
		t.Fatal("managed title failed", f)
	}
	x.retag.Store(true)
	if out, usage, f := x.generate(t.Context(), &r); f != "model_changed" || out != "" || usage.Input != 12 {
		t.Fatal("retag during inference accepted", f, usage)
	}
	n := x.calls.Load()
	if _, _, f := x.generate(t.Context(), &r); f != "model_changed" || x.calls.Load() != n {
		t.Fatal("changed tag reached inference", f)
	}
	if _, err := x.TitleFrom(t.Context(), strings.NewReader(strings.Repeat("x", maxGoal+1))); err == nil {
		t.Fatal("accepted oversized stdin")
	}
	x = newProbeFixture(t)
	if out, err := x.TitleFrom(t.Context(), strings.NewReader("Archive today's photographs.")); err != nil || out != "Photograph collections" {
		t.Fatal("direct title failed", err)
	}
}

func TestCallerCancellation(t *testing.T) {
	x := newProbeFixture(t)
	ctx, cancel := context.WithTimeout(t.Context(), time.Nanosecond)
	defer cancel()
	<-ctx.Done()
	b, _ := json.Marshal(x.req(ontologyagent.ProbeTitle))
	_, err := x.client.Probe(ctx, b, ontologyagent.ModelKey{})
	if status.Code(err) != codes.DeadlineExceeded {
		t.Fatal("deadline lost", err)
	}
}
