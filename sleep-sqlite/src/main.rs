use std::process::ExitCode;

fn main() -> ExitCode {
    seconds::main(
        "sleep-sqlite",
        "Transactional sleep: wait for SECONDS on a SQLite write lock.",
        sleep_sqlite::sleep,
    )
}
