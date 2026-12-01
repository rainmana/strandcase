// SPDX-License-Identifier: Apache-2.0
package foundryread

import (
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ai"
	"github.com/helixdb/helix-foundry/backend/cmd/strandcase-agent/titleagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent"
	"github.com/helixdb/helix-foundry/backend/ontologyagent/contracttest"
	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"github.com/helixdb/helix-foundry/backend/store/model"
	"google.golang.org/grpc"
)

func TestIndependentTitleAgent(t *testing.T) {
	const name = "archive:local"
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/tags", func(w http.ResponseWriter, _ *http.Request) {
		io.WriteString(w, `{"models":[{"name":"archive:local"}]}`)
	})
	mux.HandleFunc("POST /api/show", func(w http.ResponseWriter, _ *http.Request) {
		io.WriteString(w, `{"model_info":{"general.architecture":"llama"}}`)
	})
	mux.HandleFunc("POST /api/chat", func(w http.ResponseWriter, _ *http.Request) {
		io.WriteString(w, `{"done":true,"done_reason":"stop","message":{"role":"assistant","content":"Parts inventory"},"prompt_eval_count":9,"eval_count":2}`)
	})
	provider := httptest.NewServer(mux)
	defer provider.Close()
	title, err := titleagent.New(provider.URL, name)
	if err != nil {
		t.Fatal(err)
	}
	lis, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	secondary := grpc.NewServer()
	pb.RegisterAgentServer(secondary, title)
	go secondary.Serve(lis)
	t.Cleanup(secondary.Stop)

	h := newHarnessWithTitle(t, lis.Addr().String())
	m := ai.Model{Name: name, Price: ai.PriceFree{}}
	settings, err := json.Marshal(ai.Settings{Provider: ai.Ollama{BaseURL: provider.URL, ContextTokens: 8192}, Models: ai.Roles{Draft: m, Ask: m, Extract: m, Verify: m}})
	if err != nil {
		t.Fatal(err)
	}
	h.store.ai = map[string]*model.FoundryAIConfig{"ws-1": {ID: "config-1", WorkspaceID: "ws-1", Kind: "ollama", Settings: settings}}
	reply, err := h.reader.Title(t.Context(), titleRequest())
	if err != nil || reply.GetText() != "Parts inventory" || len(h.agent.titles) != 0 {
		t.Fatal("title did not reach dedicated local agent", err, reply)
	}
	read, err := h.reader.Read(t.Context(), request("ws-1", "ont-1"))
	if err != nil || read.GetResultJson() != okResult([]string{"entity", "explain"}) {
		t.Fatal("normal read route failed", err)
	}
	reads, _ := h.agent.calls()
	if len(reads) != 1 {
		t.Fatal("full agent did not receive the read")
	}
}

func TestFreshWorkspaceLocalTitle(t *testing.T) {
	h := newHarness(t)
	local := newHarness(t)
	local.agent.providers = []string{"ollama"}
	local.agent.title = func(string) (string, error) { return titled("Inventory"), nil }
	h.reader.localTitle = local.reader.titleAgent.(*ontologyagent.Client)
	h.reader.cfg.Foundry.Read.LocalTitle.Model = "archive:local"
	h.ai.Deployment.Default = nil
	h.ai.Deployment.Local = true

	reply, err := h.reader.Title(t.Context(), titleRequest())
	if err != nil || reply.GetText() != "Inventory" || len(local.agent.titles) != 1 || len(h.agent.titles) != 0 {
		t.Fatalf("fresh Title = %v, %v", reply, err)
	}
	raw := local.agent.titles[0]
	if err := contracttest.Validate(t, contracttest.Schema(t, "title_request.json"), []byte(raw)); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(raw, `"ollama":{"base_url":"http://127.0.0.1:11434"}`) ||
		!strings.Contains(raw, `"title":{"name":"archive:local","price":"free","reasoning":false}`) ||
		len(local.agent.titleKeys[0]) != 0 {
		t.Fatalf("unexpected title models or credential metadata")
	}
	if _, err := h.ai.Resolve(t.Context(), "ws-1"); !errors.Is(err, ai.ErrNotConfigured) {
		t.Fatalf("general workspace AI should remain unconfigured, got %v", err)
	}

	// A genuine saved choice goes to the ordinary title agent. A broken
	// saved choice is reported rather than silently sending its goal elsewhere.
	m := ai.Model{Name: "user-model", Price: ai.PriceFree{}}
	settings, err := json.Marshal(ai.Settings{Provider: ai.Ollama{BaseURL: "http://localhost:2048", ContextTokens: 4096}, Models: ai.Roles{Draft: m, Ask: m, Extract: m, Verify: m}})
	if err != nil {
		t.Fatal(err)
	}
	saved := &model.FoundryAIConfig{ID: "config-1", Kind: "ollama", Settings: settings}
	h.store.ai = map[string]*model.FoundryAIConfig{"ws-1": saved}
	h.agent.providers = []string{"ollama"}
	reply, err = h.reader.Title(t.Context(), titleRequest())
	if err != nil || reply.GetText() != "Customer churn" || len(local.agent.titles) != 1 || len(h.agent.titles) != 1 {
		t.Fatalf("saved Title = %v, %v", reply, err)
	}
	saved.Settings = json.RawMessage(`{}`)
	if _, err := h.reader.Title(t.Context(), titleRequest()); err == nil || len(local.agent.titles) != 1 || len(h.agent.titles) != 1 {
		t.Fatalf("unreadable saved setting reached a title agent: %v", err)
	}
}
