//go:build strandcase_turso && unix

// SPDX-License-Identifier: Apache-2.0
package tursodb

import (
	"os"
	"syscall"
)

func singleLink(_ string, info os.FileInfo) (bool, error) {
	return info.Sys().(*syscall.Stat_t).Nlink == 1, nil
}
