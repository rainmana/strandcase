use std::process::ExitCode;

fn main() -> ExitCode {
    match strandcase_native::serve_from_env() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{}", server::error_report(&*error));
            ExitCode::FAILURE
        }
    }
}
