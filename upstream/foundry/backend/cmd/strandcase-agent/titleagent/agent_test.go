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

func TestFoundryClientTitle(t *testing.T) {
	const goal = "Organize the archive's photographs by creator and collection."
	const model = "archive:local"
	revision := strings.Repeat("a", 64)
	var count atomic.Int32
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/tags", func(w http.ResponseWriter, _ *http.Request) {
		json.NewEncoder(w).Encode(map[string]any{"models": []map[string]string{{"name": model, "digest": revision}}})
	})
	mux.HandleFunc("POST /api/show", func(w http.ResponseWriter, r *http.Request) {
		var q map[string]string
		if json.NewDecoder(r.Body).Decode(&q) != nil || q["model"] != model {
			t.Error("invalid model lookup")
		}
		w.Write([]byte(`{"model_info":{"general.architecture":"llama"}}`))
	})
	mux.HandleFunc("POST /api/chat", func(w http.ResponseWriter, r *http.Request) {
		var chat struct {
			Model    string
			Stream   bool
			Think    bool
			Tools    json.RawMessage
			Options  map[string]int
			Messages []struct{ Role, Content string }
		}
		if json.NewDecoder(r.Body).Decode(&chat) != nil || chat.Model != model || chat.Stream || chat.Think || chat.Tools != nil ||
			len(chat.Messages) != 2 || chat.Messages[1].Role != "user" || chat.Messages[1].Content != goal || chat.Options["num_predict"] != 24 || chat.Options["num_ctx"] != 8192 || r.Header.Get("Authorization") != "" {
			t.Error("wrong Ollama title request")
		}
		count.Add(1)
		w.Write([]byte(`{"done":true,"done_reason":"stop","message":{"role":"assistant","content":"Photograph collections"},"prompt_eval_count":11,"eval_count":3}`))
	})
	ollama := httptest.NewServer(mux)
	defer ollama.Close()
	agent, err := New(ollama.URL, model)
	if err != nil {
		t.Fatal(err)
	}
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := grpc.NewServer()
	pb.RegisterAgentServer(srv, agent)
	go srv.Serve(l)
	t.Cleanup(srv.Stop)
	client, err := ontologyagent.Dial(l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	info, err := client.Info(ctx)
	if err != nil || info.GetContractVersion() != ontologyagent.ContractVersion || strings.Join(info.GetProviders(), ",") != "ollama" {
		t.Fatal("unexpected agent capabilities", err)
	}
	raw := func(base, rev string) []byte {
		t.Helper()
		data, err := json.Marshal(ontologyagent.TitleRequest{RequestID: "generation-1", Goal: goal, Models: ontologyagent.TitleModels{
			Endpoint: ontologyagent.Endpoint{Provider: ontologyagent.Ollama{BaseURL: base}, CallTimeoutSecs: 2, MaxCallsInFlight: 1},
			Title:    ontologyagent.ModelSpec{Name: model, Price: ontologyagent.PriceFree{}, Revision: rev, ContextTokens: 8192, MaxOutputTokens: 24},
		}})
		if err != nil {
			t.Fatal(err)
		}
		if err := contracttest.Validate(t, contracttest.Schema(t, "title_request.json"), data); err != nil {
			t.Fatal(err)
		}
		return data
	}
	body := raw(ollama.URL, "sha256:"+revision)
	out, err := client.Title(ctx, body, ontologyagent.ModelKey{})
	if err != nil {
		t.Fatal(err)
	}
	if err := contracttest.Validate(t, contracttest.Schema(t, "title_result.json"), out); err != nil {
		t.Fatal(err)
	}
	title, err := ontologyagent.DecodeTitleResult(out)
	if err != nil || title.Failure != "" || title.Text != "Photograph collections" || title.Usage.Input != 11 || title.Usage.Output != 3 || title.Usage.USD != 0 {
		t.Fatal("unexpected title or usage", err, title)
	}
	if _, err := client.Read(ctx, []byte("{}")); status.Code(err) != codes.Unimplemented {
		t.Fatal("partial agent accepted Read", err)
	}
	if _, err := client.Title(ctx, raw("http://127.0.0.1:1", ""), ontologyagent.ModelKey{}); status.Code(err) != codes.FailedPrecondition {
		t.Fatal("unexpected endpoint accepted", err)
	}
	if _, err := client.Title(ctx, body, ontologyagent.NewModelKey("test-key")); status.Code(err) != codes.InvalidArgument {
		t.Fatal("unexpected key accepted", err)
	}
	out, err = client.Title(ctx, raw(ollama.URL, "sha256:"+strings.Repeat("b", 64)), ontologyagent.ModelKey{})
	if err != nil {
		t.Fatal(err)
	}
	title, err = ontologyagent.DecodeTitleResult(out)
	if err != nil || title.Failure != ontologyagent.ModelChanged || count.Load() != 1 {
		t.Fatal("changed model ran", err, title, count.Load())
	}
}

func TestRejectRemoteModelAndRedirect(t *testing.T) {
	for _, test := range []struct {
		name, tags, show string
		redirect         bool
		want             ontologyagent.ModelFailure
	}{
		{"remote tag", `{"models":[{"name":"alias","remote_host":"https://example.invalid"}]}`, "", false, ontologyagent.ModelUnsupported},
		{"remote alias", `{"models":[{"name":"alias","digest":"a"}]}`, `{"remote_model":"hosted","model_info":{"x":1}}`, false, ontologyagent.ModelUnsupported},
		{"redirect", "", "", true, ontologyagent.ModelUnavailable},
	} {
		t.Run(test.name, func(t *testing.T) {
			mux := http.NewServeMux()
			mux.HandleFunc("/api/tags", func(w http.ResponseWriter, r *http.Request) {
				if test.redirect {
					http.Redirect(w, r, "/unexpected", http.StatusFound)
					return
				}
				w.Write([]byte(test.tags))
			})
			mux.HandleFunc("/api/show", func(w http.ResponseWriter, _ *http.Request) { w.Write([]byte(test.show)) })
			mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
				t.Error("unexpected model or redirect call")
				w.WriteHeader(500)
			})
			ollama := httptest.NewServer(mux)
			defer ollama.Close()
			s, err := New(ollama.URL, "alias")
			if err != nil {
				t.Fatal(err)
			}
			_, _, f := s.generate(t.Context(), &request{})
			if f != string(test.want) {
				t.Fatalf("got %s, want %s", f, test.want)
			}
		})
	}
}
