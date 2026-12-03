// SPDX-License-Identifier: Apache-2.0
//! Finder must register the real app with Launch Services before any bundled helper starts.
use super::{
    Options, POLL, STOP, check_stop, managed::StopOnClose, start_workspace, until_stopped,
};
use crate::{FoundryWindow, Result};
use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use tauri::{AppHandle, RunEvent, WindowEvent};

fn receive<T>(channel: Receiver<T>) -> Result<T> {
    loop {
        check_stop()?;
        match channel.recv_timeout(POLL) {
            Ok(value) => return Ok(value),
            Err(RecvTimeoutError::Timeout) => continue,
            Err(RecvTimeoutError::Disconnected) => {
                check_stop()?;
                return Err("Foundry window closed".into());
            }
        }
    }
}

// An absent dependency, a service crash or a signal must also close the native
// event loop when startup has yet to open a window. Dispatch exit on the main
// thread; an already closed loop can safely discard the request.
struct ExitOnServiceStop(AppHandle);

impl Drop for ExitOnServiceStop {
    fn drop(&mut self) {
        let app = self.0.clone();
        let _ = self.0.run_on_main_thread(move || app.exit(0));
    }
}

pub(super) fn run(opts: Options) -> Result<()> {
    let mut context = tauri::generate_context!();
    let window = FoundryWindow::prepare(&mut context, 3000)?;
    let app = tauri::Builder::default().build(context)?;
    let handle = app.handle().clone();
    let (launch, registered) = mpsc::channel();

    std::thread::scope(|scope| {
        let worker = scope.spawn(move || {
            let exit_guard = ExitOnServiceStop(handle);
            receive(registered)?;
            start_workspace(opts, || {
                let (opened, result) = mpsc::channel();
                let ui = exit_guard.0.clone();
                exit_guard.0.run_on_main_thread(move || {
                    if !STOP.load(Ordering::Relaxed) {
                        let _ = opened.send(window.open(&ui));
                    }
                })?;
                receive(result)??;
                Ok(())
            })
        });

        let code = {
            let _stop = StopOnClose(&STOP);
            app.run_return(move |app, event| match event {
                RunEvent::Ready => {
                    let _ = launch.send(());
                }
                RunEvent::WindowEvent {
                    event: WindowEvent::Destroyed,
                    ..
                } => app.exit(0),
                RunEvent::ExitRequested { .. } | RunEvent::Exit => {
                    STOP.store(true, Ordering::Relaxed)
                }
                _ => {}
            })
        };
        until_stopped(worker.join().map_err(|_| "workspace supervisor panicked")?)?;
        if code != 0 {
            return Err(format!("Foundry window exited with status {code}").into());
        }
        Ok(())
    })
}
