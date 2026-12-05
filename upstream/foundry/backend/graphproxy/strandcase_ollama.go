// SPDX-License-Identifier: Apache-2.0
// Copyright Strandcase contributors.
package graphproxy

import (
	"errors"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"time"
)

// Ollama is the only model endpoint reachable from the isolated guest. Never
// use proxy environment variables, forward guest cookies or credentials, or
// follow a redirect. Model installation and management remain host operations.
func ollamaCallbacks() (http.Handler, func()) {
	transport := &http.Transport{IdleConnTimeout: 30 * time.Second}
	origin := &url.URL{Scheme: "http", Host: "127.0.0.1:11434"}
	return ollamaHandler(origin, transport), transport.CloseIdleConnections
}

func ollamaHandler(origin *url.URL, transport http.RoundTripper) http.Handler {
	proxy := &httputil.ReverseProxy{
		Transport:     transport,
		FlushInterval: -1, // deliver streaming chat chunks as they arrive
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(origin)
			r.Out.Host = origin.Host
			r.Out.Header = make(http.Header)
			if r.In.Method == http.MethodPost {
				r.Out.Header.Set("Content-Type", "application/json")
			}
			r.Out.Trailer = nil
		},
		ModifyResponse: func(r *http.Response) error {
			if r.StatusCode == http.StatusSwitchingProtocols || r.StatusCode >= 300 && r.StatusCode < 400 {
				return errors.New("Ollama returned a redirect or upgrade")
			}
			contentType := r.Header.Get("Content-Type")
			r.Header = make(http.Header)
			if contentType != "" {
				r.Header.Set("Content-Type", contentType)
			}
			r.Trailer = nil
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			http.Error(w, "local Ollama request failed", http.StatusBadGateway)
		},
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.IsAbs() || r.URL.Host != "" || r.RequestURI != r.URL.Path || r.URL.RawPath != "" {
			http.NotFound(w, r)
			return
		}
		if len(r.Header.Values("Upgrade")) != 0 || len(r.Trailer) != 0 {
			http.Error(w, "upgrades and trailers are unsupported", http.StatusBadRequest)
			return
		}
		for _, value := range r.Header.Values("Connection") {
			for _, token := range strings.Split(value, ",") {
				if strings.EqualFold(strings.TrimSpace(token), "upgrade") {
					http.Error(w, "upgrades are unsupported", http.StatusBadRequest)
					return
				}
			}
		}
		var method string
		switch r.URL.Path {
		case "/api/tags", "/api/version":
			method = http.MethodGet
		case "/api/chat", "/api/show":
			method = http.MethodPost
		default:
			http.NotFound(w, r)
			return
		}
		if r.Method != method {
			w.Header().Set("Allow", method)
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		if method == http.MethodGet && (r.ContentLength != 0 || len(r.TransferEncoding) != 0) {
			http.Error(w, "unexpected body", http.StatusBadRequest)
			return
		}
		// Agent RPCs have a 32 MiB message budget.
		const limit = 32 << 20
		if r.ContentLength > limit {
			http.Error(w, "request exceeds the agent's size limit", http.StatusRequestEntityTooLarge)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, limit)
		proxy.ServeHTTP(w, r)
	})
}
