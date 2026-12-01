// SPDX-License-Identifier: Apache-2.0

package strandcasejev

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

var testStatement = json.RawMessage(`{"subject":{"type":"Company","name":"North","id":"hidden-record"},"object":{"type":"Company","name":"South"},"props":{"year":2024},"workspace_id":"hidden-workspace"}`)

// The real subprocess boundary is exercised on every supported OS using the
// test executable in place of Strandcase; no provider or network is needed.
func TestMain(m *testing.M) {
	if len(os.Args) > 2 && os.Args[1] == "model" && os.Args[2] == "decide" {
		os.Exit(decisionFixture())
	}
	os.Exit(m.Run())
}

func decisionFixture() int {
	input, err := io.ReadAll(os.Stdin)
	if err != nil || bytes.Contains(input, []byte("hidden-")) || bytes.Contains(input, []byte("fixture-bearer")) ||
		os.Getenv("STRANDCASE_JEV_BEARER") != "" || os.Getenv("UNRELATED_SITE_TOKEN") != "" ||
		os.Getenv("STRANDCASE_DECISION_AUTH") != "fixture-bearer" || slices.Contains(os.Args, "fixture-bearer") {
		return 1
	}
	want := []string{"model", "decide", "--provider", "compatible", "--model", "local-jev", "--timeout-seconds", "45",
		"--endpoint", "http://127.0.0.1:8000/private?version=1", "--api-key-env", "STRANDCASE_DECISION_AUTH"}
	if !slices.Equal(os.Args[1:], want) || os.Getenv("SSL_CERT_FILE") != "fixture-trust" {
		return 1
	}
	var body struct {
		State struct {
			Statement           assertion
			Relationship, Quote string
		}
		Questions map[string]struct {
			Type, Instructions string
			Criteria           map[string]string
		}
	}
	if json.Unmarshal(input, &body) != nil || body.State.Statement.Subject.Name != "North" ||
		body.State.Statement.Object.Name != "South" || string(body.State.Statement.Props["year"]) != "2024" ||
		body.State.Relationship != "partner_of" || len(body.Questions["verdict"].Criteria) != 3 ||
		body.Questions["verdict"].Type != "choice" {
		return 1
	}
	switch body.State.Quote {
	case "stop":
		fmt.Fprint(os.Stderr, "private stderr data")
		return 1
	case "large":
		fmt.Print(strings.Repeat("x", maxReply+1))
	case "wait":
		time.Sleep(2 * time.Minute)
	case "incorrect shape":
		fmt.Print(`{"answers":{"verdict":{"type":"score","choice":"supported"}}}`)
	case "unknown choice":
		fmt.Print(`{"answers":{"verdict":{"type":"choice","choice":"false"}}}`)
	default:
		b, _ := json.Marshal(map[string]any{"answers": map[string]any{"verdict": map[string]string{"type": "choice", "choice": body.State.Quote}}, "unneeded": "private output"})
		os.Stdout.Write(b)
	}
	return 0
}

func config(t *testing.T) {
	t.Helper()
	for _, key := range []string{"PROVIDER", "MODEL", "ENDPOINT", "BEARER", "PROGRAM"} {
		t.Setenv("STRANDCASE_JEV_"+key, "")
	}
	program, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("STRANDCASE_JEV_PROGRAM", program)
}

func fixture(t *testing.T) *Runner {
	t.Helper()
	config(t)
	t.Setenv("STRANDCASE_JEV_PROVIDER", "compatible")
	t.Setenv("STRANDCASE_JEV_MODEL", "local-jev")
	t.Setenv("STRANDCASE_JEV_ENDPOINT", "http://127.0.0.1:8000/private?version=1")
	t.Setenv("STRANDCASE_JEV_BEARER", "fixture-bearer")
	t.Setenv("STRANDCASE_JEV_ENV_SSL_CERT_FILE", "fixture-trust")
	t.Setenv("UNRELATED_SITE_TOKEN", "hidden-site-token")
	r, err := FromEnv()
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func TestDecisionRoute(t *testing.T) {
	config(t)
	if r, err := FromEnv(); err != nil || r != nil {
		t.Fatal("expected disabled", err)
	}
	t.Setenv("STRANDCASE_JEV_PROVIDER", "venice")
	if _, err := FromEnv(); err == nil {
		t.Fatal("preset without selected credential")
	}
	t.Setenv("STRANDCASE_JEV_BEARER", "fixture")
	r, err := FromEnv()
	if err != nil || r.Provider != "venice" || r.Model != "jev-latest" {
		t.Fatal("unexpected preset", err)
	}
	t.Setenv("STRANDCASE_JEV_PROVIDER", "typesafe")
	r, err = FromEnv()
	if err != nil || r.Model != "jev-1.14.0" {
		t.Fatal("unexpected preset", err)
	}
	t.Setenv("STRANDCASE_JEV_ENDPOINT", "https://models.example/private?version=1")
	t.Setenv("STRANDCASE_JEV_BEARER", "")
	r, err = FromEnv()
	if err != nil || r.Provider != "typesafe (https://models.example)" || slices.Contains(r.args, "--api-key-env") {
		t.Fatal("custom keyless destination", err)
	}
	first := r.RouteID
	r, err = FromEnv()
	if err != nil || len(r.RouteID) != 32 || r.RouteID == first {
		t.Fatal("stale route identifier")
	}
	for _, endpoint := range []string{"http://remote.test/x", "https://user:pass@remote.test/x", "https://www.test/#x", "http://localhost:99999/a"} {
		t.Setenv("STRANDCASE_JEV_ENDPOINT", endpoint)
		if _, err := FromEnv(); err == nil {
			t.Fatal("invalid configured decision URL accepted")
		}
	}
}

func TestDecisionVerdicts(t *testing.T) {
	r := fixture(t)
	for _, v := range []string{"supported", "contradicted", "insufficient"} {
		got, err := r.Evaluate(t.Context(), testStatement, "partner_of", v)
		if err != nil || got != v {
			t.Fatalf("expected %s; got %s (%v)", v, got, err)
		}
	}
	for _, v := range []string{"stop", "large", "incorrect shape", "unknown choice"} {
		got, err := r.Evaluate(t.Context(), testStatement, "partner_of", v)
		if got != "" || !errors.Is(err, ErrUnavailable) {
			t.Fatalf("expected safe failure (%v)", err)
		}
	}
	if _, err := r.Evaluate(t.Context(), json.RawMessage(`{}`), "partner_of", "quote"); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatal(err)
	}
	if _, err := r.Evaluate(t.Context(), testStatement, "partner_of", strings.Repeat("x", maxQuote+1)); !errors.Is(err, ErrInvalidEvidence) {
		t.Fatal(err)
	}
}

func TestConcurrentDecisionAndCancellation(t *testing.T) {
	r := fixture(t)
	ctx, cancel := context.WithCancel(t.Context())
	t.Cleanup(cancel)
	done := make(chan error, 1)
	go func() { _, err := r.Evaluate(ctx, testStatement, "partner_of", "wait"); done <- err }()
	deadline := time.Now().Add(5 * time.Second)
	for len(r.slot) == 0 {
		if time.Now().After(deadline) {
			t.Fatal("runner failed to start")
		}
		time.Sleep(time.Millisecond)
	}
	if _, err := r.Evaluate(t.Context(), testStatement, "partner_of", "supported"); !errors.Is(err, ErrBusy) {
		t.Fatal("expected busy", err)
	}
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Fatal("expected cancel", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("model child did not stop")
	}
	if v, err := r.Evaluate(t.Context(), testStatement, "partner_of", "insufficient"); err != nil || v != "insufficient" {
		t.Fatal("slot not released", err)
	}
}
