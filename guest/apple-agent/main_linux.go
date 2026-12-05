// SPDX-License-Identifier: Apache-2.0
// PID 1 for the diskless Strandcase Apple Silicon agent guest.
package main

import (
	"errors"
	"fmt"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"
	"unsafe"
)

const (
	agentPath = "/opt/strandcase/bin/ontology-agent"
	workTag   = "strandcase-work"
	workRoot  = "/work"
	agentHome = "/run/strandcase-agent"
	agentAddr = "127.0.0.1:50051"
)

func main() {
	if os.Getpid() != 1 {
		fmt.Fprintln(os.Stderr, "Strandcase guest init must run as PID 1")
		os.Exit(1)
	}
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "Strandcase guest:", err)
	}
	syscall.Sync()
	if err := syscall.Reboot(syscall.LINUX_REBOOT_CMD_POWER_OFF); err != nil {
		fmt.Fprintln(os.Stderr, "Strandcase guest poweroff:", err)
	}
	// Exiting PID 1 causes a kernel panic if the platform cannot power off.
	for {
		time.Sleep(time.Hour)
	}
}

func run() error {
	terminate := make(chan os.Signal, 1)
	signal.Notify(terminate, syscall.SIGTERM, syscall.SIGINT, syscall.SIGPWR)
	defer signal.Stop(terminate)
	if err := prepareGuest(); err != nil {
		return err
	}
	failed := make(chan error, 3)
	grpc, err := listenVSocket(50051)
	if err != nil {
		return fmt.Errorf("open host gRPC transport: %w", err)
	}
	defer grpc.Close()
	go func() {
		failed <- serve(grpc.acceptHost, func() (fixedStream, error) { return dialLoopback(agentAddr) })
	}()
	// These are the only guest-to-host routes. RPC payloads and HTTP bytes are
	// forwarded unchanged, including scoped graph credentials and model streams.
	for _, port := range []int{11434, 18452} {
		listener, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: port})
		if err != nil {
			return fmt.Errorf("open loopback bridge %d: %w", port, err)
		}
		defer listener.Close()
		go func() {
			failed <- serve(func() (fixedStream, error) { return listener.AcceptTCP() },
				func() (fixedStream, error) { return dialHost(uint32(port)) })
		}()
	}

	proc, err := startAgent()
	if err != nil {
		return fmt.Errorf("start ontology agent: %w", err)
	}
	defer proc.Release()
	exited := make(chan error, 1)
	go func() { exited <- reapAgent(proc.Pid) }()
	var reason error
	select {
	case err := <-exited:
		return err
	case err := <-failed:
		reason = fmt.Errorf("agent transport stopped: %w", err)
	case <-terminate:
	}
	// For a guest-requested shutdown the agent receives its drain interval.
	// A host VM stop also destroys all guest processes and transport endpoints.
	_ = syscall.Kill(-proc.Pid, syscall.SIGTERM)
	select {
	case <-exited:
	case <-time.After(105 * time.Second):
		_ = syscall.Kill(-proc.Pid, syscall.SIGKILL)
	}
	return reason
}

func prepareGuest() error {
	secure := uintptr(syscall.MS_NOSUID | syscall.MS_NODEV | syscall.MS_NOEXEC)
	for _, m := range []struct {
		source, target, typ, options string
		flags                        uintptr
	}{
		{"devtmpfs", "/dev", "devtmpfs", "mode=0755", syscall.MS_NOSUID | syscall.MS_NOEXEC},
		{"proc", "/proc", "proc", "", secure},
		{"sysfs", "/sys", "sysfs", "", secure | syscall.MS_RDONLY},
		{"tmpfs", "/tmp", "tmpfs", "mode=1777", secure},
		{"tmpfs", "/run", "tmpfs", "mode=0755", secure},
	} {
		if err := syscall.Mount(m.source, m.target, m.typ, m.flags, m.options); err != nil {
			return fmt.Errorf("mount %s: %w", m.target, err)
		}
	}
	for _, name := range []string{"vsock", "vmw_vsock_virtio_transport_common", "vmw_vsock_virtio_transport"} {
		if err := loadModule(name); err != nil {
			return fmt.Errorf("load %s: %w", name, err)
		}
	}
	if err := enableLoopback(); err != nil {
		return fmt.Errorf("enable loopback: %w", err)
	}
	// The PCI share can finish probing shortly after the kernel starts init.
	deadline := time.Now().Add(10 * time.Second)
	for {
		err := syscall.Mount(workTag, workRoot, "virtiofs", secure|syscall.MS_RDONLY, "")
		if err == nil {
			return nil
		}
		if !(errors.Is(err, syscall.ENOENT) || errors.Is(err, syscall.ENODEV)) || time.Now().After(deadline) {
			return fmt.Errorf("mount read-only work share: %w", err)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

func loadModule(name string) error {
	data, err := os.ReadFile("/lib/strandcase/modules/" + name + ".ko")
	if err != nil {
		return err
	}
	if len(data) == 0 {
		return errors.New("empty kernel module")
	}
	var params [1]byte
	_, _, errno := syscall.Syscall(syscall.SYS_INIT_MODULE, uintptr(unsafe.Pointer(&data[0])), uintptr(len(data)), uintptr(unsafe.Pointer(&params[0])))
	if errno != 0 && errno != syscall.EEXIST {
		return errno
	}
	return nil
}

func enableLoopback() error {
	fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer syscall.Close(fd)
	// Linux struct ifreq uses a 16-byte interface name and a union; only its
	// short flags member is used here (the remaining bytes reserve the union).
	req := struct {
		Name  [16]byte
		Flags uint16
		_     [22]byte
	}{}
	copy(req.Name[:], "lo")
	ioctl := func(op uintptr) syscall.Errno {
		_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), op, uintptr(unsafe.Pointer(&req)))
		return errno
	}
	if errno := ioctl(syscall.SIOCGIFFLAGS); errno != 0 {
		return errno
	}
	req.Flags |= syscall.IFF_UP
	if errno := ioctl(syscall.SIOCSIFFLAGS); errno != 0 {
		return errno
	}
	return nil
}

func startAgent() (*os.Process, error) {
	// Use the staged tree's POSIX owner so the agent can read private files.
	// Both the host share and the guest mount disallow writes to host files.
	var share syscall.Stat_t
	if err := syscall.Stat(workRoot, &share); err != nil {
		return nil, err
	}
	if err := os.Mkdir(agentHome, 0700); err != nil {
		return nil, err
	}
	if err := os.Chown(agentHome, int(share.Uid), int(share.Gid)); err != nil {
		return nil, err
	}
	// Agent logs can contain model requests. Keep them out of the VM console.
	null, err := os.OpenFile(os.DevNull, os.O_RDWR, 0)
	if err != nil {
		return nil, err
	}
	defer null.Close()
	args := []string{agentPath, "serve", "--addr", agentAddr, "--files-root", workRoot, "--allow-private-model-hosts",
		"--max-concurrent-turns", "2", "--max-concurrent-reads", "8", "--max-concurrent-asks", "4",
		"--max-concurrent-titles", "4", "--max-concurrent-probes", "1", "--drain-secs", "100"}
	return os.StartProcess(agentPath, args, &os.ProcAttr{
		Dir: agentHome, Files: []*os.File{null, null, null},
		Env: []string{"PATH=/opt/strandcase/bin", "HOME=" + agentHome, "TMPDIR=/tmp"},
		Sys: &syscall.SysProcAttr{Setpgid: true, Credential: &syscall.Credential{Uid: share.Uid, Gid: share.Gid}},
	})
}

// PID 1 must reap orphan descendants as well as the original worker. One
// wait loop owns all children, avoiding a race with process-specific waits.
func reapAgent(pid int) error {
	for {
		var status syscall.WaitStatus
		reaped, err := syscall.Wait4(-1, &status, 0, nil)
		if errors.Is(err, syscall.EINTR) {
			continue
		}
		if err != nil {
			return fmt.Errorf("wait for guest worker: %w", err)
		}
		if reaped == pid {
			if status.Signaled() {
				return fmt.Errorf("ontology agent exited on signal %d", status.Signal())
			}
			return fmt.Errorf("ontology agent exited with status %d", status.ExitStatus())
		}
	}
}
