//go:build unix

// SPDX-License-Identifier: Apache-2.0
package graphproxy

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
)

func privateSocketDirectory(path string) error {
	info, err := os.Lstat(path)
	if err != nil {
		return err
	}
	uid := uint32(os.Geteuid())
	if !info.IsDir() || info.Mode().Perm() != 0700 || info.Sys().(*syscall.Stat_t).Uid != uid {
		return errors.New("VM sockets require an existing owner-private (0700) directory")
	}
	// The launcher creates this directory under the system's sticky /tmp.
	// A user setting the variable directly must not route through a directory
	// another account can rename. Check both the supplied path and its actual
	// ancestors (e.g. macOS resolves /tmp to /private/tmp).
	real, err := filepath.EvalSymlinks(path)
	if err != nil {
		return err
	}
	root, err := os.Stat("/")
	if err != nil {
		return err
	}
	systemUID := root.Sys().(*syscall.Stat_t).Uid
	for _, start := range []string{path, real} {
		for dir := start; ; dir = filepath.Dir(dir) {
			m, err := os.Lstat(dir)
			if err != nil {
				return err
			}
			owner := m.Sys().(*syscall.Stat_t).Uid
			if owner != 0 && owner != uid && owner != systemUID {
				return errors.New("untrusted VM socket ancestor")
			}
			if m.Mode()&os.ModeSymlink == 0 && (!m.IsDir() || (m.Mode().Perm()&0022 != 0 && m.Mode()&os.ModeSticky == 0)) {
				return errors.New("VM socket ancestor can be replaced by another user")
			}
			if filepath.Dir(dir) == dir {
				break
			}
		}
	}
	return nil
}
