//go:build !unix

// SPDX-License-Identifier: Apache-2.0
package graphproxy

import "errors"

func privateSocketDirectory(string) error {
	return errors.New("VM callbacks require Unix sockets in a private directory")
}
