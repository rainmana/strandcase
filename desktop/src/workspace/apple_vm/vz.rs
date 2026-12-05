// SPDX-License-Identifier: Apache-2.0
//! Ownership boundary for desktop/macos/vz_agent.h.
use super::MAX_STREAMS;
use crate::Result;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::io;
use std::os::fd::{BorrowedFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::ptr::NonNull;
use std::sync::Arc;
use tokio::net::UnixStream as AsyncStream;
use tokio::runtime::Handle;
use tokio::sync::Semaphore;

const GRAPH: u32 = 18452;
const MODEL: u32 = 11434;
const AGENT: u32 = 50051;

type Accept = extern "C" fn(*mut c_void, u32, c_int, *mut c_void);

unsafe extern "C" {
    fn sc_vz_start(
        kernel: *const c_char,
        initrd: *const c_char,
        work: *const c_char,
        accept: Accept,
        ctx: *mut c_void,
        error: *mut c_char,
        error_len: usize,
    ) -> *mut c_void;
    fn sc_vz_running(machine: *mut c_void) -> bool;
    fn sc_vz_connect(
        machine: *mut c_void,
        port: u32,
        fd: *mut c_int,
        error: *mut c_char,
        error_len: usize,
    ) -> *mut c_void;
    fn sc_vz_connection_release(connection: *mut c_void);
    fn sc_vz_stop(machine: *mut c_void);
}

struct Routes {
    graph: PathBuf,
    ollama: PathBuf,
    runtime: Handle,
    slots: Arc<Semaphore>,
}

pub(super) struct Machine {
    handle: NonNull<c_void>,
    // The bridge borrows the stable allocation until sc_vz_stop returns.
    _routes: Box<Routes>,
}

// SAFETY: the bridge serializes every VZ operation on its own dispatch queue.
// Arc owners keep the machine alive until all calls to connect have returned.
unsafe impl Send for Machine {}
unsafe impl Sync for Machine {}

impl Machine {
    pub(super) fn start(
        kernel: &Path,
        initrd: &Path,
        work: &Path,
        graph: &Path,
        runtime: Handle,
    ) -> Result<Self> {
        let path = |p: &Path| CString::new(p.as_os_str().as_bytes());
        let (kernel, initrd, work) = (path(kernel)?, path(initrd)?, path(work)?);
        let mut ollama = graph.as_os_str().to_owned();
        ollama.push(".ollama");
        let mut routes = Box::new(Routes {
            graph: graph.to_owned(),
            ollama: PathBuf::from(ollama),
            runtime,
            slots: Arc::new(Semaphore::new(MAX_STREAMS)),
        });
        let mut error = [0; 1024];
        // SAFETY: paths live through the call. Routes outlives all callbacks.
        let ptr = unsafe {
            sc_vz_start(
                kernel.as_ptr(),
                initrd.as_ptr(),
                work.as_ptr(),
                accept,
                (&raw mut *routes).cast(),
                error.as_mut_ptr(),
                error.len(),
            )
        };
        let handle = NonNull::new(ptr).ok_or_else(|| message(&error))?;
        Ok(Self {
            handle,
            _routes: routes,
        })
    }

    pub(super) fn running(&self) -> bool {
        unsafe { sc_vz_running(self.handle.as_ptr()) }
    }

    pub(super) fn connect_agent(&self) -> io::Result<Connection> {
        let mut fd = -1;
        let mut error = [0; 1024];
        let ptr = unsafe {
            sc_vz_connect(
                self.handle.as_ptr(),
                AGENT,
                &mut fd,
                error.as_mut_ptr(),
                error.len(),
            )
        };
        let handle = NonNull::new(ptr).ok_or_else(|| message(&error))?;
        Ok(Connection { handle, fd })
    }
}

fn message(error: &[c_char]) -> io::Error {
    // The bridge always NUL terminates the buffer.
    let detail = unsafe { CStr::from_ptr(error.as_ptr()) }.to_string_lossy();
    io::Error::other(format!("Apple Virtualization: {detail}"))
}

impl Drop for Machine {
    fn drop(&mut self) {
        unsafe { sc_vz_stop(self.handle.as_ptr()) };
    }
}

pub(super) struct Connection {
    handle: NonNull<c_void>,
    fd: RawFd,
}

// SAFETY: the bridge transfers a retained connection with its open descriptor;
// either direction may release its retain on any thread after forwarding stops.
unsafe impl Send for Connection {}

impl Connection {
    pub(super) fn stream(&self) -> io::Result<AsyncStream> {
        // The VZ connection owns the original fd for the whole copy operation.
        let fd = unsafe { BorrowedFd::borrow_raw(self.fd) }.try_clone_to_owned()?;
        let stream = UnixStream::from(fd);
        stream.set_nonblocking(true)?;
        AsyncStream::from_std(stream)
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        unsafe { sc_vz_connection_release(self.handle.as_ptr()) };
    }
}

extern "C" fn accept(ctx: *mut c_void, port: u32, fd: c_int, ptr: *mut c_void) {
    let Some(handle) = NonNull::new(ptr) else {
        return;
    };
    let connection = Connection { handle, fd };
    // SAFETY: sc_vz_stop drains callbacks before Machine frees its Routes.
    let routes = unsafe { &*ctx.cast::<Routes>() };
    let path = match port {
        GRAPH => routes.graph.clone(),
        MODEL => routes.ollama.clone(),
        _ => return,
    };
    let Ok(permit) = routes.slots.clone().try_acquire_owned() else {
        return;
    };
    routes.runtime.spawn(async move {
        let _slot = permit;
        if let Ok(mut guest) = connection.stream()
            && let Ok(mut host) = AsyncStream::connect(path).await
        {
            let _ = tokio::io::copy_bidirectional(&mut guest, &mut host).await;
        }
    });
}
