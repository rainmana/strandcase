//go:build unix

// SPDX-License-Identifier: Apache-2.0
package graphproxy

import (
	"bytes"
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/helixdb/helix-foundry/backend/pkg/helixgateway"
)

// Keep the private path short enough for Darwin's sockaddr_un.
func vmSocketPath(t *testing.T) string {
	t.Helper()
	d, err := os.MkdirTemp("/tmp", "sc-g-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(d) })
	return filepath.Join(d, "graph")
}

func vmClient(t *testing.T, path string) *http.Client {
	t.Helper()
	tr := &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", path)
	}}
	t.Cleanup(tr.CloseIdleConnections)
	return &http.Client{Transport: tr, Timeout: 5 * time.Second}
}

func TestVMScopesGraphCallbacks(t *testing.T) {
	path := vmSocketPath(t)
	vm, err := ListenVMCallbacks(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(vm.Close)
	for _, p := range []string{path, path + ".ollama"} {
		info, err := os.Lstat(p)
		if err != nil || info.Mode().Perm() != 0600 || info.Mode()&os.ModeSocket == 0 {
			t.Fatalf("private socket %s: %v %v", p, info, err)
		}
	}
	client := vmClient(t, path)
	g := &gateway{answer: helixgateway.Response{StatusCode: 200}}
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	writer, err := Serve(ctx, Binding{TenantID: "write-owner", Endpoint: "write-db"}, g, nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { writer.Close() })
	reader := serveReadOnly(t, g, 0)
	rc, end := context.WithCancel(t.Context())
	defer end()
	token := register(t, reader, rc, "read-owner")
	if reader.URL() != vmGraphURL || writer.URL() != vmGraphURL {
		t.Fatal("VM targets do not use guest loopback")
	}
	request := func(path, body string, tokens []string, want int) {
		t.Helper()
		req, _ := http.NewRequest(http.MethodPost, vmGraphURL+path, strings.NewReader(body))
		for _, s := range tokens {
			req.Header.Add("Authorization", "Bearer "+s)
		}
		r, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		r.Body.Close()
		if r.StatusCode != want {
			t.Fatalf("status %d, want %d", r.StatusCode, want)
		}
	}
	w := []string{writer.Token()}
	r := []string{token}
	request(QueryPath, "{}", w, 200)
	request(QueryPath, readQueryBody, r, 200)
	request(QueryPath, `{"request_type":"write"}`, r, 403)
	request(QueryPath, readQueryBody, []string{token, writer.Token()}, 401)
	request(QueryPath, readQueryBody, []string{"unknown"}, 401)
	request("/%762/query", "{}", w, 404)
	sent := g.sent()
	if len(sent) != 2 || sent[0].tenant != "write-owner" || sent[1].tenant != "read-owner" {
		t.Fatalf("wrong gateway bindings: %v", sent)
	}
	end()
	request(QueryPath, readQueryBody, r, 401)
	request(QueryPath, "{}", w, 200)
	cancel()
	request(QueryPath, "{}", w, 401)
	// Closing a shared read proxy revokes otherwise-live tokens.
	token = register(t, reader, t.Context(), "read-owner")
	reader.Close()
	request(QueryPath, readQueryBody, []string{token}, 401)
	if _, err := reader.Register(t.Context(), Binding{}, nil); err == nil {
		t.Fatal("closed read proxy registered a token")
	}
}

func TestVMRevokesInflightWrite(t *testing.T) {
	path := vmSocketPath(t)
	vm, err := ListenVMCallbacks(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(vm.Close)
	g := &blockingGateway{started: make(chan struct{}), cancelled: make(chan struct{})}
	p, err := Serve(t.Context(), Binding{}, g, nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	client := vmClient(t, path)
	req, _ := http.NewRequest(http.MethodPost, p.URL()+QueryPath, strings.NewReader("{}"))
	req.Header.Set("Authorization", "Bearer "+p.Token())
	done := make(chan struct{})
	go func() {
		defer close(done)
		r, _ := client.Do(req)
		if r != nil {
			r.Body.Close()
		}
	}()
	select {
	case <-g.started:
	case <-time.After(3 * time.Second):
		t.Fatal("gateway never received the request")
	}
	p.Close()
	select {
	case <-g.cancelled:
	case <-time.After(3 * time.Second):
		t.Fatal("gateway kept running after close")
	}
	<-done
}

func TestVMRequiresPrivateSocketPaths(t *testing.T) {
	path := vmSocketPath(t)
	if err := os.Chmod(filepath.Dir(path), 0755); err != nil {
		t.Fatal(err)
	}
	if _, err := ListenVMCallbacks(path); err == nil {
		t.Fatal("public parent accepted")
	}
	if err := os.Chmod(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	public := filepath.Join(filepath.Dir(path), "shared")
	if err := os.Mkdir(public, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(public, 0777); err != nil {
		t.Fatal(err)
	}
	inner := filepath.Join(public, "private")
	if err := os.Mkdir(inner, 0700); err != nil {
		t.Fatal(err)
	}
	if _, err := ListenVMCallbacks(filepath.Join(inner, "graph")); err == nil {
		t.Fatal("replaceable private parent was accepted")
	}
	if err := os.WriteFile(path+".ollama", []byte("existing"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := ListenVMCallbacks(path); err == nil {
		t.Fatal("existing model endpoint replaced")
	}
	data, err := os.ReadFile(path + ".ollama")
	if err != nil || string(data) != "existing" {
		t.Fatal("existing endpoint changed")
	}
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		t.Fatal("graph socket survived partial setup")
	}
}

func TestVMCallbackShutdown(t *testing.T) {
	path := vmSocketPath(t)
	for range 2 {
		vm, err := ListenVMCallbacks(path)
		if err != nil {
			t.Fatal(err)
		}
		reader := serveReadOnly(t, &gateway{}, 0)
		vm.Close()
		if _, err := reader.Register(t.Context(), Binding{}, nil); err == nil {
			t.Fatal("closed VM router accepted token")
		}
		for _, p := range []string{path, path + ".ollama"} {
			if _, err := os.Lstat(p); !os.IsNotExist(err) {
				t.Fatal("shutdown left a VM socket")
			}
		}
	}
}

func TestVMOllamaAllowlist(t *testing.T) {
	var calls int
	host := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" || r.Header.Get("X-Forwarded-Host") != "" || r.Header.Get("Origin") != "" {
			t.Error("guest headers reached Ollama")
		}
		if r.URL.Path == "/api/version" {
			w.Header().Set("Location", "http://example.invalid")
			w.WriteHeader(307)
			return
		}
		w.Header().Set("Set-Cookie", "upstream=x")
		w.Header().Set("Content-Type", "application/x-ndjson")
		io.Copy(w, r.Body)
	}))
	defer host.Close()
	origin, _ := url.Parse(host.URL)
	proxy := ollamaHandler(origin, &http.Transport{})
	for _, tc := range []struct {
		method, path, body string
		status             int
	}{
		{"GET", "/api/tags", "", 200}, {"POST", "/api/chat", `{"stream":true}`, 200}, {"POST", "/api/show", "{}", 200},
		{"GET", "/api/version", "", 502}, {"GET", "/api/chat", "", 405}, {"POST", "/api/pull", "{}", 404},
		{"POST", "/api/%63hat", "{}", 404}, {"POST", "/api/chat?escape=1", "{}", 404}, {"GET", "/api/tags", "bad", 400},
		{"POST", "http://other.invalid/api/chat", "{}", 404},
	} {
		r := httptest.NewRequest(tc.method, tc.path, bytes.NewBufferString(tc.body))
		r.Header.Set("Authorization", "bearer test")
		r.Header.Set("Cookie", "guest=x")
		r.Header.Set("Origin", "http://other.invalid")
		rec := httptest.NewRecorder()
		proxy.ServeHTTP(rec, r)
		if rec.Code != tc.status || rec.Header().Get("Set-Cookie") != "" || rec.Header().Get("Location") != "" {
			t.Fatalf("%s %s: %d, %v", tc.method, tc.path, rec.Code, rec.Header())
		}
		if rec.Code == 200 && rec.Body.String() != tc.body {
			t.Fatal("chat bytes changed")
		}
	}
	r := httptest.NewRequest("POST", "/api/chat", nil)
	r.Header.Set("Connection", "lease, Upgrade")
	rec := httptest.NewRecorder()
	proxy.ServeHTTP(rec, r)
	if rec.Code != 400 || calls != 4 {
		t.Fatalf("upgrade status %d, upstream calls %d", rec.Code, calls)
	}
}
