// SPDX-License-Identifier: Apache-2.0
package id

import (
	"crypto/sha256"
	"fmt"
	"strings"
	"testing"
)

func TestWorkerIDFitsLeaseColumns(t *testing.T) {
	const pid = 34567
	boundaryHost := strings.Repeat("h", 58)
	for _, host := range []string{"", "case-workstation", boundaryHost} {
		want := fmt.Sprintf("%s:%d", host, pid)
		if got := workerID(host, pid); got != want {
			t.Fatalf("short worker ID = %q, want %q", got, want)
		}
	}
	longHost := strings.Repeat("h", 63)
	want := fmt.Sprintf("%x", sha256.Sum256([]byte(longHost+":34567")))
	if got := workerID(longHost, pid); got != want || len(got) != 64 {
		t.Fatalf("extended worker ID = %q, want %q", got, want)
	}
	if want == workerID(longHost+"2", pid) || want == workerID(longHost, pid+1) {
		t.Fatal("distinct long hosts and processes need distinct lease owners")
	}
}
