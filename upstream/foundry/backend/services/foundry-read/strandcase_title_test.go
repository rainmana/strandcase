// SPDX-License-Identifier: Apache-2.0
package foundryread

import (
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/helixdb/helix-foundry/backend/ai"
	"github.com/helixdb/helix-foundry/backend/cmd/strandcase-agent/titleagent"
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
