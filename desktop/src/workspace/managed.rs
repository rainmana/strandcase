//! Keep the window and the supervisor in the same lifetime, including startup failures.

use crate::Result;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Sender};
use std::thread;

type CloseWindow = Box<dyn FnOnce() + Send>;

pub(super) struct StopOnClose<'a>(pub(super) &'a AtomicBool);

impl Drop for StopOnClose<'_> {
    fn drop(&mut self) {
        self.0.store(true, Ordering::Relaxed);
    }
}

pub(super) fn session(
    stop: &AtomicBool,
    supervise: impl FnOnce(Sender<()>) -> Result<()> + Send,
    open_window: impl FnOnce(Sender<CloseWindow>) -> Result<()>,
) -> Result<()> {
    let (ready, wait_ready) = mpsc::channel();
    let (window, handle) = mpsc::channel::<CloseWindow>();
    thread::scope(|scope| {
        let worker = scope.spawn(move || {
            let result = supervise(ready);
            if let Ok(close) = handle.recv() {
                close();
            }
            result
        });
        let view = {
            // Tauri can also unwind if native window creation fails. Stop children
            // before the scoped thread joins, including that failure path.
            let _stop = StopOnClose(stop);
            if wait_ready.recv().is_ok() {
                open_window(window)
            } else {
                drop(window);
                Ok(())
            }
        };
        worker
            .join()
            .map_err(|_| "workspace supervisor panicked")??;
        view
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::channel;
    use std::time::Duration;

    #[test]
    fn startup_failure_exits_without_opening_a_window() {
        let stop = AtomicBool::new(false);
        let result = session(
            &stop,
            |_| Err("missing service".into()),
            |_| panic!("opened prematurely"),
        );
        assert_eq!(result.unwrap_err().to_string(), "missing service");
    }

    #[test]
    fn closing_window_stops_supervisor_and_waits_for_shutdown() {
        let stop = AtomicBool::new(false);
        let drained = AtomicBool::new(false);
        session(
            &stop,
            |ready| {
                ready.send(())?;
                while !stop.load(Ordering::Relaxed) {
                    thread::yield_now();
                }
                drained.store(true, Ordering::Relaxed);
                Ok(())
            },
            |handle| {
                handle.send(Box::new(|| ())).unwrap();
                Ok(())
            },
        )
        .unwrap();
        assert!(drained.load(Ordering::Relaxed));
    }

    #[test]
    fn service_failure_closes_window_and_preserves_the_error() {
        let stop = AtomicBool::new(false);
        let (closed, wait) = channel();
        let result = session(
            &stop,
            |ready| {
                ready.send(())?;
                Err("service exited".into())
            },
            |handle| {
                handle
                    .send(Box::new(move || closed.send(()).unwrap()))
                    .unwrap();
                wait.recv_timeout(Duration::from_secs(3))?;
                Ok(())
            },
        );
        assert_eq!(result.unwrap_err().to_string(), "service exited");
    }
}
