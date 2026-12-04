// SPDX-License-Identifier: Apache-2.0
package titleagent

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	pb "github.com/helixdb/helix-foundry/backend/pb/gen/go/ontology_agent/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

const titleContext uint32 = 4096
const maxContext uint32 = 131072
const maxGoal = 32 << 10

type probeCheck struct {
	Role  string    `json:"role"`
	Model modelSpec `json:"model"`
}

type probeRequest struct {
	ID       string       `json:"request_id"`
	Endpoint endpointSpec `json:"endpoint"`
	Checks   []probeCheck `json:"checks"`
	Limits   struct {
		Spend *float64 `json:"max_usd"`
		Wall  uint32   `json:"max_wall_secs"`
	} `json:"limits"`
}

type observation struct {
	Digest       string   `json:"digest"`
	Context      uint32   `json:"context_length"`
	Capabilities []string `json:"capabilities"`
}

type passed struct {
	Seconds   float64 `json:"seconds"`
	Reasoning bool    `json:"reasoning"`
}

type failed struct {
	Failure string `json:"failure"`
	Detail  string `json:"detail"`
}

type outcome struct {
	Passed *passed `json:"passed,omitempty"`
	Failed *failed `json:"failed,omitempty"`
}
type checkResult struct {
	Role    string  `json:"role"`
	Outcome outcome `json:"outcome"`
}
type probeResult struct {
	Checks []checkResult `json:"checks"`
	Usage  tokenUsage    `json:"usage"`
	Ollama *observation  `json:"ollama,omitempty"`
}

func failure(kind, detail string) outcome {
	return outcome{Failed: &failed{Failure: kind, Detail: detail}}
}

func nameOK(name string) bool {
	return name != "" && utf8.RuneCountInString(name) <= 200 && !strings.ContainsFunc(name,
		func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) })
}

func priceKind(raw json.RawMessage) string {
	var choice string
	if json.Unmarshal(raw, &choice) == nil && (choice == "free" || choice == "table") {
		return choice
	}
	var price struct {
		As    *string `json:"table_as"`
		Rates *struct {
			In    *uint64 `json:"input"`
			Out   uint64  `json:"output"`
			Read  *uint64 `json:"cache_read"`
			Write *uint64 `json:"cache_write"`
		} `json:"rates"`
	}
	if strict(raw, &price) {
		if price.As != nil && nameOK(*price.As) && price.Rates == nil {
			return "table"
		}
		if price.As == nil && price.Rates != nil && price.Rates.In != nil && price.Rates.Out > 0 {
			return "rates"
		}
	}
	return ""
}

func (s *Server) validateProbe(r probeRequest) error {
	if strings.TrimSpace(r.ID) == "" || len(r.Checks) == 0 || len(r.Checks) > 5 || r.Limits.Spend == nil ||
		*r.Limits.Spend < 0 || r.Limits.Wall == 0 || r.Endpoint.Timeout == 0 ||
		(r.Endpoint.Concurrency != nil && *r.Endpoint.Concurrency == 0) || len(r.Endpoint.Provider) == 0 {
		return status.Error(codes.InvalidArgument, "invalid probe request")
	}
	roles := []string{"draft", "ask", "extract", "verify", "title"}
	seen := map[string]bool{}
	for _, c := range r.Checks {
		m := c.Model
		if !slices.Contains(roles, c.Role) || seen[c.Role] || !nameOK(m.Name) || priceKind(m.Price) == "" ||
			(m.Revision != "" && !digest.MatchString(m.Revision)) || (m.Output != nil && *m.Output == 0) || (m.Context != nil && *m.Context == 0) {
			return status.Error(codes.InvalidArgument, "invalid probe role or model")
		}
		seen[c.Role] = true
	}
	return s.checkEndpoint(r.Endpoint.Provider)
}

func (s *Server) Probe(ctx context.Context, in *pb.ProbeRequest) (*pb.ProbeResponse, error) {
	if len(metadata.ValueFromIncomingContext(ctx, "x-foundry-model-key")) > 0 {
		return nil, status.Error(codes.InvalidArgument, "local Ollama does not accept a model key")
	}
	if len(in.GetRequestJson()) > 128<<10 {
		return nil, status.Error(codes.ResourceExhausted, "probe request too large")
	}
	var r probeRequest
	if !strict([]byte(in.GetRequestJson()), &r) {
		return nil, status.Error(codes.InvalidArgument, "invalid probe JSON")
	}
	if err := s.validateProbe(r); err != nil {
		return nil, err
	}
	result, err := s.probe(ctx, r)
	if err != nil {
		return nil, err
	}
	raw, err := json.Marshal(result)
	if err != nil {
		return nil, status.Error(codes.Internal, "could not encode probe result")
	}
	return &pb.ProbeResponse{ResultJson: string(raw)}, nil
}

func (s *Server) probe(ctx context.Context, r probeRequest) (probeResult, error) {
	var result probeResult
	select {
	case s.busy <- struct{}{}:
		defer func() { <-s.busy }()
	default:
		return result, status.Error(codes.ResourceExhausted, "local model is busy")
	}
	wall, cancel := context.WithTimeout(ctx, time.Duration(min(r.Limits.Wall, 90))*time.Second)
	defer cancel()
	for _, check := range r.Checks {
		call, stop := context.WithTimeout(wall, time.Duration(min(r.Endpoint.Timeout, 90))*time.Second)
		o := s.probeRole(call, check, &result)
		if call.Err() != nil {
			o = failure("timeout", "none")
		}
		stop()
		if ctx.Err() != nil {
			return probeResult{}, status.FromContextError(ctx.Err()).Err()
		}
		result.Checks = append(result.Checks, checkResult{check.Role, o})
	}
	return result, nil
}

// Probe only workloads implemented by this helper. The other roles need the full agent's
// real tool catalogs, extraction and verification schemas, and task-specific working context.
func (s *Server) probeRole(ctx context.Context, c probeCheck, result *probeResult) outcome {
	start := time.Now()
	m := c.Model
	switch priceKind(m.Price) {
	case "table":
		return failure("unsupported", "unpriced")
	case "rates":
		return failure("unsupported", "none")
	}
	if m.Name != s.model {
		return failure("unsupported", "none")
	}
	window := titleContext
	if c.Role == "draft" && s.files != nil {
		window = draftContext
	} else if c.Role != "title" {
		return failure("unsupported", "none")
	}
	m, obs, f := s.localModel(ctx, m, window)
	if obs != nil {
		result.Ollama = obs
	}
	if f != "" {
		detail := "none"
		if f == "context_too_long" {
			detail = "context_too_small"
		}
		return failure(f, detail)
	}
	if c.Role == "draft" {
		startInput := startInput{Workflow: "Model the relationship in this note.", Goals: []string{}}
		_, usage, f := s.propose(ctx, startInput, []draftDocument{{ID: "probe-note", Text: "Harbor Lab monitors Beacon Station."}}, "probe-set", m)
		result.Usage.Input += usage.Input
		result.Usage.Output += usage.Output
		if f != "" {
			return failure(f, "none")
		}
		return outcome{Passed: &passed{Seconds: time.Since(start).Seconds(), Reasoning: false}}
	}
	// Exercise exactly the same text inference that serves a Foundry generation title.
	const goal = "Organize an archive of photographs by collection."
	text, usage, f := s.titleChat(ctx, goal, m)
	result.Usage.Input += usage.Input
	result.Usage.Output += usage.Output
	if f == "text_missing" {
		return failure("malformed", "text_missing")
	}
	if f != "" {
		return failure(f, "none")
	}
	if !oneLineTitle(text) {
		return failure("malformed", "none")
	}
	return outcome{Passed: &passed{Seconds: time.Since(start).Seconds(), Reasoning: false}}
}

// localModel pins one validated local model to the requested (or default) context window.
func (s *Server) localModel(ctx context.Context, m modelSpec, defaultWindow uint32) (modelSpec, *observation, string) {
	revision, show, f := s.inspect(ctx, m.Revision)
	if f != "" {
		return m, nil, f
	}
	obs := observed(revision, show)
	if obs == nil {
		return m, nil, "malformed"
	}
	if !slices.Contains(show.Capabilities, "completion") {
		return m, obs, "unsupported"
	}
	window := min(obs.Context, defaultWindow)
	if m.Context != nil {
		window = *m.Context
	}
	if window > maxContext || window > obs.Context || (s.pinnedContext != 0 && window > s.pinnedContext) {
		return m, obs, "context_too_long"
	}
	m.Context, m.Revision = &window, revision
	return m, obs, ""
}

func observed(revision string, show modelShow) *observation {
	var arch string
	var length uint32
	if !digest.MatchString(revision) || json.Unmarshal(show.Info["general.architecture"], &arch) != nil || arch == "" ||
		json.Unmarshal(show.Info[arch+".context_length"], &length) != nil || length == 0 || show.Capabilities == nil {
		return nil
	}
	return &observation{revision, length, show.Capabilities}
}

func oneLineTitle(text string) bool {
	title := strings.TrimSpace(text)
	return title != "" && !strings.ContainsFunc(title, unicode.IsControl)
}

// TitleProbeSummary is safe to print. It includes no prompt, completion, credential or service URL.
type TitleProbeSummary struct {
	Model   string     `json:"model"`
	Digest  string     `json:"digest,omitempty"`
	Context uint32     `json:"tested_context_tokens,omitempty"`
	Outcome outcome    `json:"outcome"`
	Usage   tokenUsage `json:"usage"`
}

// TestTitle runs the title role with the same model checks and inference as the public RPC.
// When requested by the supervisor, pin the tested digest and window before listening.
func (s *Server) TestTitle(ctx context.Context, pin bool) (TitleProbeSummary, error) {
	m := modelSpec{Name: s.model, Price: json.RawMessage(`"free"`)}
	r := probeRequest{Checks: []probeCheck{{"title", m}}}
	r.Endpoint.Timeout, r.Limits.Wall = 90, 90
	result, err := s.probe(ctx, r)
	summary := TitleProbeSummary{Model: s.model}
	if err != nil {
		return summary, err
	}
	summary.Outcome, summary.Usage = result.Checks[0].Outcome, result.Usage
	if obs := result.Ollama; obs != nil {
		summary.Digest = obs.Digest
		if summary.Outcome.Passed != nil {
			summary.Context = min(obs.Context, titleContext)
		}
	}
	if f := summary.Outcome.Failed; f != nil {
		return summary, fmt.Errorf("local title probe failed (%s, %s)", f.Failure, f.Detail)
	}
	if pin {
		s.pinnedDigest, s.pinnedContext = summary.Digest, summary.Context
	}
	return summary, nil
}

// TitleFrom reads one goal without trusting the size of stdin. Only the resulting title is returned.
func (s *Server) TitleFrom(ctx context.Context, input io.Reader) (string, error) {
	goal, err := io.ReadAll(io.LimitReader(input, maxGoal+1))
	if err != nil || len(goal) > maxGoal || !utf8.Valid(goal) || strings.TrimSpace(string(goal)) == "" {
		return "", errors.New("provide a nonempty UTF-8 goal of at most 32 KiB on stdin")
	}
	call, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	rev, show, f := s.inspect(call, "")
	if f != "" {
		return "", fmt.Errorf("local title failed (%s)", f)
	}
	obs := observed(rev, show)
	if obs == nil {
		return "", errors.New("local model lacks digest, context or capability metadata")
	}
	if !slices.Contains(obs.Capabilities, "completion") {
		return "", errors.New("local model does not advertise completion")
	}
	window := min(obs.Context, titleContext)
	title, _, f := s.titleChat(call, string(goal), modelSpec{Context: &window, Revision: rev})
	if f != "" {
		return "", fmt.Errorf("local title failed (%s)", f)
	}
	if !oneLineTitle(title) {
		return "", errors.New("local model did not return a one-line title")
	}
	return strings.TrimSpace(title), nil
}
