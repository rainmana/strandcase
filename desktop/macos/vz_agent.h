// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// The callback runs on the VM's serial queue. Hand the connection to a worker
// promptly. Each successful accept/connect transfers one connection handle.
// The descriptor is borrowed and remains valid until the handle is released.
typedef void (*sc_vz_accept_cb)(void *ctx, uint32_t host_port, int socket_fd, void *connection);

// Paths are NUL-terminated filesystem representations. Call from outside the
// VM queue. Keep ctx valid until stop returns. Serialize stop with other
// operations on the same VM handle. stop consumes the VM handle.
void *sc_vz_start(const char *kernel, const char *initrd, const char *work,
                  sc_vz_accept_cb accept, void *ctx, char *error, size_t error_len);
void *sc_vz_connect(void *vm, uint32_t guest_port, int *fd, char *error, size_t error_len);
bool sc_vz_running(void *vm);
void sc_vz_stop(void *vm);
void sc_vz_connection_release(void *connection);
