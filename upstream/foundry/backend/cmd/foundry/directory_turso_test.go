//go:build strandcase_turso

// SPDX-License-Identifier: Apache-2.0
package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestTursoWorkspaceIdentity(t *testing.T) {
	root := t.TempDir()
	path := filepath.Join(root, "secrets")
	require.NoError(t, os.Mkdir(path, 0700))
	cfg := &Config{}
	for _, invalid := range []string{"", "secrets", root, path} {
		cfg.Local.SecretsDir = invalid
		_, _, err := openDirectory(t.Context(), cfg, nil)
		require.Error(t, err)
	}
	identity := filepath.Join(path, "workspace-id")
	require.NoError(t, os.WriteFile(identity, []byte(strings.Repeat("x", 32)), 0600))
	_, _, err := openDirectory(t.Context(), cfg, nil)
	require.ErrorContains(t, err, "invalid Strandcase workspace identity")
	if runtime.GOOS == "windows" && len(filepath.VolumeName(path)) == 2 {
		cfg.Local.SecretsDir = "\\\\?\\" + path
	}
	for _, id := range []string{strings.Repeat("ab", 16), strings.Repeat("cd", 16)} {
		require.NoError(t, os.WriteFile(identity, []byte(id), 0600))
		_, closeDB, err := openDirectory(t.Context(), cfg, nil)
		require.NoError(t, err)
		require.NoError(t, closeDB())
		require.FileExists(t, filepath.Join(root, "metadata-"+id+".db"))
	}
}
