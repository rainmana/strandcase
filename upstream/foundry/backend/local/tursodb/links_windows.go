//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package tursodb

import (
	"os"
	"syscall"
)

func singleLink(path string, _ os.FileInfo) (bool, error) {
	file, err := os.Open(path)
	if err != nil {
		return false, err
	}
	defer file.Close()
	var info syscall.ByHandleFileInformation
	err = syscall.GetFileInformationByHandle(syscall.Handle(file.Fd()), &info)
	return info.NumberOfLinks == 1, err
}
