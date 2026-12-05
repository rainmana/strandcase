// SPDX-License-Identifier: Apache-2.0
// Copyright Strandcase contributors.
package graphproxy

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// The guest bridges this loopback port to the host's graph socket. It has no
// direct route to HelixDB. Every callback still runs the original scoped handler.
const vmGraphURL = "http://127.0.0.1:18452"

var activeVM atomic.Pointer[VMCallbacks]

type vmRoute struct {
	handler http.Handler
	ctx     context.Context
	proxy   context.Context
}

// VMCallbacks owns both owner-private Unix listeners for one Foundry process.
type VMCallbacks struct {
	mu         sync.RWMutex
	routes     map[string]vmRoute
	graph      *http.Server
	model      *http.Server
	closeModel func()
	serving    sync.WaitGroup
}

// ListenVMCallbacks serves graph and local Ollama callbacks over sockets inside
// an existing private directory. A requested setup that cannot bind fails closed.
func ListenVMCallbacks(path string) (*VMCallbacks, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return nil, errors.New("expected an absolute, clean graph socket path")
	}
	if err := privateSocketDirectory(filepath.Dir(path)); err != nil {
		return nil, err
	}
	graph, err := listenPrivate(path)
	if err != nil {
		return nil, err
	}
	model, err := listenPrivate(path + ".ollama")
	if err != nil {
		graph.Close()
		return nil, err
	}
	handler, closeModel := ollamaCallbacks()
	vm := &VMCallbacks{routes: make(map[string]vmRoute), closeModel: closeModel}
	vm.graph = &http.Server{Handler: vm, ReadHeaderTimeout: 10 * time.Second}
	vm.model = &http.Server{Handler: handler, ReadHeaderTimeout: 10 * time.Second}
	if !activeVM.CompareAndSwap(nil, vm) {
		graph.Close()
		model.Close()
		closeModel()
		return nil, errors.New("VM callbacks already running")
	}
	vm.serving.Go(func() { _ = vm.graph.Serve(graph) })
	vm.serving.Go(func() { _ = vm.model.Serve(model) })
	return vm, nil
}

func listenPrivate(path string) (net.Listener, error) {
	ln, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		return nil, err
	}
	// The 0700 parent protects the entry between bind and chmod.
	if err := os.Chmod(path, 0600); err != nil {
		ln.Close()
		return nil, err
	}
	return ln, nil
}

func (vm *VMCallbacks) Close() {
	vm.mu.Lock()
	vm.routes = nil
	vm.mu.Unlock()
	vm.graph.Close()
	vm.model.Close()
	vm.serving.Wait() // both socket names have been unlinked, even after immediate shutdown
	vm.closeModel()
	activeVM.CompareAndSwap(vm, nil)
}

func (vm *VMCallbacks) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	// Exactly one bearer. A second header could otherwise be interpreted
	// differently by an HTTP implementation on the other side of the bridge.
	auth := req.Header.Values("Authorization")
	if len(auth) != 1 {
		http.Error(w, "a live graph token is required", http.StatusUnauthorized)
		return
	}
	token, ok := strings.CutPrefix(auth[0], "Bearer ")
	vm.mu.RLock()
	route, exists := vm.routes[token]
	vm.mu.RUnlock()
	if !ok || !exists || route.ctx.Err() != nil || route.proxy.Err() != nil {
		http.Error(w, "a live graph token is required", http.StatusUnauthorized)
		return
	}
	if req.URL.IsAbs() || req.RequestURI != QueryPath {
		http.NotFound(w, req)
		return
	}
	// Preserve both directions of cancellation. The VM connection can drop,
	// or the attempt can be revoked while a host gateway query is in flight.
	ctx, cancel := context.WithCancel(req.Context())
	defer cancel()
	stop := context.AfterFunc(route.ctx, cancel)
	defer stop()
	route.handler.ServeHTTP(w, req.WithContext(ctx))
}

type callbackEndpoint struct {
	url    string
	ctx    context.Context
	cancel context.CancelFunc
	vm     *VMCallbacks
	native *http.Server
}

func serveCallback(parent context.Context, h http.Handler) (*callbackEndpoint, error) {
	ctx, cancel := context.WithCancel(parent)
	e := &callbackEndpoint{ctx: ctx, cancel: cancel, vm: activeVM.Load()}
	if e.vm != nil {
		e.url = vmGraphURL
		return e, nil
	}
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		cancel()
		return nil, fmt.Errorf("graphproxy: listen: %w", err)
	}
	e.url = "http://" + ln.Addr().String()
	e.native = &http.Server{Handler: h, ReadHeaderTimeout: 10 * time.Second, BaseContext: func(net.Listener) context.Context { return ctx }}
	go func() { _ = e.native.Serve(ln) }()
	return e, nil
}

func (e *callbackEndpoint) register(call context.Context, token string, h http.Handler) error {
	if e.vm == nil {
		return nil
	}
	vm := e.vm
	vm.mu.Lock()
	defer vm.mu.Unlock()
	if err := call.Err(); err != nil {
		return err
	}
	if err := e.ctx.Err(); err != nil {
		return err
	}
	if vm.routes == nil {
		return errors.New("graphproxy: VM callbacks closed")
	}
	if _, exists := vm.routes[token]; exists {
		return errors.New("graphproxy: duplicate VM route")
	}
	ctx, cancel := context.WithCancel(call)
	vm.routes[token] = vmRoute{h, ctx, e.ctx}
	stop := context.AfterFunc(e.ctx, cancel)
	context.AfterFunc(ctx, func() {
		stop()
		vm.mu.Lock()
		delete(vm.routes, token)
		vm.mu.Unlock()
	})
	return nil
}

func (e *callbackEndpoint) Close() error {
	e.cancel()
	if e.native != nil {
		return e.native.Close()
	}
	return nil
}
