// Modified by Strandcase contributors to fit worker identities in Foundry lease columns.

package id

import (
	"crypto/rand"
	"crypto/sha256"
	"fmt"
	"os"
	"time"

	"github.com/oklog/ulid/v2"
)

// New returns a fresh monotonic ULID as a string.
func New() string {
	entropy := ulid.Monotonic(rand.Reader, 0)
	id, _ := ulid.New(ulid.Timestamp(time.Now()), entropy)
	return id.String()
}

// NewWorkerID identifies this process across workers, including those with 64-character lease columns.
func NewWorkerID() string {
	host, _ := os.Hostname()
	return workerID(host, os.Getpid())
}

func workerID(host string, pid int) string {
	identity := fmt.Sprintf("%s:%d", host, pid)
	if len(identity) <= 64 {
		return identity
	}
	return fmt.Sprintf("%x", sha256.Sum256([]byte(identity)))
}
