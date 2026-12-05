// SPDX-License-Identifier: Apache-2.0
package main

import (
	"io"
	"net"
	"time"
)

// fixedStream is shared by TCP connections and the virtio socket transport.
type fixedStream interface {
	io.ReadWriteCloser
	CloseWrite() error
}

func dialLoopback(address string) (fixedStream, error) {
	conn, err := net.DialTimeout("tcp4", address, 5*time.Second)
	if err != nil {
		return nil, err
	}
	return conn.(*net.TCPConn), nil
}

// Keep the other direction alive after an orderly FIN. Some request streams
// close their writing half while waiting for the last bytes of the reply.
func relay(left, right fixedStream) {
	defer left.Close()
	defer right.Close()
	copyHalf := func(dst, src fixedStream) {
		// Some virtio hosts accept only one data descriptor per guest
		// packet. Larger writes can be dropped even under light load.
		// Hide ReaderFrom and WriterTo so socket fast paths cannot bypass
		// this 4 KiB bound. Each direction still forwards arbitrary streams.
		writer, reader := struct{ io.Writer }{dst}, struct{ io.Reader }{src}
		if _, err := io.CopyBuffer(writer, reader, make([]byte, 4096)); err == nil {
			if dst.CloseWrite() == nil {
				return
			}
		}
		// A reset or failed shutdown must also wake the other copy.
		dst.Close()
		src.Close()
	}
	done := make(chan struct{})
	go func() {
		copyHalf(right, left)
		close(done)
	}()
	copyHalf(left, right)
	<-done
}

func serve(accept, dial func() (fixedStream, error)) error {
	// Bound live and pending connections without stalling established streams.
	available := make(chan struct{}, 64)
	for {
		in, err := accept()
		if err != nil {
			return err
		}
		select {
		case available <- struct{}{}:
			go func() {
				defer func() { <-available }()
				out, err := dial()
				if err != nil {
					in.Close()
					return
				}
				relay(in, out)
			}()
		default:
			in.Close()
		}
	}
}
