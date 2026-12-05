// SPDX-License-Identifier: Apache-2.0
package main

import (
	"os"
	"syscall"
	"time"
	"unsafe"
)

// Linux UAPI <linux/vm_sockets.h>. Go's syscall package does not expose
// sockaddr_vm. Only the host CID is accepted as a peer in either direction.
const (
	afVSOCK = 40
	cidHost = 2
	cidAny  = ^uint32(0)
)

type sockaddrVM struct {
	Family uint16
	_      uint16
	Port   uint32
	CID    uint32
	_      [4]byte
}

type vmSocket struct{ *os.File }

func newVSocket() (vmSocket, error) {
	fd, err := syscall.Socket(afVSOCK, syscall.SOCK_STREAM|syscall.SOCK_NONBLOCK|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return vmSocket{}, err
	}
	return vmSocket{os.NewFile(uintptr(fd), "vsock")}, nil
}

func (s vmSocket) CloseWrite() error {
	raw, err := s.SyscallConn()
	if err != nil {
		return err
	}
	var shutdown error
	if err := raw.Control(func(fd uintptr) { shutdown = syscall.Shutdown(int(fd), syscall.SHUT_WR) }); err != nil {
		return err
	}
	return shutdown
}

func listenVSocket(port uint32) (vmSocket, error) {
	s, err := newVSocket()
	if err != nil {
		return vmSocket{}, err
	}
	address := sockaddrVM{Family: afVSOCK, CID: cidAny, Port: port}
	if _, _, errno := syscall.Syscall(syscall.SYS_BIND, s.Fd(), uintptr(unsafe.Pointer(&address)), unsafe.Sizeof(address)); errno != 0 {
		s.Close()
		return vmSocket{}, errno
	}
	if err := syscall.Listen(int(s.Fd()), 64); err != nil {
		s.Close()
		return vmSocket{}, err
	}
	return s, nil
}

func (s vmSocket) acceptHost() (fixedStream, error) {
	raw, err := s.SyscallConn()
	if err != nil {
		return nil, err
	}
	for {
		var fd uintptr
		var peer sockaddrVM
		var errno syscall.Errno
		err = raw.Read(func(listener uintptr) bool {
			for {
				size := uint32(unsafe.Sizeof(peer))
				fd, _, errno = syscall.Syscall6(syscall.SYS_ACCEPT4, listener,
					uintptr(unsafe.Pointer(&peer)), uintptr(unsafe.Pointer(&size)),
					syscall.SOCK_NONBLOCK|syscall.SOCK_CLOEXEC, 0, 0)
				if errno != syscall.EINTR {
					return errno != syscall.EAGAIN
				}
			}
		})
		if err != nil {
			return nil, err
		}
		if errno != 0 {
			if errno == syscall.ECONNABORTED {
				continue
			}
			return nil, errno
		}
		if peer.Family == afVSOCK && peer.CID == cidHost {
			return vmSocket{os.NewFile(fd, "vsock-host")}, nil
		}
		syscall.Close(int(fd))
	}
}

func dialHost(port uint32) (fixedStream, error) {
	s, err := newVSocket()
	if err != nil {
		return nil, err
	}
	if err := s.connectHost(port); err != nil {
		s.Close()
		return nil, err
	}
	return s, nil
}

func (s vmSocket) connectHost(port uint32) error {
	address := sockaddrVM{Family: afVSOCK, CID: cidHost, Port: port}
	_, _, errno := syscall.Syscall(syscall.SYS_CONNECT, s.Fd(), uintptr(unsafe.Pointer(&address)), unsafe.Sizeof(address))
	if errno == 0 {
		return nil
	}
	if errno != syscall.EINPROGRESS && errno != syscall.EINTR {
		return errno
	}
	// Poll level-triggered readiness, including when the connect completes
	// before the wait begins. SO_ERROR is meaningful after writable readiness.
	fd := s.Fd()
	poll := struct {
		FD       int32
		Events   int16
		Returned int16
	}{FD: int32(fd), Events: 4} // POLLOUT
	deadline := time.Now().Add(5 * time.Second)
	for {
		remaining := time.Until(deadline)
		if remaining <= 0 {
			return os.ErrDeadlineExceeded
		}
		wait := syscall.NsecToTimespec(remaining.Nanoseconds())
		n, _, errno := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&poll)), 1, uintptr(unsafe.Pointer(&wait)), 0, 0, 0)
		if errno == syscall.EINTR {
			continue
		}
		if errno != 0 {
			return errno
		}
		if n == 0 {
			return os.ErrDeadlineExceeded
		}
		result, err := syscall.GetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_ERROR)
		if err == nil && result != 0 {
			err = syscall.Errno(result)
		}
		return err
	}
}
