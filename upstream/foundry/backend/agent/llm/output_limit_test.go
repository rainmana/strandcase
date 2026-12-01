// SPDX-License-Identifier: Apache-2.0
package llm

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"github.com/openai/openai-go/v3/option"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/helixdb/helix-foundry/backend/ai"
)

func limitRefusal(w http.ResponseWriter, status int, code, field, message string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{
		"type": "invalid_request_error", "code": code, "param": field, "message": message,
	}})
}

func TestChatRetriesRejectedFieldWithSameOutputCeiling(t *testing.T) {
	for _, refuseModern := range []bool{false, true} {
		var calls atomic.Int32
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			var got recorded
			record(t, &got, r)
			assert.Equal(t, "/v1/chat/completions", got.path)
			assert.Len(t, got.body["tools"], 1)
			if calls.Add(1) == 1 {
				assert.EqualValues(t, 341, got.body["max_tokens"])
				assert.NotContains(t, got.body, "max_completion_tokens")
				limitRefusal(w, 400, "unsupported_parameter", "max_tokens", "Use max_completion_tokens instead")
				return
			}
			assert.NotContains(t, got.body, "max_tokens")
			assert.EqualValues(t, 341, got.body["max_completion_tokens"])
			if refuseModern {
				limitRefusal(w, 422, "", "", "Unsupported parameter: 'max_completion_tokens'.")
				return
			}
			writeChunks(w, chunk(`{"tool_calls":[{"index":0,"id":"c","function":{"name":"record_word","arguments":"{}"}}]}`, "tool_calls"), chatUsage)
		}))
		model := newChat(server.URL+"/v1", "", "chat-latest", false, 0, local, nil, option.WithMaxRetries(0))
		chunks, err := collect(t, model, Request{MaxOutput: 341, Tools: []Tool{listTool}})
		server.Close()
		require.EqualValues(t, 2, calls.Load())
		if refuseModern {
			require.ErrorIs(t, err, ErrOutputLimit)
			assert.Empty(t, chunks)
		} else {
			require.NoError(t, err)
			assert.Equal(t, []Chunk{
				ToolUse{ID: "c", Name: "record_word", Input: json.RawMessage("{}")},
				Usage{In: 200, Out: 40, CacheRead: 800}, Stop{Reason: StopToolUse},
			}, chunks)
		}
	}
}

func TestFounderDoesNotRelaxOutputCeilingOnProviderErrors(t *testing.T) {
	for _, tc := range []struct {
		name, code, field, message string
		status                     int
	}{
		{"context", "context_length_exceeded", "max_tokens", "max_tokens is not supported at this context size", 400},
		{"other field", "unsupported_parameter", "temperature", "replace max_tokens", 422},
		{"different limit", "unsupported_parameter", "", "unknown parameter: max_output_tokens", 422},
		{"different field in message", "unsupported_parameter", "", "Unsupported parameter: temperature. Use max_tokens instead.", 400},
		{"value range", "invalid_value", "max_tokens", "the requested value exceeds the maximum of 256 tokens", 400},
		{"server", "unsupported_parameter", "max_tokens", "unsupported parameter", 500},
		{"within stream", "", "", "", 200},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				calls.Add(1)
				if tc.status == 200 {
					writeChunks(w, chunk(`{"content":"first"}`, ""), `{"error":{"code":"unsupported_parameter","param":"max_tokens","message":"max_tokens is not supported"}}`)
				} else {
					limitRefusal(w, tc.status, tc.code, tc.field, tc.message)
				}
			}))
			defer server.Close()
			m := newChat(server.URL, "", "local", false, 0, local, nil, option.WithMaxRetries(0))
			chunks, err := collect(t, m, Request{MaxOutput: 1})
			require.Error(t, err)
			assert.False(t, errors.Is(err, ErrOutputLimit))
			if tc.status == 200 {
				assert.Equal(t, []Chunk{TextDelta{Text: "first"}}, chunks)
			}
			assert.EqualValues(t, 1, calls.Load())
		})
	}
}

func TestResponsesRefusesAnUncappedCall(t *testing.T) {
	for _, host := range []responsesHost{responsesCompatible, responsesOpenAI, responsesAzure} {
		t.Run(string(host.kind()), func(t *testing.T) {
			var calls atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				var got recorded
				record(t, &got, r)
				assert.EqualValues(t, 123, got.body["max_output_tokens"])
				limitRefusal(w, 400, "unsupported_parameter", "max_output_tokens", "Unsupported parameter")
			}))
			defer server.Close()
			model := newResponses(host, server.URL, "", "chat-latest", false, 0, local, nil, option.WithMaxRetries(0))
			chunks, err := collect(t, model, Request{MaxOutput: 123})
			require.ErrorIs(t, err, ErrOutputLimit)
			var refused *Error
			require.ErrorAs(t, err, &refused)
			assert.False(t, refused.Retryable())
			assert.Empty(t, chunks)
			assert.EqualValues(t, 1, calls.Load())
		})
	}
}

func TestAssistantToolCheckUsesBoundedChatFallback(t *testing.T) {
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		var got recorded
		record(t, &got, r)
		if _, old := got.body["max_tokens"]; old {
			assert.EqualValues(t, MaxOutput, got.body["max_tokens"])
			limitRefusal(w, 422, "invalid_request_error", "", "'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.")
			return
		}
		assert.EqualValues(t, MaxOutput, got.body["max_completion_tokens"])
		writeChunks(w, chunk(`{"tool_calls":[{"index":0,"id":"c","function":{"name":"record_word","arguments":"{}"}}]}`, "tool_calls"), chatUsage)
	}))
	defer server.Close()
	r := ai.Resolved{Settings: ai.Settings{Provider: ai.Compatible{BaseURL: server.URL, API: ai.CompatChatCompletions}, Models: ai.Roles{Ask: ai.Model{Name: "chat-latest", Price: ai.PriceFree{}}}}, Rules: ai.Rules{AllowPrivate: true}}
	catalog, err := ai.VendoredCatalog()
	require.NoError(t, err)
	check, err := CheckTools(context.Background(), r, catalog)
	require.NoError(t, err)
	assert.Equal(t, ai.AssistantPassed, check)
	assert.EqualValues(t, 2, calls.Load())
}
