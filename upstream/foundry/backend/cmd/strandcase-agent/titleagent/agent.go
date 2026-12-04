// SPDX-License-Identifier: Apache-2.0
// Package titleagent implements local titles and title probes for Foundry's ontology agent protocol.
package titleagent

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

type Server struct {
	pb.UnimplementedAgentServer
	base  string
	model string
	http  *http.Client
	busy  chan struct{}
	files *os.Root
	// Set before serving in managed mode.
	pinnedDigest  string
	pinnedContext uint32
}

// A change to the pinned wire contract requires an interoperability review.
const testedContract = "4.35.0"

// Keep the production executable's dependencies limited to the public gRPC bindings.
// The upstream client and its JSON schema checker validate this wire shape in tests.
type tokenUsage struct {
	Input      uint64  `json:"input"`
	Output     uint64  `json:"output"`
	CacheRead  uint64  `json:"cache_read"`
	CacheWrite uint64  `json:"cache_write"`
	USD        float64 `json:"usd"`
}

var digest = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
var cloudTag = regexp.MustCompile(`(?i):(?:.*-)?cloud$`)

func endpoint(raw string) (string, error) {
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "http" || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || (u.EscapedPath() != "" && u.EscapedPath() != "/") {
		return "", errors.New("expected an HTTP loopback origin for Ollama")
	}
	host := u.Hostname()
	if host == "localhost" {
		host = "127.0.0.1"
	}
	ip, err := netip.ParseAddr(host)
	if err != nil || !ip.IsLoopback() || ip.Zone() != "" {
		return "", errors.New("Ollama must listen on loopback")
	}
	port := u.Port()
	if port == "" {
		port = "80"
	}
	n, err := strconv.ParseUint(port, 10, 16)
	if err != nil || n == 0 {
		return "", errors.New("invalid Ollama port")
	}
	return "http://" + net.JoinHostPort(ip.String(), strconv.FormatUint(n, 10)), nil
}

// New pins the model and destination at startup. No request can select another listener.
func New(base, model string) (*Server, error) {
	base, err := endpoint(base)
	if err != nil {
		return nil, err
	}
	if !nameOK(model) || cloudTag.MatchString(model) {
		return nil, errors.New("choose an installed local Ollama model")
	}
	return &Server{base: base, model: model, busy: make(chan struct{}, 1), http: &http.Client{
		Transport:     &http.Transport{MaxIdleConnsPerHost: 1, IdleConnTimeout: 30 * time.Second, MaxResponseHeaderBytes: 32 << 10},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

func (s *Server) GetInfo(context.Context, *pb.GetInfoRequest) (*pb.GetInfoResponse, error) {
	if s.files != nil {
		return &pb.GetInfoResponse{ContractVersion: testedContract, PromptVersion: "strandcase-document-draft-1",
			Build: "strandcase-draft/1", Providers: []string{"ollama"}, PrivateModelHosts: true}, nil
	}
	return &pb.GetInfoResponse{ContractVersion: testedContract, PromptVersion: "strandcase-title-1",
		Build: "strandcase-title/1", Providers: []string{"ollama"}, PrivateModelHosts: true}, nil
}

type endpointSpec struct {
	Provider    json.RawMessage `json:"provider"`
	Timeout     uint32          `json:"call_timeout_secs"`
	Concurrency *uint16         `json:"max_calls_in_flight"`
}

type modelSpec struct {
	Name      string          `json:"name"`
	Price     json.RawMessage `json:"price"`
	Revision  string          `json:"revision"`
	Reasoning *bool           `json:"reasoning"`
	Context   *uint32         `json:"context_tokens"`
	Output    *uint32         `json:"max_output_tokens"`
}

type request struct {
	RequestID string `json:"request_id"`
	Goal      string `json:"goal"`
	Models    struct {
		Endpoint endpointSpec `json:"endpoint"`
		Title    modelSpec    `json:"title"`
	} `json:"models"`
}

func (s *Server) checkEndpoint(provider json.RawMessage) error {
	var p struct {
		Ollama *struct {
			Base string `json:"base_url"`
		} `json:"ollama"`
	}
	if !strict(provider, &p) || p.Ollama == nil {
		return status.Error(codes.FailedPrecondition, "provider_not_supported")
	}
	base, err := endpoint(p.Ollama.Base)
	if err != nil || base != s.base {
		return status.Error(codes.FailedPrecondition, "select the configured local Ollama endpoint")
	}
	return nil
}

func strict(raw []byte, value any) bool {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	return d.Decode(value) == nil && d.Decode(new(any)) == io.EOF
}

func (s *Server) Title(ctx context.Context, in *pb.TitleRequest) (*pb.TitleResponse, error) {
	if len(metadata.ValueFromIncomingContext(ctx, "x-foundry-model-key")) > 0 {
		return nil, status.Error(codes.InvalidArgument, "local Ollama does not accept a model key")
	}
	if len(in.GetRequestJson()) > 128<<10 {
		return nil, status.Error(codes.ResourceExhausted, "title request too large")
	}
	var r request
	if !strict([]byte(in.GetRequestJson()), &r) || strings.TrimSpace(r.Goal) == "" || strings.TrimSpace(r.RequestID) == "" {
		return nil, status.Error(codes.InvalidArgument, "invalid title request")
	}
	e, m := r.Models.Endpoint, r.Models.Title
	if e.Timeout == 0 || (e.Concurrency != nil && *e.Concurrency == 0) || m.Name == "" || len(e.Provider) == 0 || len(m.Price) == 0 ||
		(m.Revision != "" && !digest.MatchString(m.Revision)) || (m.Output != nil && *m.Output == 0) || (m.Context != nil && *m.Context == 0) {
		return nil, status.Error(codes.InvalidArgument, "invalid endpoint or title model")
	}
	if err := s.checkEndpoint(e.Provider); err != nil {
		return nil, err
	}
	var price string
	if m.Name != s.model || json.Unmarshal(m.Price, &price) != nil || price != "free" {
		return nil, status.Error(codes.FailedPrecondition, "select the configured local endpoint and free title model")
	}
	if len(r.Goal) > maxGoal || (m.Context != nil && *m.Context > maxContext) {
		return nil, status.Error(codes.ResourceExhausted, "title exceeds the local goal or context limit")
	}
	select {
	case s.busy <- struct{}{}:
		defer func() { <-s.busy }()
	default:
		return nil, status.Error(codes.ResourceExhausted, "title writer is busy")
	}
	call, cancel := context.WithTimeout(ctx, time.Duration(min(e.Timeout, 30))*time.Second)
	defer cancel()
	text, usage, failure := s.generate(call, &r)
	if ctx.Err() != nil {
		return nil, status.FromContextError(ctx.Err()).Err()
	}
	if call.Err() != nil {
		failure = "timeout"
	}
	outcome := map[string]any{"text": map[string]string{"text": text}}
	if failure != "" {
		outcome = map[string]any{"failed": map[string]any{"failure": failure}}
	}
	raw, err := json.Marshal(map[string]any{"outcome": outcome, "usage": usage})
	if err != nil {
		return nil, status.Error(codes.Internal, "unable to encode title result")
	}
	return &pb.TitleResponse{ResultJson: string(raw)}, nil
}

func (s *Server) json(ctx context.Context, path string, body any, out any) string {
	method := http.MethodGet
	var data []byte
	if body != nil {
		method = http.MethodPost
		var err error
		data, err = json.Marshal(body)
		if err != nil {
			return "malformed"
		}
	}
	req, err := http.NewRequestWithContext(ctx, method, s.base+path, bytes.NewReader(data))
	if err != nil {
		return "malformed"
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := s.http.Do(req)
	if err != nil {
		return "unavailable"
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusOK:
	case http.StatusUnauthorized:
		return "auth"
	case http.StatusForbidden:
		return "permission"
	case http.StatusNotFound:
		return "not_found"
	case http.StatusTooManyRequests:
		return "rate_limited"
	case http.StatusBadRequest, http.StatusUnprocessableEntity:
		return "unsupported"
	default:
		return "unavailable"
	}
	const limit = 4 << 20
	raw, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return "unavailable"
	}
	if len(raw) > limit || json.Unmarshal(raw, out) != nil {
		return "malformed"
	}
	return ""
}

type modelInfo struct {
	Name        string `json:"name"`
	Digest      string `json:"digest"`
	RemoteHost  string `json:"remote_host"`
	RemoteModel string `json:"remote_model"`
}

type modelShow struct {
	modelInfo
	Info         map[string]json.RawMessage `json:"model_info"`
	Capabilities []string                   `json:"capabilities"`
}

// Look up the configured tag. Ollama exposes both explicit cloud models and remote aliases.
func (s *Server) tagDigest(ctx context.Context, revision string) (string, string) {
	var tags struct {
		Models []modelInfo `json:"models"`
	}
	if f := s.json(ctx, "/api/tags", nil, &tags); f != "" {
		return "", f
	}
	for _, tag := range tags.Models {
		if tag.Name != s.model && tag.Name != s.model+":latest" {
			continue
		}
		if tag.RemoteHost != "" || tag.RemoteModel != "" {
			return "", "unsupported"
		}
		actual := "sha256:" + strings.TrimPrefix(tag.Digest, "sha256:")
		if (revision != "" && revision != actual) || (s.pinnedDigest != "" && s.pinnedDigest != actual) {
			return "", "model_changed"
		}
		return actual, ""
	}
	return "", "not_found"
}

func (s *Server) inspect(ctx context.Context, revision string) (string, modelShow, string) {
	var show modelShow
	actual, f := s.tagDigest(ctx, revision)
	if f != "" {
		return "", show, f
	}
	if f := s.json(ctx, "/api/show", map[string]string{"model": s.model}, &show); f != "" {
		return "", show, f
	}
	if show.RemoteHost != "" || show.RemoteModel != "" || len(show.Info) == 0 {
		return "", show, "unsupported"
	}
	return actual, show, ""
}

func (s *Server) generate(ctx context.Context, req *request) (string, tokenUsage, string) {
	model := req.Models.Title
	if _, _, f := s.inspect(ctx, model.Revision); f != "" {
		return "", tokenUsage{}, f
	}
	if s.pinnedContext > 0 {
		if model.Context != nil && *model.Context > s.pinnedContext {
			return "", tokenUsage{}, "context_too_long"
		}
		if model.Context == nil {
			model.Context = &s.pinnedContext
		}
	}
	text, usage, f := s.titleChat(ctx, req.Goal, model)
	if f == "text_missing" {
		f = "malformed"
	}
	return text, usage, f
}

func (s *Server) titleChat(ctx context.Context, goal string, model modelSpec) (string, tokenUsage, string) {
	return s.chat(ctx, model, "Write a short descriptive title for the user's ontology generation goal. Return only the title on one line.", goal, 128, false)
}

func (s *Server) chat(ctx context.Context, model modelSpec, system, user string, maxTokens uint32, jsonOutput bool) (string, tokenUsage, string) {
	var usage tokenUsage
	if model.Output != nil {
		maxTokens = min(maxTokens, *model.Output)
	}
	options := map[string]uint32{"num_predict": maxTokens}
	if model.Context != nil {
		options["num_ctx"] = *model.Context
	}
	payload := map[string]any{"model": s.model, "stream": false, "think": false, "options": options,
		"messages": []map[string]string{
			{"role": "system", "content": system},
			{"role": "user", "content": user},
		}}
	if jsonOutput {
		payload["format"] = "json"
	}

	var result struct {
		Model   string `json:"model"`
		Done    bool   `json:"done"`
		Reason  string `json:"done_reason"`
		Message struct {
			Role      string
			Content   string
			ToolCalls []json.RawMessage `json:"tool_calls"`
		} `json:"message"`
		Input  *uint64 `json:"prompt_eval_count"`
		Output *uint64 `json:"eval_count"`
	}
	if f := s.json(ctx, "/api/chat", payload, &result); f != "" {
		return "", usage, f
	}
	if result.Input == nil || result.Output == nil {
		return "", usage, "malformed"
	}
	usage.Input, usage.Output = *result.Input, *result.Output
	if result.Model != "" && result.Model != s.model && result.Model != s.model+":latest" {
		return "", usage, "model_changed"
	}
	if !result.Done {
		return "", usage, "malformed"
	}
	if result.Reason == "length" {
		return "", usage, "truncated"
	}
	if result.Reason != "stop" || result.Message.Role != "assistant" || len(result.Message.ToolCalls) > 0 {
		return "", usage, "malformed"
	}
	if strings.TrimSpace(result.Message.Content) == "" {
		return "", usage, "text_missing"
	}
	// A tag can move while the inference is running. Discard an answer from a changed tag.
	if model.Revision != "" || s.pinnedDigest != "" {
		if _, f := s.tagDigest(ctx, model.Revision); f != "" {
			return "", usage, f
		}
	}
	return result.Message.Content, usage, ""
}
