// SPDX-License-Identifier: Apache-2.0
package main

import (
	"bytes"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func tcpPair(t *testing.T) (*net.TCPConn, *net.TCPConn) {
	t.Helper()
	server, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	left, err := net.DialTCP("tcp4", nil, server.Addr().(*net.TCPAddr))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { left.Close() })
	right, err := server.AcceptTCP()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { right.Close() })
	if err := left.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	return left, right
}

// Exercise the same pollable descriptor and SHUT_WR path as AF_VSOCK on CI
// machines without a hypervisor. Native VM acceptance covers the actual CID.
func fileSocketPair(t *testing.T) (vmSocket, vmSocket) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_NONBLOCK|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	left := vmSocket{os.NewFile(uintptr(fds[0]), "test-guest")}
	right := vmSocket{os.NewFile(uintptr(fds[1]), "test-host")}
	t.Cleanup(func() { left.Close(); right.Close() })
	if err := right.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	return left, right
}

func TestRelayPreservesFinalReplyAfterRequestFIN(t *testing.T) {
	client, left := tcpPair(t)
	right, server := fileSocketPair(t)
	done := make(chan struct{})
	go func() {
		relay(left, right)
		close(done)
	}()
	request := []byte{0, 1, 2, 0xff}
	if _, err := client.Write(request); err != nil {
		t.Fatal(err)
	}
	if err := client.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	actual, err := io.ReadAll(server)
	if err != nil || !bytes.Equal(actual, request) {
		t.Fatalf("request %x, error %v", actual, err)
	}
	response := bytes.Repeat([]byte("source evidence\n"), 3072)
	if _, err := server.Write(response); err != nil {
		t.Fatal(err)
	}
	if err := server.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	actual, err = io.ReadAll(client)
	if err != nil || !bytes.Equal(actual, response) {
		t.Fatalf("reply has %d bytes, error %v", len(actual), err)
	}
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("stream relay remained live after both peers finished")
	}
}

func TestFailedDialClosesOnlyThatConnection(t *testing.T) {
	client, in := tcpPair(t)
	offered := true
	stop := errors.New("listener closed")
	err := serve(func() (fixedStream, error) {
		if offered {
			offered = false
			return in, nil
		}
		return nil, stop
	}, func() (fixedStream, error) { return nil, syscall.ECONNREFUSED })
	if err != stop {
		t.Fatalf("unexpected listener error %v", err)
	}
	var b [1]byte
	if n, err := client.Read(b[:]); n != 0 || !errors.Is(err, io.EOF) {
		t.Fatalf("unavailable destination returned %d bytes and error %v", n, err)
	}
}

func TestGuestGRPCRejectsForeignPeer(t *testing.T) {
	// The accept wrapper must discard a connection outside the host address
	// family/CID even if a listener handed it a valid data stream.
	address := filepath.Join(t.TempDir(), "listen")
	original, err := net.ListenUnix("unix", &net.UnixAddr{Name: address, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer original.Close()
	raw, err := original.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	dup := -1
	var dupErr error
	if err := raw.Control(func(fd uintptr) {
		dup, dupErr = syscall.Dup(int(fd))
	}); err != nil || dupErr != nil {
		t.Fatalf("duplicate listener: %v/%v", err, dupErr)
	}
	socket := vmSocket{os.NewFile(uintptr(dup), "foreign-listener")}
	defer socket.Close()
	type accepted struct {
		foreign bool
		err     error
	}
	done := make(chan accepted, 1)
	go func() {
		conn, err := socket.acceptHost()
		if conn != nil {
			conn.Close()
		}
		done <- accepted{conn != nil, err}
	}()
	client, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: address, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if err := client.SetReadDeadline(time.Now().Add(5 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var b [1]byte
	if _, err := client.Read(b[:]); !errors.Is(err, io.EOF) {
		t.Fatalf("foreign peer could still use guest gRPC: %v", err)
	}
	socket.Close()
	select {
	case result := <-done:
		if result.foreign || result.err == nil {
			t.Fatalf("foreign peer accepted or listener did not close: %+v", result)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("guest listener did not wake on close")
	}
}
